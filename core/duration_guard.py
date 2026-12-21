"""
V4.59: حراسة مدة الريل — تقدير مدة السرد من النص قبل TTS/الرندر، وتخطيط تطويل النص.

المشكلة الحقيقية (تشغيل 21/12، الحزمة b4aee71d): نص الريل طلع 33.12ث، والتعديل الوحيد المتاح كان
سرعة النطق مرة واحدة، فبقى 43.96ث — لسه أقصر من 44.5ث. السرعة لوحدها مش حل لنص أقصر من النطاق بكتير.
الحل: تقدير المدة من عدد الحروف/الكلمات **قبل** الـTTS، وتطويل النص بطلب مشاهد/جمل إضافية من الموديل،
والسرعة تفضل تعديل دقيق في نطاق ضيق بس.
"""
from __future__ import annotations

import re

from core.config import MAX_REEL_SCENES, MAX_REEL_SEC, MIN_REEL_SCENES, MIN_REEL_SEC

# معايرة تقدير المدة لسرد عربي طبيعي على edge-tts بسرعة 1.0× (حروف/ثانية).
# (نص عربي متوسط ~15 حرف/ثانية؛ الرقم ده مقاس على الريلز الحقيقية للنظام 44–60ث.)
ARABIC_CHARS_PER_SEC = 15.0
# هامش الأمان: أقل من (الحد الأدنى - الهامش) = «قصير بشكل واضح» ويستحق تطويل قبل الرندر
CLEARLY_SHORT_MARGIN_SEC = 4.0
# نطاق تعديل السرعة المسموح كتعديل دقيق (مش حل للمدى البعيد)
FINE_SPEED_MIN = 0.90
FINE_SPEED_MAX = 1.15
# الحد الأقصى لمحاولات التعديل بعد الرندر (تطويل نص/قص مشهد/سرعة دقيقة)
MAX_DURATION_ATTEMPTS = 3


def _clean(text: str) -> str:
    t = re.sub(r"[#*_`>~]", " ", str(text or ""))
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def scene_narration(scene: dict) -> str:
    if not isinstance(scene, dict):
        return ""
    return str(scene.get("narration") or scene.get("text") or scene.get("voiceover") or "")


def narration_text(scenes: list[dict]) -> str:
    return " ".join(_clean(scene_narration(sc)) for sc in (scenes or []) if isinstance(sc, dict))


def estimate_narration_seconds(scenes_or_text, speed: float = 1.0) -> float:
    """تقدير مدة السرد بالثواني من النص (قبل أي TTS). بيرجع 0.0 لو مفيش نص."""
    text = scenes_or_text if isinstance(scenes_or_text, str) else narration_text(scenes_or_text or [])
    chars = len(_clean(text))
    if not chars:
        return 0.0
    sp = float(speed or 1.0)
    if sp <= 0:
        sp = 1.0
    return round((chars / ARABIC_CHARS_PER_SEC) / sp, 2)


def duration_report(scenes: list[dict], speed: float = 1.0, *, min_sec: float | None = None, max_sec: float | None = None) -> dict:
    """تقرير مدة متوقع: status = short | in_range | long، مع العجز/الزيادة وحاجة التطويل."""
    lo = float(MIN_REEL_SEC if min_sec is None else min_sec)
    hi = float(MAX_REEL_SEC if max_sec is None else max_sec)
    est = estimate_narration_seconds(scenes, speed)
    chars = len(narration_text(scenes or []))
    if est <= 0:
        status = "short"
    elif est < lo:
        status = "short"
    elif est > hi:
        status = "long"
    else:
        status = "in_range"
    deficit = round(max(0.0, (lo + 1.5) - est), 2) if status == "short" else 0.0
    surplus = round(max(0.0, est - (hi - 1.5)), 2) if status == "long" else 0.0
    return {
        "estimated_s": est,
        "chars": chars,
        "min_s": lo,
        "max_s": hi,
        "speed": float(speed or 1.0),
        "status": status,
        "deficit_s": deficit,
        "surplus_s": surplus,
        "clearly_short": bool(status == "short" and est < (lo - CLEARLY_SHORT_MARGIN_SEC)),
        "scenes": len([s for s in (scenes or []) if isinstance(s, dict)]),
    }


def chars_needed_for(scenes: list[dict], target_sec: float, speed: float = 1.0) -> int:
    """كام حرف زيادة محتاجين عشان نوصل لمدة هدف معينة (بنفس السرعة)."""
    have = len(narration_text(scenes or []))
    want = int(round(float(target_sec) * ARABIC_CHARS_PER_SEC * float(speed or 1.0)))
    return max(0, want - have)


def plan_extension(scenes: list[dict], rendered_s: float, *, min_sec: float | None = None,
                   max_sec: float | None = None) -> dict:
    """
    يخطط تطويل النص بعد رندر قصير: كام مشهد زيادة وكام حرف زيادة.
    بيرجع {"ok","extra_scenes","extra_chars","target_s","reason"}.
    """
    lo = float(MIN_REEL_SEC if min_sec is None else min_sec)
    hi = float(MAX_REEL_SEC if max_sec is None else max_sec)
    scenes = [s for s in (scenes or []) if isinstance(s, dict)]
    if not scenes or rendered_s <= 0:
        return {"ok": False, "reason": "مفيش مشاهد أو مدة صالحة للتخطيط."}
    target = min(hi - 1.5, lo + 3.0)
    if rendered_s >= target:
        return {"ok": False, "reason": f"المدة {rendered_s:.2f}ث كافية."}
    ratio = target / float(rendered_s)
    cur_chars = max(1, len(narration_text(scenes)))
    extra_chars = max(60, int(round(cur_chars * (ratio - 1.0))))
    avg_scene_chars = max(1, cur_chars // max(1, len(scenes)))
    extra_scenes = max(1, min(MAX_REEL_SCENES - len(scenes), int(round(extra_chars / avg_scene_chars)) or 1))
    if MAX_REEL_SCENES - len(scenes) <= 0:
        # على أقصى عدد مشاهد مسموح: التطويل بيبقى بجمل أطول في نفس المشاهد
        return {
            "ok": True, "extra_scenes": 0, "extra_chars": extra_chars, "target_s": round(target, 2),
            "reason": (f"المدة {rendered_s:.2f}ث < {lo}ث — لازم ~{extra_chars} حرف زيادة جوه المشاهد الحالية "
                       f"(وصلنا {len(scenes)} مشهد = الحد الأقصى)."),
        }
    return {
        "ok": True, "extra_scenes": int(extra_scenes), "extra_chars": int(extra_chars),
        "target_s": round(target, 2),
        "reason": (f"المدة {rendered_s:.2f}ث < {lo}ث — محتاجين ~{extra_chars} حرف زيادة "
                   f"(حوالي {extra_scenes} مشهد) للوصول لـ{round(target, 2)}ث."),
    }


def fine_speed_for(rendered_s: float, *, min_sec: float | None = None, max_sec: float | None = None,
                   base_speed: float = 1.0) -> float | None:
    """
    تعديل سرعة **دقيق** بس (0.90–1.15×): بيرجع السرعة الجديدة، أو None لو النص بعيد عن النطاق
    وسرعة النطق مش هتحله (زي 33ث → محتاج 36% زيادة، مش سرعة).
    """
    lo = float(MIN_REEL_SEC if min_sec is None else min_sec)
    hi = float(MAX_REEL_SEC if max_sec is None else max_sec)
    if rendered_s <= 0:
        return None
    target = (lo + 2.0) if rendered_s < lo else (hi - 2.0)
    needed = float(base_speed or 1.0) * (float(rendered_s) / target)
    clamped = max(FINE_SPEED_MIN, min(FINE_SPEED_MAX, needed))
    if abs(clamped - float(base_speed or 1.0)) < 0.01:
        return None
    projected = float(rendered_s) * (float(base_speed or 1.0) / clamped)
    if not (lo <= projected <= hi):
        return None
    return round(clamped, 3)


def generation_target_spec(scene_count: int | None = None) -> dict:
    """
    V4.60 (بند 1): مواصفات التوليد المشتقة من نطاق المدة — عدد المشاهد وطول كل مشهد بالحروف
    (محسوبة من معدل النطق المقاس 15 حرف/ثانية). الهدف: النص يطلع داخل 44.5–60.5ث **من التوليد**،
    والتطويل يبقى احتياطي بس.
    """
    lo, hi = float(MIN_REEL_SEC), float(MAX_REEL_SEC)
    total_min = int(round(lo * ARABIC_CHARS_PER_SEC))
    total_max = int(round(hi * ARABIC_CHARS_PER_SEC))
    n = int(scene_count or MIN_REEL_SCENES)
    n = max(MIN_REEL_SCENES, min(MAX_REEL_SCENES, n))
    per_min = int(round(total_min / n))
    per_max = int(round(total_max / n))
    return {
        "scenes_min": MIN_REEL_SCENES,
        "scenes_max": MAX_REEL_SCENES,
        "scenes": n,
        "chars_total_min": total_min,
        "chars_total_max": total_max,
        "chars_per_scene_min": per_min,
        "chars_per_scene_max": per_max,
        "chars_per_sec": ARABIC_CHARS_PER_SEC,
        "min_s": lo,
        "max_s": hi,
    }


def describe_target_for_prompt(spec: dict | None = None) -> str:
    """نص جاهز للبرومبت: عدد المشاهد + طول كل مشهد + مجموع الحروف المطلوب."""
    sp = spec or generation_target_spec()
    return (
        f"مدته **{sp['min_s']:g} إلى {sp['max_s']:g} ثانية** عند سرعة نطق طبيعية "
        f"(~{sp['chars_per_sec']:g} حرف/ثانية). لازم يكون عدد المشاهد **{sp['scenes_min']} إلى {sp['scenes_max']} مشهداً**، "
        f"وكل مشهد نصه **{sp['chars_per_scene_min']} إلى {sp['chars_per_scene_max']} حرفاً** عربياً على الأقل، "
        f"ومجموع نص المشاهد كلها **{sp['chars_total_min']} إلى {sp['chars_total_max']} حرفاً** — "
        "السكربت الأقصر من كده بيترفض وبيتعاد توليده."
    )
