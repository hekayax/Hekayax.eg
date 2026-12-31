"""
V4.54 (بند 4): فحص لغوي (نحو + إملاء) للنص العربي المولّد قبل الرندر/النشر.

العيب المرصود في محتوى حقيقي: «الألوان البارد» بدل «الباردة» (الصفة لازم تطابق جمع غير العاقل)،
و«كالازرق» بدل «كالأزرق» (همزة قطع بعد «كال»). فحص الكلمات في `core/word_integrity.py` مش
بيمسكهم لأن «البارد» و«ازرق» كلمات عربية سليمة تماماً — العيب في المطابقة/الهمزة مش في الكلمة.

الطبقات بالترتيب (الحتمي الأول — نفس سياسة V4.53):

  1) **قواعد حتمية ضيقة، بلا أي شبكة**:
     - همزة القطع بعد «ال» والبادئات (كال/بال/وال/فال/لل): «كالازرق» ← «كالأزرق»، «الاطفال» ← «الأطفال».
     - مطابقة الصفة لجمع غير العاقل: «الألوان البارد» ← «الألوان الباردة» (جمع + صفة مفردة، والاتنين معرّفين).
     - أخطاء إملائية قاطعة من قايمة صغيرة: لاكن/هاذا/هاذه/هذة/اللة/مسؤل/الى/اكثر/اهم...
     - «انشاء الله» ← «إن شاء الله».
     كل قاعدة ليها شرط إضافي بيمنع لمس الكلام السليم: النص المشكّل محمي، والنص بين « » محمي
     (اقتباس حرفي متحقق)، وحقول المصدر مش بتتلمس، وقوايم الأسماء/الصفات محددة يدوياً.

  2) **حكم لغوي من نفس مزوّدي الـLLM المجانيين في المشروع** للباقي: نداء واحد لكل حزمة،
     والتصحيح بيتطبق بس لو: الثقة high + النص الأصلي موجود حرفياً + نفس عدد الكلمات +
     مسافة التعديل حرفين أو أقل (يعني مستحيل يعيد صياغة أسلوب الكاتب) + الحروف مسموحة.
     في وضع الأوفلاين/الاختبار المحلي مفيش أي نداء شبكة خالص.

  3) **«مش متأكد» = مايلمسش النص**: الحالات الغامضة (همزة غير محسومة، أو حكم لغوي بثقة
     متوسطة/منخفضة) بتتسجل «غير متحقق منه» في تقرير الحزمة، والنص بيفضل زي ما هو.

السياسة المقصودة: **الإيجابية الكاذبة أغلى من تفويت خطأ** — الفحص ده **ما بيرفضش** أي حزمة
خالص؛ بيصحح القاطع بس، ويسجّل الباقي «غير متحقق منه». وكل تصحيح بيتسجل قبل/بعد/الموضع/السبب
في تقرير الحزمة (last_build_report.json) وفي الـaudit_log.
"""
from __future__ import annotations

import re

from core import config
from core.text_integrity import CONTENT_TEXT_FIELDS, NESTED_TEXT_FIELDS, is_allowed_char
from core.word_integrity import normalize_word

_TASHKEEL_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")
_TATWEEL = "\u0640"
_WORD_RE = re.compile(r"[\u0621-\u064A\u064B-\u065F\u0670\u0640]+")
# نصوص محمية: أي اقتباس حرفي بين « » أو " " أو “ ” ما بيتلمسش خالص.
_QUOTE_SPAN_RE = re.compile(r"«[^»]*»|\"[^\"]*\"|“[^”]*”")

# حقول مش بتتلمس: أسماء المصادر والتصنيفات التقنية (تصحيحها ممكن يكسر تحقق المصدر).
SKIP_FIELDS = ("source_reference", "source_attribution", "source_url", "visual_family")

# ==================== 1) همزة القطع بعد «ال» والبادئات ====================
# قايمة الكلمات اللي همزتها قطع (أ) وبتتكتب غلط بألف وصل بعد «ال» — محددة يدوياً بقصد.
_HAMZA_WORDS = (
    "أزرق", "أحمر", "أصفر", "أبيض", "أسود", "أخضر", "أرجواني", "أفضل", "أكبر", "أصغر",
    "أهم", "أقوى", "أضعف", "أجمل", "أوضح", "أعمق", "أسرع", "أبطأ", "أصعب", "أسهل",
    "أطول", "أقصر", "أكثر", "أقل", "أول", "أساس", "أطفال", "أصدقاء", "أسئلة", "أفكار",
    "أشكال", "ألوان", "أعمال", "أخبار", "أسرار", "أسباب", "أنواع", "أرقام", "أسماء",
    "أيام", "أوقات", "أحلام", "أهداف", "أدوات", "أجهزة", "أشخاص", "أمثلة", "أجزاء",
    "أبناء", "أصوات", "أرض", "أمر", "أهل", "أمل", "أثر", "أكل", "أمس", "أمثال", "أشياء",
    "أحداث", "أدب", "أدوية", "أعمار", "أقوال", "أفعال", "ألعاب", "أماكن", "أمن", "أنهار",
    "أولاد", "أسف", "أقرب", "أغلب", "أقل",
)
_HAMZA_TAILS = {w[1:]: w for w in _HAMZA_WORDS if len(w) > 2}
# بادئات التعريف (الأطول الأول عشان «كال» قبل «ال»).
_DEF_PREFIXES = ("كال", "بال", "وال", "فال", "لل", "ال")

# ==================== 2) مطابقة الصفة لجمع غير العاقل ====================
# جمع تكسير/جمع مؤنث لجمع غير عاقل (ولا يشمل جمع المذكر السالم «ون/ين» لأنه عاقل).
_PLURAL_NOUNS = {
    "الوان", "اشكال", "افكار", "مشاعر", "قيم", "احلام", "اسئله", "اوقات", "ذكريات", "لحظات",
    "صور", "كلمات", "جمل", "قصص", "حكايات", "دروس", "عبر", "مواقف", "تجارب", "عادات",
    "سلوكيات", "خطوات", "طرق", "اسباب", "نتائج", "اسرار", "مفاهيم", "مبادئ", "معاني",
    "اعمال", "ادوات", "وسائل", "اجهزه", "مدن", "بلاد", "دول", "شعوب", "جبال", "انهار",
    "بحار", "صحاري", "غابات", "حيوانات", "طيور", "اشجار", "نباتات", "انواع", "اصناف",
    "اعداد", "ارقام", "حقائق", "معلومات", "تفاصيل", "مظاهر", "ظواهر", "عواطف", "احاسيس",
    "افعال", "اقوال", "اشياء", "عصور", "قرون", "سنين", "شهور", "اسابيع", "درجات", "مراحل",
    "مهارات", "قدرات", "طاقات", "فرص", "مخاطر", "تحديات", "ضغوط", "صراعات", "علاقات",
    "قصص", "امثال", "ازمنه", "امكنه", "مساحات", "حدود", "قوانين", "انظمه", "اساليب",
}
# صفات مفردة مذكرة (من غير «ة») — لو جت بعد جمع غير عاقل لازم تبقى مؤنثة (تاخد «ة»).
_ADJ_LEMMAS = {
    "بارد", "ساخن", "دافئ", "جميل", "قبيح", "كبير", "صغير", "قديم", "جديد", "قوي", "ضعيف",
    "صعب", "سهل", "مهم", "غريب", "عجيب", "واضح", "غامض", "عميق", "سطحي", "طويل", "قصير",
    "سريع", "بطيء", "خطير", "بسيط", "معقد", "نادر", "شائع", "مفيد", "ضار", "صحي", "مؤلم",
    "مريح", "حزين", "سعيد", "مخيف", "مدهش", "رائع", "سيي", "جيد", "حسن", "عظيم", "هائل",
    "ضخم", "دقيق", "غبي", "ذكي", "كسول", "نشيط", "هادي", "صاخب", "مظلم", "مضيء", "ثقيل",
    "خفيف", "غالي", "رخيص", "حلو", "مالح", "فريد", "عادي", "غني", "فقير", "قاس", "رحيم",
    "عادل", "ظالم", "جاهز", "متاح", "مفتوح", "مغلق", "واسع", "ضيق", "عملي", "نظري",
    "واقعي", "خيالي", "مؤكد", "محتمل", "متوقع", "مباشر", "شخصي", "عام", "دولي", "محلي",
    "رسمي", "تجاري", "اجتماعي", "اقتصادي", "سياسي", "ديني", "علمي", "تاريخي", "ثقافي", "فني",
}

# ==================== 3) أخطاء إملائية قاطعة (قايمة صغيرة بقصد) ====================
_SPELLING_MAP = {
    "لاكن": "لكن",
    "ولاكن": "ولكن",
    "هاذا": "هذا",
    "هاذه": "هذه",
    "هذة": "هذه",
    "اللة": "الله",
    "مسؤل": "مسؤول",
    "الى": "إلى",
    "اكثر": "أكثر",
    "اهم": "أهم",
    "افضل": "أفضل",
    "اقوى": "أقوى",
    "اكبر": "أكبر",
    "اصغر": "أصغر",
    "اجمل": "أجمل",
    "احسن": "أحسن",
    "اول": "أول",
    "انسان": "إنسان",
}

# ==================== 4) همزات غامضة = تسجيل «غير متحقق منه» بلا تعديل ====================
_AMBIGUOUS_HAMZA = {
    "اخر", "امام", "اثر", "اساس", "امر", "اكل", "اهل", "اجل", "الي", "اذا", "الا", "ام", "ان",
}

_IN_SHA_ALLAAH_RE = re.compile(r"(?:انشاء|إنشاء|ان\s+شاء|إن\s+شاء)\s+الله")


class _Correction(dict):
    pass


def _quote_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _QUOTE_SPAN_RE.finditer(text)]


def _inside(pos: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= pos < b for a, b in spans)


def _has_tashkeel(text: str) -> bool:
    return bool(_TASHKEEL_RE.search(str(text or "")))


def _hamza_fix(word: str) -> tuple[str, str] | None:
    """«كالازرق» ← «كالأزرق» / «الاطفال» ← «الأطفال» — بقايمة همزات قطع محددة بس.

    بيغطي كمان واو/فاء العطف قبل البادئة: «وكالازرق» ← «وكالأزرق».
    """
    for conj in ("", "و", "ف"):
        if conj and not word.startswith(conj):
            continue
        body = word[len(conj):]
        for pref in _DEF_PREFIXES:
            if not body.startswith(pref) or len(body) <= len(pref) + 2:
                continue
            stem = body[len(pref):]
            if not stem.startswith("ا"):
                continue
            canon = _HAMZA_TAILS.get(stem[1:])
            if canon:
                fixed = conj + pref + canon
                if fixed != word:
                    return fixed, f"همزة قطع بعد «{conj + pref}»: «{word}» ← «{fixed}»"
    return None


def _is_nonhuman_plural(norm_token: str) -> bool:
    base = norm_token[2:] if norm_token.startswith("ال") else norm_token
    if base in _PLURAL_NOUNS:
        return True
    return base.endswith("ات") and len(base) >= 4


_CLAUSE_BREAKS = "،.:!?؛\n\t-—«»\"()[]"


def _at_clause_start(text: str, pos: int) -> bool:
    """هل الكلمة أول كلمة في جملة/مقطع؟ (بيمنع خطأ الإضافة: «معرض الدينصورات الجديد»)."""
    i = pos - 1
    while i >= 0 and text[i] in " \u00a0":
        i -= 1
    if i < 0:
        return True
    return text[i] in _CLAUSE_BREAKS


def _agreement_fix(plural_word: str, adj_word: str) -> tuple[str, str] | None:
    """«الألوان البارد» ← «الألوان الباردة» — جمع غير عاقل + صفة مفردة، والاتنين معرّفين بس."""
    if not (plural_word.startswith("ال") and adj_word.startswith("ال")):
        return None
    if _has_tashkeel(plural_word) or _has_tashkeel(adj_word):
        return None
    np_, na = normalize_word(plural_word), normalize_word(adj_word)
    if not _is_nonhuman_plural(np_):
        return None
    stem = na[2:] if na.startswith("ال") else na
    if not stem or stem not in _ADJ_LEMMAS:
        return None
    if na.endswith(("ه", "ات", "ين", "ون")):
        return None
    fixed = adj_word + "ة"
    return fixed, f"الصفة لازم تطابق جمع غير العاقل: «{plural_word} {adj_word}» ← «{plural_word} {fixed}»"


def _deterministic_corrections(text: str, field: str) -> list[dict]:
    """كل التصحيحات الحتمية في نص واحد (قبل/بعد/الموضع/السبب)."""
    out: list[dict] = []
    spans = _quote_spans(text)
    taken: list[tuple[int, int]] = []

    def _add(start: int, end: int, before: str, after: str, reason: str) -> None:
        out.append({"field": field, "before": before, "after": after, "position": start,
                    "reason": reason, "method": "deterministic"})
        taken.append((start, end))

    # (أ) «انشاء الله» ← «إن شاء الله»
    for m in _IN_SHA_ALLAAH_RE.finditer(text):
        if _inside(m.start(), spans):
            continue
        if m.group(0) == "إن شاء الله":
            continue
        _add(m.start(), m.end(), m.group(0), "إن شاء الله",
             "الكتابة الصحيحة «إن شاء الله» — «إنشاء» هنا خطأ إملائي")

    tokens = list(_WORD_RE.finditer(text))
    # (ب) همزة القطع + الأخطاء الإملائية القاطعة
    for m in tokens:
        word = m.group(0)
        if len(word) < 2 or _TASHKEEL_RE.search(word) or _TATWEEL in word:
            continue
        if _inside(m.start(), spans):
            continue
        fix = _SPELLING_MAP.get(word)
        if fix:
            _add(m.start(), m.end(), word, fix, f"خطأ إملائي شائع: «{word}» ← «{fix}»")
            continue
        hamza = _hamza_fix(word)
        if hamza:
            _add(m.start(), m.end(), word, hamza[0], hamza[1])

    # (ج) مطابقة الصفة لجمع غير العاقل (كلمتين متجاورتين بمسافة واحدة بس)
    for i in range(len(tokens) - 1):
        a, b = tokens[i], tokens[i + 1]
        if text[a.end():b.start()].strip():
            continue
        if _inside(a.start(), spans) or _inside(b.start(), spans):
            continue
        if any(s <= b.start() < e for s, e in taken):
            continue
        # شرط إضافي ضد الإضافة: الجمع لازم يكون أول كلمة في الجملة/المقطع
        # («معرض الدينصورات الجديد» = الجديد صفة المعرض، مش الدينصورات).
        if not _at_clause_start(text, a.start()):
            continue
        agree = _agreement_fix(a.group(0), b.group(0))
        if agree:
            _add(b.start(), b.end(), b.group(0), agree[0], agree[1])
    return out


def _apply(text: str, corrections: list[dict]) -> str:
    out = text
    for c in sorted(corrections, key=lambda x: x["position"], reverse=True):
        start, end = c["position"], c["position"] + len(c["before"])
        if out[start:end] != c["before"]:
            continue
        out = out[:start] + c["after"] + out[end:]
    return out


def _ambiguous_flags(text: str, field: str) -> list[dict]:
    """كلمات همزتها غير محسومة (أ/إ/آ) — بتتسجل «غير متحقق منه» والنص بيفضل زي ما هو."""
    flags: list[dict] = []
    spans = _quote_spans(text)
    for m in _WORD_RE.finditer(text):
        word = m.group(0)
        if _has_tashkeel(word) or _inside(m.start(), spans):
            continue
        if word != normalize_word(word):
            continue
        bases = {word}
        for pref in _DEF_PREFIXES:
            if word.startswith(pref) and len(word) > len(pref) + 1:
                bases.add(word[len(pref):])
        if bases & _AMBIGUOUS_HAMZA:
            flags.append({"field": field, "text": word, "position": m.start(),
                          "reason": "همزة غير محسومة (أ/إ/آ) — محتاجة مراجعة، والنص اتساب زي ما هو"})
    return flags


# ==================== الحكم اللغوي (نفس مزوّدي الـLLM المجانيين) ====================
_REVIEW_RULES = """أنت مدقّق لغوي عربي بتراجع نص عربي مولّد قبل النشر. مهمتك **أخطاء النحو والإملاء القاطعة بس**.

المسموح تصلّحه:
- مطابقة الصفة للموصوف (جمع غير عاقل + صفة مؤنثة: «الألوان البارد» ← «الألوان الباردة»).
- همزات القطع والوصل (كالازرق ← كالأزرق)، والتاء المربوطة والمفتوحة، والألف المقصورة.
- حروف الجر والضمائر الواضحة الغلط، وأخطاء إملائية قاطعة (لاكن ← لكن).

الممنوع تماماً:
- إعادة صياغة الأسلوب أو ترتيب الجمل أو تغيير الكلمات السليمة أو المعنى.
- اقتراح «تحسينات» بلاغية. النص بتاع كاتب، مش بتاعك.
- أي تصحيح انت مش متأكد منه 100%.

لكل خطأ قاطع: before = النص الحرفي الغلط زي ما ورد بالظبط، after = التصحيح بنفس عدد الكلمات،
reason = سبب قصير، confidence = «high». لو مش متأكد: ما تحطهوش في corrections، وحطه في unsure.

رجّع JSON بس (من غير أي كلام تاني):
{"corrections":[{"field":"caption","before":"الألوان البارد","after":"الألوان الباردة","reason":"الصفة لازم تطابق جمع غير العاقل","confidence":"high"}],"unsure":[{"field":"caption","text":"...","reason":"..."}]}"""


def _providers_configured() -> bool:
    return bool(config.GROQ_API_KEY or config.GEMINI_API_KEY or config.OPENROUTER_API_KEY)


# V4.83 (بند ١٩٩): مراجعة النحو نداء واحد لكل الحزمة — لكن الحزمة بتتراجع أكتر من مرة في
# التشغيل الواحد (بعد التصحيح، وبعد إعادة التوليد) والنص ساعتها بيبقى زي ما هو أو اتغيّر حرف
# واحد. النداء التاني على نفس النص (أو فرق حرف) = حرق نداء من الـ١٥ على نفس السبب.
_LAST_REVIEWED: dict = {}


def _diff_at_most_one_char(a: str, b: str) -> bool:
    """True لو الفرق بين النصين حرف واحد بس (إضافة/حذف/استبدال) — مقارنة بسيطة بلا مكتبات."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = 0
    while i < la and a[i] == b[i]:
        i += 1
    if la == lb:
        return a[i + 1:] == b[i + 1:]
    return a[i:] == b[i + 1:]


def _llm_review(items: list[dict]) -> dict:
    """نداء واحد لكل الحقول النصية في الحزمة. بيرجع {"status","corrections","unsure","reason"}."""
    if not items:
        return {"status": "not_needed", "corrections": [], "unsure": [], "reason": "مفيش نص للفحص"}
    # V4.83 (بند ١٩٩): نفس النص (أو فرق حرف واحد) اتراجع قبل كده في نفس التشغيلة ⇒ مفيش نداء.
    try:
        _same = all(
            it.get("field") in _LAST_REVIEWED
            and _diff_at_most_one_char(str(it.get("text") or ""), str(_LAST_REVIEWED.get(it.get("field")) or ""))
            for it in items
        )
    except Exception:  # noqa: BLE001 - الكاش مش حرج
        _same = False
    if _same:
        print("GRAMMAR_REVIEW_CACHE_HIT: الفرق حرف واحد أو صفر — مفيش نداء", flush=True)
        return {"status": "unchanged", "corrections": [], "unsure": [],
                "reason": "النص ما اتغيّرش غير حرف واحد على الأكثر"}

    # V4.88 (بند ٢٢٨): مراجعة النحو اختيارية — ممنوعة تلمس الوقت المحجوز للتوليد.
    try:
        from core import brain as _brain_g
        if not _brain_g.llm_optional_time_allowed():
            return {"status": "time_reserved", "corrections": [], "unsure": [],
                    "reason": "الوقت محجوز للتوليد"}
    except Exception:  # noqa: BLE001
        pass
    if not config.GRAMMAR_GUARD_LLM_ENABLED:
        return {"status": "disabled", "corrections": [], "unsure": [],
                "reason": "GRAMMAR_GUARD_LLM_ENABLED=false"}
    if config.offline_mode():
        return {"status": "offline", "corrections": [], "unsure": [],
                "reason": "وضع أوفلاين/اختبار محلي — ممنوع أي نداء LLM"}
    if not _providers_configured():
        return {"status": "no_provider", "corrections": [], "unsure": [],
                "reason": "مفيش مفاتيح مزوّد AI مضبوطة"}
    try:
        from core import brain  # lazy: brain نفسه بيستورد الحراس
    except Exception as exc:
        return {"status": "unavailable", "corrections": [], "unsure": [], "reason": str(exc)[:200]}

    lines = [_REVIEW_RULES, "", "الحقول:"]
    for it in items:
        lines.append(f"[{it['field']}] {it['text']}")
    try:
        raw = brain.generate_json_from_llm("\n".join(lines), "corrections", temperature=0.0)
    except Exception as exc:
        return {"status": "unavailable", "corrections": [], "unsure": [], "reason": str(exc)[:300]}

    if not isinstance(raw, dict):
        return {"status": "bad_format", "corrections": [], "unsure": [], "reason": "الرد مش JSON"}
    corr = raw.get("corrections") if isinstance(raw.get("corrections"), list) else []
    unsure = raw.get("unsure") if isinstance(raw.get("unsure"), list) else []
    # V4.83 (بند ١٩٩): بنسجّل آخر نص اتراجع لكل حقل — النداء الجاي على نفس النص بيتخطى.
    try:
        for it in items:
            _LAST_REVIEWED[str(it.get("field"))] = str(it.get("text") or "")
    except Exception:  # noqa: BLE001
        pass
    return {"status": "ok", "corrections": corr, "unsure": unsure, "reason": ""}


def _edit_distance(a: str, b: str, cap: int = 3) -> int:
    """مسافة ليفنشتاين بعدّاد قصير — بتقف عند السقف (مش محتاجين الرقم الدقيق)."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def _llm_correction_allowed(field_text: str, row: dict, field: str) -> tuple[dict | None, str]:
    """هل التصحيح المقترح من الموديل آمن؟ بيرجع (تصحيح، سبب الرفض)."""
    before = str(row.get("before") or "")
    after = str(row.get("after") or "")
    conf = str(row.get("confidence") or "").strip().lower()
    if conf != "high":
        return None, "ثقة أقل من high — ممنوع نلمس النص"
    if not before or not after or before == after:
        return None, "قبل/بعد فاضيين أو متطابقين"
    if before not in field_text:
        return None, "النص الأصلي مش موجود حرفياً في الحقل"
    if len(before.split()) != len(after.split()):
        return None, "عدد الكلمات اتغيّر — ده إعادة صياغة مش تصحيح"
    if any(not is_allowed_char(ch) for ch in after):
        return None, "التصحيح فيه حروف غير مسموحة"
    if _edit_distance(before, after) > 2:
        return None, "التعديل أكبر من حرفين — ممنوع (حماية أسلوب الكاتب)"
    pos = field_text.find(before)
    spans = _quote_spans(field_text)
    if _inside(pos, spans):
        return None, "التصحيح جوه اقتباس حرفي محمي"
    return {"field": field, "before": before, "after": after, "position": pos,
            "reason": str(row.get("reason") or "حكم لغوي")[:200], "method": "llm"}, ""


# ==================== الواجهة ====================
def _new_report() -> dict:
    return {
        "ok": True, "enabled": bool(config.GRAMMAR_GUARD_ENABLED),
        "fields_checked": 0, "chars_checked": 0,
        "corrections": [], "unverified": [],
        "llm": {"status": "not_called", "reason": "", "applied": 0, "rejected": 0},
    }


def _process_field(text: str, field: str, report: dict, llm_rows: list[dict] | None) -> str:
    """يصحح نص واحد (حتمي ثم اختياري بـLLM) ويحدّث التقرير."""
    if not isinstance(text, str) or not text.strip():
        return text
    report["fields_checked"] += 1
    report["chars_checked"] += len(text)

    corrections = _deterministic_corrections(text, field)
    fixed = _apply(text, corrections) if corrections else text
    report["corrections"].extend(corrections)

    if llm_rows:
        for row in llm_rows:
            if not isinstance(row, dict):
                continue
            row_field = str(row.get("field") or "").strip()
            if row_field and row_field != field:
                continue
            corr, why = _llm_correction_allowed(fixed, row, field)
            if corr:
                fixed = _apply(fixed, [corr])
                report["corrections"].append(corr)
                report["llm"]["applied"] = int(report["llm"].get("applied") or 0) + 1
            elif why:
                report["llm"]["rejected"] = int(report["llm"].get("rejected") or 0) + 1

    report["unverified"].extend(_ambiguous_flags(fixed, field))
    return fixed


def _iter_text_fields(content: dict):
    if not isinstance(content, dict):
        return
    for key in CONTENT_TEXT_FIELDS:
        if key in SKIP_FIELDS:
            continue
        val = content.get(key)
        if isinstance(val, str) and val.strip():
            yield content, key, key
    for list_key in ("slides", "scenes", "hashtags_list"):
        items = content.get(list_key)
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items):
            if isinstance(item, str):
                if item.strip():
                    yield items, i, f"{list_key}[{i}]"
            elif isinstance(item, dict):
                for sub in NESTED_TEXT_FIELDS:
                    if isinstance(item.get(sub), str) and item[sub].strip():
                        yield item, sub, f"{list_key}[{i}].{sub}"


def _quote_field_is_attributed(content: dict) -> bool:
    """حقل `quote` منسوب لمصدر = اقتباس حرفي متحقق — ممنوع نلمسه."""
    if not isinstance(content, dict):
        return False
    if str(content.get("source_attribution") or "").strip():
        return True
    src = str(content.get("source_reference") or "").strip()
    return bool(src) and not src.startswith("صياغة أصلية")


def check_content(content: dict, *, allow_llm: bool = True) -> dict:
    """
    فحص لغوي لكل الحقول النصية في الحزمة (كابشن/شرائح/سرد/عنوان...).
    **ما بيرفضش أي حزمة**: بيصحح القاطع ويسجّل الباقي «غير متحقق منه».
    """
    report = _new_report()
    if not config.GRAMMAR_GUARD_ENABLED or not isinstance(content, dict):
        return report

    targets = list(_iter_text_fields(content))
    if _quote_field_is_attributed(content):
        targets = [t for t in targets if t[1] != "quote"]
    if not targets:
        report["llm"]["status"] = "not_needed"
        return report

    llm_rows: list[dict] = []
    if allow_llm:
        payload = []
        budget = int(config.GRAMMAR_GUARD_MAX_LLM_CHARS)
        used = 0
        for container, key, field in targets:
            text = str(container[key])
            if used + len(text) > budget:
                break
            used += len(text)
            payload.append({"field": field, "text": text})
        if payload:
            res = _llm_review(payload)
            report["llm"]["status"] = res["status"]
            report["llm"]["reason"] = res.get("reason", "")
            if res["status"] == "ok":
                llm_rows = list(res.get("corrections") or [])
                for row in (res.get("unsure") or []):
                    if isinstance(row, dict) and str(row.get("text") or "").strip():
                        report["unverified"].append({
                            "field": str(row.get("field") or ""), "text": str(row.get("text"))[:120],
                            "position": -1, "reason": str(row.get("reason") or "حكم لغوي غير حاسم")[:160],
                        })
        else:
            report["llm"]["status"] = "not_needed"
    else:
        report["llm"]["status"] = "skipped"

    for container, key, field in targets:
        try:
            container[key] = _process_field(str(container[key]), field, report, llm_rows)
        except Exception:  # الفحص اللغوي مش حرج — عمره ما يوقف حزمة
            continue

    # سقف معلوماتي: عدد كبير من التصحيحات = النص محتاج مراجعة بشرية (بس من غير رفض).
    cap = int(config.GRAMMAR_GUARD_MAX_CORRECTIONS)
    if len(report["corrections"]) > cap:
        report["needs_review"] = True
        report["review_reason"] = f"عدد التصحيحات اللغوية كبير ({len(report['corrections'])}) — راجع النص"
    report["ok"] = True
    return report


def check_text(text: str, *, field: str = "text", allow_llm: bool = True) -> tuple[str, dict]:
    """فحص نص واحد — بيرجع (النص بعد التصحيح، تقرير)."""
    report = _new_report()
    if not config.GRAMMAR_GUARD_ENABLED or not isinstance(text, str) or not text.strip():
        report["llm"]["status"] = "disabled" if not config.GRAMMAR_GUARD_ENABLED else "empty"
        return text, report
    llm_rows: list[dict] = []
    if allow_llm:
        res = _llm_review([{"field": field, "text": text[: int(config.GRAMMAR_GUARD_MAX_LLM_CHARS)]}])
        report["llm"]["status"] = res["status"]
        report["llm"]["reason"] = res.get("reason", "")
        if res["status"] == "ok":
            llm_rows = list(res.get("corrections") or [])
            for row in (res.get("unsure") or []):
                if isinstance(row, dict) and str(row.get("text") or "").strip():
                    report["unverified"].append({
                        "field": field, "text": str(row.get("text"))[:120], "position": -1,
                        "reason": str(row.get("reason") or "حكم لغوي غير حاسم")[:160],
                    })
    else:
        report["llm"]["status"] = "skipped"
    fixed = _process_field(text, field, report, llm_rows)
    report["ok"] = True
    return fixed, report


def describe_report(report: dict) -> str:
    """سطر مختصر لتقرير الحزمة/التليجرام."""
    if not isinstance(report, dict) or not report.get("enabled"):
        return "فحص اللغة: متوقف"
    corr = report.get("corrections") or []
    parts = [f"حقول مفحوصة: {report.get('fields_checked', 0)}"]
    if corr:
        samples = "، ".join(f"«{c['before']}» ← «{c['after']}»" for c in corr[:3])
        parts.append(f"تصحيحات: {len(corr)} ({samples})")
    else:
        parts.append("تصحيحات: 0")
    if report.get("unverified"):
        parts.append(f"غير متحقق منه: {len(report['unverified'])}")
    status = (report.get("llm") or {}).get("status", "")
    if status:
        parts.append(f"الحكم اللغوي: {status}")
    return " | ".join(parts)
