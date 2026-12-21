import os
import asyncio
import base64
import inspect
import json
import math
import re
import shutil
import subprocess
import wave
from pathlib import Path

try:
    import edge_tts
except ImportError:
    edge_tts = None
import numpy as np
# V4.44 (بند 10): gTTS اتشال من requirements.txt لأنه مش مستخدم في أي مسار صوتي (الصوت كله edge-tts).
# السطر محتفظ بالاسم كـNone عشان أي patch قديم/اختبار يقدر يشوفه، ومفيش import للحزمة خلاص.
gTTS = None

from core.config import (
    ALLOW_MUSIC,
    AUDIO_BOUNDARY_PAUSE_TOLERANCE_MS,
    AUDIO_MEASURE_WIN_MS,
    AUDIO_SHARED_REF_REL_DB_MIN,
    QA_MAX_INTERNAL_PAUSE_MS,
    AUDIO_NOISE_LIFT_DB,
    AUDIO_ROOM_NOISE_MAX_DB,
    AUDIO_SILENCE_FLOOR_DB,
    AUDIO_SILENCE_REL_DB,
    AUDIO_SR,
    CUSTOM_SFX_DIR,
    FPS,
    GEMINI_API_KEY,
    GEMINI_TTS_MODELS,
    HTTP_POST,
    KARAOKE_DEV_EDGE_MS,
    KARAOKE_DEV_EST_MS,
    LOUDNORM_TP_DB,
    LUFS_TARGET,
    LUFS_TOLERANCE,
    PAUSE_TARGET_MS,
    PIPER_MODEL_PATH,
    SAMPLES_PER_FRAME,
    NARRATOR_VOICE,
    TTS_PROVIDER,
    GEMINI_TTS_VOICE,
    VOICE_FALLBACK_ENABLED,
    VOICE_FALLBACK_PROVIDERS,
    VOICE_ROTATION_IDS,
    VOICE_SPEED,
    redact_secrets,
)
from core.memory import get_active_seasonal_tone, log_warning
from core.telegram_ui import notify
from core.safety import SFX_CATALOG

assert ALLOW_MUSIC is False, "Music is permanently disabled in HekayaX."

_TTS_SEM = asyncio.Semaphore(3)
HAMED_VOICE_ID = NARRATOR_VOICE  # "ar-SA-HamedNeural"


class NarratorVoiceUnavailableError(RuntimeError):
    """يُرفع عند تعذّر توليد الصوت بكل الأصوات الأربعة المؤهّلة عبر edge-tts — ممنوع البديل المدفوع أو مزوّد آخر."""


HamedVoiceUnavailableError = NarratorVoiceUnavailableError


_AR_DIACRITICS_RE = re.compile(r"[ً-ْٰ]")
_AR_LETTER_RE = re.compile(r"[ء-ي]")

_AMBIGUOUS_TTS_REPHRASINGS: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"قَبْلَ\s+صِيَاغَةِ\s+أَوَّلِ\s+رَدٍّ"), "قَبْلَ أَنْ تُجِيبَ", "قبل صياغة أول رد -> قبل أن تجيب"),
    (re.compile(r"قبل\s+صياغة\s+أول\s+رد"), "قَبْلَ أَنْ تُجِيبَ", "قبل صياغة أول رد -> قبل أن تجيب"),
    (re.compile(r"قَبْلَ\s+أَوَّلِ\s+رَدٍّ\s+انْفِعَالِيٍّ"), "قَبْلَ أَنْ تُجِيبَ بِانْفِعَالٍ", "قبل أول رد انفعالي -> قبل أن تجيب بانفعال"),
    (re.compile(r"قبل\s+أول\s+رد\s+انفعالي"), "قَبْلَ أَنْ تُجِيبَ بِانْفِعَالٍ", "قبل أول رد انفعالي -> قبل أن تجيب بانفعال"),
    (re.compile(r"قَبْلَ\s+أَوَّلِ\s+رَدٍّ"), "قَبْلَ أَنْ تُجِيبَ", "قبل أول رد -> قبل أن تجيب"),
    (re.compile(r"قبل\s+أول\s+رد"), "قَبْلَ أَنْ تُجِيبَ", "قبل أول رد -> قبل أن تجيب"),
    (re.compile(r"قبل\s+اول\s+رد"), "قَبْلَ أَنْ تُجِيبَ", "قبل اول رد -> قبل أن تجيب"),
    (re.compile(r"بِلَا\s+رَدٍّ"), "مِنْ دُونِ إِجَابَةٍ", "بلا رد -> من دون إجابة"),
    (re.compile(r"بلا\s+رد(?=\s|$|[.،؛؟])"), "مِنْ دُونِ إِجَابَةٍ", "بلا رد -> من دون إجابة"),
    (re.compile(r"عَلَى\s+الرَّدِّ"), "عَلَى الْإِجَابَةِ", "على الرد -> على الإجابة"),
    (re.compile(r"على\s+الرد(?=\s|$|[.،؛؟])"), "عَلَى الْإِجَابَةِ", "على الرد -> على الإجابة"),
]


def get_voice_speed(override: float | None = None) -> float:
    """يقرأ سرعة السرد من المتغير البيئي VOICE_SPEED (الافتراضي 1.0×، النطاق الآمن 0.75–1.80) دون تعديل الملفات."""
    if override is not None:
        return max(0.75, min(1.80, float(override)))
    raw = os.environ.get("VOICE_SPEED", "").strip()
    if raw:
        try:
            return max(0.75, min(1.80, float(raw)))
        except (ValueError, TypeError) as exc:
            log_warning("audio_studio", f"Invalid VOICE_SPEED={raw!r} (using default {VOICE_SPEED})", exc)
    return max(0.75, min(1.80, float(VOICE_SPEED)))


def get_effective_cadence(mood: str = "deep", seasonal_tone: str | None = None) -> tuple[str, str]:
    """توجيه محايد 100% للأصوات الأربعة (V4.18): صفر سرعة مزاجية/موسمية فوق VOICE_SPEED وصفر تغيير طبقة (+0Hz)."""
    return "+0%", "+0Hz"


def rephrase_ambiguous_tts_phrases(text: str) -> tuple[str, list[str]]:
    out = (text or "").strip()
    applied: list[str] = []
    for pat, repl, desc in _AMBIGUOUS_TTS_REPHRASINGS:
        if pat.search(out):
            out = pat.sub(repl, out)
            applied.append(desc)
    return out, applied


def strip_tashkeel_pyarabic(text: str) -> str:
    """V4.62 (بند 13): تجريد التشكيل بـPyArabic (أدق من regex في الحالات المركّبة)، مع fallback."""
    raw = str(text or "")
    try:
        import pyarabic.araby as araby

        return araby.strip_tashkeel(raw)
    except Exception:  # noqa: BLE001
        return _AR_DIACRITICS_RE.sub("", raw)


def compute_arabic_diacritics_ratio(text: str) -> float:
    """
    نسبة التشكيل = علامات التشكيل ÷ الحروف العربية بعد تجريد التشكيل.
    V4.62: العدّ بقى على النص المجرّد من PyArabic (الحروف المركّبة زي «أ» كانت بتتحسب غلط).
    """
    clean = (text or "").strip()
    if not clean:
        return 0.0
    diac_marks = len(_AR_DIACRITICS_RE.findall(clean))
    stripped = strip_tashkeel_pyarabic(clean)
    ar_letters = len(_AR_LETTER_RE.findall(stripped))
    if ar_letters == 0:
        return 1.0
    return round(min(1.0, diac_marks / float(ar_letters)), 3)


def is_fully_diacritized_arabic(text: str, min_ratio: float = 0.48) -> bool:
    return compute_arabic_diacritics_ratio(text) >= float(min_ratio)


_ALL_AR_DIACRITICS_RE = re.compile(r"[ً-ٰٟ]")


def strip_arabic_diacritics(text: str) -> str:
    """يزيل حركات التشكيل للعرض النظيف على الشاشة مع إبقاء نفس الكلمات والترقيم دون تغيير (V4.16)."""
    clean = _ALL_AR_DIACRITICS_RE.sub("", text or "")
    return re.sub(r"\s+", " ", clean).strip()


def prepare_narration_for_tts(text: str, *, require_diacritics: bool = True, voice_id: str = "") -> tuple[str, dict]:
    rephrased, changes = rephrase_ambiguous_tts_phrases(text)
    ratio = compute_arabic_diacritics_ratio(rephrased)
    fully_diac = ratio >= 0.48
    if require_diacritics and not fully_diac:
        v_note = f" ({voice_id})" if voice_id else ""
        raise ValueError(
            f"نص السرد غير مشكّل بالكامل قبل النطق{v_note} (نسبة التشكيل={ratio:.2f} < 0.48 — التشكيل الكامل شرط لكل الأصوات الأربعة): {rephrased[:80]}"
        )
    return rephrased, {
        "rephrased_changes": changes,
        "diacritics_ratio": ratio,
        "fully_diacritized": fully_diac,
        "display_text": strip_arabic_diacritics(rephrased),
    }


def prepare_narration_for_hamed_tts(text: str, *, require_diacritics: bool = False) -> tuple[str, dict]:
    return prepare_narration_for_tts(text, require_diacritics=require_diacritics, voice_id=NARRATOR_VOICE)


def get_media_duration(media_path: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(media_path)],
        capture_output=True, text=True, check=True,
    )
    return max(0.2, float(res.stdout.strip()))


def _read_wav_float32_stereo(wav_path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(wav_path), "rb") as wf:
        nch, sw, sr = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
        assert sw == 2, f"Expected 16-bit PCM WAV, got {sw * 8}-bit"
        raw = wf.readframes(wf.getnframes())
    arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    stereo = np.column_stack((arr, arr)) if nch == 1 else arr.reshape(-1, nch)[:, :2]
    return stereo, sr


def _write_wav_float32_stereo(wav_path: Path, stereo: np.ndarray, sr: int = AUDIO_SR):
    pcm = np.clip(stereo * 32767.0, -32767, 32767).astype(np.int16)
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.ravel().tobytes())




def _compute_voice_band_flatness_and_flux(mono: np.ndarray, sr: int = AUDIO_SR) -> tuple[float, float]:
    n_fft = 2048
    hop = max(1, int(round(sr * 0.040)))
    if len(mono) < n_fft:
        pad = np.zeros(n_fft, dtype=np.float32)
        pad[: len(mono)] = mono
        frames = pad[None, :]
    else:
        n_f = min(60, 1 + (len(mono) - n_fft) // hop)
        frames = np.stack([mono[i * hop : i * hop + n_fft] for i in range(n_f)], axis=0)
    win = np.hanning(n_fft).astype(np.float32)
    mag = np.abs(np.fft.rfft(frames * win, axis=1))
    power = mag * mag + 1e-18
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    band = (freqs >= 150.0) & (freqs <= 6000.0)
    b_pow = power[:, band]
    gm = np.exp(np.mean(np.log(b_pow), axis=1))
    am = np.mean(b_pow, axis=1)
    med_flat = float(np.median(gm / am))

    frame_rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    p90 = float(np.percentile(frame_rms, 90))
    act_idx = np.where(frame_rms >= max(1e-5, p90 * 0.15))[0]
    if len(act_idx) < 3:
        return med_flat, 0.0

    sband = (freqs >= 40.0) & (freqs <= 6000.0)
    v = mag[act_idx][:, sband]
    vn = v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-12)
    d1 = 1.0 - np.sum(vn[:-1] * vn[1:], axis=1)
    d2 = 1.0 - np.sum(vn[:-2] * vn[2:], axis=1)
    flux = float(max(np.median(d1), np.median(d2)))
    return med_flat, flux


def analyze_audio_speech_vs_noise(stereo: np.ndarray, sr: int = AUDIO_SR) -> dict:
    mono = np.mean(stereo, axis=1) if stereo.ndim == 2 else stereo
    if len(mono) < int(0.05 * sr):
        return {"ok": False, "pure_noise_or_silent": True, "reason": "ملف الصوت فارغ أو أقصر من 50ms", "overall_db": -120.0, "flatness": 1.0, "spread_90_10_db": 0.0, "spectral_flux": 0.0}

    overall_rms = float(np.sqrt(np.mean(mono * mono) + 1e-12))
    overall_db = 20.0 * math.log10(max(overall_rms, 1e-9))
    if overall_db < -55.0:
        return {"ok": False, "pure_noise_or_silent": True, "reason": f"صمت كامل بلا كلام ({overall_db:.1f} dBFS)", "overall_db": round(overall_db, 1), "flatness": 1.0, "spread_90_10_db": 0.0, "spectral_flux": 0.0}

    w20 = max(1, int(round(sr * 0.020)))
    n20 = len(mono) // w20
    if n20 < 3:
        return {"ok": True, "pure_noise_or_silent": False, "reason": "OK", "overall_db": round(overall_db, 1), "flatness": 0.0, "spread_90_10_db": 0.0, "spectral_flux": 1.0}

    rms20 = np.sqrt(np.mean(mono[: n20 * w20].reshape(n20, w20) ** 2, axis=1) + 1e-12)
    db20 = 20.0 * np.log10(np.maximum(rms20, 1e-9))
    sp90_10 = float(np.percentile(db20, 90) - np.percentile(db20, 10))
    sp95_05 = float(np.percentile(db20, 95) - np.percentile(db20, 5))
    flat, flux = _compute_voice_band_flatness_and_flux(mono, sr=sr)

    if flat >= 0.045 and sp90_10 < 10.5 and sp95_05 < 13.5:
        return {
            "ok": False,
            "pure_noise_or_silent": True,
            "reason": f"ضجيج خالص بلا كلام (level={overall_db:.1f} dBFS, flatness={flat:.3f}, spread={sp90_10:.1f} dB)",
            "overall_db": round(overall_db, 1),
            "flatness": round(flat, 4),
            "spread_90_10_db": round(sp90_10, 2),
            "spectral_flux": round(flux, 4),
        }

    if sp90_10 < 2.5 and sp95_05 < 4.0:
        return {
            "ok": False,
            "pure_noise_or_silent": True,
            "reason": f"طنين ثابت أو نغمة مستمرة بلا كلام (level={overall_db:.1f} dBFS, spread={sp90_10:.2f} dB)",
            "overall_db": round(overall_db, 1),
            "flatness": round(flat, 4),
            "spread_90_10_db": round(sp90_10, 2),
            "spectral_flux": round(flux, 4),
        }

    if len(mono) >= int(0.35 * sr) and flux < 0.035:
        return {
            "ok": False,
            "pure_noise_or_silent": True,
            "reason": f"طنين متغيّر الشدة أو نغمة رتيبة بلا كلام (level={overall_db:.1f} dBFS, flux={flux:.4f}, spread={sp90_10:.1f} dB)",
            "overall_db": round(overall_db, 1),
            "flatness": round(flat, 4),
            "spread_90_10_db": round(sp90_10, 2),
            "spectral_flux": round(flux, 4),
        }

    # فحص النقرات الإيقاعية / النبضات القصيرة بلا كلام متصل (V4.18):
    if len(mono) >= int(0.35 * sr):
        peak20 = np.max(np.abs(mono[: n20 * w20].reshape(n20, w20)), axis=1)
        p90_rms = float(np.percentile(rms20, 90))
        act20 = rms20 >= max(1e-5, p90_rms * 0.25)
        duty20 = float(np.mean(act20))
        crest_act = float(np.median(peak20[act20] / np.maximum(rms20[act20], 1e-9))) if np.any(act20) else 99.0
        overall_crest = float(np.max(np.abs(mono)) / max(overall_rms, 1e-9))
        w5 = max(1, int(round(sr * 0.005)))
        n5 = len(mono) // w5
        rms5 = np.sqrt(np.mean(mono[: n5 * w5].reshape(n5, w5) ** 2, axis=1) + 1e-12)
        duty5 = float(np.mean(rms5 >= max(1e-5, float(np.max(rms5)) * 0.15)))
        if (duty5 < 0.10) or (overall_crest >= 14.0 and duty20 < 0.16) or (crest_act >= 5.2 and duty5 < 0.15):
            return {
                "ok": False,
                "pure_noise_or_silent": True,
                "reason": (
                    f"نقرات إيقاعية أو نبضات قصيرة بلا كلام متصل "
                    f"(duty5={duty5:.3f}, duty20={duty20:.3f}, crest_act={crest_act:.2f}, overall_crest={overall_crest:.1f})"
                ),
                "overall_db": round(overall_db, 1),
                "flatness": round(flat, 4),
                "spread_90_10_db": round(sp90_10, 2),
                "spectral_flux": round(flux, 4),
                "duty5": round(duty5, 3),
                "crest_act": round(crest_act, 2),
            }

    return {
        "ok": True,
        "pure_noise_or_silent": False,
        "reason": "OK",
        "overall_db": round(overall_db, 1),
        "flatness": round(flat, 4),
        "spread_90_10_db": round(sp90_10, 2),
        "spectral_flux": round(flux, 4),
    }


def validate_scene_audio_speech(wav_path: Path, scene_number: int) -> dict:
    """
    فحص صوت كل مشهد على حدة قبل تجميع الريل (V4.6):
    لو مشهد واحد فقط كان صمتاً أو ضجيجاً (حتى عند -30 أو -25 dBFS) يرفضه فوراً برسالة صريحة تحتوي رقم المشهد!
    """
    if not wav_path.exists():
        raise RuntimeError(f"فشل فحص الصوت في المشهد {scene_number}: ملف صوت المشهد غير موجود ({wav_path.name}).")
    stereo, sr = _read_wav_float32_stereo(wav_path)
    res = analyze_audio_speech_vs_noise(stereo, sr=sr)
    if not res["ok"]:
        raise RuntimeError(f"فشل فحص الصوت في المشهد {scene_number}: {res['reason']} — تم رفض الريل قبل التجميع.")
    return res


def compute_relative_silence_threshold_lin(
    rms_frames: np.ndarray,
    rel_db: float = AUDIO_SILENCE_REL_DB,
    floor_db: float = AUDIO_SILENCE_FLOOR_DB,
) -> tuple[float, float, bool]:
    """
    عتبة صمت نسبية لمستوى الكلام مع حارس أرضية ضجيج الغرفة (V4.5):
      1. ضجيج غرفة خالص بلا كلام (speech_ref_db <= -30.0dBFS وتباين < 6dB) -> is_pure_noise=True.
      2. صمت رقمي نظيف -> عتبة نسبية خالصة (speech_ref_db - 28dB بأرضية -60dBFS) ثابتة عبر 0/-12/+6/-24 dB.
      3. ضجيج غرفة مستقر مع كلام (-60 < p1 <= -30.0 dBFS وSNR >= 12dB — يشمل -35dBFS و-40dBFS):
         رفع العتبة +3.5dB فوق أرضية الضجيج (<= speech_ref - 12dB) ليحفظ هامش وقفة أوسع تحت 130ms.
    يعيد: (thresh_linear, speech_ref_db, is_pure_noise)
    """
    if len(rms_frames) == 0:
        return 10.0 ** (floor_db / 20.0), floor_db, True
    floor_lin = 10.0 ** (floor_db / 20.0)
    active = rms_frames[rms_frames >= (10.0 ** (-75.0 / 20.0))]
    if len(active) == 0:
        return floor_lin, floor_db, True

    speech_ref_lin = float(np.percentile(active, 90))
    speech_ref_db = 20.0 * math.log10(max(speech_ref_lin, 1e-9))

    noise_lin = float(np.percentile(rms_frames, 1))
    noise_db = 20.0 * math.log10(max(noise_lin, 1e-9))

    if speech_ref_db <= AUDIO_ROOM_NOISE_MAX_DB and (speech_ref_db - noise_db) < 6.0:
        return 10.0 ** ((speech_ref_db + 3.0) / 20.0), round(speech_ref_db, 2), True

    thresh_db = max(floor_db, speech_ref_db - abs(float(rel_db)))

    if floor_db < noise_db <= AUDIO_ROOM_NOISE_MAX_DB and (speech_ref_db - noise_db) >= 12.0:
        adaptive_noise_thresh = min(speech_ref_db - 12.0, noise_db + AUDIO_NOISE_LIFT_DB)
        thresh_db = max(thresh_db, adaptive_noise_thresh)

    return 10.0 ** (thresh_db / 20.0), round(speech_ref_db, 2), False


def trim_and_cap_pauses_pcm(
    stereo: np.ndarray,
    sr: int = AUDIO_SR,
    max_pause_ms: int = PAUSE_TARGET_MS,
    rel_silence_db: float = AUDIO_SILENCE_REL_DB,
    win_ms: int = AUDIO_MEASURE_WIN_MS,
) -> tuple[np.ndarray, list[tuple[float, float, float]], dict]:
    """
    المرجع الوحيد لقص صمت الأطراف وتقييد الوقفات الداخلية بـ 120ms بدقة 2ms عند -45dBFS:
      - بدون أي هامش صمت مضاف قبل أول كلام أو بعد آخر كلام (first_f = speech_indices[0], last_f = speech_indices[-1] + 1).
      - de-click ramp ناعم 1-2ms على حافة الوصلات لمنع الطقطقة دون إضافة صمت.
    """
    n_samples = len(stereo)
    if n_samples == 0:
        return stereo, [], {"leading_trimmed_ms": 0.0, "trailing_trimmed_ms": 0.0, "max_internal_pause_ms": 0.0, "pauses_capped": 0}

    win = max(1, int(round(sr * (win_ms / 1000.0))))  # 2ms = 96 samples @ 48kHz
    n_frames = n_samples // win
    if n_frames == 0:
        return stereo, [(0.0, n_samples / float(sr), 0.0)], {"leading_trimmed_ms": 0.0, "trailing_trimmed_ms": 0.0, "max_internal_pause_ms": 0.0, "pauses_capped": 0}

    mono = np.mean(stereo[: n_frames * win], axis=1).reshape(n_frames, win)
    rms = np.sqrt(np.mean(mono * mono, axis=1) + 1e-12)
    thresh_lin, _, is_pure_noise = compute_relative_silence_threshold_lin(rms, rel_db=rel_silence_db)
    is_speech = np.zeros(len(rms), dtype=bool) if is_pure_noise else (rms >= thresh_lin)

    speech_indices = np.where(is_speech)[0]
    if len(speech_indices) == 0:
        return stereo, [(0.0, n_samples / float(sr), 0.0)], {"leading_trimmed_ms": 0.0, "trailing_trimmed_ms": 0.0, "max_internal_pause_ms": 0.0, "pauses_capped": 0}

    first_f = int(speech_indices[0])
    last_f = min(n_frames, int(speech_indices[-1]) + 1)
    leading_trimmed_ms = first_f * float(win_ms)
    trailing_trimmed_ms = (n_frames - last_f) * float(win_ms)

    max_pause_frames = max(1, int(round(max_pause_ms / float(win_ms))))  # 60 windows = 120.0ms
    kept_ranges: list[tuple[int, int]] = []
    cur_start = first_f
    f = first_f
    pauses_capped = 0
    max_remaining_pause_ms = 0.0

    while f < last_f:
        if not is_speech[f]:
            sil_start = f
            while f < last_f and not is_speech[f]:
                f += 1
            sil_len = f - sil_start
            if sil_len > max_pause_frames:
                head_keep = max_pause_frames // 2
                tail_keep = max_pause_frames - head_keep
                seg_end = min(last_f, sil_start + head_keep)
                if seg_end > cur_start:
                    kept_ranges.append((cur_start, seg_end))
                cur_start = max(sil_start + head_keep, f - tail_keep)
                pauses_capped += 1
                max_remaining_pause_ms = max(max_remaining_pause_ms, max_pause_frames * float(win_ms))
            else:
                max_remaining_pause_ms = max(max_remaining_pause_ms, sil_len * float(win_ms))
        else:
            f += 1

    if last_f > cur_start:
        kept_ranges.append((cur_start, last_f))

    chunks: list[np.ndarray] = []
    time_map: list[tuple[float, float, float]] = []
    out_cursor = 0
    fade_n = min(int(sr * 0.002), max(2, win // 2))

    for idx_r, (rf0, rf1) in enumerate(kept_ranges):
        s0, s1 = rf0 * win, min(n_samples, rf1 * win)
        seg = stereo[s0:s1].copy()
        if idx_r > 0 and fade_n > 2 and len(seg) > fade_n * 2 and chunks and len(chunks[-1]) > fade_n * 2:
            ramp_in = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)[:, None]
            ramp_out = np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, None]
            chunks[-1][-fade_n:] *= ramp_out
            seg[:fade_n] *= ramp_in
        time_map.append((s0 / float(sr), s1 / float(sr), out_cursor / float(sr)))
        chunks.append(seg)
        out_cursor += len(seg)

    out_stereo = np.vstack(chunks) if chunks else stereo[:1]
    stats = {
        "leading_trimmed_ms": round(leading_trimmed_ms, 1),
        "trailing_trimmed_ms": round(trailing_trimmed_ms, 1),
        "max_internal_pause_ms": round(max_remaining_pause_ms, 1),
        "pauses_capped": pauses_capped,
    }
    return out_stereo, time_map, stats


def remap_timestamp(orig_s: float, time_map: list[tuple[float, float, float]], max_dur_s: float) -> float:
    if not time_map:
        return max(0.0, min(max_dur_s, orig_s))
    for s0, s1, new0 in time_map:
        if orig_s < s0:
            return max(0.0, min(max_dur_s, new0))
        if s0 <= orig_s <= s1:
            return max(0.0, min(max_dur_s, new0 + (orig_s - s0)))
    last_s0, last_s1, last_new0 = time_map[-1]
    return max(0.0, min(max_dur_s, last_new0 + (last_s1 - last_s0)))


def scale_word_timings_for_speed(word_events: list[dict], voice_speed: float = 1.0) -> list[dict]:
    if not word_events:
        return []
    spd = max(0.5, float(voice_speed or 1.0))
    if abs(spd - 1.0) < 1e-4:
        return [dict(ev) for ev in word_events]
    scaled = []
    for ev in word_events:
        st = float(ev.get("start") or 0.0) / spd
        en = float(ev.get("end") or (st * spd + 0.08)) / spd
        scaled.append({"text": ev["text"], "start": st, "end": max(st + 0.04, en)})
    return scaled


def remap_word_timings(
    word_events: list[dict],
    time_map: list[tuple[float, float, float]],
    trimmed_dur_s: float,
    *,
    voice_speed: float = 1.0,
) -> list[dict]:
    if not word_events:
        return []
    sped_events = scale_word_timings_for_speed(word_events, voice_speed=voice_speed)
    out = []
    for ev in sped_events:
        st = remap_timestamp(float(ev.get("start") or 0.0), time_map, trimmed_dur_s)
        en = remap_timestamp(float(ev.get("end") or st + 0.08), time_map, trimmed_dur_s)
        clean_w = strip_arabic_diacritics(str(ev.get("text") or ""))
        if clean_w:
            out.append({"text": clean_w, "start": st, "end": max(st + 0.06, min(trimmed_dur_s, en))})
    return out


def build_voice_preprocess_af(voice_speed: float = 1.0) -> str:
    spd = max(0.75, min(1.80, float(voice_speed or 1.0)))
    chain = f"aformat=sample_rates={AUDIO_SR}:channel_layouts=stereo,highpass=f=75,acompressor=threshold=-20dB:ratio=2.4:attack=10:release=100"
    if abs(spd - 1.0) > 1e-3:
        chain += f",atempo={spd:.4f}"
    return chain


def decode_scene_voice_pcm(raw_audio: Path, voice_speed: float | None = None) -> tuple[np.ndarray, int]:
    """V4.50 (بند 1): يفك ترميز صوت المشهد ويطبّق سلسلة المعالجة فقط (بلا قص ولا تسقيف)."""
    eff_speed = get_voice_speed(voice_speed)
    probe_tmp = Path(raw_audio).with_name(Path(raw_audio).stem + ".probe.dec.wav")
    try:
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", str(raw_audio),
                "-af", build_voice_preprocess_af(eff_speed),
                "-ar", str(AUDIO_SR), "-ac", "2", "-c:a", "pcm_s16le", str(probe_tmp),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return _read_wav_float32_stereo(probe_tmp)
    finally:
        probe_tmp.unlink(missing_ok=True)


def _frame_rms(stereo: np.ndarray, sr: int, win_ms: int = AUDIO_MEASURE_WIN_MS) -> tuple[np.ndarray, int]:
    """V4.50 (بند 1): RMS لكل نافذة قياس (2ms) — نفس تجزيء inspect_wav_pauses_and_edges."""
    win = max(1, int(round(sr * (win_ms / 1000.0))))
    n_frames = len(stereo) // win
    if n_frames == 0:
        return np.zeros(0, dtype=np.float32), win
    mono = np.mean(stereo[: n_frames * win], axis=1).reshape(n_frames, win)
    return np.sqrt(np.mean(mono * mono, axis=1) + 1e-12), win


def measure_scene_speech_ref_db(raw_audio: Path, voice_speed: float | None = None) -> float | None:
    """V4.50 (بند 1): مرجع مستوى الكلام (p90 لإطارات RMS النشطة) لمقطع بعد المعالجة وقبل القص."""
    try:
        stereo, sr = decode_scene_voice_pcm(raw_audio, voice_speed)
    except Exception as exc:
        log_warning("audio_studio", f"scene speech ref measurement failed ({Path(raw_audio).name})", exc)
        return None
    rms, _win = _frame_rms(stereo, sr)
    if len(rms) == 0:
        return None
    _thresh, speech_ref_db, is_pure_noise = compute_relative_silence_threshold_lin(rms, rel_db=AUDIO_SILENCE_REL_DB)
    if is_pure_noise:
        return None
    return round(float(speech_ref_db), 2)


def plan_shared_speech_reference(
    raw_paths: list[Path],
    voice_speed: float | None = None,
) -> dict:
    """
    V4.50 (بند 1): مرجع كلام مشترك لكل مشاهد الريل.

    السبب الحقيقي لعيب الـ148ms: كل مقطع كان يتقص على عتبة نسبية لمرجعه هو، بينما بوابة الجودة
    تقيس على الملف المتصل بمرجع أعلى مشهد. فمقطع أهدى من غيره كان يسيب ذيل/بداية كلام هادي
    فوق عتبته هو وتحت عتبة الملف كله، فتُحسب صمتاً إضافياً فوق الـ120ms.
    الحل: العتبة المطلقة = مرجع أعلى مشهد - 28dB، لكل المشاهد.
    """
    refs = [measure_scene_speech_ref_db(p, voice_speed) for p in raw_paths]
    valid = [r for r in refs if r is not None]
    if not valid:
        return {
            "shared_ref_db": None,
            "scene_refs_db": refs,
            "rel_db_by_scene": [AUDIO_SILENCE_REL_DB for _ in raw_paths],
        }
    shared = max(valid)
    rels: list[float] = []
    for r in refs:
        if r is None:
            rels.append(AUDIO_SILENCE_REL_DB)
            continue
        rel = AUDIO_SILENCE_REL_DB - max(0.0, float(shared) - float(r))
        rels.append(round(max(AUDIO_SHARED_REF_REL_DB_MIN, min(AUDIO_SILENCE_REL_DB, rel)), 2))
    return {"shared_ref_db": round(float(shared), 2), "scene_refs_db": refs, "rel_db_by_scene": rels}


def cap_internal_pauses_at_threshold_pcm(
    stereo: np.ndarray,
    sr: int,
    thresh_lin: float,
    max_pause_ms: int = PAUSE_TARGET_MS,
    win_ms: int = AUDIO_MEASURE_WIN_MS,
) -> tuple[np.ndarray, dict]:
    """
    V4.50 (بند 1): تسقيف الوقفات الداخلية بعتبة صمت **مطلقة** (عتبة الملف المتصل المشتركة).

    السبب: القص لكل مشهد لوحده بيستخدم عتبة نسبية لمرجعه، فمشهد أهدى بكتير من أعلى مشهد بيسيب
    وقفة داخلية مقاسة على الملف المتصل أطول من 120ms. الدالة دي بتشيل الزيادة من الصمت فقط
    (نص الزيادة من كل ناحية) بنفس طريقة trim_and_cap_pauses_pcm، فالكلام نفسه مايتلمسش.
    """
    info = {"capped_pauses": 0, "max_pause_before_ms": 0.0, "max_pause_after_ms": 0.0, "removed_ms": 0.0}
    if len(stereo) == 0 or thresh_lin <= 0:
        return stereo, info
    rms, win = _frame_rms(stereo, sr, win_ms)
    if len(rms) == 0:
        return stereo, info
    is_speech = rms >= thresh_lin
    speech_idx = np.where(is_speech)[0]
    if len(speech_idx) == 0:
        return stereo, info
    first_f, last_f = int(speech_idx[0]), int(speech_idx[-1])
    max_pause_frames = max(1, int(round(max_pause_ms / float(win_ms))))
    keep_ranges: list[tuple[int, int]] = []
    cur_start = first_f
    f = first_f
    removed_frames = 0
    while f <= last_f:
        if not is_speech[f]:
            run_start = f
            while f <= last_f and not is_speech[f]:
                f += 1
            run_len = f - run_start
            info["max_pause_before_ms"] = max(info["max_pause_before_ms"], run_len * float(win_ms))
            if run_len > max_pause_frames:
                head_keep = max_pause_frames // 2
                tail_keep = max_pause_frames - head_keep
                seg_end = min(last_f + 1, run_start + head_keep)
                if seg_end > cur_start:
                    keep_ranges.append((cur_start, seg_end))
                removed_frames += run_len - max_pause_frames
                cur_start = max(run_start + head_keep, f - tail_keep)
                info["capped_pauses"] += 1
        else:
            f += 1
    if last_f + 1 > cur_start:
        keep_ranges.append((cur_start, last_f + 1))
    if not keep_ranges or info["capped_pauses"] == 0:
        return stereo, info

    chunks: list[np.ndarray] = []
    fade_n = min(int(sr * 0.002), max(2, win // 2))
    for idx_r, (rf0, rf1) in enumerate(keep_ranges):
        s0, s1 = rf0 * win, min(len(stereo), rf1 * win)
        seg = stereo[s0:s1].copy()
        if idx_r > 0 and fade_n > 2 and len(seg) > fade_n * 2 and chunks and len(chunks[-1]) > fade_n * 2:
            chunks[-1][-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, None]
            seg[:fade_n] *= np.linspace(0.0, 1.0, fade_n, dtype=np.float32)[:, None]
        chunks.append(seg)
    out = np.vstack(chunks) if chunks else stereo
    info["removed_ms"] = round((removed_frames * float(win_ms)), 1)
    after_rms, _w = _frame_rms(out, sr, win_ms)
    if len(after_rms) > 0:
        sp_after = np.where(after_rms >= thresh_lin)[0]
        if len(sp_after) > 0:
            max_after = 0.0
            g = int(sp_after[0])
            end_g = int(sp_after[-1])
            while g <= end_g:
                if not (after_rms[g] >= thresh_lin):
                    st_g = g
                    while g <= end_g and not (after_rms[g] >= thresh_lin):
                        g += 1
                    max_after = max(max_after, (g - st_g) * float(win_ms))
                else:
                    g += 1
            info["max_pause_after_ms"] = round(max_after, 1)
    return out, info


def measure_edge_silence_ms(
    stereo: np.ndarray,
    sr: int,
    thresh_lin: float,
    win_ms: int = AUDIO_MEASURE_WIN_MS,
) -> tuple[float, float]:
    """V4.50 (بند 1): صمت البداية وصمت النهاية لمقطع بعتبة معيّنة (ms)."""
    rms, _win = _frame_rms(stereo, sr, win_ms)
    if len(rms) == 0:
        return 0.0, 0.0
    speech_idx = np.where(rms >= thresh_lin)[0]
    if len(speech_idx) == 0:
        return float(len(rms)) * float(win_ms), float(len(rms)) * float(win_ms)
    lead_ms = float(speech_idx[0]) * float(win_ms)
    trail_ms = float(len(rms) - 1 - int(speech_idx[-1])) * float(win_ms)
    return lead_ms, trail_ms


def prepare_trimmed_scene_voice(
    raw_audio: Path,
    trimmed_wav: Path,
    max_pause_ms: int = PAUSE_TARGET_MS,
    *,
    voice_speed: float | None = None,
    rel_silence_db: float = AUDIO_SILENCE_REL_DB,
) -> tuple[float, list[tuple[float, float, float]], dict]:
    """
    يفك ترميز صوت المشهد، يطبّق سرعة السرد (مرة واحدة فقط عبر atempo، ويتخطّى atempo تماماً عند 1.0×)،
    ثم يقص صمت الأطراف ويسقّف الوقفات عند `max_pause_ms`.
    ملاحظة (V4.20): عند تمرير `voice_speed=None` تُقرأ السرعة من المتغير البيئي `VOICE_SPEED` (الافتراضي 1.0×)؛
    للحزم القديمة التي لا تخزّن `voice_speed` يُمرَّر `voice_speed=1.0` صراحةً للحفاظ على سرعتها الأصلية.
    ملاحظة (V4.50 بند 1): `rel_silence_db` بيسمح بتظبيط عتبة الصمت النسبية على مرجع الكلام المشترك
    لكل مشاهد الريل (`plan_shared_speech_reference`) بدل مرجع المشهد وحده.
    """
    eff_speed = get_voice_speed(voice_speed)
    decoded_tmp = trimmed_wav.with_suffix(".dec.wav")
    af_chain = build_voice_preprocess_af(eff_speed)
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", str(raw_audio),
            "-af", af_chain,
            "-ar", str(AUDIO_SR), "-ac", "2", "-c:a", "pcm_s16le", str(decoded_tmp),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    stereo, sr = _read_wav_float32_stereo(decoded_tmp)
    decoded_tmp.unlink(missing_ok=True)
    cleaned, time_map, stats = trim_and_cap_pauses_pcm(
        stereo, sr=sr, max_pause_ms=max_pause_ms, rel_silence_db=rel_silence_db,
    )
    stats = dict(stats)
    stats["rel_silence_db_used"] = round(float(rel_silence_db), 2)
    _write_wav_float32_stereo(trimmed_wav, cleaned, sr=sr)
    return len(cleaned) / float(sr), time_map, stats


def inspect_pcm_pauses_and_edges(
    stereo: np.ndarray,
    sr: int = AUDIO_SR,
    rel_silence_db: float = AUDIO_SILENCE_REL_DB,
    win_ms: int = AUDIO_MEASURE_WIN_MS,
) -> dict:
    """V4.50 (بند 1): نفس قياس inspect_wav_pauses_and_edges بس على PCM في الذاكرة (بلا ملف)."""
    peak_lin = float(np.max(np.abs(stereo))) if len(stereo) else 0.0
    peak_dbfs = round(20.0 * math.log10(max(peak_lin, 1e-9)), 2)

    win = max(1, int(round(sr * (win_ms / 1000.0))))
    n_frames = len(stereo) // win

    speech_chk = analyze_audio_speech_vs_noise(stereo, sr=sr)
    if not speech_chk["ok"]:
        dur_ms = round(n_frames * float(win_ms), 1)
        return {
            "leading_silence_ms": dur_ms,
            "trailing_silence_ms": dur_ms,
            "max_internal_pause_ms": dur_ms,
            "pause_variance_ms": 0.0,
            "peak_linear": round(peak_lin, 4),
            "peak_dbfs": peak_dbfs,
            "pure_noise_or_silent": True,
            "noise_reason": speech_chk["reason"],
        }
    if n_frames == 0:
        return {
            "leading_silence_ms": 0.0,
            "trailing_silence_ms": 0.0,
            "max_internal_pause_ms": 0.0,
            "pause_variance_ms": 0.0,
            "peak_linear": round(peak_lin, 4),
            "peak_dbfs": peak_dbfs,
        }

    mono = np.mean(stereo[: n_frames * win], axis=1).reshape(n_frames, win)
    rms = np.sqrt(np.mean(mono * mono, axis=1) + 1e-12)
    thresh_lin, _, is_pure_noise = compute_relative_silence_threshold_lin(rms, rel_db=rel_silence_db)
    is_speech = np.zeros(len(rms), dtype=bool) if is_pure_noise else (rms >= thresh_lin)
    sp = np.where(is_speech)[0]
    if len(sp) == 0:
        dur_ms = round(n_frames * float(win_ms), 1)
        return {
            "leading_silence_ms": dur_ms,
            "trailing_silence_ms": dur_ms,
            "max_internal_pause_ms": dur_ms,
            "pause_variance_ms": 0.0,
            "peak_linear": round(peak_lin, 4),
            "peak_dbfs": peak_dbfs,
            "pure_noise_or_silent": True,
        }

    lead_ms = int(sp[0]) * float(win_ms)
    trail_ms = (n_frames - 1 - int(sp[-1])) * float(win_ms)
    pauses: list[float] = []
    f = int(sp[0])
    end_f = int(sp[-1])
    min_pause_frames = max(1, int(round(30.0 / float(win_ms))))
    while f <= end_f:
        if not is_speech[f]:
            st = f
            while f <= end_f and not is_speech[f]:
                f += 1
            if (f - st) >= min_pause_frames:
                pauses.append((f - st) * float(win_ms))
        else:
            f += 1

    max_p = max(pauses) if pauses else 0.0
    p_std = float(np.std(pauses)) if len(pauses) >= 2 else 0.0
    return {
        "leading_silence_ms": round(lead_ms, 1),
        "trailing_silence_ms": round(trail_ms, 1),
        "max_internal_pause_ms": round(max_p, 1),
        "pause_variance_ms": round(p_std, 1),
        "peak_linear": round(peak_lin, 4),
        "peak_dbfs": peak_dbfs,
        "pure_noise_or_silent": False,
    }


def inspect_wav_pauses_and_edges(
    wav_path: Path,
    rel_silence_db: float = AUDIO_SILENCE_REL_DB,
    win_ms: int = AUDIO_MEASURE_WIN_MS,
) -> dict:
    stereo, sr = _read_wav_float32_stereo(wav_path)
    return inspect_pcm_pauses_and_edges(stereo, sr=sr, rel_silence_db=rel_silence_db, win_ms=win_ms)


def inspect_media_audio_pauses_and_peak(media_path: Path) -> dict:
    tmp_wav = media_path.with_suffix(".qa_decoded.wav")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(media_path), "-vn", "-ar", str(AUDIO_SR), "-ac", "2", "-c:a", "pcm_s16le", str(tmp_wav)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return inspect_wav_pauses_and_edges(tmp_wav)
    finally:
        tmp_wav.unlink(missing_ok=True)


def _pink_noise(n: int, rng: np.random.Generator) -> np.ndarray:
    white = rng.standard_normal(n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / AUDIO_SR)
    scale = np.ones_like(freqs)
    nz = freqs > 20.0
    scale[nz] = 1.0 / np.sqrt(freqs[nz] / 20.0)
    scale[0] = 0.0
    pink = np.fft.irfft(spec * scale, n=n)
    return (pink / (np.max(np.abs(pink)) + 1e-9)).astype(np.float32)


def _bandpass_fft(sig: np.ndarray, low_hz: float, high_hz: float) -> np.ndarray:
    spec = np.fft.rfft(sig)
    freqs = np.fft.rfftfreq(len(sig), d=1.0 / AUDIO_SR)
    mask = np.ones_like(freqs)
    if low_hz > 0:
        mask *= 1.0 / (1.0 + (low_hz / np.maximum(freqs, 1e-3)) ** 4)
    if high_hz > 0:
        mask *= 1.0 / (1.0 + (freqs / high_hz) ** 4)
    mask[0] = 0.0
    out = np.fft.irfft(spec * mask, n=len(sig))
    return (out / (np.max(np.abs(out)) + 1e-9)).astype(np.float32)


def synthesize_brand_opener_pcm(n_samples: int) -> np.ndarray:
    rng = np.random.default_rng(2026)
    sig = np.zeros(n_samples, dtype=np.float32)
    seg_len = min(int(0.30 * AUDIO_SR), max(0, n_samples - int(0.02 * AUDIO_SR)))
    if seg_len > 200:
        start = int(0.02 * AUDIO_SR)
        lt = np.arange(seg_len, dtype=np.float32) / AUDIO_SR
        dur = seg_len / float(AUDIO_SR)
        raw = _bandpass_fft(rng.standard_normal(seg_len).astype(np.float32), 1800.0, 6200.0)
        env = (np.sin(np.pi * lt / dur) ** 1.5) * (0.7 + 0.3 * np.sin(2.0 * np.pi * 8.0 * lt) ** 2)
        gain = 10.0 ** (-18.5 / 20.0)
        sig[start : start + seg_len] = (raw * env / (np.max(np.abs(raw * env)) + 1e-9)) * gain
    return np.column_stack((sig, sig))


def synthesize_natural_sfx_pcm(sfx_key: str, n_samples: int, seed: int = 42, tmp_dir: Path | None = None) -> np.ndarray | None:
    if sfx_key not in SFX_CATALOG or sfx_key == "none" or n_samples <= 0:
        return None
    duration = n_samples / float(AUDIO_SR)
    gain_db = SFX_CATALOG[sfx_key]["gain_db"]
    gain_lin = 10.0 ** (gain_db / 20.0)

    for ext in (".wav", ".mp3", ".ogg"):
        custom = CUSTOM_SFX_DIR / f"{sfx_key}{ext}"
        if custom.exists() and tmp_dir is not None:
            out_w = tmp_dir / f"custom_sfx_{sfx_key}_{seed}.wav"
            fade_out = max(0.05, duration - 0.16)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-stream_loop", "-1", "-i", str(custom),
                    "-t", f"{duration:.6f}",
                    "-af", f"volume={gain_db}dB,afade=t=in:st=0:d=0.10,afade=t=out:st={fade_out:.3f}:d=0.14",
                    "-ar", str(AUDIO_SR), "-ac", "2", "-c:a", "pcm_s16le", str(out_w),
                ],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            st_arr, _ = _read_wav_float32_stereo(out_w)
            out_w.unlink(missing_ok=True)
            if len(st_arr) >= n_samples:
                return st_arr[:n_samples]
            return np.vstack([st_arr, np.zeros((n_samples - len(st_arr), 2), dtype=np.float32)])

    t = np.arange(n_samples, dtype=np.float32) / AUDIO_SR
    rng = np.random.default_rng(seed)
    sig = np.zeros(n_samples, dtype=np.float32)

    if sfx_key == "rain":
        base = _bandpass_fft(_pink_noise(n_samples, rng), 450.0, 4800.0)
        drops = np.zeros(n_samples, dtype=np.float32)
        positions = rng.integers(0, max(1, n_samples - 800), size=max(6, int(duration * 14)))
        dt = np.arange(600, dtype=np.float32) / AUDIO_SR
        for pos in positions:
            env = np.exp(-dt * rng.uniform(55.0, 95.0))
            burst = _bandpass_fft(rng.standard_normal(600).astype(np.float32), 1800.0, 6000.0) * env
            drops[pos : pos + 600] += burst * rng.uniform(0.15, 0.45)
        sig = 0.72 * base + 0.28 * (drops / (np.max(np.abs(drops)) + 1e-6))
    elif sfx_key == "car_interior":
        rumble = _bandpass_fft(_pink_noise(n_samples, rng), 45.0, 190.0)
        tire = _bandpass_fft(_pink_noise(n_samples, rng), 250.0, 850.0)
        sig = (0.78 * rumble + 0.22 * tire) * (0.90 + 0.10 * np.sin(2.0 * np.pi * 0.35 * t))
    elif sfx_key == "wind":
        sig = _bandpass_fft(_pink_noise(n_samples, rng), 180.0, 680.0) * (0.55 + 0.45 * np.sin(2.0 * np.pi * 0.28 * t + 0.6))
    elif sfx_key == "clock_tick":
        idx, pos_sec = 0, 0.20
        while pos_sec < duration - 0.15:
            start = int(pos_sec * AUDIO_SR)
            seg_len = min(int(0.035 * AUDIO_SR), n_samples - start)
            if seg_len > 20:
                lt = np.arange(seg_len, dtype=np.float32) / AUDIO_SR
                f0 = 2450.0 if idx % 2 == 0 else 1920.0
                sig[start : start + seg_len] += ((np.sin(2.0 * np.pi * f0 * lt) * 0.5 + rng.standard_normal(seg_len) * 0.5) * np.exp(-lt * 220.0)).astype(np.float32)
            pos_sec += 1.0
            idx += 1
    elif sfx_key == "door_knock":
        for k_sec in (0.14, 0.40, 0.66):
            if k_sec >= duration - 0.15:
                break
            start = int(k_sec * AUDIO_SR)
            seg_len = min(int(0.14 * AUDIO_SR), n_samples - start)
            if seg_len > 50:
                lt = np.arange(seg_len, dtype=np.float32) / AUDIO_SR
                wood = (
                    0.65 * np.sin(2.0 * np.pi * 155.0 * lt) * np.exp(-lt * 34.0)
                    + 0.35 * np.sin(2.0 * np.pi * 310.0 * lt) * np.exp(-lt * 52.0)
                    + 0.25 * _bandpass_fft(rng.standard_normal(seg_len).astype(np.float32), 400.0, 1800.0) * np.exp(-lt * 90.0)
                )
                sig[start : start + seg_len] += wood.astype(np.float32)
    elif sfx_key in ("paper_rustle", "page_turn"):
        start = int(min(0.16, duration * 0.12) * AUDIO_SR)
        seg_len = min(int((0.42 if sfx_key == "page_turn" else 0.65) * AUDIO_SR), n_samples - start)
        if seg_len > 200:
            lt = np.arange(seg_len, dtype=np.float32) / AUDIO_SR
            raw = _bandpass_fft(rng.standard_normal(seg_len).astype(np.float32), 1900.0, 6600.0)
            env = np.sin(np.pi * lt / (seg_len / AUDIO_SR)) ** 1.35 * (0.65 + 0.35 * np.sin(2.0 * np.pi * 6.5 * lt) ** 2)
            sig[start : start + seg_len] += (raw * env).astype(np.float32)
    elif sfx_key == "footsteps":
        for step_sec in (0.15, 0.70, 1.26, 1.82):
            if step_sec >= duration - 0.18:
                break
            start = int(step_sec * AUDIO_SR)
            seg_len = min(int(0.11 * AUDIO_SR), n_samples - start)
            if seg_len > 50:
                lt = np.arange(seg_len, dtype=np.float32) / AUDIO_SR
                thud = _bandpass_fft(rng.standard_normal(seg_len).astype(np.float32), 90.0, 520.0) * np.exp(-lt * 48.0)
                scuff = _bandpass_fft(rng.standard_normal(seg_len).astype(np.float32), 900.0, 2600.0) * np.exp(-lt * 75.0)
                sig[start : start + seg_len] += (0.75 * thud + 0.25 * scuff).astype(np.float32)
    elif sfx_key == "phone_vibrate":
        for v_sec in (0.14, 0.72):
            if v_sec >= duration - 0.25:
                break
            start = int(v_sec * AUDIO_SR)
            seg_len = min(int(0.36 * AUDIO_SR), n_samples - start)
            if seg_len > 100:
                lt = np.arange(seg_len, dtype=np.float32) / AUDIO_SR
                env = np.minimum(1.0, lt / 0.025) * np.minimum(1.0, (seg_len / AUDIO_SR - lt) / 0.03)
                buzz = (
                    0.65 * np.sin(2.0 * np.pi * 145.0 * lt)
                    + 0.25 * np.sin(2.0 * np.pi * 290.0 * lt)
                    + 0.15 * _bandpass_fft(rng.standard_normal(seg_len).astype(np.float32), 180.0, 600.0)
                ) * env
                sig[start : start + seg_len] += buzz.astype(np.float32)
    elif sfx_key == "heartbeat":
        pos_sec = 0.20
        while pos_sec < duration - 0.35:
            for offset, freq, amp in ((0.0, 56.0, 1.0), (0.21, 46.0, 0.72)):
                start = int((pos_sec + offset) * AUDIO_SR)
                seg_len = min(int(0.14 * AUDIO_SR), n_samples - start)
                if seg_len > 40:
                    lt = np.arange(seg_len, dtype=np.float32) / AUDIO_SR
                    sig[start : start + seg_len] += (amp * np.sin(2.0 * np.pi * freq * lt) * np.exp(-lt * 26.0)).astype(np.float32)
            pos_sec += 0.92

    peak = float(np.max(np.abs(sig)))
    if peak < 1e-6:
        return None
    sig = (sig / peak) * gain_lin
    fi, fo = min(int(0.08 * AUDIO_SR), n_samples // 4), min(int(0.14 * AUDIO_SR), n_samples // 4)
    if fi > 0:
        sig[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)
    if fo > 0:
        sig[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)
    return np.column_stack((sig, sig))


def assemble_continuous_reel_audio(
    trimmed_scene_wavs: list[Path],
    scene_sfx_keys: list[str],
    out_continuous_wav: Path,
    *,
    boundary_pause_ms: int = PAUSE_TARGET_MS,
    tmp_dir: Path | None = None,
) -> tuple[list[tuple[float, float]], float, list[str], dict]:
    """الخط الصوتي المرجعي المتصل: 0ms في الأطراف، 120.0ms بالضبط (5760 عيّنة) بين المشاهد، بدون تعديل سرعة.

    V4.50 (بند 1): الصمت المتبقي على طرفي أي مقطع بعد القص بيتقاس بنفس عتبة بوابة الجودة **على الملف
    المتصل نفسه** (بعد إضافة البراند/المؤثرات)، والفجوة المزروعة بتتقصّ بالفرق، وأي وقفة داخلية أطول
    من الهدف بتتسقّف بعتبة الملف المتصل — فالفجوة الفعلية بين الجمل تفضل 120ms بدل ما تزيد لـ148ms.
    """
    target_gap_ms = float(boundary_pause_ms)
    default_gap_samples = int(round((target_gap_ms / 1000.0) * AUDIO_SR))

    scene_pcms: list[np.ndarray] = []
    for idx, wav_p in enumerate(trimmed_scene_wavs):
        validate_scene_audio_speech(wav_p, scene_number=idx + 1)
        voice_pcm, sr = _read_wav_float32_stereo(wav_p)
        assert sr == AUDIO_SR, f"Unexpected sample rate {sr}"
        scene_pcms.append(voice_pcm)

    used_sfx_labels: list[str] = []

    def _mix_and_concat(pcms: list[np.ndarray], gaps: list[int]) -> tuple[np.ndarray, list[tuple[float, float]]]:
        nonlocal used_sfx_labels
        used_sfx_labels = []
        chunks: list[np.ndarray] = []
        spans: list[tuple[float, float]] = []
        cursor = 0
        for idx, voice_pcm in enumerate(pcms):
            n_samp = len(voice_pcm)
            mixed = voice_pcm.copy()
            if idx == 0:
                mixed = np.clip(mixed + synthesize_brand_opener_pcm(n_samp), -0.99, 0.99)
            else:
                sfx_key = scene_sfx_keys[idx] if idx < len(scene_sfx_keys) else "none"
                if sfx_key != "none":
                    sfx_pcm = synthesize_natural_sfx_pcm(sfx_key, n_samp, seed=500 + idx * 19, tmp_dir=tmp_dir)
                    if sfx_pcm is not None:
                        mixed = np.clip(mixed + sfx_pcm, -0.99, 0.99)
                        lbl = SFX_CATALOG[sfx_key]["label_ar"]
                        if lbl not in used_sfx_labels:
                            used_sfx_labels.append(lbl)
            spans.append((cursor / float(AUDIO_SR), (cursor + n_samp) / float(AUDIO_SR)))
            chunks.append(mixed)
            cursor += n_samp
            if idx < len(pcms) - 1:
                gap_n = gaps[idx] if idx < len(gaps) else default_gap_samples
                if gap_n > 0:
                    chunks.append(np.zeros((gap_n, 2), dtype=np.float32))
                    cursor += gap_n
        full = np.vstack(chunks) if chunks else np.zeros((1, 2), dtype=np.float32)
        return full, spans

    def _continuous_threshold(pcm: np.ndarray) -> float:
        rms, _win = _frame_rms(pcm, AUDIO_SR)
        if len(rms) == 0:
            return 0.0
        thresh_lin, _ref_db, pure = compute_relative_silence_threshold_lin(rms, rel_db=AUDIO_SILENCE_REL_DB)
        return 0.0 if pure else thresh_lin

    # pass 0: الملف المتصل الافتراضي -> عتبة القياس الحقيقية (زي بوابة الجودة بالحرف)
    full_pcm, scene_spans_s = _mix_and_concat(scene_pcms, [default_gap_samples] * max(0, len(scene_pcms) - 1))
    boundary_thresh_lin = _continuous_threshold(full_pcm)
    if boundary_thresh_lin <= 0 and len(full_pcm) > 0:
        # احتياطي: لو قياس العتبة النسبية رجّع "ضجيج خالص"، نستخدم عتبة مطلقة من الذروة (-28dB × 0.6).
        peak_lin = float(np.max(np.abs(full_pcm)))
        boundary_thresh_lin = max(1e-7, peak_lin * (10.0 ** (-28.0 / 20.0)))
    shared_ref_db = None
    if scene_pcms:
        joined_rms, _w = _frame_rms(np.vstack(scene_pcms), AUDIO_SR)
        if len(joined_rms) > 0:
            _t, shared_ref_db, _pure = compute_relative_silence_threshold_lin(joined_rms, rel_db=AUDIO_SILENCE_REL_DB)

    internal_pause_caps: list[dict] = []
    boundary_adjustments: list[dict] = []
    gap_samples_by_boundary: list[int] = []
    max_boundary_pause_ms = 0.0

    # V4.50 (بند 1): هامش أمان متزايد لو القياس النهائي على الملف المكتوب طلع فوق الهدف —
    # تحويل 16-bit وتغيّر عتبة الضجيج ممكن يزوّدوا القياس 10-16ms، والقرار للقياس النهائي مش لقيمة التسقيف.
    cap_margins_ms = (0.0, 6.0, 12.0)
    for _attempt in range(len(cap_margins_ms)):
        cap_target_ms = max(40, int(round(boundary_pause_ms - cap_margins_ms[_attempt])))
        # عتبة أشد شوية (-4.4dB) لقياس/تسقيف الصمت: بتعدّد إطارات أكتر كصمت، فالنتيجة على الملف
        # النهائي تفضل <= الهدف حتى لو عتبة القياس النهائية طلعت أعلى شوية.
        # عتبة أعلى شوية (+2.9dB): بتعدّد إطارات أكتر كصمت، فتقدير الصمت المتبقي يبقى حداً أعلى
        # والنتيجة على الملف النهائي تفضل <= الهدف حتى لو عتبة القياس النهائية اختلفت شوية.
        safe_thresh = boundary_thresh_lin * 1.4 if boundary_thresh_lin > 0 else 0.0
        # 1) تسقيف الوقفات الداخلية بعتبة الملف المتصل (الصمت فقط، الكلام مايتلمسش).
        if safe_thresh > 0:
            for idx in range(len(scene_pcms)):
                capped_pcm, cap_info = cap_internal_pauses_at_threshold_pcm(
                    scene_pcms[idx], AUDIO_SR, safe_thresh, max_pause_ms=cap_target_ms,
                )
                if cap_info["capped_pauses"] > 0:
                    scene_pcms[idx] = capped_pcm
                    cap_info["scene"] = idx + 1
                    cap_info["attempt"] = _attempt + 1
                    internal_pause_caps.append(cap_info)

        # 2) تعديل الفجوات بالصمت المتبقي على أطراف المقاطع (بنفس العتبة).
        boundary_adjustments = []
        gap_samples_by_boundary = []
        max_boundary_pause_ms = 0.0
        for idx in range(max(0, len(scene_pcms) - 1)):
            lead_next_ms = 0.0
            trail_ms = 0.0
            if safe_thresh > 0:
                _lead_cur, trail_ms = measure_edge_silence_ms(scene_pcms[idx], AUDIO_SR, safe_thresh)
                lead_next_ms, _trail_next = measure_edge_silence_ms(scene_pcms[idx + 1], AUDIO_SR, safe_thresh)
            residual_ms = trail_ms + lead_next_ms
            trimmed_tail_ms = 0.0
            if residual_ms > target_gap_ms:
                cut_ms = min(trail_ms, residual_ms - target_gap_ms)
                cut_n = min(len(scene_pcms[idx]), int(round((cut_ms / 1000.0) * AUDIO_SR)))
                if cut_n > 0:
                    kept = scene_pcms[idx][: len(scene_pcms[idx]) - cut_n].copy()
                    fade_n = min(int(AUDIO_SR * 0.002), max(0, len(kept) // 2))
                    if fade_n > 2:
                        kept[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)[:, None]
                    scene_pcms[idx] = kept
                    trimmed_tail_ms = (cut_n / float(AUDIO_SR)) * 1000.0
                    trail_ms = max(0.0, trail_ms - trimmed_tail_ms)
                    residual_ms = trail_ms + lead_next_ms
            gap_ms = max(0.0, target_gap_ms - residual_ms)
            gap_samples_by_boundary.append(int(round((gap_ms / 1000.0) * AUDIO_SR)))
            max_boundary_pause_ms = max(max_boundary_pause_ms, residual_ms + gap_ms)
            boundary_adjustments.append({
                "boundary": idx + 1,
                "trail_silence_ms": round(trail_ms, 1),
                "lead_silence_ms": round(lead_next_ms, 1),
                "inserted_gap_ms": round(gap_ms, 1),
                "trimmed_tail_ms": round(trimmed_tail_ms, 1),
                "measured_pause_ms": round(residual_ms + gap_ms, 1),
                "attempt": _attempt + 1,
            })

        full_pcm, scene_spans_s = _mix_and_concat(scene_pcms, gap_samples_by_boundary)
        # القياس على الملف المكتوب نفسه (16-bit) — نفس مصدر الحقيقة اللي بوابة الجودة بتقيس عليه.
        _write_wav_float32_stereo(out_continuous_wav, full_pcm, sr=AUDIO_SR)
        measured = inspect_wav_pauses_and_edges(out_continuous_wav)
        max_internal_after_cap = float(measured.get("max_internal_pause_ms") or 0.0)
        if max_internal_after_cap <= min(target_gap_ms + 2.0, float(QA_MAX_INTERNAL_PAUSE_MS) - 4.0):
            break
        readback_pcm, _rb_sr = _read_wav_float32_stereo(out_continuous_wav)
        new_thresh = _continuous_threshold(readback_pcm)
        if new_thresh <= 0 or abs(new_thresh - boundary_thresh_lin) < 1e-12:
            break
        boundary_thresh_lin = new_thresh

    _write_wav_float32_stereo(out_continuous_wav, full_pcm, sr=AUDIO_SR)
    pause_stats = inspect_wav_pauses_and_edges(out_continuous_wav)
    pause_stats["shared_speech_ref_db"] = shared_ref_db
    pause_stats["internal_pause_caps"] = internal_pause_caps
    pause_stats["boundary_adjustments"] = boundary_adjustments
    pause_stats["max_boundary_pause_ms"] = round(max_boundary_pause_ms, 1)
    pause_stats["boundary_pause_tolerance_ms"] = float(AUDIO_BOUNDARY_PAUSE_TOLERANCE_MS)
    if boundary_adjustments and max_boundary_pause_ms > target_gap_ms + float(AUDIO_BOUNDARY_PAUSE_TOLERANCE_MS):
        log_warning(
            "audio_studio",
            f"boundary pause above target ({max_boundary_pause_ms:.1f}ms > {target_gap_ms:.1f}ms)",
            boundary_adjustments,
        )
    return scene_spans_s, len(full_pcm) / float(AUDIO_SR), used_sfx_labels, pause_stats


def _try_gemini_tts(text: str, out_path: Path) -> bool:
    if not GEMINI_API_KEY:
        return False
    clean_verbatim = (text or "").strip()
    if not clean_verbatim:
        return False

    for tts_model in GEMINI_TTS_MODELS:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{tts_model}:generateContent"
            r = HTTP_POST.post(
                url,
                headers={"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"},
                json={
                    "contents": [{"parts": [{"text": clean_verbatim}]}],
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                        "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Charon"}}},
                    },
                },
                timeout=50,
            )
            if r.status_code != 200:
                log_warning("audio_studio", f"Gemini TTS HTTP {r.status_code} ({tts_model}, voice=Charon)", redact_secrets(r.text[:220]))
                continue
            parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
            got_audio = False
            for p in parts:
                inline = p.get("inlineData") or p.get("inline_data")
                if inline and inline.get("data"):
                    raw_pcm = base64.b64decode(inline["data"])
                    if len(raw_pcm) > 1000:
                        wav_tmp = out_path.with_suffix(".gemini.wav")
                        with wave.open(str(wav_tmp), "wb") as wf:
                            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(24000)
                            wf.writeframes(raw_pcm)
                        shutil.move(str(wav_tmp), str(out_path))
                        got_audio = True
                        return True
            if not got_audio:
                log_warning("audio_studio", f"Gemini TTS empty audio ({tts_model}, voice=Charon)", "HTTP 200 returned no inline audio data")
        except Exception as exc:
            log_warning("audio_studio", f"Gemini TTS ({tts_model})", exc)
    return False


def _try_piper_tts(text: str, out_path: Path) -> bool:
    piper_bin = shutil.which("piper")
    if not piper_bin or not PIPER_MODEL_PATH or not Path(PIPER_MODEL_PATH).exists():
        return False
    try:
        wav_tmp = out_path.with_suffix(".piper.wav")
        subprocess.run(
            [piper_bin, "--model", PIPER_MODEL_PATH, "--output_file", str(wav_tmp)],
            input=text.encode("utf-8"), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
        )
        if wav_tmp.exists() and wav_tmp.stat().st_size > 1000:
            shutil.move(str(wav_tmp), str(out_path))
            return True
    except Exception as exc:
        log_warning("audio_studio", "Piper TTS", exc)
    return False


# ==================== V4.45 (بند 1): سلسلة بدائل الصوت ====================
# الترتيب: edge-tts (الأصوات الأربعة) -> Gemini TTS (مجاني) -> Piper (محلي).
# مفيش أي مزوّد صوت مدفوع في الكود (ElevenLabs اتشال خالص في V4.45).
VOICE_FALLBACK_LABELS_AR = {
    "gemini": "Gemini TTS (سحابي، مجاني)",
    "piper": "Piper (محلي بدون إنترنت)",
}


def voice_fallback_provider_id(provider: str) -> str:
    """معرّف المزوّد اللي بيتسجل في الحزمة والتقرير (مثال: gemini-tts:Charon)."""
    p = str(provider or "").strip().lower()
    if p == "gemini":
        return f"gemini-tts:{GEMINI_TTS_VOICE}"
    if p == "piper":
        stem = Path(PIPER_MODEL_PATH).stem if PIPER_MODEL_PATH else "local"
        return f"piper:{stem or 'local'}"
    return p


def voice_fallback_label_ar(provider_id: str) -> str:
    base = str(provider_id or "").split(":")[0].strip().lower()
    return VOICE_FALLBACK_LABELS_AR.get(base, provider_id or "مزوّد غير معروف")


def _try_fallback_provider_scene(provider: str, text: str, out_path: Path) -> bool:
    if provider == "gemini":
        return bool(_try_gemini_tts(text, out_path))
    if provider == "piper":
        return bool(_try_piper_tts(text, out_path))
    return False


async def synthesize_scenes_with_voice_fallback(
    prepared_texts: list[str],
    work_dir: Path,
) -> tuple[list[Path], str, str]:
    """
    V4.45 (بند 1): السلسلة البديلة بعد فشل كل أصوات edge-tts.
    بتجرب Gemini TTS (مجاني) ثم Piper (محلي) مشهد بمشهد، وبترجع:
      (مسارات المشاهد، معرّف المزوّد، سبب فشل كل البدائل).
    لو الكل فشل بترجع ([], "", الأسباب) — والقرار بعدها إن الريل يتأجل (نفس سلوك V4.44).
    """
    reasons: list[str] = []
    for provider in VOICE_FALLBACK_PROVIDERS:
        paths: list[Path] = []
        failed_at = 0
        for idx, txt in enumerate(prepared_texts):
            out_p = work_dir / f"voice_raw_fb_{provider}_{idx:02d}.wav"
            try:
                ok_scene = _try_fallback_provider_scene(provider, txt, out_p)
            except Exception as exc:
                log_warning("audio_studio", f"voice_fallback_provider ({provider}, scene {idx + 1})", exc)
                ok_scene = False
            if not ok_scene or not out_p.exists() or out_p.stat().st_size <= 1000:
                failed_at = idx + 1
                break
            paths.append(out_p)
        if failed_at == 0 and len(paths) == len(prepared_texts):
            return paths, voice_fallback_provider_id(provider), ""
        for p_rm in paths:
            p_rm.unlink(missing_ok=True)
        reasons.append(f"{provider}:فشل عند المشهد {failed_at or 1}")
        log_warning(
            "audio_studio",
            f"voice_fallback_provider_failed ({provider})",
            f"فشل عند المشهد {failed_at or 1}/{len(prepared_texts)} — التالي في السلسلة",
        )
    return [], "", " | ".join(reasons)


def announce_voice_fallback(meta: dict, chat_id: str = "") -> dict:
    """
    V4.45 (بند 1): تنبيه صريح للمالك قبل النشر إن الريل ده اتعمل بصوت بديل مش الراوي الأصلي.
    بيتنادى بعد التجهيز وقبل أي نشر — وممنوع يكون صامت.
    """
    if not isinstance(meta, dict) or not meta.get("voice_fallback_used"):
        return {"ok": True, "sent": False, "text": ""}
    provider_id = str(meta.get("voice_provider") or "")
    label = voice_fallback_label_ar(provider_id)
    reason = redact_secrets(str(meta.get("voice_fallback_reason") or "")).strip()[:400]
    text = (
        "🔊 تنبيه: الريل ده بصوت بديل — صوت الراوي الأصلي مش متاح\n"
        f"• المزوّد اللي اتستخدم: {label} ({provider_id or 'غير معروف'})\n"
        "• edge-tts (الأصوات الأربعة المعتمدة) فشل في كل الأصوات، فالسلسلة البديلة اشتغلت.\n"
        + (f"• السبب: {reason}\n" if reason else "")
        + "• راجع الصوت قبل ما تدوس نشر. لإرجاع سلوك V4.44 بالظبط (بلا أي بديل): VOICE_FALLBACK_ENABLED=false"
    )
    res = notify(text, chat_id=chat_id, silent=False)
    return {"ok": bool(isinstance(res, dict) and res.get("ok")), "sent": True, "text": text}


async def _try_edge_tts(
    text: str,
    mood: str,
    out_path: Path,
    *,
    voice_id: str = NARRATOR_VOICE,
    require_diacritics: bool = True,
) -> tuple[bool, list[dict], str]:
    if voice_id not in VOICE_ROTATION_IDS:
        raise ValueError(f"صوت غير معتمد خارج قائمة الأصوات الأربعة: {voice_id!r}")
    if edge_tts is None:
        return False, [], "مكتبة edge-tts غير مثبّتة في البيئة"
    eff_rate, eff_pitch = get_effective_cadence(mood)
    spoken_text, _ = prepare_narration_for_tts(text, require_diacritics=require_diacritics, voice_id=voice_id)
    supports_boundary = "boundary" in inspect.signature(edge_tts.Communicate.__init__).parameters
    last_err = "لم يُرجع edge-tts بيانات صوتية صالحة"

    async with _TTS_SEM:
        for attempt in range(2):
            try:
                kwargs = {"rate": eff_rate, "pitch": eff_pitch}
                if supports_boundary:
                    kwargs["boundary"] = "WordBoundary"
                comm = edge_tts.Communicate(spoken_text, voice_id, **kwargs)
                audio_bytes = bytearray()
                events: list[dict] = []
                async for chunk in comm.stream():
                    ct = chunk.get("type")
                    if ct == "audio":
                        audio_bytes.extend(chunk["data"])
                    elif ct == "WordBoundary":
                        st = chunk.get("offset", 0) / 10_000_000.0
                        du = chunk.get("duration", 0) / 10_000_000.0
                        w = str(chunk.get("text", "")).strip()
                        if w:
                            events.append({"text": w, "start": st, "end": st + max(0.08, du)})
                if len(audio_bytes) > 500:
                    out_path.write_bytes(bytes(audio_bytes))
                    return True, events, ""
            except Exception as exc:
                last_err = redact_secrets(str(exc))[:180]
                log_warning("audio_studio", f"Edge-TTS ({voice_id}, try {attempt + 1})", exc)
                await asyncio.sleep(1.5 * (attempt + 1))
    return False, [], last_err


async def synthesize_voice_with_timings(
    text: str,
    mood: str,
    output_audio: Path,
    *,
    voice_id: str = NARRATOR_VOICE,
    require_diacritics: bool = True,
) -> tuple[list[dict], str]:
    ok, events, err = await _try_edge_tts(
        text, mood, output_audio, voice_id=voice_id, require_diacritics=require_diacritics,
    )
    if ok:
        return events, f"edge-tts:{voice_id}"
    raise NarratorVoiceUnavailableError(
        f"تعذّر توليد الصوت بالراوي ({voice_id}) عبر edge-tts (تم منع أي بديل مدفوع أو مزوّد آخر): {err}"
    )


async def synthesize_reel_scenes_single_voice(
    spoken_texts: list[str],
    moods: list[str],
    work_dir: Path,
    candidate_voices: list[str],
    *,
    require_diacritics: bool = True,
) -> tuple[list[Path], list[list[dict]], str, list[dict]]:
    if not spoken_texts:
        raise ValueError("لا توجد مشاهد لتوليد الصوت.")

    prepared_texts: list[str] = []
    for idx_s, raw_t in enumerate(spoken_texts, 1):
        p_txt, _ = prepare_narration_for_tts(raw_t, require_diacritics=require_diacritics, voice_id=f"scene_{idx_s}")
        prepared_texts.append(p_txt)

    valid_candidates = [v for v in (candidate_voices or []) if v in VOICE_ROTATION_IDS]
    if not valid_candidates:
        raise NarratorVoiceUnavailableError("لا يوجد صوت مؤهّل متاح للتدوير (تأكد من إعدادات التدوير وسجل آخر صوت).")

    attempts_log: list[dict] = []
    for v_idx, voice_id in enumerate(valid_candidates):
        try_paths: list[Path] = []
        timings_list: list[list[dict]] = []
        failed_scene = -1
        fail_err = ""

        for sc_idx, sc_txt in enumerate(prepared_texts):
            out_p = work_dir / f"voice_raw_v{v_idx}_{sc_idx:02d}.mp3"
            sc_mood = moods[sc_idx] if sc_idx < len(moods) else "deep"
            try:
                evs, prov = await synthesize_voice_with_timings(
                    sc_txt, sc_mood, out_p, voice_id=voice_id, require_diacritics=require_diacritics,
                )
                assert prov == f"edge-tts:{voice_id}"
                try_paths.append(out_p)
                timings_list.append(evs)
            except NarratorVoiceUnavailableError as v_err:
                failed_scene = sc_idx + 1
                fail_err = str(v_err)
                break

        if failed_scene == -1 and len(try_paths) == len(prepared_texts):
            final_paths: list[Path] = []
            for sc_idx, tp in enumerate(try_paths):
                dst = work_dir / f"voice_raw_{sc_idx:02d}.mp3"
                shutil.move(str(tp), str(dst))
                final_paths.append(dst)
            attempts_log.append({"voice": voice_id, "status": "ok", "scenes_completed": len(final_paths)})
            return final_paths, timings_list, voice_id, attempts_log

        for tp in try_paths:
            tp.unlink(missing_ok=True)
        (work_dir / f"voice_raw_v{v_idx}_{max(0, failed_scene - 1):02d}.mp3").unlink(missing_ok=True)
        attempts_log.append({
            "voice": voice_id,
            "status": "failed_mid_reel" if failed_scene > 1 else "failed_start",
            "failed_at_scene": failed_scene,
            "discarded_partial_scenes": len(try_paths),
            "error": fail_err[:180],
        })
        log_warning(
            "audio_studio",
            f"voice_rotation_fallback ({voice_id} failed at scene {failed_scene}/{len(prepared_texts)}; discarded {len(try_paths)} partial scenes -> trying next eligible voice)",
            fail_err,
        )

    summary = " | ".join(f"{a['voice']}:scene{a.get('failed_at_scene', 1)}" for a in attempts_log)
    fallback_err = ""
    # V4.45 (بند 1): بعد فشل كل أصوات edge-tts -> السلسلة البديلة (Gemini ثم Piper) إلا لو المالك قفلها.
    if VOICE_FALLBACK_ENABLED:
        fb_paths, fb_provider, fallback_err = await synthesize_scenes_with_voice_fallback(prepared_texts, work_dir)
        if fb_provider:
            attempts_log.append({
                "voice": fb_provider,
                "provider": fb_provider,
                "status": "ok_fallback",
                "scenes_completed": len(fb_paths),
                "edge_tts_failures": summary[:240],
            })
            log_warning(
                "audio_studio",
                "voice_fallback_used",
                f"{fb_provider} بعد فشل كل أصوات edge-tts ({summary}) — لازم تنبيه للمالك قبل النشر",
            )
            # V4.46 (بند 1): بدل توقيت تقديري بالكامل، نقيس حدود الكلام الحقيقية على الملف المتولّد.
            fb_timings: list[list[dict]] = []
            timing_sources: list[str] = []
            for sc_idx, fb_path in enumerate(fb_paths):
                evs, src_t = derive_word_events_from_audio(prepared_texts[sc_idx], fb_path)
                fb_timings.append(evs)
                timing_sources.append(src_t)
            measured_n = sum(1 for x in timing_sources if x == VOICE_TIMING_SOURCE_MEASURED)
            attempts_log[-1]["timing_source"] = (
                f"{VOICE_TIMING_SOURCE_MEASURED}:{measured_n}/{len(fb_paths)}"
                if measured_n
                else VOICE_TIMING_SOURCE_ESTIMATE
            )
            if measured_n != len(fb_paths):
                log_warning(
                    "audio_studio",
                    "voice_timing_estimate_fallback",
                    f"قياس silencedetect فشل في {len(fb_paths) - measured_n}/{len(fb_paths)} مشهد — "
                    f"رجعنا للتوقيت التقديري الحالي للمشاهد دي",
                )
            return fb_paths, fb_timings, fb_provider, attempts_log
    raise NarratorVoiceUnavailableError(
        f"تعذّر توليد الصوت بكل الأصوات المؤهّلة عبر edge-tts ({summary}) — سيتم تأجيل تجهيز نفس الريل بلا بديل مدفوع."
        + (f" | البدائل (Gemini/Piper) فشلت كذلك: {fallback_err}" if fallback_err else "")
    )


# ==================== V4.46 (بند 1): توقيت حقيقي من الصوت البديل عبر ffmpeg silencedetect ====================
# مزوّدو الصوت البديل (Gemini TTS / Piper) مالهمش WordBoundary زي edge-tts، فالتوقيت كان تقديري بالكامل.
# الحل: نقيس حدود الكلام الحقيقية على الملف المتولّد بـsilencedetect، ونوزّع كلمات الجملة على حدودها المقاسة.
# لو القياس فشل (ffmpeg مش موجود / ملف غير قابل للفك / مفيش صمت خالص) بنرجع للتقدير الحالي ونقولها في السجل.
VOICE_TIMING_SILENCE_NOISE_DB = -35.0
VOICE_TIMING_SILENCE_MIN_S = 0.12
VOICE_TIMING_SOURCE_MEASURED = "silencedetect"
VOICE_TIMING_SOURCE_ESTIMATE = "char_estimate"


def measure_speech_segments_silencedetect(
    audio_path: Path,
    *,
    noise_db: float = VOICE_TIMING_SILENCE_NOISE_DB,
    min_silence_s: float = VOICE_TIMING_SILENCE_MIN_S,
) -> dict:
    """
    V4.46 (بند 1): قياس حدود الكلام الحقيقية في ملف صوتي عبر ffmpeg silencedetect.
    بيرجّع {"ok": bool, "segments": [(start,end), ...], "duration": float, "reason": str}.
    "ok" معناها إن الصوت اتفك وطلع منه مقطع كلام واحد على الأقل.
    """
    out = {"ok": False, "segments": [], "duration": 0.0, "reason": ""}
    path = Path(audio_path)
    if not path.exists() or path.stat().st_size <= 0:
        out["reason"] = "ملف الصوت غير موجود أو فاضي"
        return out
    try:
        duration = float(get_media_duration(path))
    except Exception as exc:
        out["reason"] = f"تعذّر قياس مدة الصوت: {redact_secrets(str(exc))[:120]}"
        return out
    if not (duration > 0.05):
        out["reason"] = f"مدة الصوت غير صالحة ({duration})"
        return out
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", str(path),
                "-af", f"silencedetect=noise={noise_db:g}dB:d={min_silence_s:g}",
                "-f", "null", "-",
            ],
            capture_output=True, text=True, timeout=60,
        )
    except FileNotFoundError:
        out["reason"] = "ffmpeg غير مثبّت في البيئة"
        return out
    except subprocess.TimeoutExpired:
        out["reason"] = "قياس silencedetect تجاوز 60 ثانية"
        return out
    except Exception as exc:
        out["reason"] = f"تعذّر تشغيل silencedetect: {redact_secrets(str(exc))[:120]}"
        return out

    stderr = proc.stderr or ""
    silences: list[tuple[float, float]] = []
    cur_start: float | None = None
    for m in re.finditer(r"silence_(start|end):\s*(-?[0-9.]+)", stderr):
        val = float(m.group(2))
        if m.group(1) == "start":
            cur_start = max(0.0, val)
        else:
            s_start = cur_start if cur_start is not None else 0.0
            s_end = max(s_start, min(duration, val))
            if s_end - s_start > 0:
                silences.append((s_start, s_end))
            cur_start = None
    if cur_start is not None:
        silences.append((max(0.0, min(cur_start, duration)), duration))

    segments: list[tuple[float, float]] = []
    cursor = 0.0
    for s_start, s_end in sorted(silences):
        if s_start - cursor > 0.05:
            segments.append((round(cursor, 3), round(s_start, 3)))
        cursor = max(cursor, s_end)
    if duration - cursor > 0.05:
        segments.append((round(cursor, 3), round(duration, 3)))
    if not segments:
        out["reason"] = "مفيش مقطع كلام مقاس (ملف غير قابل للفك أو صمت كامل)"
        return out
    out.update({"ok": True, "segments": segments, "duration": round(duration, 3)})
    return out


def build_word_events_from_speech_segments(narration: str, segments: list[tuple[float, float]]) -> list[dict]:
    """
    V4.46 (بند 1): توزيع كلمات النص على مقاطع الكلام المقاسة.
    - عدد الكلمات بيتوزّع على المقاطع بنسبة مدة كل مقطع (كل مقطع بياخد كلمة واحدة على الأقل لو أمكن).
    - جوه المقطع، كل كلمة بتاخد نسبة من زمنه حسب طولها بالحروف.
    """
    words = strip_arabic_diacritics(str(narration or "")).split()
    if not words or not segments:
        return []
    usable = [(float(a), float(b)) for a, b in segments if float(b) - float(a) > 0.02]
    if not usable:
        return []
    total_seg_dur = sum(b - a for a, b in usable)
    if total_seg_dur <= 0:
        return []
    # توزيع عدد الكلمات على المقاطع بالتناسب مع مدتها، مع كلمة واحدة على الأقل لكل مقطع.
    n_words = len(words)
    n_segs = len(usable)
    if n_words >= n_segs:
        counts = [1] * n_segs
        remaining = n_words - n_segs
        weights = [(b - a) for a, b in usable]
        wsum = sum(weights) or 1.0
        raw = [remaining * (w / wsum) for w in weights]
        floors = [int(x) for x in raw]
        left = remaining - sum(floors)
        order = sorted(range(n_segs), key=lambda i: raw[i] - floors[i], reverse=True)
        for i in order[:left]:
            floors[i] += 1
        counts = [c + f for c, f in zip(counts, floors)]
    else:
        # كلمات أقل من المقاطع: كل مقطع بياخد كلمة بالترتيب والمقاطع الزيادة بتتدمج في اللي قبلها.
        counts = [1 if i < n_words else 0 for i in range(n_segs)]
        if sum(counts) != n_words:
            counts = [0] * n_segs
            for i in range(n_words):
                counts[min(n_segs - 1, i)] += 1
    events: list[dict] = []
    w_idx = 0
    for seg_i, (seg_start, seg_end) in enumerate(usable):
        take = counts[seg_i] if seg_i < len(counts) else 0
        if take <= 0:
            continue
        chunk = words[w_idx:w_idx + take]
        w_idx += take
        if not chunk:
            continue
        seg_dur = max(0.02, seg_end - seg_start)
        total_chars = max(1, sum(len(w) for w in chunk))
        t = seg_start
        for word in chunk:
            share = seg_dur * (max(1, len(word)) / total_chars)
            st = t
            en = min(seg_end, st + max(0.06, share))
            events.append({
                "text": word,
                "start": round(st, 3),
                "end": round(max(st + 0.04, en), 3),
                "timing_source": VOICE_TIMING_SOURCE_MEASURED,
            })
            t = max(t, en)
    return events


def derive_word_events_from_audio(narration: str, audio_path: Path) -> tuple[list[dict], str]:
    """
    V4.46 (بند 1): تواقيت كلمات من الملف الصوتي المتولّد فعلياً (مزوّد بديل).
    بترجع (events, source)؛ لو القياس فشل بترجع ([], "char_estimate") وده معناه إن المسار هيرجع
    للتقدير الحالي (build_karaoke_subtitle_steps) — والسجل بيذكر السبب.
    """
    meas = measure_speech_segments_silencedetect(audio_path)
    if not meas.get("ok"):
        return [], VOICE_TIMING_SOURCE_ESTIMATE
    events = build_word_events_from_speech_segments(narration, meas.get("segments") or [])
    if not events:
        return [], VOICE_TIMING_SOURCE_ESTIMATE
    return events, VOICE_TIMING_SOURCE_MEASURED


def voice_provider_or_default(meta_or_provider) -> str:
    """
    V4.46 (بند 6): المزوّد المسجّل في أي حزمة ريل، وبافتراض «edge-tts» لو مش موجود/فاضي.
    بتقبل dict (meta/package) أو نص جاهز.
    """
    if isinstance(meta_or_provider, dict):
        prov = str(meta_or_provider.get("voice_provider") or "").strip()
    else:
        prov = str(meta_or_provider or "").strip()
    return prov or "edge-tts"


def build_karaoke_subtitle_steps(
    narration: str,
    word_events: list[dict],
    voice_offset_s: float,
    total_scene_dur: float,
) -> tuple[list[tuple[list[str], int, float, float]], bool, int]:
    if word_events:
        groups: list[list[dict]] = []
        cur: list[dict] = []
        cur_chars = 0
        for ev in word_events:
            w = strip_arabic_diacritics(str(ev.get("text") or ""))
            if cur and (len(cur) >= 4 or cur_chars + len(w) + 1 > 26):
                groups.append(cur)
                cur, cur_chars = [], 0
            cur.append(ev)
            cur_chars += len(w) + 1
        if cur:
            groups.append(cur)
        if len(groups) >= 2 and len(groups[-1]) == 1 and len(groups[-2]) <= 4:
            groups[-2].extend(groups[-1])
            groups.pop()

        steps: list[tuple[list[str], int, float, float]] = []
        for g_idx, grp in enumerate(groups):
            g_words = [strip_arabic_diacritics(str(x.get("text") or "")) for x in grp]
            next_group_start = groups[g_idx + 1][0]["start"] + voice_offset_s if g_idx < len(groups) - 1 else total_scene_dur
            for w_idx, ev in enumerate(grp):
                st = 0.0 if (g_idx == 0 and w_idx == 0) else max(0.0, ev["start"] + voice_offset_s)
                en = max(st + 0.06, grp[w_idx + 1]["start"] + voice_offset_s) if w_idx < len(grp) - 1 else max(st + 0.08, next_group_start)
                steps.append((g_words, w_idx, min(total_scene_dur, st), min(total_scene_dur, en)))
        if steps:
            lw, li, lst, _ = steps[-1]
            steps[-1] = (lw, li, lst, total_scene_dur)
        return steps, False, KARAOKE_DEV_EDGE_MS

    words = strip_arabic_diacritics(narration).split()
    if not words:
        return [], True, KARAOKE_DEV_EST_MS
    groups_w = [words[i : i + 4] for i in range(0, len(words), 4)]
    total_chars = max(1, sum(len(w) for w in words))
    t0 = 0.0
    steps = []
    for g_idx, gw in enumerate(groups_w):
        for w_idx, w in enumerate(gw):
            d = total_scene_dur * (max(1, len(w)) / total_chars)
            t1 = total_scene_dur if (g_idx == len(groups_w) - 1 and w_idx == len(gw) - 1) else min(total_scene_dur, t0 + d)
            steps.append((gw, w_idx, t0, t1))
            t0 = t1
    return steps, True, KARAOKE_DEV_EST_MS


def measure_integrated_lufs(media_path: Path) -> float | None:
    p = subprocess.run(
        ["ffmpeg", "-y", "-i", str(media_path), "-af", f"loudnorm=I={LUFS_TARGET}:TP={LOUDNORM_TP_DB}:LRA=9:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr or "", flags=re.DOTALL)
    if matches:
        try:
            val = float(json.loads(matches[-1])["input_i"])
            if math.isfinite(val):
                return round(val, 2)
        except Exception as exc:
            log_warning("audio_studio", "measure_integrated_lufs parse", exc)
    return None


def master_continuous_wav_2pass(
    continuous_wav: Path,
    master_m4a: Path,
    export_mp3: Path | None = None,
    export_wav: Path | None = None,
) -> float | None:
    """
    ماسترنج خطي بتمريرتين (loudnorm @ TP=-2.0 بدون محدد ذروة إضافي وبدون تعديل سرعة) إلى -16 LUFS ± 1.0 LU.
    عند تمرير export_wav يُنتَج ماستر PCM غير مضغوط يُستخدم في دمج الـ MP4 لترميز AAC مرة واحدة فقط!
    """
    p1 = subprocess.run(
        ["ffmpeg", "-y", "-i", str(continuous_wav), "-af", f"loudnorm=I={LUFS_TARGET}:TP={LOUDNORM_TP_DB}:LRA=9:print_format=json", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    af = f"loudnorm=I={LUFS_TARGET}:TP={LOUDNORM_TP_DB}:LRA=9"
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", p1.stderr or "", flags=re.DOTALL)
    if matches:
        try:
            st = json.loads(matches[-1])
            af = (
                f"loudnorm=I={LUFS_TARGET}:TP={LOUDNORM_TP_DB}:LRA=9:linear=true:"
                f"measured_I={st['input_i']}:measured_TP={st['input_tp']}:"
                f"measured_LRA={st['input_lra']}:measured_thresh={st['input_thresh']}:"
                f"offset={st['target_offset']}"
            )
        except Exception as exc:
            log_warning("audio_studio", "loudnorm 2-pass parse", exc)

    if export_wav is not None:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(continuous_wav), "-af", af, "-c:a", "pcm_s16le", "-ar", str(AUDIO_SR), "-ac", "2", str(export_wav)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        post_lufs = measure_integrated_lufs(export_wav)
        if post_lufs is not None and abs(post_lufs - LUFS_TARGET) > LUFS_TOLERANCE:
            log_warning("audio_studio", "post-master LUFS drift", f"Measured {post_lufs} LUFS (target {LUFS_TARGET} ± {LUFS_TOLERANCE})")
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(export_wav), "-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_SR), "-ac", "2", str(master_m4a)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        mp3_src = export_wav
    else:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(continuous_wav), "-af", af, "-c:a", "aac", "-b:a", "192k", "-ar", str(AUDIO_SR), "-ac", "2", str(master_m4a)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        post_lufs = measure_integrated_lufs(master_m4a)
        if post_lufs is not None and abs(post_lufs - LUFS_TARGET) > LUFS_TOLERANCE:
            log_warning("audio_studio", "post-master LUFS drift", f"Measured {post_lufs} LUFS (target {LUFS_TARGET} ± {LUFS_TOLERANCE})")
        mp3_src = master_m4a

    if export_mp3 is not None:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(mp3_src), "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(export_mp3)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    return post_lufs
