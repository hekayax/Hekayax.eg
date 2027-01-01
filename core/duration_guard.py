"""
V4.59: حراسة مدة الريل — تقدير مدة السرد من النص قبل TTS/الرندر، وتخطيط تطويل النص.

المشكلة الحقيقية (تشغيل 21/12، الحزمة b4aee71d): نص الريل طلع 33.12ث، والتعديل الوحيد المتاح كان
سرعة النطق مرة واحدة، فبقى 43.96ث — لسه أقصر من 44.5ث. السرعة لوحدها مش حل لنص أقصر من النطاق بكتير.
الحل: تقدير المدة من عدد الحروف/الكلمات **قبل** الـTTS، وتطويل النص بطلب مشاهد/جمل إضافية من الموديل،
والسرعة تفضل تعديل دقيق في نطاق ضيق بس.
"""
from __future__ import annotations

import re
import time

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


MEASURED_RATE_SAMPLES = 5   # V5.24: آخر N قياس يدخلوا في المتوسط
RATE_MIN_PLAUSIBLE = float(env_str("TTS_RATE_MIN", "3.0") or "3.0")
RATE_MAX_PLAUSIBLE = float(env_str("TTS_RATE_MAX", "60.0") or "60.0")


def record_measured_rate(chars: int, seconds: float) -> float:
    """يسجّل معدل حروف/ثانية مقاس من نطق فعلي، ويرجعه (0 لو القياس مش معقول)."""
    try:
        seconds = float(seconds)
        chars = int(chars)
        if seconds <= 0.5 or chars <= 0:
            print(f"TTS_RATE_CALIBRATION_FAILED: chars={chars} seconds={seconds} "
                  "(قياس فاضي أو أقصر من 0.5ث) — مش هيتسجل", flush=True)
            return 0.0
        rate = chars / seconds
        # V4.78 (بند ٥٨): النطاق القديم (8–40) كان بيرمي قياس حقيقي (50 حرف / 6.5ث = 7.7) ويرجّع 0
        # بهدوء، فالسطر كان بيطبع chars_per_sec=none والميزانية كلها تتقري على قيمة غلط.
        if not (RATE_MIN_PLAUSIBLE <= rate <= RATE_MAX_PLAUSIBLE):
            print(f"TTS_RATE_CALIBRATION_FAILED: rate={round(rate, 2)} حرف/ث خارج النطاق المعقول "
                  f"({RATE_MIN_PLAUSIBLE}–{RATE_MAX_PLAUSIBLE}) — القياس مش هيتسجل", flush=True)
            return 0.0
        from core import memory as _mem
        st = _mem.load_strategy() or {}
        # V5.24 (بند ٣٢٣): متوسط **آخر N قياس** بدل رقم واحد قديم (EMA) — الرقم القديم ٩.٠٧
        # كان متوسط بين أصوات مختلفة وفضل ثابت فالمدة طلعت ٣٤.٦ث بدل ٥٢.
        samples = [float(x) for x in (st.get("measured_rate_samples") or []) if x not in (None, "", 0)]
        if not samples and st.get("measured_chars_per_sec"):
            samples = [float(st["measured_chars_per_sec"])]
        samples.append(round(rate, 2))
        samples = samples[-MEASURED_RATE_SAMPLES:]
        new_rate = round(sum(samples) / len(samples), 2)
        st["measured_rate_samples"] = samples
        st["measured_chars_per_sec"] = new_rate
        _mem.save_strategy(st)
        print(f"TTS_RATE_CALIBRATED: {round(rate, 2)} حرف/ث (متوسط آخر {len(samples)}: {new_rate})", flush=True)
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
# V5.12 (بند ٢٩٥): النطاق المعلن لعبدالله ٤٤.٥–٦٠.٥ث. السماح الناعم ١.٥ث كان بيسمح بريل ٤٣ث
# يعدّي وهو بره النطاق — بقى ٠.٥ث (نفس هامش الطرفين) وأي ريل أقصى منه بيروح لمسار التطويل.
DURATION_SOFT_TOLERANCE_SEC = float(env_str("DURATION_SOFT_TOLERANCE_SEC", "0.5") or "0.5")
# هامش الأمان: أقل من (الحد الأدنى - الهامش) = «قصير بشكل واضح» ويستحق تطويل قبل الرندر
CLEARLY_SHORT_MARGIN_SEC = 4.0
# نطاق تعديل السرعة المسموح كتعديل دقيق (مش حل للمدى البعيد)
# الحد الأقصى لمحاولات التعديل بعد الرندر (تطويل نص/قص مشهد/سرعة دقيقة)
# V5.13 (بند ٢٩٧): محاولتان (أصلية + واحدة تصحيحية). ٣ محاولات × (ميديا + صوت + رندر) كانت
# بتاكل ٢٠ دقيقة وتقتل الجوب: #1437 عمل دورتين كاملتين ثم بدأ ثالثة وقطع.
MAX_DURATION_ATTEMPTS = 2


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


# V5.16 (بند ٣٠٧): التقدير بقى يستخدم `effective_chars_per_sec()` (المعدل المقاس من نطق حقيقي
# والمسجّل في strategy) بدل الثابت الاسمي — ده اللي بيخلي هدف التوليد مطابق للصوت الفعلي.
_ESTIMATE_RATE_PRINTED = {"done": False}


def estimate_narration_seconds(scenes_or_text, speed: float = 1.0) -> float:
    """تقدير مدة السرد بالثواني من النص (قبل أي TTS). بيرجع 0.0 لو مفيش نص.

    V5.16 (بند ٣٠٧): بيستخدم **المعدل المقاس** من نطق حقيقي (`record_measured_rate`) بدل
    الثابت الاسمي، عشان هدف التوليد يبقى مطابق للصوت الفعلي والمحاولة الأولى تطلع جوه النطاق.
    """
    text = scenes_or_text if isinstance(scenes_or_text, str) else narration_text(scenes_or_text or [])
    chars = len(_clean(text))
    if not chars:
        return 0.0
    sp = float(speed or 1.0)
    if sp <= 0:
        sp = 1.0
    rate = float(effective_chars_per_sec())
    if not _ESTIMATE_RATE_PRINTED["done"]:
        _ESTIMATE_RATE_PRINTED["done"] = True
        _stored = ""
        try:
            from core import memory as _mem_er
            _st = _mem_er.load_strategy() or {}
            _smp = _st.get("measured_rate_samples") or []
            _stored = _smp[-1] if _smp else (_st.get("measured_chars_per_sec") or "")
        except Exception:  # noqa: BLE001
            pass
        print(f"ESTIMATE_RATE: chars_per_sec={rate} "
              f"source={'measured' if rate != float(ARABIC_CHARS_PER_SEC) else 'default'} "
              f"measured_now={_stored} stored={rate} used={rate} "
              f"(default={ARABIC_CHARS_PER_SEC})", flush=True)
    return round((chars / rate) / sp, 2)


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


# ==================== V4.78 (بند ٥١): ميزانية الحروف — التحكم في المدة بيبدأ من السكريبت ====================
# القياس الحي: صوت خام 112.58ث → بعد حذف مشهد 87.13ث → ×1.08 = 80.7ث. عشان ندخل 60.5ث بالقصّ
# محتاجين صوت خام ≤65.3ث، وده مستحيل بأرضية 7 مشاهد. فالميزانية بتتفرض على **النص** قبل الـTTS.
SCRIPT_TARGET_SEC = float(env_str("SCRIPT_TARGET_SEC", "58.0") or "58.0")
SCRIPT_BUDGET_SHRINK = 0.85          # كل محاولة إعادة توليد بتاخد 85% من اللي قبلها
SCRIPT_BUDGET_MIN_SEC = 44.0         # ممنوع ننزل تحت الحد الأدنى للريل


# V4.78 (بند ١٢٦): السكريبت لازم يطلع بطول عناصر المكتبة (١١٢٠–١٢٢٠ حرف) ومدة ٥٠–٥٥ث.
# المعدل المقاس ممكن يطلع منخفض من عيّنة فيها صمت، فالميزانية كانت بتنزل لـ٤٩٨ حرف والمدة
# تفضل على الحد. الأرضية والسقف بيثبتوا الطول مهما كان المعدل.
# V5.23 (بند ٣٢٢): الأرضية الثابتة ١١٢٠ كانت بتتغلّب على المعدل المقاس — معدل ٩.٠٧ حرف/ث
# كان المفروض يعني هدف ٤٧٦ حرف، والأرضية رجّعته ١١٢٠ فالمدة طلعت ٤٠.٢ث بره النطاق.
SCRIPT_MIN_CHARS = 200
SCRIPT_MAX_CHARS = 3000
SCRIPT_TARGET_MID_SEC = 52.5


def script_char_budget(target_sec: float | None = None, *, rate: float | None = None) -> int:
    """ميزانية الحروف الكلية للسكريبت = ثواني الهدف × معدل النطق **المقاس**، مثبتة بين
    ١١٢٠ و١٢٢٠ حرف (طول المكتبة) عشان المدة تفضل في نص المدى مش على الحد."""
    sec = float(SCRIPT_TARGET_MID_SEC if target_sec is None else target_sec)
    r = float(rate if rate is not None else effective_chars_per_sec())
    chars = int(round(sec * r))
    return int(max(SCRIPT_MIN_CHARS, min(SCRIPT_MAX_CHARS, chars)))


def scene_char_cap(total_limit: int, scenes: int) -> int:
    """سقف الحروف لكل مشهد — بيتطبع في البرومبت نفسه."""
    return max(1, int(total_limit) // max(1, int(scenes)))


def script_char_report(scenes: list[dict], limit: int) -> dict:
    """طول النص الفعلي مقابل الميزانية — **قبل** أي TTS."""
    per = [len(scene_narration(sc)) for sc in (scenes or [])]
    total = sum(per)
    over = [(i + 1, n) for i, n in enumerate(per) if n > scene_char_cap(limit, len(per or [1]))]
    return {
        "chars": total, "limit": int(limit), "scenes": len(per),
        "per_scene_cap": scene_char_cap(limit, len(per or [1])),
        "over": total > int(limit), "over_scenes": over,
        "per_scene_chars": per,
    }


def describe_script_budget(limit: int, scenes: int | None = None) -> str:
    """سطر البرومبت اللي بيحدد السقف صريح: لكل مشهد وللمجموع."""
    n = int(scenes or MIN_REEL_SCENES)
    cap = scene_char_cap(limit, n)
    return (
        f"ميزانية الحروف إلزامية: **كل مشهد ≤ {cap} حرفاً**، و**إجمالي كل المشاهد ≤ {int(limit)} حرفاً** "
        f"(غير مسافات). السكريبت الأطول من كده بيترفض قبل التسجيل ويضيع وقت — التزم بالأرقام دي حرفياً."
    )


def measured_needed_chars(measured_sec: float, target_sec: float | None = None,
                          chars: int | None = None) -> int:
    """من **رقم مقاس** (مدة صوت حقيقية أو طول نص حقيقي) لعدد الحروف المسموح."""
    sec = float(SCRIPT_TARGET_SEC if target_sec is None else target_sec)
    if measured_sec and float(measured_sec) > 0 and chars:
        return max(1, int(round(float(chars) * sec / float(measured_sec))))
    return script_char_budget(sec)


def next_script_budget(current: int, *, measured_sec: float | None = None,
                       chars: int | None = None) -> int:
    """محاولة إعادة التوليد بتاخد ميزانية أصغر فعلاً: min(current×0.85, المحتاج المقاس)."""
    shrunk = int(float(current) * SCRIPT_BUDGET_SHRINK)
    if measured_sec and chars:
        needed = measured_needed_chars(measured_sec, chars=chars)
        return max(1, min(shrunk, needed))
    return max(1, shrunk)


HARD_TRUNCATE_ENDERS = ("؟", "!", ".", "…", "؛", ",")


# V4.78 (بند ١١٨): أرضية القص — مشهد أقصر من كده بيبقى نص جملة.
HARD_TRUNCATE_MIN_KEEP = 60




# V5.25 (بند ٣٢٨): كلمات معلّقة في آخر المشهد = جملة مقطوعة.
DANGLING_END_WORDS = {
    "يصل", "الذي", "التي", "الذين", "أن", "ان", "في", "من", "إلى", "على", "و", "أو",
    "لكن", "حتى", "كيف", "ما", "لا", "ثم", "عن", "مع", "بين", "عند", "هو", "هي",
    "أكثر", "أقل", "قبل", "بعد", "خلال", "حول", "بسبب", "لأن", "كما", "أي", "هذه", "هؤلاء",
}


def scene_text_truncated(scene_text: str) -> bool:
    """هل نص المشهد بينتهي بكلمة معلّقة أو جملة بلا فعل؟"""
    txt = str(scene_text or "").strip()
    if not txt:
        return False
    words = [w.strip("،,.!?؛:«»\"()") for w in txt.split() if w.strip("،,.!?؛:«»\"()")]
    if not words:
        return False
    if words[-1] in DANGLING_END_WORDS:
        return True
    return False


def hard_truncate_scenes(scenes: list[dict], limit: int, *, min_scenes: int | None = None) -> tuple[list[dict], dict]:
    """آخر حل: قصّ **حرفي** على حدود الجمل لأطول المشاهد لحد ما مجموع الحروف يدخل الميزانية.

    الأول وسؤال الإغلاق مابيتلمسوش، وعدد المشاهد ماينزلش عن الأرضية.
    """
    out = [dict(sc) for sc in (scenes or [])]
    floor_n = int(min_scenes if min_scenes is not None else 2)
    before = sum(len(scene_narration(sc)) for sc in out)
    events: list[dict] = []
    guard = 0
    tried: set[int] = set()
    while sum(len(scene_narration(sc)) for sc in out) > int(limit) and guard < 40:
        guard += 1
        # أطول مشهد مسموح بقصّه (مش الأول ولا الأخير، ومش واحد جرّبناه وفشل)
        candidates = [i for i in range(1, max(1, len(out) - 1)) if i not in tried]
        if not candidates:
            break
        idx = max(candidates, key=lambda i: len(scene_narration(out[i])))
        cur = scene_narration(out[idx])
        excess = sum(len(scene_narration(sc)) for sc in out) - int(limit)
        # V4.78 (بند ١١٨): كان `max(20, …)` فمشهد ٢٦٦ حرف اتقص لـ١٥ حرف (نص جملة).
        # السقف لكل مشهد = الميزانية ÷ عدد المشاهد، والأرضية ٦٠ حرف — مشهد مقصوص لنص كلمة
        # أسوأ من مشهد أطول شوية.
        _per_scene_cap = max(20, int(limit) // max(1, len(out)))
        # الأرضية ٦٠ حرف، بس لو السقف نفسه أقل من كده (ميزانية صغيرة) بنمشي بالسقف
        _floor = min(HARD_TRUNCATE_MIN_KEEP, _per_scene_cap)
        keep_chars = max(_floor, min(len(cur) - excess, _per_scene_cap))
        cut_at = -1
        for ender in HARD_TRUNCATE_ENDERS:
            pos = cur.rfind(ender, 0, keep_chars)
            if pos > cut_at:
                cut_at = pos
        if cut_at <= 0:
            # مفيش نهاية جملة داخل السقف ⇒ آخر نهاية جملة في المشهد كله (قص على جملة كاملة).
            for ender in HARD_TRUNCATE_ENDERS:
                pos = cur.rfind(ender)
                if pos > cut_at:
                    cut_at = pos
        # V5.25 (بند ٣٢٨): القص على **آخر جملة كاملة** بس — ممنوع القطع في نص جملة.
        # قبل كده كان بيرجع لآخر مسافة ويقص جملة زي «…وتحدد كيف يصل.».
        new_text = cur[:cut_at + 1].strip() if cut_at > 0 else ""
        if not new_text or len(new_text) >= len(cur):
            tried.add(idx)
            continue
        out[idx]["narration"] = new_text
        if out[idx].get("narration_tts"):
            out[idx]["narration_tts"] = new_text
        events.append({"scene": idx + 1, "chars": len(cur), "after": len(new_text)})
    after = sum(len(scene_narration(sc)) for sc in out)
    return out, {"before_chars": before, "after_chars": after, "limit": int(limit),
                 "events": events, "in_budget": after <= int(limit), "min_scenes": floor_n}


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


SCENE_TERMINALS = ("؟", "!", "?", ".", "…", "؛", ";", "،", ",")


def ensure_terminal_punctuation(text: str) -> str:
    """V4.81 (بند ١٨٧): كل مشهد لازم ينتهي بعلامة. القسمة عند شرطة/فاصلة أو تحريك بقية الخطاف
    كانت بتسيب مشهد بينتهي بـ«— عليها بعدها» بلا علامة (اتشافت في smoke_test)."""
    t = str(text or "").rstrip()
    if not t:
        return t
    if t.endswith(SCENE_TERMINALS):
        return t
    return t + "."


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
    # V4.81 (بند ١٨٧): القسمة عند فاصلة/شرطة ممنوعة تسيب نص بلا علامة نهاية (النصين مع بعض).
    left = ensure_terminal_punctuation(left)
    right = ensure_terminal_punctuation(right)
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
