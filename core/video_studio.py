import asyncio
import math
import re
import time
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core import brain  # V4.59: تطويل نص الريل عند خروجه من نطاق المدة
# V4.78 (بند ٤٧): استيراد على مستوى الموديول — الاستيراد المحلي جوه دالة كان بيخلّي `dg`
# غير معرّف في دالة تانية (NameError مبلوع)، فمعايرة معدل الحروف عمرها ما اشتغلت في التشغيل الحي.
from core import duration_guard as dg
from core.errors import QualityGateError  # V4.60: فشل بوابة جودة = مش عطل كود
from core.audio_studio import (
    assemble_continuous_reel_audio,
    build_karaoke_subtitle_steps,
    NarratorVoiceUnavailableError,
    get_media_duration,
    get_voice_speed,
    prepare_narration_for_tts,
    strip_arabic_diacritics,
    synthesize_reel_scenes_single_voice,
    master_continuous_wav_2pass,
    validate_scene_audio_speech,
    prepare_trimmed_scene_voice,
    plan_shared_speech_reference,
    remap_word_timings,
    synthesize_voice_with_timings,
    voice_provider_or_default,
)
from core.config import (
    PACKAGE_ATTEMPT_MIN_SEC,
    TASHKEEL_MIN_COVERAGE,
    ALLOW_SOLID_BG,
    AUDIO_SILENCE_REL_DB,
    AUDIO_SR,
    FFMPEG_RENDER_WORKERS,
    FPS,
    MASTER_VIDEO_CRF,
    MASTER_VIDEO_LEVEL,
    MASTER_VIDEO_MAXRATE_K,
    MASTER_VIDEO_PROFILE,
    MAX_REEL_SCENES,
    MAX_REEL_SEC,
    MAX_TELEGRAM_PREVIEW_MB,
    MIN_REEL_SCENES,
    MIN_REEL_SEC,
    NARRATOR_VOICE,
    REEL_COVER_MODE,
    REEL_H,
    PREVIEW_VIDEO_CRF,
    PREVIEW_VIDEO_LEVEL,
    PREVIEW_VIDEO_MAXRATE_K,
    PREVIEW_VIDEO_PROFILE,
    REEL_W,
    TEST_FIXTURES_DIR,
    VIDEO_GOP_FRAMES,
    XFADE_SEC,
    STAGE_CAP_MEDIA_SEC,
    STAGE_CAP_TTS_SEC,
    STAGE_CAP_RENDER_SEC,
)
from core.design_studio import (
    render_reel_standalone_cover,
    render_reel_subtitle_overlay,
    verify_all_editorial_fonts,
)
from core.errors import MediaSceneEmptyError
from core.media_studio import acquire_reel_media_assets, record_reel_clips
from core.memory import (
    append_audit_log,
    get_eligible_voice_candidates,
    load_series_state,
    log_warning,
    record_voice_rotation_prepared,
    redact_secrets,
)
from core.qa_gate import inspect_subtitle_overlay_safe_zone, inspect_video_quality_gate
from core.storage import is_gdrive_configured, upload_master_auto, upload_master_to_gdrive

assert ALLOW_SOLID_BG is False, "Solid backgrounds are permanently disabled."


def compute_audio_master_xfade_plan(
    scene_spans_s: list[tuple[float, float]],
    total_audio_dur_s: float,
) -> tuple[list[dict], list[float]]:
    """الصوت هو المرجع المطلق؛ عدد فريمات الفيديو يساوي ceil(طول الصوت × FPS) بالضبط بدون +3 وبدون -shortest حتى لا يُقص أي فريم من مشهد النهاية."""
    n = len(scene_spans_s)
    # V4.67: الانتقال لازم يطابق XFADE_SEC بالظبط — عند 30fps = 5 فريمات (167ms)، مش 4.
    default_ov = max(3, int(round(XFADE_SEC * FPS)))

    cut_frames: list[int] = [0]
    for i in range(n - 1):
        target_start_s = max(0.0, scene_spans_s[i][1] - 0.02)
        cf = max(cut_frames[-1] + 6, int(round(target_start_s * FPS)))
        cut_frames.append(cf)

    end_video_frame = max(cut_frames[-1] + 6, int(math.ceil(total_audio_dur_s * FPS)))
    cut_frames.append(end_video_frame)

    slot_frames = [cut_frames[i + 1] - cut_frames[i] for i in range(n)]
    plan: list[dict] = []
    cut_timestamps: list[float] = []

    for i in range(n):
        if i < n - 1:
            shortest = min(slot_frames[i], slot_frames[i + 1])
            ov = min(default_ov, max(2, shortest // 4))
            cut_timestamps.append(cut_frames[i + 1] / float(FPS))
        else:
            ov = 0

        visual_start_s = cut_frames[i] / float(FPS)
        voice_offset_in_clip_s = max(0.0, scene_spans_s[i][0] - visual_start_s)
        plan.append({
            "slot_frames": slot_frames[i],
            "video_frames": slot_frames[i] + ov,
            "overlap_frames": ov,
            "visual_start_s": visual_start_s,
            "voice_offset_in_clip_s": voice_offset_in_clip_s,
            "xfade_offset_s": cut_frames[i + 1] / float(FPS) if i < n - 1 else 0.0,
        })

    return plan, cut_timestamps


def _build_short_clip_filter_and_inputs(
    source_path: Path,
    scene_dur: float,
    video_frames: int,
    *,
    source_dur_s: float | None = None,
) -> tuple[list[str], str, str]:
    src_dur = source_dur_s
    if src_dur is None:
        try:
            src_dur = get_media_duration(source_path)
        except Exception:
            src_dur = scene_dur

    scale_tail = (
        f"fps={FPS},"
        f"scale={REEL_W}:{REEL_H}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={REEL_W}:{REEL_H},"
        f"eq=contrast=1.04:saturation=0.90:brightness=-0.02,"
        f"format=rgba[v0]"
    )

    if src_dur >= (scene_dur - 0.04):
        return ["-threads", "1", "-i", str(source_path)], f"[0:v]{scale_tail}", "direct"

    ratio = scene_dur / max(0.25, src_dur)
    if ratio <= 1.35:
        return (
            ["-threads", "1", "-i", str(source_path)],
            f"[0:v]setpts={ratio:.5f}*PTS,{scale_tail}",
            "smooth_slowmo",
        )

    # V4.78 (بند ١٥٨): ممنوع الـpingpong (ذهاب وعودة) — بيبان كأن المشهد بيتكرر.
    # البديل: لفّ أمامي بس، والمسار الحقيقي إن الميديا تختار كليب أطول من الصوت (بند ١٥٩).
    cycles_needed = max(1, int(math.ceil(scene_dur / max(0.25, src_dur))))
    print(f"SHORT_CLIP_FORWARD_LOOP: src={src_dur:.2f}s scene={scene_dur:.2f}s "
          f"loops={cycles_needed} (بلا pingpong)", flush=True)
    fwd_chain = (
        f"[0:v]fps={FPS},scale={REEL_W}:{REEL_H}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={REEL_W}:{REEL_H},eq=contrast=1.04:saturation=0.90:brightness=-0.02"
    )
    if cycles_needed > 1:
        fwd_chain += f",loop=loop={cycles_needed - 1}:size=32767:start=0"
    fwd_chain += ",setpts=PTS-STARTPTS,format=rgba[v0]"
    return ["-threads", "1", "-i", str(source_path)], fwd_chain, "forward_loop"


def _render_scene_clip(
    source_path: Path,
    is_video: bool,
    overlay_segments: list[tuple[Path, float, float]],
    video_frames: int,
    out_mp4: Path,
    scene_idx: int = 0,
    x264_preset: str = "medium",
    is_last_scene: bool = False,
):
    scene_dur = video_frames / float(FPS)
    if is_video:
        inputs, base_chain, _ = _build_short_clip_filter_and_inputs(source_path, scene_dur, video_frames)
    else:
        zoom_step = 0.12 / max(1, video_frames)
        inputs = ["-loop", "1", "-i", str(source_path)]
        base_chain = (
            f"[0:v]scale=2160:3840:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=2160:3840,"
            f"zoompan=z='min(1.14,1.0+{zoom_step:.6f}*on)':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={video_frames}:s={REEL_W}x{REEL_H}:fps={FPS},"
            f"eq=contrast=1.04:saturation=0.90:brightness=-0.02,"
            f"format=rgba[v0]"
        )

    for ovl_p, _, _ in overlay_segments:
        inputs.extend(["-i", str(ovl_p)])

    filter_parts = [base_chain]
    n_segs = len(overlay_segments)
    for i, (_, st, en) in enumerate(overlay_segments):
        in_l = f"[v{i}]"
        out_l = f"[v{i + 1}]" if i < n_segs - 1 else "[vfinal]"
        if is_last_scene and i == n_segs - 1:
            cond = f"gte(t,{st:.3f})"
        else:
            cond = f"gte(t,{st:.3f})*lt(t,{en:.3f})"
        filter_parts.append(f"{in_l}[{i + 1}:v]overlay=0:0:eof_action=repeat:enable='{cond}'{out_l}")

    final_label = "[vfinal]" if n_segs > 0 else "[v0]"
    filter_parts.append(f"{final_label}format=yuv420p[vout]")

    subprocess.run(
        [
            "ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filter_parts), "-map", "[vout]", "-an",
            "-frames:v", str(video_frames), "-r", str(FPS),
            "-threads", "2", "-c:v", "libx264", "-preset", x264_preset, "-x264-params", "rc-lookahead=12:sync-lookahead=0:threads=2",
            "-profile:v", MASTER_VIDEO_PROFILE, "-level", MASTER_VIDEO_LEVEL,
            "-crf", str(MASTER_VIDEO_CRF),
            "-maxrate", f"{MASTER_VIDEO_MAXRATE_K}k", "-bufsize", f"{MASTER_VIDEO_MAXRATE_K * 2}k",
            "-g", str(VIDEO_GOP_FRAMES), "-keyint_min", str(VIDEO_GOP_FRAMES), "-sc_threshold", "0", "-bf", "2",
            "-pix_fmt", "yuv420p", str(out_mp4),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def ensure_yuv420p(path: Path, *, color_range: str = "tv") -> dict:
    """V4.87 (بند ٢٢٢): يضمن إن مخرج الريل `yuv420p` بنطاق `tv` قبل بوابة الجودة.

    التشغيل الحقيقي رفض الماستر بـ`yuvj420p` (full-range) — ده بيطلع لما ffmpeg بياخد مدخلات
    JPEG/صور full-range وما بيحوّلش النطاق. إنستجرام بعد كده بيعيد الضغط والألوان بتتقلب على
    الموبايل. هنا بنقيس المخرج فعليًا، ولو مش yuv420p/limited بنعيد ترميزه مرة واحدة.
    """
    import json as _json

    src = Path(str(path))
    info = {"path": str(src), "pix_fmt_before": "", "pix_fmt_after": "", "reencoded": False}
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=pix_fmt,color_range", "-of", "json", str(src)],
            capture_output=True, text=True, timeout=60, check=False)
        data = _json.loads(probe.stdout or "{}")
        streams = data.get("streams") or [{}]
        info["pix_fmt_before"] = str(streams[0].get("pix_fmt") or "")
        info["color_range"] = str(streams[0].get("color_range") or "")
    except Exception as exc:  # noqa: BLE001 - القياس مش حرج، الترميز الافتراضي آمن
        log_warning("video_studio", "pix_fmt_probe_failed", exc)
        return info

    if info["pix_fmt_before"] == "yuv420p" and info.get("color_range") in ("tv", "limited", ""):
        return info

    tmp = src.with_suffix(".yuv420p.mp4")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", str(MASTER_VIDEO_CRF),
             # V5.13 (بند ٢٩٦): الإعادة دي كانت بتخرج High لأنها بلا `-profile:v`، وبوابة
             # التوافق بعدها بترفض الحزمة: «بروفايل الفيديو (High) غير مطابق». البروفايل
             # المطلوب بيتحدد هنا صراحة زي باقي مسارات الترميز.
             "-profile:v", MASTER_VIDEO_PROFILE, "-level", MASTER_VIDEO_LEVEL,
             "-pix_fmt", "yuv420p", "-color_range", color_range,
             "-vf", f"scale=in_range=full:out_range={color_range}" if color_range == "tv" else "null",
             "-c:a", "copy", "-movflags", "+faststart", str(tmp)],
            capture_output=True, timeout=600, check=False)
        if tmp.exists() and tmp.stat().st_size > 0:
            tmp.replace(src)
            info["reencoded"] = True
            info["pix_fmt_after"] = "yuv420p"
            print(f"MASTER_PIX_FMT_FIXED: {src.name} {info['pix_fmt_before'] or '?'} → yuv420p "
                  f"(range={color_range})", flush=True)
        else:
            print(f"MASTER_PIX_FMT_FIX_FAILED: {src.name} — الترميز ما أنتجش ملف", flush=True)
    except Exception as exc:  # noqa: BLE001
        log_warning("video_studio", "pix_fmt_reencode_failed", exc)
        print(f"MASTER_PIX_FMT_FIX_FAILED: {src.name} — {type(exc).__name__}", flush=True)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
    return info


def _concat_and_mux_exact_frames(
    video_clips: list[Path],
    scene_plan: list[dict],
    master_audio_path: Path,
    out_master_mp4: Path,
    x264_preset: str = "medium",
):
    n = len(video_clips)
    total_video_frames = sum(int(p["slot_frames"]) for p in scene_plan)
    video_only_mp4 = out_master_mp4.with_suffix(".video_only.mp4")

    try:
        v_inputs: list[str] = []
        for cp in video_clips:
            v_inputs.extend(["-threads", "1", "-i", str(cp)])

        if n == 1:
            subprocess.run(
                [
                    "ffmpeg", "-y", *v_inputs,
                    "-map", "0:v:0", "-an",
                    "-r", str(FPS),
                    "-frames:v", str(total_video_frames),
                    "-threads", "2", "-c:v", "libx264", "-preset", x264_preset, "-x264-params", "rc-lookahead=12:sync-lookahead=0:threads=2",
                    "-profile:v", MASTER_VIDEO_PROFILE, "-level", MASTER_VIDEO_LEVEL,
                    "-crf", str(MASTER_VIDEO_CRF),
                    "-maxrate", f"{MASTER_VIDEO_MAXRATE_K}k", "-bufsize", f"{MASTER_VIDEO_MAXRATE_K * 2}k",
                    "-g", str(VIDEO_GOP_FRAMES), "-keyint_min", str(VIDEO_GOP_FRAMES), "-sc_threshold", "0", "-bf", "2",
                    "-pix_fmt", "yuv420p", str(video_only_mp4),
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        else:
            filter_parts: list[str] = []
            for i in range(n):
                filter_parts.append(f"[{i}:v]settb=AVTB,fps={FPS},format=yuv420p[s{i}]")

            prev_label = "[s0]"
            for i in range(n - 1):
                ov_dur_s = scene_plan[i]["overlap_frames"] / float(FPS)
                offset_s = scene_plan[i]["xfade_offset_s"]
                next_label = f"[x{i + 1}]" if i < n - 2 else "[vout]"
                filter_parts.append(
                    f"{prev_label}[s{i + 1}]xfade=transition=fade:duration={ov_dur_s:.6f}:offset={offset_s:.6f}{next_label}"
                )
                prev_label = next_label

            subprocess.run(
                [
                    "ffmpeg", "-y", *v_inputs,
                    "-filter_complex", ";".join(filter_parts),
                    "-map", "[vout]", "-an",
                    "-r", str(FPS),
                    "-frames:v", str(total_video_frames),
                    "-threads", "2", "-c:v", "libx264", "-preset", x264_preset, "-x264-params", "rc-lookahead=12:sync-lookahead=0:threads=2",
                    "-profile:v", MASTER_VIDEO_PROFILE, "-level", MASTER_VIDEO_LEVEL,
                    "-crf", str(MASTER_VIDEO_CRF),
                    "-maxrate", f"{MASTER_VIDEO_MAXRATE_K}k", "-bufsize", f"{MASTER_VIDEO_MAXRATE_K * 2}k",
                    "-g", str(VIDEO_GOP_FRAMES), "-keyint_min", str(VIDEO_GOP_FRAMES), "-sc_threshold", "0", "-bf", "2",
                    "-pix_fmt", "yuv420p", str(video_only_mp4),
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", str(video_only_mp4),
                "-i", str(master_audio_path),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_SR), "-ac", "2",
                "-movflags", "+faststart",
                str(out_master_mp4),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    finally:
        video_only_mp4.unlink(missing_ok=True)


_concat_and_mux_with_xfade_shortest = _concat_and_mux_exact_frames


def _create_telegram_preview_copy(
    master_mp4: Path,
    preview_mp4: Path,
    duration_s: float,
    expected_video_frames: int | None = None,
    x264_preset: str = "medium",
    master_audio_path: Path | None = None,
) -> Path:
    size_cap_kbps = int((15.5 * 8192) / max(15.0, duration_s)) - 128
    target_kbps = max(900, min(PREVIEW_VIDEO_MAXRATE_K, size_cap_kbps))
    prev_video_only = preview_mp4.with_suffix(".video_only.mp4")

    try:
        v_cmd = [
            "ffmpeg", "-y", "-threads", "1", "-i", str(master_mp4),
            "-map", "0:v:0", "-an",
            "-r", str(FPS),
        ]
        if expected_video_frames and expected_video_frames > 0:
            v_cmd.extend(["-frames:v", str(int(expected_video_frames))])
        v_cmd.extend([
            "-threads", "2", "-c:v", "libx264", "-preset", x264_preset, "-x264-params", "rc-lookahead=12:sync-lookahead=0:threads=2",
            "-profile:v", PREVIEW_VIDEO_PROFILE, "-level", PREVIEW_VIDEO_LEVEL,
            "-crf", str(PREVIEW_VIDEO_CRF),
            "-maxrate", f"{target_kbps}k", "-bufsize", f"{target_kbps * 2}k",
            "-g", str(VIDEO_GOP_FRAMES), "-keyint_min", str(VIDEO_GOP_FRAMES), "-sc_threshold", "0", "-bf", "2",
            "-pix_fmt", "yuv420p", str(prev_video_only),
        ])
        subprocess.run(v_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        audio_in = master_audio_path if (master_audio_path is not None and master_audio_path.exists()) else master_mp4
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", str(prev_video_only),
                "-i", str(audio_in),
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "128k", "-ar", str(AUDIO_SR), "-ac", "2",
                "-movflags", "+faststart",
                str(preview_mp4),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    finally:
        prev_video_only.unlink(missing_ok=True)
    return preview_mp4


# V4.59: ميزانية نداء تطويل النص (مش نداء توليد كامل) — عشان التعديل ماياكلش وقت الـjob
EXTEND_SCRIPT_BUDGET_SEC = 75.0


class DurationOutOfRangeError(RuntimeError):
    """
    V4.55 (بند 3): المدة بره النطاق المعتمد — استثناء خاص عشان التشغيل يعمل **محاولة تعديل واحدة**
    (سرعة النطق أو المشاهد) قبل ما يفشل، بدل الفشل الفوري زي ما كان بيحصل (42.71ث و65.00ث).
    """

    def __init__(self, duration_s: float, min_dur: float, max_dur: float, issues: list[str] | None = None):
        self.duration_s = float(duration_s)
        self.min_dur = float(min_dur)
        self.max_dur = float(max_dur)
        self.issues = list(issues or [])
        super().__init__(
            f"مدة الريل ({self.duration_s:.2f}ث) خارج النطاق المعتمد ({self.min_dur}–{self.max_dur}ث)"
        )


# V4.63 (بند ٩): plan_duration_retry اتشال — مفيش تعديل سرعة/حذف مشهد.
# أي مدة خارج النطاق بتتعالج بإعادة توليد النص فعلياً (brain.regenerate_reel_script_for_duration).


async def build_editorial_reel(content: dict, work_dir: Path, pkg_id: str, *, local_test: bool = False, offline_fixture: bool = False, voice_speed: float | None = None, candidate_voices: list[str] | None = None, deadline_mono: float | None = None) -> tuple[Path, Path, Path, Path | None, dict]:
    """
    يبني ريلز متكامل. أولوية سرعة الصوت: وسيط `voice_speed` الصريح -> `content["voice_speed"]` -> `1.0` في `offline_fixture` -> المتغير البيئي `VOICE_SPEED`.

    V4.61: مفيش أي «تطويل بعد الرندر». لو المدة طلعت بره النطاق، العلاج **إعادة توليد كاملة للسكريبت
    من الأول** بتعليمة تصحيحية صريحة (كام ثانية وكام حرف ناقصين) — لحد `MAX_DURATION_ATTEMPTS` محاولات،
    وبعدها الفشل برسالة فيها مدة كل محاولة. عدد المشاهد وطول كل مشهد بيتحددوا وقت التوليد نفسه
    (`core.duration_guard.generation_target_spec`) عشان الحالة دي متحصلش من الأصل.
    """
    cur_content = dict(content)
    cur_speed = voice_speed
    attempts: list[dict] = []
    last_err: DurationOutOfRangeError | None = None
    out = None

    # V4.87 (بند ٢٢٦): ذاكرة رفض الميديا للحزمة الواحدة — المقاطع المرفوضة (ظلام/تكرار) في
    # محاولة أولى ما ترجعش في المحاولة اللي بعدها. اللوج الحقيقي رفض نفس ٤ مقاطع في كل محاولة.
    try:
        from core.media_studio import reset_package_rejections as _reset_rej
        _reset_rej()
    except Exception:  # noqa: BLE001
        pass
    for attempt_no in range(1, dg.MAX_DURATION_ATTEMPTS + 1):
        # V4.78 (بند ٣٩): ميزانية الحزمة بتتفحص قبل **كل** محاولة رندر — مش مرة واحدة قبل الحلقة.
        if deadline_mono is not None:
            _left = float(deadline_mono) - time.monotonic()
            # V5.15 (بند ٣٠٥): ممنوع نبدأ شغل مستحيل يخلص. لو المتبقي أقل من احتياج محاولة كاملة:
            # لو عندنا محاولة ناجحة بالفعل ⇒ بنسلّمها؛ ولو مفيش ⇒ بنوقف بسبب مكتوب.
            _need = float(PACKAGE_ATTEMPT_MIN_SEC)
            if _left < _need:
                print(f"PACKAGE_BUDGET_STOP: remaining={round(_left, 1)}s needed={_need:.0f}s "
                      f"attempt={attempt_no} has_result={out is not None}", flush=True)
                try:
                    append_audit_log({"action": "package_budget_stop", "pkg_id": pkg_id,
                                      "attempt": attempt_no, "remaining_s": round(_left, 1),
                                      "needed_s": _need, "delivered_existing": out is not None})
                except Exception:  # noqa: BLE001
                    pass
                if out is not None:
                    break
                from core.errors import PackageLevelError as _PLE2
                raise _PLE2(
                    f"ميزانية الحزمة لا تكفي محاولة رندر (المتبقي {round(_left, 1)}ث، المطلوب {_need:.0f}ث) — "
                    "الحزمة اتحفظت بدل ما تبدأ وتُقطع."
                )
            if _left < 240.0:
                print(f"PACKAGE_WALL_BUDGET_EXHAUSTED_IN_RENDER: attempt={attempt_no} left={round(_left, 1)}s", flush=True)
                try:
                    append_audit_log({"action": "package_wall_budget_exceeded", "stage": "render_attempt",
                                      "attempt": attempt_no, "left_s": round(_left, 1)})
                except Exception:  # noqa: BLE001
                    pass
                from core.errors import PackageLevelError as _PLE
                raise _PLE(
                    f"ميزانية الحزمة الزمنية خلصت قبل محاولة الرندر {attempt_no} (المتبقي {round(_left, 1)}ث) — "
                    "الحزمة اتحفظت للإعادة بدل ما الجوب يتقتل."
                )
        try:
            # V4.87 (بند ٢٢٧): كل محاولة بتاخد **نصيبها** من ميزانية الحزمة، مش الميزانية كلها.
            # قبل كده ٣ محاولات × رندر كامل = 1212ث في خطوة سقفها 1200ث → الخطوة ضربت timeout.
            _attempt_deadline = deadline_mono
            if deadline_mono is not None:
                _left_now = float(deadline_mono) - time.monotonic()
                _attempts_left = max(1, dg.MAX_DURATION_ATTEMPTS - attempt_no + 1)
                _share = max(60.0, _left_now / float(_attempts_left))
                _attempt_deadline = min(float(deadline_mono), time.monotonic() + _share)
                print(f"RENDER_ATTEMPT_BUDGET: attempt={attempt_no}/{dg.MAX_DURATION_ATTEMPTS} "
                      f"share={round(_share, 1)}s left={round(_left_now, 1)}s", flush=True)
            out = await _build_editorial_reel_once(
                cur_content, work_dir, pkg_id, local_test=local_test, offline_fixture=offline_fixture,
                voice_speed=cur_speed, candidate_voices=candidate_voices,
                deadline_mono=_attempt_deadline,
            )
            break
        except DurationOutOfRangeError as err:
            last_err = err
            if float(err.duration_s) < float(err.min_dur):
                try:
                    _def_s = float(err.min_dur) - float(err.duration_s)
                    print(f"DURATION_SHORT_RETRY: got={round(float(err.duration_s), 2)}s "
                          f"target={err.min_dur}s adding={int(round(_def_s * float(dg.effective_chars_per_sec())))} chars "
                          f"attempt={attempt_no}", flush=True)
                except Exception:  # noqa: BLE001
                    pass
            attempts.append({
                "attempt": attempt_no,
                "duration_s": round(err.duration_s, 2),
                "scenes": len(cur_content.get("scenes") or []),
                "estimated_s": dg.duration_report(cur_content.get("scenes") or [])["estimated_s"],
            })
            log_warning("video_studio", "duration_out_of_range",
                        f"محاولة {attempt_no}/{dg.MAX_DURATION_ATTEMPTS}: {err.duration_s:.2f}ث")
            if attempt_no >= dg.MAX_DURATION_ATTEMPTS:
                break
            # V4.61: العلاج الوحيد = إعادة توليد كاملة من الأول بتعليمة تصحيحية
            try:
                regenerated = await asyncio.to_thread(
                    brain.regenerate_reel_script_for_duration, cur_content, err.duration_s,
                    min_s=err.min_dur, max_s=err.max_dur,
                )
            except Exception as exc:  # noqa: BLE001
                log_warning("video_studio", "duration_regeneration_failed", exc)
                regenerated = None
            if not regenerated:
                # إعادة التوليد نفسها فشلت (مزوّد/شبكة) — محاولة تانية لحد ما المحاولات تخلص
                attempts[-1]["adjust"] = "regeneration_failed"
                continue
            new_content = dict(cur_content)
            new_content.update({k: v for k, v in regenerated.items() if v not in (None, "", [], {})})
            cur_content = new_content
            attempts[-1]["adjust"] = "full_regeneration"
            append_audit_log({"action": "reel_duration_full_regeneration", "pkg_id": pkg_id,
                              "attempt": attempt_no, "previous_duration_s": round(err.duration_s, 2),
                              "new_scenes": len(new_content.get("scenes") or [])})
            continue

    if out is None:
        tried = "، ".join(f"محاولة {a['attempt']}: {a['duration_s']}ث" for a in attempts) or "لا محاولات"
        _short_fail = bool(last_err is not None and float(last_err.duration_s) < float(last_err.min_dur))
        raise QualityGateError(
            ("DURATION_SHORT_AFTER_ATTEMPTS: " if _short_fail else "")
            + f"فشل الريل بعد {len(attempts)} محاولات: {tried} — لسه خارج "
            f"{(last_err.min_dur if last_err else MIN_REEL_SEC)}–{(last_err.max_dur if last_err else MAX_REEL_SEC)}ث "
            "حتى بعد إعادة توليد السكريبت من الأول. محتاج مراجعة يدوية للفكرة أو النص."
        ) from last_err

    meta = out[4] if len(out) > 4 and isinstance(out[4], dict) else {}
    if attempts:
        meta["duration_retry"] = {
            "attempts": attempts,
            "attempts_used": len(attempts),
            "final_duration_s": round(float(meta.get("duration_s") or 0.0), 2),
        }
    return out


class PlainBackgroundError(RuntimeError):
    """V4.80 (بند ١٨٤): مشهد خلفيته شبه سادة — مرفوض قبل الرندر."""


def karaoke_visible_counts(k_steps: list, total_words: int, *, first_scene_full: bool = False) -> list[int]:
    """V4.83 (بند ٢٠٨): عدد الكلمات الظاهرة في كل خطوة — عدّاد تراكمي على الجملة كلها.

    قبل كده كان `len(g_words)` (كلمات المجموعة الحالية، ٤ بحد أقصى)، والرسم بيقص على
    `words[:visible]` من أول الجملة — فالتظليل كان بيقف عند أول كام كلمة والباقي ثابت.
    """
    counts: list[int] = []
    seen = 0
    for step in k_steps or []:
        g_words, active_idx = step[0], int(step[1])
        counts.append(min(int(total_words), seen + active_idx + 1))
        if active_idx >= len(g_words) - 1:
            seen += len(g_words)
    if first_scene_full and counts:
        return [int(total_words)] * len(counts)
    return counts


class SceneTextEmptyError(RuntimeError):
    """V4.83 (بند ٢٠٧): مشهد فيه صوت ومفيش نص على الشاشة — عبدالله شافه في ريلز منشورة."""


def ensure_scene_text_present(scenes: list[dict], display_narrations: list[str]) -> list[str]:
    """بوابة: أي مشهد ليه narration لازم يطلع عليه نص فعلي.

    لو نص العرض فاضي والنطق موجود، بنملأه من النطق من غير تشكيل (المعروض بيتكتب بلا حركات)
    وبنطبع `SCENE_TEXT_FILLED`. لو الاتنين فاضيين، المشهد مرفوض — ممنوع ريل بصوت بلا كلام مكتوب.
    """
    from core.audio_studio import strip_arabic_diacritics

    out = list(display_narrations or [])
    for i, sc in enumerate(scenes or []):
        spoken = str(sc.get("narration_tts") or sc.get("narration") or "").strip()
        shown = str(out[i] if i < len(out) else "").strip()
        if shown:
            continue
        if spoken:
            out[i] = strip_arabic_diacritics(spoken).strip()
            print(f"SCENE_TEXT_FILLED: scene={i + 1} من النطق ({len(out[i])} حرف)", flush=True)
            continue
        raise SceneTextEmptyError(
            f"المشهد {i + 1} فيه صوت بس مفيش نص على الشاشة (نص العرض فاضي والنطق فاضي)")
    return out


def narration_requires_diacritics() -> bool:
    """V4.91 (بند ٢٣٦): هل نُلزم التشكيل الكامل قبل النطق؟

    عناصر المكتبة مخزّنة **بلا تشكيل** (نسبة 0.00)، وحد التشكيل 0.48، وتشكيلها محتاج LLM —
    والمكتبة بتشتغل أصلاً لما المزوّدين واقعين. يعني المكتبة كانت بتفشل في اللحظة اللي
    اتعملت عشانها. فمسار المكتبة بينطق بلا إلزام تشكيل (مع تحذير مسجّل)، ومسار التوليد
    العادي بيفضل بإلزامه زي ما هو.
    """
    try:
        from core import brain as _br
        if str((getattr(_br, "_LIB_FALLBACK_MARK", {}) or {}).get("id") or ""):
            print("TTS_DIACRITICS_NOT_REQUIRED: library_item — نطق بلا إلزام تشكيل", flush=True)
            return False
    except Exception:  # noqa: BLE001
        pass
    return True


def _plain_background_guard(media: list, work_scenes: list) -> list:
    """V5.03 (بند ٢٦٩): أي مشهد خلفيته سادة = مرفوض (قاعدة عبدالله ١٢ ديسمبر).

    السلوك المعلن والمختبر سلوكيًا:
      1) لو فيه مشهد سليم ⇒ المشهد السادة **بيستعير كليبه** (`SCENE_PLAIN_REPLACED_FROM_NEIGHBOUR`):
         ممنوع فريم لون، ومش بنقصّر الريل.
      2) لو مفيش مشهد سليم نستعير منه ⇒ `PlainBackgroundError` بالمشهد الأول غير المحلول.
         اللي بيلتقطه حلقة الإزالة في `acquire_scene_media_with_quality_fallback`:
         **المشهد بيتشال** طالما العدد فوق `MIN_REEL_SCENES`، و**الحزمة تفشل** عند الحد الأدنى.
    """
    from core.media_studio import scene_frame_richness as _richness
    _plain: list[int] = []
    for _i, _m in enumerate(media or []):
        _path = str((_m or {}).get("path") or "")
        if not _path:
            continue
        _rep = _richness(Path(_path), bool((_m or {}).get("media_kind") == "video"))
        if _rep.get("measured") and _rep.get("dark"):
            # V5.10 (بند ٢٨٤): فريم غامق = مرفوض بنفس مسار الخلفية السادة (استعارة كليب جار،
            # وبعدها الإزالة) — مش بس بيتسجل في اللوج.
            print(f"SCENE_DARK_FRAME: scene={_i + 1} mean={_rep.get('mean')} std={_rep.get('std')} "
                  f"clip={(_m or {}).get('clip_id') or '-'}", flush=True)
            try:
                append_audit_log({"action": "scene_dark_frame", "scene": _i + 1,
                                  "mean": _rep.get("mean"), "std": _rep.get("std")})
            except Exception:  # noqa: BLE001
                pass
        if _rep.get("measured") and (_rep.get("plain") or _rep.get("dark")):
            _plain.append(_i + 1)
            print(f"SCENE_PLAIN_BACKGROUND: scene={_i + 1} std={_rep.get('std')} "
                  f"edges={_rep.get('edges')} clip={(_m or {}).get('clip_id') or '-'}", flush=True)
            try:
                (work_scenes[_i] if _i < len(work_scenes) else {}).setdefault("plain_background", True)
            except Exception:  # noqa: BLE001
                pass
    if _plain:
        print(f"SCENE_PLAIN_BACKGROUND_SCENES: {','.join(str(x) for x in _plain)}", flush=True)
        try:
            append_audit_log({"action": "scene_plain_background", "scenes": _plain,
                              "first_scene": 1 in _plain})
        except Exception:  # noqa: BLE001
            pass
        # V5.02 (بند ٢٦٨): أي مشهد بخلفية سادة = مرفوض، مش الأول بس. عبدالله شاف ٣ فريمات
        # برتقالي متدرّج بلا أي صورة في ريل حقيقي، والبوابة كانت بترفض المشهد الأول فقط
        # والباقي بيتسجل في اللوج وبيمر. دلوقتي المشهد السادة بيتشال وبيتعاد اختيار ميديا له.
        # V5.02: قبل ما نشيل المشهد — نستعير كليب مشهد مجاور نجح (أحسن من فريم لون،
        # ومش بيقصّر الريل). لو مفيش جار سليم، بنرفع الاستثناء والمشهد بيتشال.
        _rich_idx = [i for i in range(len(media or []))
                     if (i + 1) not in _plain and str((media[i] or {}).get("path") or "")]
        _unresolved: list[int] = []
        for _pi in _plain:
            _zero = _pi - 1
            _donor = None
            for _cand in _rich_idx:
                if abs(_cand - _zero) <= 2:
                    _donor = _cand
                    break
            if _donor is None and _rich_idx:
                _donor = _rich_idx[0]
            if _donor is None:
                _unresolved.append(_pi)
                continue
            media[_zero] = dict(media[_donor])
            print(f"SCENE_PLAIN_REPLACED_FROM_NEIGHBOUR: scene={_pi} donor_scene={_donor + 1} "
                  f"clip={(media[_donor] or {}).get('clip_id') or '-'}", flush=True)
            try:
                append_audit_log({"action": "scene_plain_replaced_from_neighbour",
                                  "scene": _pi, "donor_scene": _donor + 1})
            except Exception:  # noqa: BLE001
                pass
        if _unresolved:
            raise PlainBackgroundError(
                f"خلفية سادة في المشهد {_unresolved[0]} (std/edges واطية) — ممنوع فريم فاضي أو "
                "خلفية سادة بين المشاهد، ومفيش مشهد سليم نستعير منه. لازم كليب تاني."
            )
    return media


def acquire_scene_media_with_quality_fallback(
    scenes: list[dict],
    work_dir: Path,
    *,
    current_reel_number: int,
    visual_family: str = "",
    topic_tag: str = "",
    commit_clips: bool = False,
) -> tuple[list[dict], list[dict], dict]:
    """V4.66: الجودة أهم من عدد المشاهد.

    كل مشهد لازم كليب بعرض 1080 على الأقل (ممنوع تكبير كليب أصغر وتسميته 1080p). لو مشهد
    مش لاقي مصدر مطابق، بنشيل مشاهد من الآخر لحد ما التحصيل ينجح، بحد أدنى MIN_REEL_SCENES.
    بيرجّع (المشاهد اللي اتحصلت فعلاً، الميديا، الإحصائيات) عشان اللي بعده يبني على العدد الحقيقي.
    """
    work_scenes = list(scenes)
    while True:
        try:
            media, stats = acquire_reel_media_assets(
                work_scenes, work_dir, current_reel_number=current_reel_number,
                visual_family=visual_family, topic_tag=topic_tag, commit_clips=commit_clips,
            )
            # V5.03 (بند ٢٦٩): بوابة الخلفية السادة **جوه** الحلقة، عشان المشهد السادة يتشال
            # بنفس مسار الإزالة بدل ما الحزمة تفشل فورًا بعد الحلقة.
            media = _plain_background_guard(media, work_scenes)
            break
        except (MediaSceneEmptyError, PlainBackgroundError) as scene_exc:
            if len(work_scenes) <= MIN_REEL_SCENES:
                raise
            # V4.67 (بند ١): ممنوع نفقد المشهد الأخير — هو اللي فيه السؤال التفاعلي، وبوابة الجودة
            # بترفض الريل من غيره. بنشيل المشهد اللي فشل لو مش الأخير، وإلا اللي قبله.
            _drop_at = None
            _m = re.search(r"المشهد\s+(\d+)", str(scene_exc))
            if _m:
                _failed_idx = int(_m.group(1)) - 1
                if 0 <= _failed_idx < len(work_scenes) - 1:
                    _drop_at = _failed_idx
            if _drop_at is None:
                _drop_at = max(0, len(work_scenes) - 2)
            _dropped = work_scenes.pop(_drop_at)
            print(f"SCENE_DROPPED: scene={_drop_at + 1} reason=quality "
                  f"narration={str((_dropped or {}).get('narration') or '')[:70]!r}", flush=True)
            log_warning("video_studio", "scene_dropped_for_quality",
                        f"عدد المشاهد بقى {len(work_scenes)} (اتشال المشهد {_drop_at + 1} مش الأخير): {scene_exc}")
    stats = dict(stats or {})
    if len(work_scenes) != len(scenes):
        stats["scenes_dropped_for_quality"] = True
        stats["scenes_before_quality_drop"] = len(scenes)
        try:
            append_audit_log({"action": "reel_scenes_dropped_for_quality",
                              "scenes": len(work_scenes), "before": len(scenes),
                              "reason": "no_1080p_source"})
        except Exception:
            pass
    return work_scenes, media, stats


def record_master_local_only(pkg_id: str, master_path: Path, work_dir: Path) -> dict:
    """V4.78 (بند ١٦٥): Drive/GitHub مش متاحين؟ الماستر يتحفظ محلياً في الأرتيفاكت
    وبيطبع `MASTER_LOCAL_ONLY: pkg=… size=…` والنشر بيكمّل — الحزمة مابتتقفلش."""
    src = Path(str(master_path))
    mb = round(src.stat().st_size / (1024 * 1024), 2) if src.exists() else 0.0
    dst = Path(str(work_dir)) / f"master_{pkg_id}_local.mp4"
    saved = False
    try:
        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            saved = dst.exists()
    except Exception as exc:  # noqa: BLE001
        log_warning("video_studio", "master_local_copy_failed", exc)
    print(f"MASTER_LOCAL_ONLY: pkg={pkg_id} size={mb:.2f}MB saved={saved} path={dst}", flush=True)
    try:
        append_audit_log({"action": "master_local_only", "pkg_id": pkg_id, "master_mb": mb,
                          "saved": saved, "path": str(dst)})
    except Exception:  # noqa: BLE001
        pass
    return {"master_local_only": True, "master_local_mb": mb, "master_local_path": str(dst) if saved else "",
            "size_label": f"{mb:.2f}MB"}


def alert_master_upload_failure(pkg_id: str, master_mb: float, error: str) -> dict:
    """V4.77 (بند ١٠): تنبيه واحد واضح للمالك لما رفع الماستر يفشل على كل الـbackends.

    بيسجّل سطر أوديت (master_upload_failed_owner_alert) وبيبعت رسالة واحدة فيها حجم الماستر
    وسببه وإيه اللي يتظبط — بدل ما الفشل يفضل جوه اللوج لوحده. مابيغيّرش قرار النشر:
    master_upload_failed بيفضل False والقرار (أ)/(ب) لصاحب المشروع.
    """
    mb = round(float(master_mb or 0.0), 2)
    err = str(error or "")
    out: dict = {"audited": False, "notified": False}
    try:
        append_audit_log({"action": "master_upload_failed_owner_alert", "pkg_id": pkg_id,
                          "master_mb": mb, "error": err[:200]})
        out["audited"] = True
    except Exception:  # noqa: BLE001
        pass
    try:
        from core.telegram_ui import notify as _notify
        _notify(
            f"⚠️ فشل رفع الماستر ({mb:.1f} ميجا) للحزمة {pkg_id}:\n"
            f"{err[:300]}\n"
            "لو مفيش أي backend شغال، النشر هيتقفل برسالة «مفيش ماستر كامل للحزمة» — "
            "راجع GITHUB_TOKEN (contents: write) أو إعداد الدرايف.",
            silent=False,
        )
        out["notified"] = True
    except Exception:  # noqa: BLE001
        pass
    return out


def trim_scenes_after_tts(scenes: list[dict], raw_voice_paths: list[Path], *,
                          max_sec: float | None = None, min_scenes: int | None = None) -> tuple[list[int], dict]:
    """V4.78 (بند ٣٧): قصّ على **المدد الحقيقية** بعد النطق — مش على تقدير النص.

    يرجّع (فهارس المشاهد المحفوظة، تقرير). بيشيل أقصر مشهد أوسط (الأول والسؤال الأخير محفوظين دايماً)
    لحد ما مجموع الصوت الحقيقي يدخل تحت السقف. صفر نداءات نموذج، ورندر واحد صح.
    """
    from core.config import MAX_REEL_SEC, MIN_REEL_SEC, MIN_REEL_SCENES, REEL_SCENE_FLOOR_HARD

    limit = float(MAX_REEL_SEC if max_sec is None else max_sec)
    # V4.78 (بند ٥٤): الأرضية في القصّ ٥ مشاهد (الأول وسؤال الإغلاق محفوظين) — ٧ كانت بتخلّي
    # السقف مستحيل: صوت خام 112ث بأرضية ٧ مشاهد عمره ما يدخل 60.5ث.
    floor_n = int(REEL_SCENE_FLOOR_HARD if min_scenes is None else min_scenes)

    durs: list[float] = []
    for p in raw_voice_paths:
        try:
            durs.append(float(get_media_duration(Path(p))))
        except Exception:  # noqa: BLE001
            durs.append(0.0)
    keep = list(range(len(scenes)))
    total = sum(durs[i] for i in keep)
    before = total
    dropped: list[int] = []
    while total > limit and len(keep) > max(floor_n, 2):
        mids = [i for i in keep[1:-1]]
        if not mids:
            break
        # V4.78 (بند ٤٨): بنشيل **أطول** مشهد أوسط مش الأقصر — بندخل تحت السقف بأقل عدد حذف
        # (مشاهد أقل ضايعة). الأول والسؤال الأخير محفوظين دايماً.
        victim = max(mids, key=lambda i: durs[i] or 0.0)
        keep.remove(victim)
        dropped.append(victim)
        total -= durs[victim]
        # V5.18 (بند ٣١٤): ممنوع مشهد يختفي بصمت — كل حذف بيتطبع بسببه ونصه.
        try:
            print(f"SCENE_DROPPED: scene={victim + 1} reason=duration_trim "
                  f"dur={round(float(durs[victim] or 0.0), 2)}s total={round(total, 2)}s "
                  f"limit={limit}s narration={str((scenes[victim] or {}).get('narration') or '')[:70]!r}",
                  flush=True)
            append_audit_log({"action": "scene_dropped", "scene": victim + 1,
                              "reason": "duration_trim", "dur_s": round(float(durs[victim] or 0.0), 2),
                              "narration": str((scenes[victim] or {}).get("narration") or "")[:200]})
        except Exception:  # noqa: BLE001
            pass
    # V4.87 (بند ٢٢٥): القص ممنوع ينزل تحت الحد الأدنى للمدة. التشغيل الحقيقي قصّ
    # 61.06ث → 46.25ث وبعدها الفيديو طلع 37.8ث (تحت 44.5) — يعني القص شال مشاهد زيادة
    # عن اللازم. لو النزول تحت الحد، بنرجّع آخر المشاهد المحذوفة ما دام السقف بيسمح.
    restored: list[int] = []
    if dropped and total < float(MIN_REEL_SEC):
        for victim in reversed(dropped):
            if total >= float(MIN_REEL_SEC):
                break
            if total + (durs[victim] or 0.0) > limit:
                continue
            keep.append(victim)
            keep.sort()
            total += durs[victim] or 0.0
            restored.append(victim)
        if restored:
            dropped = [d for d in dropped if d not in restored]
            print(f"POST_TTS_TRIM_RESTORED: مشاهد رجعت {[r + 1 for r in restored]} — "
                  f"المدة {round(total, 2)}s (الحد الأدنى {float(MIN_REEL_SEC)}s)", flush=True)
    # لو لسه فوق السقف بعد ما وصلنا للحد الأدنى من المشاهد: تسريع بسيط للصوت (≤8%) بدل قتل الحزمة.
    speedup = 1.0
    if total > limit:
        speedup = min(1.08, max(1.0, total / limit))
        total = total / speedup
    # V4.78 (بند ٦٢): السطر بيتطبع بس لما الأرضية **اتطبقت فعلاً** (نزلنا تحت الحد الأدنى للتوليد).
    if len(keep) < int(MIN_REEL_SCENES):
        print(f"SCENE_FLOOR_APPLIED: floor={floor_n} scenes={len(keep)} "
              f"(الحد الأدنى للتوليد {MIN_REEL_SCENES})", flush=True)
    report = {
        "before_s": round(before, 2), "after_s": round(total, 2), "limit_s": limit,
        "min_sec": float(MIN_REEL_SEC), "dropped_scenes": [d + 1 for d in dropped],
        "kept": len(keep), "in_range": total <= limit, "short": total < float(MIN_REEL_SEC),
        "restored_scenes": [r + 1 for r in restored],
        "speedup": round(speedup, 3),
        "scene_durs": [round(d, 2) for d in durs],
    }
    return keep, report


def rebuild_clip_lists_after_trim(media_stats: dict, scene_media: list, keep: list[int]) -> list:
    """V4.78 (بند ٤٨): بعد أي قصّ، قايمة الكليبات وإحصائيات الميديا بتتبني **من جديد** من المشاهد
    المحفوظة — القايمة القديمة كانت بتفضل بطول ما قبل القص، فبوابة الجودة كانت بتقول
    «clip counter 8 != scenes 7» ووقتها المدة الزايدة كانت بتعدّي."""
    media = list(scene_media or [])
    rebuilt = [media[i] for i in keep if 0 <= i < len(media)]
    if isinstance(media_stats, dict):
        media_stats["clip_ids"] = [str(m.get("clip_id") or "") for m in rebuilt]
        media_stats["sources_sequence"] = [str(m.get("source") or "") for m in rebuilt]
        media_stats["stock_clips_used"] = len(rebuilt)
        media_stats["stock_videos_used"] = sum(1 for m in rebuilt if m.get("is_video"))
        media_stats["stock_photos_used"] = sum(1 for m in rebuilt if not m.get("is_video"))
    print(f"POST_TTS_CLIPS_REBUILT: clips={len(rebuilt)} scenes={len(keep)}", flush=True)
    return rebuilt


def enforce_measured_duration_fit(report: dict) -> None:
    """V4.78 (بند ٤٩): الحلقة على الصوت **المقاس** — لو المدة المقاسة بعد القص والتسريع لسه فوق السقف،
    مفيش رندر أصلاً: بنفشل بالمدة المقاسة (واللي بعدنا بيعيد المحاولة بسكريبت أقصر)."""
    measured = float(report.get("after_s") or 0.0)
    if measured <= float(MAX_REEL_SEC):
        return
    print(f"POST_TTS_STILL_LONG: measured={round(measured, 2)}s limit={MAX_REEL_SEC}s "
          f"scenes={report.get('kept')} speedup=×{report.get('speedup')} — "
          "مفيش رندر، بنعيد المحاولة بسكريبت أقصر", flush=True)
    try:
        append_audit_log({"action": "post_tts_still_long", "measured_s": round(measured, 2),
                          "limit_s": float(MAX_REEL_SEC), "scenes": report.get("kept"),
                          "speedup": report.get("speedup")})
    except Exception:  # noqa: BLE001
        pass
    raise DurationOutOfRangeError(
        measured, MIN_REEL_SEC, MAX_REEL_SEC,
        [f"مدة الفيديو بعد القص على الصوت المقاس {measured:.2f}ث أكبر من الحد {MAX_REEL_SEC}ث"],
    )


def calibrate_tts_rate(spoken_texts: list, raw_voice_paths: list, scenes: list | None = None) -> float | None:
    """V4.78 (بند ٤٧): معايرة معدل الحروف من **أول مشهد منطوق** (حروف/ثانية حقيقية) — وبتتطبع
    دايماً: نجاح (`TTS_RATE_CALIBRATED`) أو فشل (`TTS_RATE_CALIBRATION_FAILED`) بصوت عالي."""
    try:
        # V5.24 (بند ٣٢٣): القياس على **كل** المشاهد مجمّعة (حروف/مدة) بدل أول مشهد بس —
        # أول مشهد ممكن يكون قصير/فيه صمت فيطلع رقم مش ممثل للريل.
        _texts = [str(t or "") for t in (spoken_texts or [])]
        if not _texts and scenes:
            _texts = [str(sc.get("narration") or "") for sc in scenes]
        _chars = sum(len(t.replace(" ", "")) for t in _texts)
        _first_dur = sum(float(get_media_duration(Path(p))) for p in (raw_voice_paths or []))
        _rate = dg.record_measured_rate(_chars, _first_dur)
        _computed = round(_chars / _first_dur, 2) if _first_dur else 0.0
        if not _rate:
            # V4.78 (بند ٥٨): صفر/none ممنوع يعدّي كنجاح — لازم فشل صريح برقم.
            print(f"TTS_RATE_CALIBRATION_FAILED: chars={_chars} seconds={round(_first_dur, 2)} "
                  f"computed_rate={_computed} — مش هيتسجل، والميزانية هتتحسب على المعدل الافتراضي",
                  flush=True)
            return None
        print(f"TTS_RATE_CALIBRATED: chars={_chars} seconds={round(_first_dur, 2)} "
              f"chars_per_sec={_rate} (القياس الخام {_computed})", flush=True)
        try:
            append_audit_log({"action": "tts_rate_calibrated", "chars": _chars,
                              "seconds": round(_first_dur, 2), "chars_per_sec": _rate})
        except Exception:  # noqa: BLE001
            pass
        return _rate
    except Exception as _rate_exc:  # noqa: BLE001
        print(f"TTS_RATE_CALIBRATION_FAILED: {type(_rate_exc).__name__}: {str(_rate_exc)[:200]}", flush=True)
        log_warning("video_studio", "tts_rate_calibration_failed", _rate_exc)
        return None


async def _build_editorial_reel_once(content: dict, work_dir: Path, pkg_id: str, *, local_test: bool = False, offline_fixture: bool = False, voice_speed: float | None = None, candidate_voices: list[str] | None = None, deadline_mono: float | None = None) -> tuple[Path, Path, Path, Path | None, dict]:
    """بناء الريل مرة واحدة (الدالة الداخلية). المتدخل الخارجي هو `build_editorial_reel` اللي بيعمل محاولة التعديل."""
    verify_all_editorial_fonts()
    work_dir.mkdir(parents=True, exist_ok=True)
    # V4.87 (بند ٢٢٧): نصيب المحاولة من ميزانية الحزمة بيتمرر للرندر — عشان ما نتجاوزش سقف الخطوة.
    if deadline_mono is not None:
        print(f"RENDER_ATTEMPT_DEADLINE: left={round(float(deadline_mono) - time.monotonic(), 1)}s", flush=True)
    scenes = content.get("scenes") or []
    if not (MIN_REEL_SCENES <= len(scenes) <= MAX_REEL_SCENES):
        raise RuntimeError(f"عدد مشاهد الريل ({len(scenes)}) خارج النطاق المعتمد ({MIN_REEL_SCENES}–{MAX_REEL_SCENES}).")

    badge_ar = content["badge_ar"]
    ep_label = content.get("episode_label", "")
    topic_tag = content.get("arc_name") or content.get("pillar") or "general"
    visual_family = content.get("visual_family") or topic_tag

    ser_state = load_series_state()
    current_reel_num = max(
        int(content.get("episode_number") or 0),
        int(ser_state.get("reserved_episode_number") or 0),
        int(ser_state.get("episode_number") or 0) + 1,
    )

    if offline_fixture:
        diverse_vids = sorted(TEST_FIXTURES_DIR.glob("scene_*.mp4"))
        diverse_wavs = sorted(TEST_FIXTURES_DIR.glob("speech_*.wav"))
        if not diverse_vids:
            fb_v = TEST_FIXTURES_DIR / "sample_video.mp4"
            if fb_v.exists():
                diverse_vids = [fb_v]
        if not diverse_wavs:
            fb_w = TEST_FIXTURES_DIR / "sample_speech.wav"
            if fb_w.exists():
                diverse_wavs = [fb_w]
        if not diverse_vids or not diverse_wavs:
            raise RuntimeError(
                f"ملفات اختبار الأوفلاين غير موجودة في {TEST_FIXTURES_DIR} (المطلوب scene_01..07.mp4 وspeech_01..07.wav)."
            )
        scene_media = []
        clip_ids_off: list[str] = []
        sources_seq_off: list[str] = []
        raw_voice_paths: list[Path] = []
        for i in range(len(scenes)):
            src_v = diverse_vids[i % len(diverse_vids)]
            src_w = diverse_wavs[i % len(diverse_wavs)]
            dest_v = work_dir / f"offline_media_{i:02d}_{src_v.stem}.mp4"
            shutil.copyfile(src_v, dest_v)
            cid = f"offline_{src_v.stem}_sc{i + 1:02d}"
            clip_ids_off.append(cid)
            sources_seq_off.append(f"offline:{src_v.stem}")
            scene_media.append({
                "path": dest_v,
                "clip_id": cid,
                "source": f"offline:{src_v.stem}",
                "media_kind": "video",
                "is_video": True,
                "topic": topic_tag,
                "url": "",
            })
            dest_w = work_dir / f"voice_raw_{i:02d}_{src_w.stem}.wav"
            shutil.copyfile(src_w, dest_w)
            raw_voice_paths.append(dest_w)
        media_stats = {
            "stock_clips_used": len(scenes),
            "stock_videos_used": len(scenes),
            "stock_photos_used": 0,
            "api_requests_used": 0,
            "media_api_requests": 0,
            "clip_ids": clip_ids_off,
            "sources_sequence": sources_seq_off,
        }
        raw_timings_list = [[] for _ in scenes]
        tts_providers = [f"offline:{w.stem}" for w in diverse_wavs]
        selected_voice = NARRATOR_VOICE
        voice_attempts_log = [{"voice": "offline_fixture", "status": "ok", "scenes_completed": len(scenes)}]
        voice_provider_used = f"offline:{diverse_wavs[0].stem}"
        display_narrations = [
            strip_arabic_diacritics(str(sc.get("narration_tts") or sc.get("narration") or ""))
            for sc in scenes
        ]
    else:
        # V4.51 (بند 1): حارس التشكيل قبل أي رندر — إصلاح تلقائي لكل المشاهد، والرفض بس لو كل المحاولات فشلت.
        # (شبكة أمان للحزم القديمة أو أي محتوى بيوصل للمرحلة دي بنص غير مشكّل.)
        from core.brain import apply_tts_diacritics_guard
        # V4.92 (بند ٢٣٧): حارس التشكيل بيتخطى خالص في مسار المكتبة — عناصر المكتبة مخزّنة
        # بلا تشكيل (0.00) وحدّه 0.48 وتشكيلها محتاج LLM، والمكتبة بتشتغل لما المزوّدين واقعين.
        # قبل كده كان بيطلع `tts_diacritics_degraded` وينشر بصوت غير مشكّل.
        if narration_requires_diacritics():
            scenes, tts_diacritics_report = apply_tts_diacritics_guard(scenes)
        else:
            print("TTS_DIACRITICS_GUARD_SKIPPED: library_item — النص هيتنطق زي ما هو", flush=True)
            tts_diacritics_report = {"degraded": False, "failed_indices": [], "attempts": 0,
                                     "skipped": True, "reason": "library_item"}

        _stage_media_t0 = time.monotonic()
        scenes, scene_media, media_stats = acquire_scene_media_with_quality_fallback(
            scenes, work_dir, current_reel_number=current_reel_num,
            visual_family=visual_family, topic_tag=topic_tag,
        )
        _media_elapsed = round(time.monotonic() - _stage_media_t0, 1)
        _media_reqs = (media_stats or {}).get("requests") if isinstance(media_stats, dict) else None
        print(f"STAGE_TIME: name=media elapsed={_media_elapsed}s scenes={len(scene_media or [])} "
              f"requests={_media_reqs if _media_reqs is not None else '-'}", flush=True)
        try:  # V5.28 (بند ٣٧٢): زمن المرحلة كرقم في التقرير
            from core import stage_timer as _stgv
            _stgv.record("media", _media_elapsed)
        except Exception:  # noqa: BLE001
            pass
        if _media_elapsed > float(STAGE_CAP_MEDIA_SEC):
            print(f"STAGE_CAP_EXCEEDED: name=media elapsed={_media_elapsed}s "
                  f"cap={STAGE_CAP_MEDIA_SEC}s", flush=True)

        spoken_texts: list[str] = []
        display_narrations = []
        moods_list: list[str] = []
        for idx_sc, sc in enumerate(scenes, 1):
            raw_spoken = str(sc.get("narration_tts") or sc.get("narration") or "").strip()
            try:
                clean_spoken, p_info = prepare_narration_for_tts(
                    raw_spoken, require_diacritics=narration_requires_diacritics(),
                    voice_id=f"scene_{idx_sc}")
            except Exception as _dia_exc:  # noqa: BLE001
                # V4.78 (بند ١٢٣+١٢٤): ممنوع أي استثناء قاتل قبل النطق — بننطق بلا تشكيل كامل
                # مع تحذير، والتقرير بياخد كل مفاتيحه عشان السطر اللي بعده مايقعش.
                print(f"TTS_DIACRITICS_FALLBACK: scene={idx_sc} — {type(_dia_exc).__name__}: "
                      f"{str(_dia_exc)[:120]}", flush=True)
                clean_spoken = str(raw_spoken or "")
                p_info = {"diacritics_ratio": 0.0, "fully_diacritized": False,
                          "display_text": clean_spoken, "spoken": clean_spoken,
                          "rephrased_changes": []}
            spoken_texts.append(clean_spoken)
            # V4.78 (بند ١٢٤): قراءة دفاعية — أي مفتاح ناقص مايوقّعش الرن.
            try:
                _disp = (p_info.get("display_text") or p_info.get("spoken") or clean_spoken
                         or str(sc.get("narration") or "") or raw_spoken)
            except Exception:  # noqa: BLE001
                _disp = str(raw_spoken or "")
            display_narrations.append(str(_disp))
            moods_list.append(str(sc.get("mood") or "deep"))
        # V4.83 (بند ٢٠٧): بوابة «صوت بلا نص» — قبل أي رندر، مش بعده.
        display_narrations = ensure_scene_text_present(scenes, display_narrations)

        eff_candidates = list(candidate_voices) if candidate_voices is not None else get_eligible_voice_candidates()
        _stage_tts_t0 = time.monotonic()
        raw_voice_paths, raw_timings_list, selected_voice, voice_attempts_log = await synthesize_reel_scenes_single_voice(
            spoken_texts, moods_list, work_dir, eff_candidates, require_diacritics=True,
        )
        _tts_elapsed = round(time.monotonic() - _stage_tts_t0, 1)
        print(f"STAGE_TIME: name=tts elapsed={_tts_elapsed}s scenes={len(raw_voice_paths or [])} "
              f"voice={selected_voice or '-'}", flush=True)
        try:  # V5.28 (بند ٣٧٢)
            from core import stage_timer as _stgv2
            _stgv2.record("tts", _tts_elapsed)
        except Exception:  # noqa: BLE001
            pass
        if _tts_elapsed > float(STAGE_CAP_TTS_SEC):
            print(f"STAGE_CAP_EXCEEDED: name=tts elapsed={_tts_elapsed}s cap={STAGE_CAP_TTS_SEC}s",
                  flush=True)
        # V4.63 (بند ٢): المزوّد دايماً edge-tts بالأصوات الأربعة — مفيش مسار بديل.
        _ok_attempt = next((a for a in (voice_attempts_log or []) if str(a.get("status") or "") == "ok"), {})
        # V4.46 (بند 6): أي مسار بناء ريل بيسجّل المزوّد، وبافتراض edge-tts لو مش معروف.
        voice_provider_used = voice_provider_or_default(
            _ok_attempt.get("provider") or (f"edge-tts:{selected_voice}" if selected_voice else "")
        )
        tts_providers = [voice_provider_used]

    if voice_speed is not None:
        eff_voice_speed = get_voice_speed(voice_speed)
    elif content.get("voice_speed") not in (None, "", 0, 0.0):
        eff_voice_speed = get_voice_speed(float(content["voice_speed"]))
    elif offline_fixture:
        eff_voice_speed = 1.0
    else:
        eff_voice_speed = get_voice_speed()
    # V4.78 (بند ٣٧+٣٨): بعد النطق — قصّ على المدد الحقيقية + معايرة معدل الحروف من أول مشهد منطوق.
    # V4.78 (بند ٤٨): القصّ على الصوت المقاس — مش بلوك واحد بيبلع أي خطأ. أي فشل هنا بيتطبع بصوت
    # عالي وبيوقف المحاولة (الحزمة بتتعاد)، لأن رندر بصوت أطول من السقف = حزمة مرفوضة في الآخر.
    # V4.78 (بند ٥٧): المعايرة بتتنفذ **قبل** القص وقبل أي حارس ممكن يرفع — وسطرين ENTER/EXIT
    # بيثبتوا إن النداء نفسه حاصل في المسار الحقيقي (مش مجرد تعريف دالة).
    print(f"TTS_CALIBRATION_ENTER: scenes={len(scenes)} voices={len(raw_voice_paths)}", flush=True)
    calibrate_tts_rate(locals().get("spoken_texts") or [], raw_voice_paths, scenes)
    print("TTS_CALIBRATION_EXIT", flush=True)
    _keep, _tts_rep = trim_scenes_after_tts(scenes, raw_voice_paths)
    _post_tts_speedup = float(_tts_rep.get("speedup") or 1.0)
    _pre_trim_scenes = len(scenes)
    if _tts_rep["dropped_scenes"]:
        print(f"POST_TTS_TRIM: {_tts_rep['before_s']}s → {_tts_rep['after_s']}s "
              f"(حد {_tts_rep['limit_s']}s، مشاهد محذوفة {_tts_rep['dropped_scenes']})", flush=True)
        append_audit_log({"action": "post_tts_trim", **_tts_rep})
        scenes = [scenes[i] for i in _keep]
        raw_voice_paths = [raw_voice_paths[i] for i in _keep]
        raw_timings_list = [raw_timings_list[i] for i in _keep]
        # مسار الأوفلاين (fixtures) مابيعرّفش spoken_texts/moods_list — بنقص بس الموجود فعلاً.
        if locals().get("spoken_texts"):
            spoken_texts = [spoken_texts[i] for i in _keep]
        if locals().get("display_narrations"):
            display_narrations = [display_narrations[i] for i in _keep]
        if locals().get("moods_list"):
            moods_list = [moods_list[i] for i in _keep]
        # V4.78 (بند ٤٨): قايمة الكليبات بتتبني من جديد بعد القص — القايمة القديمة كانت بتفضل
        # بطول المشاهد قبل القص، فبوابة الجودة كانت بتقول «clip counter 8 != scenes 7».
        if isinstance(locals().get("scene_media"), list):
            if len(scene_media) != _pre_trim_scenes:
                print(f"POST_TTS_CLIPS_MISMATCH: media={len(scene_media)} scenes_before={_pre_trim_scenes} "
                      f"kept={len(_keep)} — بنعيد بناء القايمة من المشاهد المحفوظة", flush=True)
            scene_media = rebuild_clip_lists_after_trim(
                locals().get("media_stats") or {}, scene_media, _keep)
    elif _tts_rep["short"]:
        print(f"POST_TTS_SHORT: {_tts_rep['after_s']}s (الحد {_tts_rep['min_sec']}s) — "
              "بنكمّل بإعادة التوقيت مش بإعادة توليد نص", flush=True)
    # V4.78 (بند ٤٧-ب): التسريع بيتطبق **بعد** ما القصّ يقرره — قبل كده كان بيقرا قيمة قديمة
    # من locals() فالتسريع ≤8% عمره ما اشتغل فعلاً في الرندر.
    if _post_tts_speedup > 1.0:
        eff_voice_speed = float(eff_voice_speed) * float(_post_tts_speedup)
        print(f"POST_TTS_SPEEDUP: ×{round(float(_post_tts_speedup), 3)} (الصوت أطول من السقف بعد القص) — "
              f"سرعة الصوت الفعلية {round(float(eff_voice_speed), 3)}", flush=True)
    # V4.78 (بند ٤٩): الحلقة على الصوت **المقاس** — قبل أي رندر.
    enforce_measured_duration_fit(_tts_rep)
    # V5.24 (بند ٣٢٤): قياس الصوت الفعلي **قبل** الرندر — لو أقصر من الحد نعيد التوليد بدل
    # ما نرندر (٧٦-٨٢ث) ونكتشف بعدها إن المدة قصيرة.
    if not offline_fixture:
        try:
            _after_s = float(_tts_rep.get("after_s") or 0.0)
            if 0 < _after_s < float(MIN_REEL_SEC) - float(getattr(dg, "DURATION_SOFT_TOLERANCE_SEC", 0.5)):
                _deficit = float(MIN_REEL_SEC) - _after_s
                _adding = int(round(_deficit * float(dg.effective_chars_per_sec())))
                print(f"DURATION_SHORT_RETRY: got={round(_after_s, 2)}s target={MIN_REEL_SEC}s "
                      f"adding={_adding} chars stage=pre_render", flush=True)
                raise DurationOutOfRangeError(_after_s, MIN_REEL_SEC, MAX_REEL_SEC,
                                              [f"مدة الفيديو المقاسة من الصوت {round(_after_s, 2)}ث أقصر من {MIN_REEL_SEC}ث"])
        except DurationOutOfRangeError:
            raise
        except Exception as _sr_exc:  # noqa: BLE001
            log_warning("video_studio", "pre_render_short_check_failed", _sr_exc)
    # V5.23 (بند ٣٢٠): النص المتشكّل وتغطية التشكيل يتسجلوا **قبل** الرندر وبوابة الجودة —
    # قبل كده كانوا بعدها فلو المدة رمت استثناء مكانوش بيطلعوا ولا بيتحفظوا.
    # V5.18 (بند ٣١٥): نحفظ **بالضبط** النص المتشكّل اللي راح للصوت — من غير ده أي شكوى نطق
    # مش قابلة للفحص. الملف بيتحفظ في مجلد البناء وبيتنسخ للأرتيفاكت.
    try:
        _tts_input = "\n".join(str(sc.get("narration_tts") or sc.get("narration") or "") for sc in scenes)
        (work_dir / "tts_input.txt").write_text(_tts_input, encoding="utf-8")
        print(f"TTS_INPUT_SAVED: path={work_dir / 'tts_input.txt'} chars={len(_tts_input)}", flush=True)
    except Exception as _tti_exc:  # noqa: BLE001
        log_warning("video_studio", "tts_input_save_failed", _tti_exc)

    # V5.17 (بند ٣١٠): تغطية التشكيل كلمة بكلمة على **النص اللي بيروح للصوت** — أي كلمة بلا
    # حركة بتظهر في TASHKEEL_GAPS، ولو التغطية أقل من الحد الحزمة ما تنشرش.
    try:
        from core.pronunciation import tashkeel_coverage as _tash_cov
        _spoken_all = " ".join(str(sc.get("narration_tts") or sc.get("narration") or "") for sc in scenes)
        _cov = _tash_cov(_spoken_all)
        content["tashkeel_coverage"] = _cov["coverage"]
        content["tashkeel_gaps"] = list(_cov["gaps"])[:20]
        print(f"TASHKEEL_COVERAGE: words={_cov['words']} covered={_cov['covered']} "
              f"ratio={_cov['coverage']} min={TASHKEEL_MIN_COVERAGE}", flush=True)
        print(f"TASHKEEL_PIPELINE: source={content.get('tashkeel_source') or 'llm'} "
              f"self_flagged={int(content.get('tashkeel_self_flagged') or 0)} "
              f"local_fixed={int(content.get('tashkeel_local_fixed') or 0)} "
              f"coverage_before={round(float(content.get('tashkeel_coverage_before') or _cov['coverage']), 3)} "
              f"coverage_after={round(float(_cov['coverage']), 3)}", flush=True)
    except Exception as _tash_exc:  # noqa: BLE001
        log_warning("video_studio", "tashkeel_coverage_failed", _tash_exc)


    # V4.50 (بند 1): عتبة قص الصمت بتتظبط على مرجع الكلام المشترك لكل المشاهد قبل القص،
    # عشان الصمت المتبقي على أطراف أي مقطع مايتحسبش صمت زيادة في القياس النهائي على الريل المتصل.
    ref_plan = plan_shared_speech_reference(raw_voice_paths, eff_voice_speed)
    trim_rel_dbs = list(ref_plan.get("rel_db_by_scene") or [])
    trimmed_wavs: list[Path] = []
    trimmed_durs_s: list[float] = []
    trimmed_rel_db_s: list[float] = []
    remapped_timings: list[list[dict]] = []
    for idx in range(len(scenes)):
        tr_wav = work_dir / f"voice_trimmed_{idx:02d}.wav"
        rel_db_used = float(trim_rel_dbs[idx]) if idx < len(trim_rel_dbs) else AUDIO_SILENCE_REL_DB
        trimmed_dur, time_map, trim_stats = prepare_trimmed_scene_voice(
            raw_voice_paths[idx], tr_wav, voice_speed=eff_voice_speed, rel_silence_db=rel_db_used,
        )
        validate_scene_audio_speech(tr_wav, scene_number=idx + 1)
        trimmed_wavs.append(tr_wav)
        trimmed_durs_s.append(float(trimmed_dur))
        trimmed_rel_db_s.append(rel_db_used)
        _rem = remap_word_timings(raw_timings_list[idx], time_map, trimmed_dur, voice_speed=eff_voice_speed)
        if not _rem:
            # V5.11 (بند ٢٨٨): مفيش توقيتات كلمات من المزوّد ⇒ بنستخرجها من الصوت المقصوص نفسه
            # (سكتات حقيقية) بدل التوزيع المتساوي على الحروف.
            try:
                from core.audio_studio import estimate_word_boundaries_from_audio as _align_words
                _display_txt = str(display_narrations[idx] if idx < len(display_narrations)
                                   else scenes[idx].get("narration") or "")
                _rem = _align_words(tr_wav, _display_txt.split())
                if _rem:
                    print(f"KARAOKE_AUDIO_ALIGNED: scene={idx + 1} words={len(_rem)} "
                          f"dur={round(float(trimmed_dur), 2)}s", flush=True)
            except Exception as _al_exc:  # noqa: BLE001
                log_warning("video_studio", "karaoke_audio_align_failed", _al_exc)
        remapped_timings.append(_rem)

    continuous_wav = work_dir / "continuous_master.wav"
    scene_spans_s, total_pcm_dur_s, used_sfx_labels, pause_stats = assemble_continuous_reel_audio(
        trimmed_wavs, [sc.get("sfx", "none") for sc in scenes], continuous_wav, tmp_dir=work_dir,
    )
    master_wav = work_dir / "master_a.wav"
    master_m4a = work_dir / "master_a.m4a"
    listen_mp3 = work_dir / f"hekayax_audio_{pkg_id}.mp3"
    # V5.16 (بند ٣٠٨): الماسترنج (loudnorm تمريرتين) كان بيقع بين طبع tts والرندر بلا أي توقيت.
    _t_master = time.monotonic()
    measured_lufs = master_continuous_wav_2pass(continuous_wav, master_m4a, export_mp3=listen_mp3, export_wav=master_wav)
    print(f"STAGE_TIME: name=master_audio elapsed={round(time.monotonic() - _t_master, 1)}s lufs={measured_lufs}", flush=True)
    master_audio_src = master_wav if master_wav.exists() else master_m4a
    master_audio_dur_s = get_media_duration(master_audio_src)

    scene_plan, cut_timestamps = compute_audio_master_xfade_plan(scene_spans_s, max(total_pcm_dur_s, master_audio_dur_s))

    render_tasks = []
    scene_subtitle_meta: list[dict] = []
    scene_clip_meta: list[dict] = []
    illustration_meta: list[dict] = []
    karaoke_estimated_any = False
    karaoke_max_dev_ms = 80

    for idx, sc in enumerate(scenes):
        is_last = (idx == len(scenes) - 1)
        sp_info = scene_plan[idx]
        v_frames = sp_info["video_frames"]
        v_dur = v_frames / float(FPS)
        slot_dur = sp_info["slot_frames"] / float(FPS)
        in_xfade_s = (scene_plan[idx - 1]["overlap_frames"] / float(FPS)) if idx > 0 else 0.0
        # V4.78 (بند ١٦٩): أول ثانيتين هي اللي بتقرر — المشهد الأول بيبدأ من الفريم صفر:
        # الهوك كامل ظاهر من أول فريم (مش كلمة كلمة)، وباقي المشاهد زي ما هي.
        sub_start_s = 0.0 if idx == 0 else max(sp_info["voice_offset_in_clip_s"], in_xfade_s + 0.02)
        sub_end_s = v_dur if is_last else max(sub_start_s + 0.25, slot_dur - 0.02)

        k_steps, is_est, dev_ms = build_karaoke_subtitle_steps(display_narrations[idx], remapped_timings[idx], sub_start_s, sub_end_s)
        if is_est:
            karaoke_estimated_any = True
            karaoke_max_dev_ms = max(karaoke_max_dev_ms, dev_ms)

        # V4.78 (بند ١٦٢): الفيديو خلفية — تعتيم + تدرج navy قبل أي نص (بلا أي مستطيل للنص).
        _bg_png = work_dir / f"bg_{idx}.png"
        try:
            from core.text_design import render_background_overlay as _bg_render
            from core.style_sheet import load_style as _load_style
            _style = _load_style(quiet=(idx > 0))
            _bg_render(_bg_png, style=_style)
        except Exception as _bg_exc:  # noqa: BLE001
            print(f"STYLE_BACKGROUND_SKIPPED: {type(_bg_exc).__name__}: {str(_bg_exc)[:120]}", flush=True)
            _bg_png = None
            _style = None
        ovl_segs = []
        if _bg_png is not None:
            ovl_segs.append((_bg_png, 0.0, v_dur))
        # V4.83 (بند ٢٠٨): التظليل كان بيقف عند أول كام كلمة. السبب: `spoken_count` كان
        # `len(g_words)` — عدد كلمات **المجموعة الحالية** (٤ بحد أقصى) — و`render_designed_overlay`
        # بيقص على `words[:visible]` من أول الجملة، فالنص بيفضل واقف على نفس البادئة.
        # الحل: عدّاد تراكمي لعدد الكلمات المنطوقة لحد اللحظة دي في الجملة كلها.
        _visible_counts = karaoke_visible_counts(
            k_steps, len(str(display_narrations[idx]).split()), first_scene_full=(idx == 0))
        # V4.99: الفهرس المطلق للكلمة اللي بتتنطق دلوقتي (كاريوكي) — تراكمي على الجملة.
        _active_abs: list[int] = []
        _seen_words = 0
        for _st in k_steps:
            _gw, _ai = _st[0], int(_st[1])
            _active_abs.append(_seen_words + min(_ai, max(0, len(_gw) - 1)))
            if _ai >= len(_gw) - 1:
                _seen_words += len(_gw)
        for s_i, (g_words, active_idx, st, en) in enumerate(k_steps):
            st_clamped = max(sub_start_s, min(st, sub_end_s - 0.02))
            en_clamped = max(st_clamped + 0.02, min(en, sub_end_s))
            is_interactive_tail = bool(is_last and (en_clamped >= max(0.0, v_dur - 3.0) or s_i >= max(0, len(k_steps) - 2)))
            # V4.78 (بند ١٦١): سطوع الشريط تحت النص من كليب المشهد نفسه — الحد والظل بيتكيفوا عليه.
            if s_i == 0:
                try:
                    from core.media_studio import probe_band_luma as _probe_luma
                    _sm = scene_media[idx] if idx < len(scene_media) else {}
                    _luma_path = _sm.get("path") or _sm.get("local_path") or ""
                    _bg_luma = (_probe_luma(Path(str(_luma_path)), bool(_sm.get("media_kind") == "video"))
                                if _luma_path else None)
                except Exception as _luma_exc:  # noqa: BLE001
                    print(f"SUBTITLE_LUMA_SKIPPED: {type(_luma_exc).__name__}", flush=True)
                    _bg_luma = None
            # V4.78 (بند ١٦٢): النص هو التصميم — الجملة كاملة بستايل الستايل شيت،
            # والكلمات بتظهر مع الصوت (word_by_word) أو الجملة كلها (block).
            try:
                from core.text_design import render_designed_overlay as _designed
                ovl_p = _designed(
                    display_narrations[idx], work_dir / f"ovl_{idx}_{s_i}.png",
                    spoken_count=_visible_counts[s_i],
                    style=_style, bg_luma=_bg_luma,
                    label=ep_label or badge_ar,
                    active_index=(_active_abs[s_i] if s_i < len(_active_abs) else None),
                )
            except Exception as _des_exc:  # noqa: BLE001
                print(f"STYLE_TEXT_FALLBACK: {type(_des_exc).__name__}: {str(_des_exc)[:120]}", flush=True)
                ovl_p = render_reel_subtitle_overlay(
                    g_words, active_idx, badge_ar, work_dir / f"ovl_{idx}_{s_i}.png",
                    episode_label=ep_label,
                    highlight_all_gold=(is_last and s_i == len(k_steps) - 1),
                    interactive_ending=is_interactive_tail,
                    bg_luma=_bg_luma,
                )
            if s_i == 0:
                ok_sz, sz_msg = inspect_subtitle_overlay_safe_zone(ovl_p)
                if not ok_sz:
                    raise RuntimeError(f"فشل فحص المنطقة الآمنة للترجمة في المشهد {idx + 1}: {sz_msg}")
            ovl_segs.append((ovl_p, st_clamped, en_clamped))


        # V4.46 (بند 1): مصدر التوقيت لكل مشهد — WordBoundary من edge-tts، أو قياس silencedetect
        # على صوت المزوّد البديل، أو تقدير بالحروف لو القياس فشل.
        _raw_ev = raw_timings_list[idx] if idx < len(raw_timings_list) else []
        if not _raw_ev:
            _timing_source = "char_estimate"
        elif str((_raw_ev[0] or {}).get("timing_source") or "") == "silencedetect":
            _timing_source = "silencedetect"
        else:
            _timing_source = "word_boundary"
        scene_subtitle_meta.append({
            "subtitle_window_start_s": round(sub_start_s, 3),
            "subtitle_window_end_s": round(sub_end_s, 3),
            "subtitle_timing_estimated": bool(is_est),
            "subtitle_timing_source": _timing_source,
            "subtitle_steps_count": len(ovl_segs),
        })
        if scene_media[idx]["is_video"]:
            try:
                src_clip_dur = round(float(get_media_duration(scene_media[idx]["path"])), 3)
            except Exception:
                src_clip_dur = round(v_dur, 3)
            _, _, sc_clip_mode = _build_short_clip_filter_and_inputs(scene_media[idx]["path"], v_dur, v_frames, source_dur_s=src_clip_dur)
        else:
            src_clip_dur = 0.0
            sc_clip_mode = "photo_kenburns"
        scene_clip_meta.append({"source_clip_dur_s": src_clip_dur, "short_clip_mode": sc_clip_mode})

        # V4.78 (بند ١٦٣): رسمة لكل مشهد من معنى جملته — الخلفية السادة أساس والرسمة فوقها.
        if len(illustration_meta) <= idx:
            try:
                from core import illustrations as _il
                if _il.illustration_enabled():
                    _ill = _il.fetch_illustration(display_narrations[idx], scene_index=idx + 1, dark_bg=True)
                    illustration_meta.append({"prompt": _ill.get("prompt", ""), "url": _ill.get("url", ""),
                                              "source": _ill.get("source") if _ill.get("ok") else "none",
                                              "path": _ill.get("path") or ""})
                    if _ill.get("ok") and _ill.get("path"):
                        try:
                            scene_media[idx]["illustration_path"] = _ill["path"]
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    illustration_meta.append({"prompt": "", "url": "", "source": "disabled", "path": ""})
            except Exception as _ill_exc:  # noqa: BLE001
                print(f"ILLUSTRATION_FALLBACK: scene={idx + 1} reason={type(_ill_exc).__name__}", flush=True)
                illustration_meta.append({"prompt": "", "url": "", "source": "error", "path": ""})

        render_preset = "veryfast" if local_test else "medium"
        render_tasks.append((scene_media[idx]["path"], scene_media[idx]["is_video"], ovl_segs, v_frames, work_dir / f"clip_{idx + 1:02d}.mp4", idx, render_preset, is_last))

    def _run_render(task):
        _render_scene_clip(*task)
        for ovl_p, _, _ in task[2]:
            try:
                Path(ovl_p).unlink(missing_ok=True)
            except Exception:
                pass
        return task[4]

    render_workers = 1 if local_test else FFMPEG_RENDER_WORKERS
    with ThreadPoolExecutor(max_workers=render_workers) as pool:
        _stage_render_t0 = time.monotonic()
        video_clips = list(pool.map(_run_render, render_tasks))
        _render_elapsed = round(time.monotonic() - _stage_render_t0, 1)
        print(f"STAGE_TIME: name=render_scenes elapsed={_render_elapsed}s clips={len(video_clips or [])}",
              flush=True)
        if _render_elapsed > float(STAGE_CAP_RENDER_SEC):
            print(f"STAGE_CAP_EXCEEDED: name=render_scenes elapsed={_render_elapsed}s "
                  f"cap={STAGE_CAP_RENDER_SEC}s", flush=True)

    master_mp4 = work_dir / f"hekayax_master_{pkg_id}.mp4"
    _concat_and_mux_exact_frames(video_clips, scene_plan, master_audio_src, master_mp4, x264_preset=("veryfast" if local_test else "medium"))
    # V4.87 (بند ٢٢٢): بوابة الألوان قبل بوابة الجودة — yuvj420p بيترفض صح، بس الأفضل ما نوصلش لها.
    ensure_yuv420p(master_mp4)

    expected_total_frames = sum(int(p["slot_frames"]) for p in scene_plan)
    qa_metrics: dict = {}
    qa_ok, qa_issues = inspect_video_quality_gate(
        master_mp4,
        cut_timestamps=cut_timestamps,
        measured_lufs=measured_lufs,
        pause_stats=pause_stats,
        stock_clips_used=media_stats["stock_clips_used"],
        total_scenes=len(scenes),
        first_scene_is_video=bool(scene_media and scene_media[0].get("is_video")),
        # V4.78 (بند ٢٣): المدة المقاسة للخطاف من التوليد — البوابة بترفض لو عدّت أول ٣ ثواني
        hook_sec=((content.get("hook_window") or {}).get("sec")),
        last_scene_narration=str(scenes[-1].get("narration") or ""),
        clip_ids=media_stats["clip_ids"],
        caption=content.get("caption", ""),
        hashtags_list=content.get("hashtags_list") or [],
        expected_video_frames=expected_total_frames,
        require_mobile_compat=True,
        metrics_out=qa_metrics,
    )
    if not qa_ok:
        _dur_issues = [i for i in qa_issues if "مدة الفيديو" in i]
        # V4.78 (بند ٥٠): المدة فوق السقف مسار مستقل — مش مشروطة إنها تكون المشكلة الوحيدة.
        # قبل كده وجود أي مشكلة تانية (زي عدم تطابق عدد الكليبات) كان بيحوّل المسار لـRuntimeError
        # ويسيب ريل ٧٣.٩ث يعدّي، مع إن الحد ٦٠.٥ث.
        _measured_now = float(qa_metrics.get("duration_s") or 0.0) or get_media_duration(master_mp4)
        if _measured_now > float(MAX_REEL_SEC):
            print(f"POST_RENDER_TOO_LONG: measured={round(_measured_now, 2)}s limit={MAX_REEL_SEC}s "
                  f"other_issues={len([i for i in qa_issues if 'مدة الفيديو' not in i])} — "
                  "بنعيد المحاولة بمدة مقاسة", flush=True)
            append_audit_log({"action": "post_render_too_long", "pkg_id": pkg_id,
                              "measured_s": round(_measured_now, 2), "limit_s": float(MAX_REEL_SEC),
                              "issues": qa_issues[:6]})
            raise DurationOutOfRangeError(_measured_now, MIN_REEL_SEC, MAX_REEL_SEC, qa_issues)
        if _dur_issues and len(_dur_issues) == len(qa_issues):
            _measured = _measured_now
            # V4.70 (بند ب): العجز الصغير تحت الحد الأدنى بيتقبل بتحذير بدل إلغاء الريل — الملف موجود
            # والمشاهد عدّت بوابة الجودة؛ الفرق الصغير مش سبب كافٍ لرمي محتوى كامل.
            from core import duration_guard as _dg_dur

            _tol = float(getattr(_dg_dur, "DURATION_SOFT_TOLERANCE_SEC", 1.5))
            if 0 < (MIN_REEL_SEC - _measured) <= _tol:
                append_audit_log({
                    "action": "reel_duration_soft_accepted",
                    "pkg_id": pkg_id,
                    "duration_s": round(_measured, 2),
                    "min_s": float(MIN_REEL_SEC),
                    "tolerance_s": _tol,
                })
                log_warning("video_studio", "duration_soft_accepted",
                            f"مدة {_measured:.2f}ث أقل من الحد بـ{MIN_REEL_SEC - _measured:.2f}ث — اتقبلت بتحذير")
                qa_metrics["duration_soft_accepted"] = {"duration_s": round(_measured, 2), "tolerance_s": _tol}
            else:
                # V4.55 (بند 3): المدة لوحدها بره النطاق -> محاولة تعديل واحدة في build_editorial_reel
                raise DurationOutOfRangeError(_measured, MIN_REEL_SEC, MAX_REEL_SEC, qa_issues)
        raise RuntimeError("فشل فحص بوابة الجودة قبل التسليم:\n• " + "\n• ".join(qa_issues))

    dur = get_media_duration(master_mp4)
    # V5.10 (بند ٢٨٥): رقم مدة واحد لكل الحقول. قبل كده كان فيه 39.7 في التقرير و48.65 في اللوج
    # (المقاسة من الماستر) — رقمين لنفس الريل. المقاسة من الماستر هي الحقيقة، وبنكتبها في كل حقل.
    _est_dur = float(content.get("duration_estimate_s") or content.get("duration_s") or 0.0)
    content["duration_s"] = round(float(dur), 2)
    content["duration_estimate_s"] = round(_est_dur, 2) if _est_dur else 0.0
    qa_metrics["duration_s"] = round(float(dur), 2)
    qa_metrics["duration_estimate_s"] = content["duration_estimate_s"]
    print(f"DURATION_SINGLE_SOURCE: master={round(float(dur), 2)}s "
          f"estimate={content['duration_estimate_s']}s fields=meta,qa,content", flush=True)
    preview_mp4 = _create_telegram_preview_copy(
        master_mp4, work_dir / f"hekayax_preview_{pkg_id}.mp4", dur,
        expected_video_frames=expected_total_frames,
        x264_preset=("veryfast" if local_test else "medium"),
        master_audio_path=master_audio_src,
    )
    preview_qa_metrics: dict = {}
    prev_ok, prev_issues = inspect_video_quality_gate(
        preview_mp4,
        expected_video_frames=expected_total_frames,
        require_mobile_compat=True,
        metrics_out=preview_qa_metrics,
    )
    if not prev_ok:
        raise RuntimeError("فشل فحص توافق نسخة معاينة الموبايل:\n• " + "\n• ".join(prev_issues))
    qa_metrics["preview_qa"] = preview_qa_metrics

    if not local_test:
        record_reel_clips(scene_media, reel_number=current_reel_num)
        if not offline_fixture:
            record_voice_rotation_prepared(selected_voice)

    master_mb = master_mp4.stat().st_size / (1024 * 1024)
    # V4.72 (بند ٣): الماستر بيروح GitHub Releases الأول (بديل الدرايف)، والدرايف اختياري تماماً.
    # لو مفيش أي backend متظبط: مفيش انتظار ومفيش اعتبارها فشل — النشر بيكمّل عادي.
    master_storage = ""
    master_url = ""
    gdrive_id = ""
    master_upload_error = ""
    if not local_test:
        # V5.16 (بند ٣٠٨): الرفع (GitHub/Drive) كان بلا توقيت — ومحاولة Drive الفاشلة بتاكل وقت.
        _t_upload = time.monotonic()
        _up = upload_master_auto(master_mp4, name=f"master_{pkg_id}.mp4", mime_type="video/mp4")
        print(f"STAGE_TIME: name=upload elapsed={round(time.monotonic() - _t_upload, 1)}s "
              f"ok={bool(_up.get('ok'))} storage={_up.get('storage') or '-'}", flush=True)
        if _up.get("ok"):
            master_storage = str(_up.get("storage") or "")
            master_url = str(_up.get("url") or "")
            if master_storage == "gdrive":
                gdrive_id = str(_up.get("id") or "")
        else:
            master_upload_error = str(_up.get("error") or "")
            if master_upload_error:
                log_warning("video_studio", "master_upload_skipped",
                            f"Master ({master_mb:.2f}MB) لم يُرفع لأي backend: {master_upload_error[:160]}")
                # V4.77 (بند ١٠): تنبيه **واحد** واضح للمالك وقت فشل رفع الماستر — مش RuntimeError
                # في اللوج بس. السلوك الحالي للنشر مابيتغيّرش هنا (القرار (أ)/(ب) لصاحب المشروع).
                alert_master_upload_failure(pkg_id, master_mb, master_upload_error)
                # V4.78 (بند ١٦٥): ماستر محلي في الأرتيفاكت + النشر بيكمّل (مش قفل الحزمة).
                try:
                    _local_master = record_master_local_only(pkg_id, master_mp4, work_dir)
                except Exception as _ml_exc:  # noqa: BLE001
                    log_warning("video_studio", "master_local_only_failed", _ml_exc)
                    _local_master = {}
    # V4.72: فشل رفع الماستر مابقاش يمنع النشر — بيتسجل في meta بس، والقرار بيتاخد في publisher.
    # V4.77 (بند ١٠): الفلاج لسه False بالقصد — تحويله True بيفعّل فرع «النشر بالمعاينة المضغوطة»
    # في publisher، وده قرار صاحب المشروع (أ)/(ب) ولسه مفتوح. التنبيه فوق بيغطي الشفافية دلوقتي.
    master_upload_failed = False
    _local_master = locals().get("_local_master") or {}
    preview_mb = preview_mp4.stat().st_size / (1024 * 1024)

    standalone_cover_png = None
    if REEL_COVER_MODE == "cover_url":
        standalone_cover_png = render_reel_standalone_cover(
            badge_ar=badge_ar,
            cover_hook=content.get("cover_hook") or content["title"],
            cover_subtitle=content.get("cover_subtitle", ""),
            output_path=work_dir / f"reel_cover_{pkg_id}.png",
            episode_label=ep_label,
        )

    if karaoke_estimated_any:
        log_warning("video_studio", "karaoke estimated timing warning", f"Fallback TTS used ({tts_providers}); estimated timing tolerance <= {karaoke_max_dev_ms}ms")

    meta = {
        "duration_s": round(dur, 2),
        "master_mb": round(master_mb, 2),
        "preview_mb": round(preview_mb, 2),
        "master_gdrive_id": gdrive_id,
        "master_storage": master_storage,
        "master_url": master_url,
        "master_upload_error": master_upload_error,
        "master_upload_failed": master_upload_failed,
        # V4.78 (بند ١٦٥): الماستر محفوظ محلياً في الأرتيفاكت لما مفيش backend — النشر بيكمّل.
        "master_local_only": bool(_local_master.get("master_local_only")),
        "master_local_mb": float(_local_master.get("master_local_mb") or 0.0),
        "master_local_path": str(_local_master.get("master_local_path") or ""),
        "master_quality_preserved": bool(master_storage) or (master_mb <= MAX_TELEGRAM_PREVIEW_MB),
        "qa_metrics": qa_metrics,
        "scene_report": [
            {
                "scene": i + 1,
                "clip_id": scene_media[i]["clip_id"],
                "source": scene_media[i]["source"],
                # V4.67 (بند ١١): الـquery والعائلة البصرية اللي اتختار عليها الكليب.
                "query": str(scenes[i].get("stock_query") or ""),
                "visual_family": str(scenes[i].get("visual_family") or visual_family or ""),
                "media_kind": scene_media[i]["media_kind"],
                "audio_start_s": round(scene_spans_s[i][0], 3),
                "audio_end_s": round(scene_spans_s[i][1], 3),
                # V4.78 (بند ١٦٠): مدة صوت المشهد صريحة في التقرير جانب مدة الكليب الأصلي.
                "audio_dur_s": round(scene_spans_s[i][1] - scene_spans_s[i][0], 3),
                "trimmed_audio_dur_s": round(trimmed_durs_s[i] if i < len(trimmed_durs_s) else (scene_spans_s[i][1] - scene_spans_s[i][0]), 3),
                "trim_rel_silence_db": round(trimmed_rel_db_s[i], 2) if i < len(trimmed_rel_db_s) else AUDIO_SILENCE_REL_DB,
                "video_frames": scene_plan[i]["video_frames"],
                "video_dur_s": round(scene_plan[i]["video_frames"] / float(FPS), 3),
                "xfade_overlap_frames": scene_plan[i]["overlap_frames"],
                "source_clip_dur_s": scene_clip_meta[i]["source_clip_dur_s"] if i < len(scene_clip_meta) else 0.0,
                # V4.78 (بند ١٦٣): رسمة المشهد من معنى جملته (Pollinations) + بديلها.
                "illustration_prompt": (illustration_meta[i]["prompt"] if i < len(illustration_meta) else ""),
                "illustration_url": (illustration_meta[i]["url"] if i < len(illustration_meta) else ""),
                "illustration_source": (illustration_meta[i]["source"] if i < len(illustration_meta) else "none"),
                "short_clip_mode": scene_clip_meta[i]["short_clip_mode"] if i < len(scene_clip_meta) else "direct",
                "subtitle_window_start_s": scene_subtitle_meta[i]["subtitle_window_start_s"] if i < len(scene_subtitle_meta) else 0.0,
                "subtitle_window_end_s": scene_subtitle_meta[i]["subtitle_window_end_s"] if i < len(scene_subtitle_meta) else 0.0,
                "subtitle_timing_estimated": scene_subtitle_meta[i]["subtitle_timing_estimated"] if i < len(scene_subtitle_meta) else True,
                "subtitle_timing_source": scene_subtitle_meta[i].get("subtitle_timing_source", "char_estimate") if i < len(scene_subtitle_meta) else "char_estimate",
            }
            for i in range(len(scenes))
        ],
        "voice_name": selected_voice,
        "voice_speed": round(eff_voice_speed, 3),
        "voice_attempts": voice_attempts_log,
        "voice_provider": voice_provider_used,
        "tts_providers": tts_providers,
        "karaoke_estimated_warning": karaoke_estimated_any,
        "karaoke_max_dev_ms": karaoke_max_dev_ms,
        "measured_lufs": measured_lufs,
        "pause_stats": pause_stats,
        "stock_clips_used": media_stats["stock_clips_used"],
        "stock_videos_used": media_stats["stock_videos_used"],
        "stock_photos_used": media_stats["stock_photos_used"],
        "media_api_requests": media_stats["api_requests_used"],
        "clip_ids": media_stats["clip_ids"],
        "sources_sequence": media_stats["sources_sequence"],
        "total_scenes": len(scenes),
        "sfx_used": used_sfx_labels,
        "qa_passed": True,
    }
    return master_mp4, preview_mp4, listen_mp3, standalone_cover_png, meta
