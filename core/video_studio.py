import asyncio
import math
import time
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core import brain  # V4.59: تطويل نص الريل عند خروجه من نطاق المدة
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
)
from core.design_studio import (
    render_reel_standalone_cover,
    render_reel_subtitle_overlay,
    verify_all_editorial_fonts,
)
from core.media_studio import acquire_reel_media_assets, record_reel_clips
from core.memory import get_eligible_voice_candidates, load_series_state, log_warning, record_voice_rotation_prepared
from core.qa_gate import inspect_subtitle_overlay_safe_zone, inspect_video_quality_gate
from core.storage import is_gdrive_configured, upload_master_to_gdrive

assert ALLOW_SOLID_BG is False, "Solid backgrounds are permanently disabled."


def compute_audio_master_xfade_plan(
    scene_spans_s: list[tuple[float, float]],
    total_audio_dur_s: float,
) -> tuple[list[dict], list[float]]:
    """الصوت هو المرجع المطلق؛ عدد فريمات الفيديو يساوي ceil(طول الصوت × 24fps) بالضبط بدون +3 وبدون -shortest حتى لا يُقص أي فريم من مشهد النهاية."""
    n = len(scene_spans_s)
    default_ov = max(3, min(4, int(round(XFADE_SEC * FPS))))  # 4 فريمات (167ms)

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

    cycle_dur = max(0.4, (2.0 * src_dur) - (1.0 / float(FPS)))
    cycles_needed = max(1, int(math.ceil(scene_dur / cycle_dur)))
    pp_chain = (
        f"[0:v]fps={FPS},scale={REEL_W}:{REEL_H}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={REEL_W}:{REEL_H},eq=contrast=1.04:saturation=0.90:brightness=-0.02,split[ppf][ppb];"
        f"[ppb]reverse,trim=start_frame=1,setpts=PTS-STARTPTS[ppr];"
        f"[ppf][ppr]concat=n=2:v=1:a=0"
    )
    if cycles_needed > 1:
        pp_chain += f",loop=loop={cycles_needed - 1}:size=32767:start=0"
    pp_chain += ",setpts=PTS-STARTPTS,format=rgba[v0]"
    return ["-threads", "1", "-i", str(source_path)], pp_chain, "pingpong"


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


class QualityGateError(RuntimeError):
    """
    V4.59 (بند 4): فشل بوابة جودة **داخل حزمة واحدة** (زي المدة بره النطاق) — بيتسجل ويتبعت للمالك،
    لكنه مايفشّلش الـjob كله. أخطاء البنية والكود لسه بتفشّل الـjob.
    """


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


def plan_duration_retry(content: dict, err: "DurationOutOfRangeError", *, voice_speed: float | None = None) -> dict:
    """
    (بند 3) يخطط محاولة تعديل واحدة تدخل المدة النطاق:
      1) تعديل النطق: سرعة السرد بتتظبط على الهدف (مش على الحد نفسه) عشان ما تتجاوزش.
      2) لو السرعة على حدها: قص مشهد من النص (للمدة الطويلة) بشرط يفضل >= MIN_REEL_SCENES.
    بيرجع {"ok","voice_speed","scenes","adjust","reason"}.
    """
    scenes = [dict(sc) for sc in (content.get("scenes") or []) if isinstance(sc, dict)]
    base_speed = get_voice_speed(voice_speed if voice_speed is not None else content.get("voice_speed"))
    too_short = err.duration_s < err.min_dur
    target = (err.min_dur + 1.5) if too_short else (err.max_dur - 1.5)
    if target <= 0:
        target = (err.min_dur + err.max_dur) / 2.0
    needed = base_speed * (err.duration_s / target)
    clamped = max(0.75, min(1.80, needed))
    if abs(clamped - base_speed) >= 0.01:
        projected = err.duration_s * (base_speed / clamped)
        best_effort = not (err.min_dur <= projected <= err.max_dur)
        return {
            "ok": True, "adjust": "narration_speed", "voice_speed": round(clamped, 3),
            "scenes": scenes, "projected_s": round(projected, 2), "best_effort": best_effort,
            "reason": (f"المدة {err.duration_s:.2f}ث خارج {err.min_dur}–{err.max_dur}ث — "
                       f"سرعة النطق {base_speed:.2f}× ← {clamped:.2f}× لمحاولة إعادة التوليد الواحدة"
                       + (" (أفضل محاولة ممكنة — السرعة على حدها)" if best_effort else "") + "."),
        }
    # السرعة على حدها: تعديل مشاهد للمدة الطويلة
    if not too_short and len(scenes) > MIN_REEL_SCENES:
        longest_i, longest_len = -1, -1
        for i, sc in enumerate(scenes[:-1]):  # ممنوع نحذف المشهد الأخير (سؤال التفاعل)
            ln = len(str(sc.get("narration") or ""))
            if ln > longest_len:
                longest_i, longest_len = i, ln
        if longest_i >= 0:
            removed = scenes.pop(longest_i)
            return {
                "ok": True, "adjust": "scene_removed", "voice_speed": base_speed, "scenes": scenes,
                "removed_scene": str(removed.get("narration") or "")[:120],
                "reason": (f"المدة {err.duration_s:.2f}ث أطول من {err.max_dur}ث والسرعة على حدها — "
                           f"اتشال أطول مشهد وسطي للمحاولة الواحدة."),
            }
    return {
        "ok": False, "adjust": "none", "voice_speed": base_speed, "scenes": scenes,
        "reason": (f"المدة {err.duration_s:.2f}ث خارج {err.min_dur}–{err.max_dur}ث، "
                   f"والسرعة على حدها ({base_speed:.2f}×) ومفيش مشهد آمن يتشال — محتاج تعديل نص يدوي."),
    }


async def build_editorial_reel(content: dict, work_dir: Path, pkg_id: str, *, local_test: bool = False, offline_fixture: bool = False, voice_speed: float | None = None, candidate_voices: list[str] | None = None) -> tuple[Path, Path, Path, Path | None, dict]:
    """
    يبني ريلز متكامل. أولوية سرعة الصوت: وسيط `voice_speed` الصريح -> `content["voice_speed"]` -> `1.0` في `offline_fixture` -> المتغير البيئي `VOICE_SPEED`.

    V4.59 (بند 1-3): المدة بقت بتتحرس في مكانين:
      (أ) **قبل** الـTTS والرندر: تقدير مدة السرد من النص (`core/duration_guard`)، ولو النص قصير بشكل واضح
          بيتطوّل بطلب مشاهد/جمل إضافية من الموديل — عشان ما نصرفش وقت على رندر ريل هيطلع قصير أصلاً.
      (ب) **بعد** الرندر: لحد `MAX_DURATION_ATTEMPTS` محاولات — تطويل نص الأول، وبعدها قص مشهد للمدة الطويلة،
          وسرعة النطق تفضل **تعديل دقيق** في نطاق 0.90–1.15× بس (مش حل لنص أقصر من النطاق بكتير).
    الفشل النهائي برسالة عربية واضحة فيها مدة كل محاولة، ومبيحصلش غير بعد استهلاك المحاولات.
    """
    from core import duration_guard as dg

    base_speed = get_voice_speed(voice_speed if voice_speed is not None else content.get("voice_speed"))
    cur_content = dict(content)
    cur_speed = voice_speed
    attempts: list[dict] = []
    preflight: dict = {}

    # ---------- (أ) حراسة قبل الرندر ----------
    report = dg.duration_report(cur_content.get("scenes") or [], base_speed)
    preflight["estimated_s"] = report["estimated_s"]
    preflight["status"] = report["status"]
    if report["status"] == "short":
        target_s = min(dg.MAX_REEL_SEC - 1.5, dg.MIN_REEL_SEC + 3.0)
        extra_chars = max(60, dg.chars_needed_for(cur_content.get("scenes") or [], target_s, base_speed))
        avg = max(1, int(report["chars"] or 1) // max(1, int(report["scenes"] or 1)))
        extra_scenes = max(1, min(dg.MAX_REEL_SCENES - int(report["scenes"] or 0) or 1, int(round(extra_chars / avg)) or 1))
        try:
            extended = await asyncio.to_thread(
                brain.extend_reel_script, cur_content, extra_scenes, extra_chars,
                deadline_mono=time.monotonic() + EXTEND_SCRIPT_BUDGET_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            log_warning("video_studio", "preflight_extend_failed", exc)
            extended = None
        if extended:
            cur_content = dict(cur_content)
            cur_content["scenes"] = extended
            preflight["extended_before_render"] = {
                "estimated_before_s": report["estimated_s"],
                "estimated_after_s": dg.estimate_narration_seconds(extended, base_speed),
                "scenes_after": len(extended),
            }
            log_warning("video_studio", "preflight_script_extended",
                        f"النص كان {report['estimated_s']}ث متوقع — اتطوّل لـ"
                        f"{dg.estimate_narration_seconds(extended, base_speed)}ث قبل الرندر")

    # ---------- (ب) رندر + محاولات تعديل ----------
    last_err: DurationOutOfRangeError | None = None
    out = None
    for attempt_no in range(1, dg.MAX_DURATION_ATTEMPTS + 1):
        try:
            out = await _build_editorial_reel_once(
                cur_content, work_dir, pkg_id, local_test=local_test, offline_fixture=offline_fixture,
                voice_speed=cur_speed, candidate_voices=candidate_voices,
            )
            break
        except DurationOutOfRangeError as err:
            last_err = err
            attempts.append({
                "attempt": attempt_no,
                "duration_s": round(err.duration_s, 2),
                "scenes": len(cur_content.get("scenes") or []),
                "voice_speed": cur_speed,
            })
            log_warning("video_studio", "duration_out_of_range",
                        f"محاولة {attempt_no}/{dg.MAX_DURATION_ATTEMPTS}: {err.duration_s:.2f}ث")
            if attempt_no >= dg.MAX_DURATION_ATTEMPTS:
                break
            too_short = err.duration_s < err.min_dur
            adjust = ""
            if too_short:
                plan = dg.plan_extension(cur_content.get("scenes") or [], err.duration_s,
                                         min_sec=err.min_dur, max_sec=err.max_dur)
                if plan.get("ok"):
                    try:
                        extended = await asyncio.to_thread(
                            brain.extend_reel_script, cur_content, plan["extra_scenes"], plan["extra_chars"],
                            deadline_mono=time.monotonic() + EXTEND_SCRIPT_BUDGET_SEC,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log_warning("video_studio", "duration_extend_failed", exc)
                        extended = None
                    if extended:
                        cur_content = dict(cur_content)
                        cur_content["scenes"] = extended
                        adjust = "script_extended"
                        attempts[-1]["adjust"] = adjust
                        attempts[-1]["reason"] = plan["reason"]
                        continue
                    attempts[-1]["reason"] = plan["reason"]
            else:
                trim = plan_duration_retry(cur_content, err, voice_speed=cur_speed)
                if trim.get("ok") and trim.get("adjust") == "scene_removed":
                    cur_content = dict(cur_content)
                    cur_content["scenes"] = trim["scenes"]
                    attempts[-1]["adjust"] = "scene_removed"
                    attempts[-1]["reason"] = trim.get("reason")
                    continue
            # آخر حل: تعديل سرعة دقيق في نطاق ضيق
            sp = dg.fine_speed_for(err.duration_s, min_sec=err.min_dur, max_sec=err.max_dur,
                                   base_speed=get_voice_speed(cur_speed if cur_speed is not None else content.get("voice_speed")))
            if sp is not None:
                cur_speed = sp
                attempts[-1]["adjust"] = "narration_speed_fine"
                attempts[-1]["reason"] = f"تعديل سرعة دقيق إلى {sp}×"
                continue
            if too_short and attempt_no < dg.MAX_DURATION_ATTEMPTS:
                # التطويل فشل (الموديل مش متاح/رجع نص مش صالح) — محاولة تانية بطلب جديد قبل الاستسلام
                attempts[-1]["adjust"] = "retry_extend"
                continue
            break

    if out is None:
        tried = "، ".join(f"محاولة {a['attempt']}: {a['duration_s']}ث" for a in attempts) or "لا محاولات"
        raise QualityGateError(
            f"فشل الريل بعد {len(attempts)} محاولات تعديل: {tried} — لسه خارج "
            f"{(last_err.min_dur if last_err else MIN_REEL_SEC)}–{(last_err.max_dur if last_err else MAX_REEL_SEC)}ث "
            f"حتى بعد تطويل النص وتعديل سرعة النطق. محتاج تعديل نص المشاهد يدوياً."
        ) from last_err

    meta = out[4] if len(out) > 4 and isinstance(out[4], dict) else {}
    if attempts or preflight.get("extended_before_render"):
        meta["duration_retry"] = {
            "attempts": attempts,
            "attempts_used": len(attempts),
            "preflight": preflight,
            "final_duration_s": round(float(meta.get("duration_s") or 0.0), 2),
        }
    if preflight.get("extended_before_render"):
        log_warning("video_studio", "reel_duration_preflight_applied", str(preflight["extended_before_render"]))
    return out


async def _build_editorial_reel_once(content: dict, work_dir: Path, pkg_id: str, *, local_test: bool = False, offline_fixture: bool = False, voice_speed: float | None = None, candidate_voices: list[str] | None = None) -> tuple[Path, Path, Path, Path | None, dict]:
    """بناء الريل مرة واحدة (الدالة الداخلية). المتدخل الخارجي هو `build_editorial_reel` اللي بيعمل محاولة التعديل."""
    verify_all_editorial_fonts()
    work_dir.mkdir(parents=True, exist_ok=True)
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
        voice_fallback_used = False
        voice_fallback_reason = ""
        display_narrations = [
            strip_arabic_diacritics(str(sc.get("narration_tts") or sc.get("narration") or ""))
            for sc in scenes
        ]
    else:
        # V4.51 (بند 1): حارس التشكيل قبل أي رندر — إصلاح تلقائي لكل المشاهد، والرفض بس لو كل المحاولات فشلت.
        # (شبكة أمان للحزم القديمة أو أي محتوى بيوصل للمرحلة دي بنص غير مشكّل.)
        from core.brain import apply_tts_diacritics_guard
        scenes, tts_diacritics_report = apply_tts_diacritics_guard(scenes)

        scene_media, media_stats = acquire_reel_media_assets(
            scenes, work_dir, current_reel_number=current_reel_num, visual_family=visual_family, topic_tag=topic_tag, commit_clips=False,
        )

        spoken_texts: list[str] = []
        display_narrations = []
        moods_list: list[str] = []
        for idx_sc, sc in enumerate(scenes, 1):
            raw_spoken = str(sc.get("narration_tts") or sc.get("narration") or "").strip()
            clean_spoken, p_info = prepare_narration_for_tts(raw_spoken, require_diacritics=True, voice_id=f"scene_{idx_sc}")
            spoken_texts.append(clean_spoken)
            display_narrations.append(p_info["display_text"])
            moods_list.append(str(sc.get("mood") or "deep"))

        eff_candidates = list(candidate_voices) if candidate_voices is not None else get_eligible_voice_candidates()
        raw_voice_paths, raw_timings_list, selected_voice, voice_attempts_log = await synthesize_reel_scenes_single_voice(
            spoken_texts, moods_list, work_dir, eff_candidates, require_diacritics=True,
        )
        # V4.45 (بند 1): المزوّد الفعلي بيتسجل من سجل المحاولات (edge-tts أو البديل Gemini/Piper).
        _ok_attempt = next(
            (a for a in (voice_attempts_log or []) if str(a.get("status") or "") in ("ok", "ok_fallback")),
            {},
        )
        # V4.46 (بند 6): أي مسار بناء ريل بيسجّل المزوّد، وبافتراض edge-tts لو مش معروف.
        voice_provider_used = voice_provider_or_default(
            _ok_attempt.get("provider") or (f"edge-tts:{selected_voice}" if selected_voice else "")
        )
        voice_fallback_used = str(_ok_attempt.get("status") or "") == "ok_fallback"
        voice_fallback_reason = str(_ok_attempt.get("edge_tts_failures") or "") if voice_fallback_used else ""
        tts_providers = [voice_provider_used]
        if voice_fallback_used:
            selected_voice = ""  # ممنوع يتسجل كصوت تدوير (الراوي الأصلي مش اللي اتولد)

    if voice_speed is not None:
        eff_voice_speed = get_voice_speed(voice_speed)
    elif content.get("voice_speed") not in (None, "", 0, 0.0):
        eff_voice_speed = get_voice_speed(float(content["voice_speed"]))
    elif offline_fixture:
        eff_voice_speed = 1.0
    else:
        eff_voice_speed = get_voice_speed()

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
        remapped_timings.append(remap_word_timings(raw_timings_list[idx], time_map, trimmed_dur, voice_speed=eff_voice_speed))

    continuous_wav = work_dir / "continuous_master.wav"
    scene_spans_s, total_pcm_dur_s, used_sfx_labels, pause_stats = assemble_continuous_reel_audio(
        trimmed_wavs, [sc.get("sfx", "none") for sc in scenes], continuous_wav, tmp_dir=work_dir,
    )
    master_wav = work_dir / "master_a.wav"
    master_m4a = work_dir / "master_a.m4a"
    listen_mp3 = work_dir / f"hekayax_audio_{pkg_id}.mp3"
    measured_lufs = master_continuous_wav_2pass(continuous_wav, master_m4a, export_mp3=listen_mp3, export_wav=master_wav)
    master_audio_src = master_wav if master_wav.exists() else master_m4a
    master_audio_dur_s = get_media_duration(master_audio_src)

    scene_plan, cut_timestamps = compute_audio_master_xfade_plan(scene_spans_s, max(total_pcm_dur_s, master_audio_dur_s))

    render_tasks = []
    scene_subtitle_meta: list[dict] = []
    scene_clip_meta: list[dict] = []
    karaoke_estimated_any = False
    karaoke_max_dev_ms = 80

    for idx, sc in enumerate(scenes):
        is_last = (idx == len(scenes) - 1)
        sp_info = scene_plan[idx]
        v_frames = sp_info["video_frames"]
        v_dur = v_frames / float(FPS)
        slot_dur = sp_info["slot_frames"] / float(FPS)
        in_xfade_s = (scene_plan[idx - 1]["overlap_frames"] / float(FPS)) if idx > 0 else 0.0
        sub_start_s = max(sp_info["voice_offset_in_clip_s"], in_xfade_s + (0.02 if idx > 0 else 0.0))
        sub_end_s = v_dur if is_last else max(sub_start_s + 0.25, slot_dur - 0.02)

        k_steps, is_est, dev_ms = build_karaoke_subtitle_steps(display_narrations[idx], remapped_timings[idx], sub_start_s, sub_end_s)
        if is_est:
            karaoke_estimated_any = True
            karaoke_max_dev_ms = max(karaoke_max_dev_ms, dev_ms)

        ovl_segs = []
        for s_i, (g_words, active_idx, st, en) in enumerate(k_steps):
            st_clamped = max(sub_start_s, min(st, sub_end_s - 0.02))
            en_clamped = max(st_clamped + 0.02, min(en, sub_end_s))
            is_interactive_tail = bool(is_last and (en_clamped >= max(0.0, v_dur - 3.0) or s_i >= max(0, len(k_steps) - 2)))
            ovl_p = render_reel_subtitle_overlay(
                g_words, active_idx, badge_ar, work_dir / f"ovl_{idx}_{s_i}.png",
                episode_label=ep_label,
                highlight_all_gold=(is_last and s_i == len(k_steps) - 1),
                interactive_ending=is_interactive_tail,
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
        video_clips = list(pool.map(_run_render, render_tasks))

    master_mp4 = work_dir / f"hekayax_master_{pkg_id}.mp4"
    _concat_and_mux_exact_frames(video_clips, scene_plan, master_audio_src, master_mp4, x264_preset=("veryfast" if local_test else "medium"))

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
        if _dur_issues and len(_dur_issues) == len(qa_issues):
            # V4.55 (بند 3): المدة لوحدها بره النطاق -> محاولة تعديل واحدة في build_editorial_reel
            raise DurationOutOfRangeError(float(qa_metrics.get("duration_s") or get_media_duration(master_mp4)),
                                          MIN_REEL_SEC, MAX_REEL_SEC, qa_issues)
        raise RuntimeError("فشل فحص بوابة الجودة قبل التسليم:\n• " + "\n• ".join(qa_issues))

    dur = get_media_duration(master_mp4)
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
    gdrive_configured = False if local_test else is_gdrive_configured()
    gdrive_id = upload_master_to_gdrive(master_mp4, mime_type="video/mp4") if gdrive_configured else ""
    master_upload_failed = bool(gdrive_configured and master_mb > MAX_TELEGRAM_PREVIEW_MB and not gdrive_id)
    if master_upload_failed:
        log_warning("video_studio", "gdrive_master_upload_failed", f"Master ({master_mb:.2f}MB) failed to upload to Google Drive — compressed publish blocked!")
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
        "master_upload_failed": master_upload_failed,
        "master_quality_preserved": bool(gdrive_id) or (master_mb <= MAX_TELEGRAM_PREVIEW_MB),
        "qa_metrics": qa_metrics,
        "scene_report": [
            {
                "scene": i + 1,
                "clip_id": scene_media[i]["clip_id"],
                "source": scene_media[i]["source"],
                "media_kind": scene_media[i]["media_kind"],
                "audio_start_s": round(scene_spans_s[i][0], 3),
                "audio_end_s": round(scene_spans_s[i][1], 3),
                "trimmed_audio_dur_s": round(trimmed_durs_s[i] if i < len(trimmed_durs_s) else (scene_spans_s[i][1] - scene_spans_s[i][0]), 3),
                "trim_rel_silence_db": round(trimmed_rel_db_s[i], 2) if i < len(trimmed_rel_db_s) else AUDIO_SILENCE_REL_DB,
                "video_frames": scene_plan[i]["video_frames"],
                "video_dur_s": round(scene_plan[i]["video_frames"] / float(FPS), 3),
                "xfade_overlap_frames": scene_plan[i]["overlap_frames"],
                "source_clip_dur_s": scene_clip_meta[i]["source_clip_dur_s"] if i < len(scene_clip_meta) else 0.0,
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
        "voice_fallback_used": bool(voice_fallback_used),
        "voice_fallback_reason": voice_fallback_reason,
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
