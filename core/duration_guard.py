"""
V4.59: حراسة مدة الريل — تقدير مدة السرد من النص قبل TTS/الرندر، وتخطيط تطويل النص.

المشكلة الحقيقية (تشغيل 21/12، الحزمة b4aee71d): نص الريل طلع 33.12ث، والتعديل الوحيد المتاح كان
سرعة النطق مرة واحدة، فبقى 43.96ث — لسه أقصر من 44.5ث. السرعة لوحدها مش حل لنص أقصر من النطاق بكتير.
الحل: تقدير المدة من عدد الحروف/الكلمات **قبل** الـTTS، وتطويل النص بطلب مشاهد/جمل إضافية من الموديل،
والسرعة تفضل تعديل دقيق في نطاق ضيق بس.
"""
from __future__ import annotations

import re

from core.config import MAX_REEL_SCENES, MAX_REEL_SEC, MIN_REEL_SCENES, MIN_REEL_SEC, env_str

# معايرة تقدير المدة لسرد عربي طبيعي على edge-tts بسرعة 1.0× (حروف/ثانية).
# V4.70 (بند ب): الرقم القديم (15.0) كان بيقدّر المدة أطول من الحقيقة بحوالي 25%، فالسكربت كان
# بيطلع 33.12ث والتقدير بيقول 44ث. القياس الفعلي على الريلز المنشورة ≈20 حرف/ثانية.
# الرقم قابل للتغيير من البيئة عشان المعايرة المستقبلية تبقى بلا نشر كود.
ARABIC_CHARS_PER_SEC = float(env_str("ARABIC_CHARS_PER_SEC", "20.0") or "20.0")


def effective_chars_per_sec() -> float:
    """V4.78 (بند ٣٨): معدل النطق المقاس من الصوت الحقيقي (لو اتقاس قبل كده)، وإلا المعدل الثابت.

    التقدير النصي كان بيغلط 1.6× (65.8ث تقدير مقابل 103ث صوت)، فبنعاير من أول مشهد منطوق.
    """
    try:
        from core import memory as _mem
        val = (_mem.load_strategy() or {}).get("measured_chars_per_sec")
        rate = float(val) if val not in (None, "", 0) else 0.0
        if 8.0 <= rate <= 40.0:
            return rate
    except Exception:  # noqa: BLE001
        pass
    return float(ARABIC_CHARS_PER_SEC)


def record_measured_rate(chars: int, seconds: float) -> float:
    """يسجّل معدل حروف/ثانية مقاس من نطق فعلي، ويرجعه (0 لو القياس مش معقول)."""
    try:
        seconds = float(seconds)
        chars = int(chars)
        if seconds <= 0.5 or chars <= 0:
            return 0.0
        rate = chars / seconds
        if not (8.0 <= rate <= 40.0):
            return 0.0
        from core import memory as _mem
        st = _mem.load_strategy() or {}
        prev = st.get("measured_chars_per_sec")
        # متوسط متحرك بسيط: القياس الجديد بياخد وزن النص، والقديم يثبت المعدل
        new_rate = round(rate, 2) if not prev else round((float(prev) * 2 + rate) / 3.0, 2)
        st["measured_chars_per_sec"] = new_rate
        _mem.save_strategy(st)
        print(f"TTS_RATE_CALIBRATED: {round(rate, 2)} حرف/ث (المستخدم {new_rate})", flush=True)
        return new_rate
    except Exception:  # noqa: BLE001
        return 0.0


def estimate_speech_sec(text: str, speed: float = 1.0) -> float:
    """V4.78 (بند ٢٣): تقدير مدة النطق لنص عربي بنفس معدل المعايرة (20 حرف/ثانية)."""
    import re as _re
    chars = len(_re.sub(r"\s+", " ", str(text or "")).strip())
    rate = float(effective_chars_per_sec()) * max(0.5, float(speed or 1.0))
    return round(chars / rate, 2)

# هامش قبول ناعم: الفرق الصغير تحت الحد الأدنى بيتعالج بالسرعة أو بيتقبل بتحذير بدل إلغاء الريل.
DURATION_SOFT_TOLERANCE_SEC = float(env_str("DURATION_SOFT_TOLERANCE_SEC", "1.5") or "1.5")
# هامش الأمان: أقل من (الحد الأدنى - الهامش) = «قصير بشكل واضح» ويستحق تطويل قبل الرندر
CLEARLY_SHORT_MARGIN_SEC = 4.0
# نطاق تعديل السرعة المسموح كتعديل دقيق (مش حل للمدى البعيد)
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


# V4.63 (بند ٩): plan_extension وfine_speed_for اتشالوا — مسار تمديد/سرعة المدة القديم.
# البديل: إعادة توليد حقيقية للنص (brain.regenerate_reel_script_for_duration).


def generation_target_spec(scene_count: int | None = None) -> dict:
    """
    V4.60 (بند 1): مواصفات التوليد المشتقة من نطاق المدة — عدد المشاهد وطول كل مشهد بالحروف
    (محسوبة من معدل النطق المقاس 15 حرف/ثانية). الهدف: النص يطلع داخل 44.5–60.5ث **من التوليد**،
    والتطويل يبقى احتياطي بس.
    """
    lo, hi = float(MIN_REEL_SEC), float(MAX_REEL_SEC)
    _rate = float(effective_chars_per_sec())
    total_min = int(round(lo * _rate))
    total_max = int(round(hi * _rate))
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
        "chars_per_sec": _rate,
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
        "السكربت الأقصر من كده أو الأطول من السقف بيترفض — التزم بالميزانية من أول مرة، "
        "وممنوع تكتب مشاهد إضافية أو تكرّر فكرة عشان تطوّل النص."
    )


# ==================== V4.73 (بند ١): ضمان عدد المشاهد بلا أي نداء LLM ====================
# العيب المرصود (ريل #c6adab24): الموديل رجّع ٦ مشاهد، وإعادة التوليد الواحدة (LLM_REEL_REGEN_MAX=1)
# رجّعت ٦ كمان، فالحزمة ماتت بـQualityGateError «6 مشهد والمطلوب 7». الحل الحتمي: قسمة أطول مشهد
# عند أقرب حد جملة (نقطة/علامة استفهام/تعجب) لحد ما العدد يوصل الحد الأدنى. مجموع الحروف مش بيتغير،
# فالمدة زي ما هي — القسمة بتنظّم الإيقاع مش بتطوّل النص.
SCENE_SPLIT_ENDERS = ("؟", "!", "?", ".", "…")
SCENE_SPLIT_SOFT_ENDERS = ("؛", ";", "،", ",")
SCENE_SPLIT_MIN_SHARE = 0.3


def _split_index(text: str, enders: tuple, *, min_share: float = SCENE_SPLIT_MIN_SHARE) -> int:
    """أقرب موضع قطع بعد نهاية جملة لنص النص، بشرط إن النصين مش أقل من min_share من الطول."""
    n = len(text)
    if n < 40:
        return -1
    lo, hi = int(n * min_share), int(n * (1 - min_share))
    best, best_dist = -1, None
    for i, ch in enumerate(text):
        if ch not in enders:
            continue
        pos = i + 1
        if pos < lo or pos > hi:
            continue
        dist = abs(pos - n // 2)
        if best_dist is None or dist < best_dist:
            best, best_dist = pos, dist
    return best


def split_scene_at_sentence(scene: dict, *, min_share: float = SCENE_SPLIT_MIN_SHARE):
    """يقسم مشهد واحد لمشهدين عند أقرب حد جملة. بيرجع (الأول، التاني) أو None لو مفيش حد جملة."""
    if not isinstance(scene, dict):
        return None
    nar = str(scene.get("narration") or "")
    cut = _split_index(nar, SCENE_SPLIT_ENDERS, min_share=min_share)
    if cut < 0:
        cut = _split_index(nar, SCENE_SPLIT_SOFT_ENDERS, min_share=min_share)
    if cut < 0:
        return None
    left, right = nar[:cut].strip(), nar[cut:].strip()
    if not left or not right:
        return None
    tts = str(scene.get("narration_tts") or "")
    tts_left, tts_right = tts, ""
    if tts:
        tts_cut = _split_index(tts, SCENE_SPLIT_ENDERS, min_share=min_share)
        if tts_cut < 0:
            tts_cut = _split_index(tts, SCENE_SPLIT_SOFT_ENDERS, min_share=min_share)
        if tts_cut < 0:
            tts_cut = max(1, min(len(tts) - 1, int(round(len(tts) * (cut / max(1, len(nar)))))))
            sp = tts.rfind(" ", 1, tts_cut)
            if sp > 0:
                tts_cut = sp
        tts_left, tts_right = tts[:tts_cut].strip(), tts[tts_cut:].strip()
    first = dict(scene)
    first["narration"] = left
    if tts:
        first["narration_tts"] = tts_left or left
    second = dict(scene)
    second["narration"] = right
    if tts:
        second["narration_tts"] = tts_right or right
    # المشهد الجديد مش بياخد نفس المؤثر مرتين — «none» عشان مايتكررش في نفس الثانية.
    second["sfx"] = "none"
    return first, second


def pad_scenes_to_min(scenes, min_scenes: int | None = None, *, max_splits: int = 20):
    """يكمّل عدد المشاهد للحد الأدنى بقسمة أطول مشهد عند حد جملة. بيرجع (المشاهد، عدد القسمات)."""
    target = int(MIN_REEL_SCENES if min_scenes is None else min_scenes)
    out = [dict(s) if isinstance(s, dict) else s for s in (scenes or [])]
    splits = 0
    while len([s for s in out if isinstance(s, dict)]) < target and splits < max_splits:
        order = sorted((i for i, s in enumerate(out) if isinstance(s, dict)),
                       key=lambda i: -len(scene_narration(out[i])))
        done = False
        for i in order:
            parts = split_scene_at_sentence(out[i])
            if not parts:
                continue
            out[i:i + 1] = [parts[0], parts[1]]
            splits += 1
            done = True
            break
        if not done:
            break
    return out, splits


def trim_scenes_to_target(scenes: list[dict], *, max_sec: float | None = None,
                          min_scenes: int | None = None, speed: float = 1.0) -> tuple[list[dict], dict]:
    """V4.78 (بند ٣٠ب): قصّ حتمي للمدة قبل أي إعادة توليد.

    بيشيل أقصر مشهد أوسط (الأول والأخير محفوظين دايماً) لحد ما التقدير يدخل النطاق، وبعدين
    بيقصّ آخر جملة من أطول مشهد أوسط. صفر نداءات نموذج.
    """
    import re as _re
    limit = float(MAX_REEL_SEC if max_sec is None else max_sec)
    floor_n = int(MIN_REEL_SCENES if min_scenes is None else min_scenes)
    work = [dict(sc) for sc in (scenes or [])]
    before_s = estimate_narration_seconds(work, speed)
    dropped = 0
    trimmed_sentences = 0
    while len(work) > max(floor_n, 2) and estimate_narration_seconds(work, speed) > limit:
        mid = list(range(1, len(work) - 1))
        if not mid:
            break
        idx = min(mid, key=lambda i: len(scene_narration(work[i])))
        work.pop(idx)
        dropped += 1
    while estimate_narration_seconds(work, speed) > limit:
        mid = list(range(1, len(work) - 1))
        if not mid:
            break
        idx = max(mid, key=lambda i: len(scene_narration(work[i])))
        txt = scene_narration(work[idx])
        parts = [p for p in _re.split(r"(?<=[.!؟…])\s+", txt) if p.strip()]
        if len(parts) <= 1:
            break
        work[idx]["narration"] = " ".join(parts[:-1]).strip()
        work[idx].pop("narration_tts", None)
        trimmed_sentences += 1
    after_s = estimate_narration_seconds(work, speed)
    return work, {
        "before_s": before_s, "after_s": after_s, "limit_s": limit,
        "dropped_scenes": dropped, "trimmed_sentences": trimmed_sentences,
        "scenes": len(work), "in_range": after_s <= limit,
    }


def short_reel_scene_count() -> int:
    """V4.73 (بند ١): «النسخة الأقصر» تقصّر المدة مش عدد المشاهد — العدد ثابت على الحد الأدنى."""
    return int(MIN_REEL_SCENES)


def describe_short_reel_rule() -> str:
    n = short_reel_scene_count()
    return (f"قاعدة ثابتة: أي نسخة أقصر (ميزانية ضيقة أو مدة أقل) تقصّر **المدة** بس — "
            f"عدد المشاهد يفضل **{n}** مشاهد، وممنوع تقل عن {n} في أي حال.")
