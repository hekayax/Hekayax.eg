"""V5.28 (بند ٣٥٠): تحقّق بصري إن الكليب المختار بيوصف جملة المشهد.

المشكلة اللي بيحلها: بوابة الجودة بتقيس سطوع/حدة/اهتزاز/تكرار، لكن مفيش حاجة بتسأل
«الصورة دي بتوصف الجملة دي؟». النتيجة: كليب حاد وساطع وبره الموضوع.

الطريقة: أول فريم لكل مشهد + نص الجملة ⟵ حكم من موديل vision مجاني (Gemini flash):
`match` / `partial` / `mismatch`. المشهد اللي حكمه `mismatch` بيتبدّل بالمرشح اللي بعده،
ولو مفيش بديل بيتبعت للرندر مع تسجيل واضح (مفيش رفض صامت).

كل حاجة هنا **اختيارية وآمنة**: لو المفتاح مش موجود، أو الموديل مش رد، أو الفريم اتقطع —
الفحص بيتخطى بسطر واضح والريل بيكمّل زي ما هو.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

from core import config as _cfg

VISION_CHECK_ENABLED = str(os.environ.get("VISION_SCENE_CHECK", "1")).strip().lower() not in (
    "0", "false", "no", "off")
VISION_MODEL = os.environ.get("VISION_CHECK_MODEL", "") or "gemini-2.0-flash"
VISION_MAX_CHECKS_PER_REEL = int(os.environ.get("VISION_MAX_CHECKS_PER_REEL", "6") or 6)

_VERDICTS = ("match", "partial", "mismatch")

_PROMPT = (
    "أنت مدقّق بصري لفيديو عربي. عندك فريم واحد من كليب، وجملة من سكربت الريل.\n"
    "السؤال: الفريم ده بيوصف الجملة دي بصرياً؟ (مش لازم حرفياً — المطلوب إن المشاهد "
    "يفهم إن الكادر بيخدم المعنى، مش كادر عشوائي بره الموضوع.)\n"
    "أعد JSON صالح فقط بالشكل: {\"verdict\":\"match|partial|mismatch\",\"why\":\"سبب قصير\"}"
)


def available() -> tuple[bool, str]:
    """الفحص متاح؟ (مفتاح Gemini + تفعيل + موديل). بيرجّع (متاح, السبب)."""
    if not VISION_CHECK_ENABLED:
        return False, "disabled"
    if not str(getattr(_cfg, "GEMINI_API_KEY", "") or "").strip():
        return False, "no_key"
    if not str(VISION_MODEL or "").strip():
        return False, "no_model"
    return True, "ok"


def first_frame(image_path: Path, out_path: Path, *, at_sec: float = 0.5) -> Path | None:
    """أول فريم من كليب/صورة — ffmpeg مباشرة (بلا مكتبات إضافية)."""
    src = Path(image_path)
    if not src.exists():
        return None
    if src.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return src
    out = Path(out_path)
    try:
        res = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, float(at_sec)):.2f}", "-i", str(src),
             "-frames:v", "1", "-vf", "scale=480:-2", str(out)],
            capture_output=True, timeout=30,
        )
        if res.returncode != 0 or not out.exists() or out.stat().st_size < 1000:
            return None
        return out
    except Exception:  # noqa: BLE001
        return None


def _ask_model(image_bytes: bytes, narration: str) -> tuple[dict | None, str]:
    """نداء واحد لموديل vision. بيرجّع (الحكم, السبب لو فشل)."""
    key = str(getattr(_cfg, "GEMINI_API_KEY", "") or "").strip()
    if not key:
        return None, "no_key"
    payload = {
        "contents": [{
            "parts": [
                {"text": _PROMPT + f"\n\nالجملة: «{str(narration or '')[:400]}»"},
                {"inline_data": {"mime_type": "image/jpeg",
                                 "data": base64.b64encode(image_bytes).decode("ascii")}},
            ]
        }],
        "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
    }
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{VISION_MODEL}:generateContent?key={key}")
    try:
        r = _cfg.HTTP_POST.post(url, json=payload, timeout=float(getattr(_cfg, "LLM_PER_CALL_TIMEOUT_SEC", 90)))
        if int(getattr(r, "status_code", 0) or 0) != 200:
            return None, f"http_{getattr(r, 'status_code', '?')}"
        data = r.json() if r.text else {}
        txt = ""
        for cand in (data.get("candidates") or []):
            for part in ((cand.get("content") or {}).get("parts") or []):
                txt += str(part.get("text") or "")
        txt = txt.strip().strip("`")
        if txt.lower().startswith("json"):
            txt = txt[4:].strip()
        obj = json.loads(txt)
        verdict = str(obj.get("verdict") or "").strip().lower()
        if verdict not in _VERDICTS:
            return None, f"bad_verdict:{verdict[:20]}"
        return {"verdict": verdict, "why": str(obj.get("why") or "")[:160]}, ""
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}"


def check_scene(media_path: Path, narration: str, *, tmp_dir: Path | None = None) -> dict:
    """فحص مشهد واحد. بيرجّع {ok, verdict, why, skipped}."""
    ok, why = available()
    if not ok:
        return {"ok": False, "skipped": why, "verdict": "", "why": why}
    tmp_dir = Path(tmp_dir or Path("/tmp"))
    frame = first_frame(Path(media_path), tmp_dir / f"vision_{abs(hash(str(media_path))) % 10 ** 8}.jpg")
    if frame is None:
        return {"ok": False, "skipped": "no_frame", "verdict": "", "why": "no_frame"}
    try:
        data = Path(frame).read_bytes()
    except Exception:  # noqa: BLE001
        return {"ok": False, "skipped": "frame_unreadable", "verdict": "", "why": "frame_unreadable"}
    res, err = _ask_model(data, narration)
    if res is None:
        return {"ok": False, "skipped": "model_failed", "verdict": "", "why": err}
    return {"ok": True, "verdict": res["verdict"], "why": res["why"], "skipped": ""}


def summary_line(results: list, *, replaced: int = 0, skipped: str = "") -> str:
    results = [r for r in (results or []) if isinstance(r, dict)]
    if not results:
        return f"VISION_SCENES: total=0 skipped={skipped or '-'}"
    match = sum(1 for r in results if r.get("verdict") == "match")
    partial = sum(1 for r in results if r.get("verdict") == "partial")
    mismatch = sum(1 for r in results if r.get("verdict") == "mismatch")
    return (f"VISION_SCENES: total={len(results)} match={match} partial={partial} "
            f"mismatch={mismatch} replaced={replaced}")
