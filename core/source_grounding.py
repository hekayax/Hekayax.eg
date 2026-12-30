"""
V4.55 (بند 6): كل ادعاء واقعي لازم مصدر متحقق — بوابة مصدر حقيقية قبل/مع الكتابة.

العيب المرصود (تشغيل حي، 20 ديسمبر 2026): كابشن قال «الألوان الدافئة ترفع الحماس وتجعل الدقائق
تمر ببطء» كأنه حقيقة علمية بلا أي مصدر، وعدّى كـ«صياغة أصلية» لأن مسار «صياغة أصلية» كان
بيعفي الحزمة من بوابة المصدر بالكامل. صاحب المشروع رفض ده: ممنوع ننشر معلومات ممكن تكون غلط.

اللي بيتنفذ هنا:

  (أ) **جلب مصدر حقيقي قبل/مع الكتابة**: بحث في ويكيبيديا (ar/en) + المصادر المجانية المتاحة
      (OpenLibrary للكتب، Crossref للدراسات) واستخراج النص والرابط فعلياً — بلا أي مفتاح مدفوع.

  (ب) **الحزمة تحمل المصدر**: `source_reference` + `source_url` بيتكتبوا في الحزمة، وبيظهروا
      في الكابشن سطر «📚 المصدر: …».

  (ج) **تحقق فعلي إن الادعاء مدعوم بالنص اللي اتجاب**: كلمات الادعاء الأساسية لازم تكون موجودة
      في المصدر (تطابق معنى/مصطلحات مش تطابق حرفي). مش موجود = غير مدعوم.

  (د) **مفيش مصدر يدعم الادعاء**: إعادة توليد واحدة تخلي الجملة تأملية (رأي/ملاحظة) مش ادعاء
      حقيقة. ولو لسه بتدّعي حقيقة بلا مصدر: الحزمة تتوقف للمراجعة اليدوية برسالة واضحة.

  (هـ) **ممنوع المصدر الوهمي**: أي رابط مش بيرجّع محتوى فعلي (فشل/صفحة خطأ/نص قصير) بيترفض.

  (و) **الكلام التأملي والنصيحة والأمثال بيعدي عادي** من غير مصدر — المطلوب بس الادعاءات
      الواقعية: رقم، تاريخ، «العلم بيقول»، «ثبت أن»، نسبة لجهة، أو نتيجة سببية مؤكدة.

  (ز) **قياس الإيجابيات الكاذبة**: `scripts/false_positive_audit_v455.py` بيقيس على نصوص حقيقية
      كام حزمة كانت هتتوقف غلط، والرقم بيتسجل في التقرير.

كل النتائج بتتسجل في الحزمة تحت `source_grounding`، والنداءات كلها بتمشي عبر `config.HTTP_GET`
عشان الاختبارات تقدر تعزلها، وفي وضع الأوفلاين مفيش أي نداء خالص.
"""
from __future__ import annotations

import re
import time

from core import config

WIKIMEDIA_USER_AGENT = (
    f"HekayaX-SourceGrounding/{config.APP_VERSION} (+https://hekayax.studio; hekayax1@gmail.com)"
)

_TASHKEEL_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_SENT_SPLIT_RE = re.compile(r"[.!؟?\n؛]+")
_DIGIT_RE = re.compile(r"[0-9\u0660-\u0669\u06F0-\u06F9]")
_WORD_RE = re.compile(r"[\u0621-\u064A]+")
_URL_RE = re.compile(r"https?://[^\s<>\"'«»،]+")

# ==================== علامات الادعاء الواقعي ====================
# مؤشرات علمية **بصيغة عبارة** مش كلمة سايبة: «أثبت» كلمة عادية في «تبقى أثبت من صوت مرتفع»،
# فالمطابقة على الكلمة لوحدها كانت هتوقف نصاً سليماً (إيجابية كاذبة). الإيجابية الكاذبة أغلى.
_SCIENCE_PATTERNS = (
    r"(الدراسات|الأبحاث|الابحاث|البحوث|دراسة|بحث|باحثون|العلماء|العلم|العلمي|الأرقام|الارقام|البيانات|الإحصاءات|الاحصاءات)\b[^.؟]{0,40}\b(أثبت|اثبت|أكد|اكد|كشف|أظهر|اظهر|تشير|يشير|توصل|توصلت|يقول|بيقول)",
    r"\b(ثبت|أثبتت|اثبتت|مثبت|مؤكد)\s+(أن|ان)\b",
    r"\b(مثبت|مؤكد)\s+(علمياً|علميا)",
    r"\b(وفقاً|وفقا|حسب|طبقاً|طبقا)\s+(ل|لـ)",
    r"\b(إحصائية|احصائية|إحصاء|احصاء|تقرير|منظمة|جامعة|معهد)\b",
    r"(العلم|العلماء)\s+(بيقول|يقول|يثبت|أثبت)",
    r"\b(في المئة|بالمئة|%)\b",
    r"\b(تشير|يشير|تؤكد|يؤكد|تكشف|يكشف|تظهر|يظهر)\s+(الأرقام|الارقام|البيانات|الدراسات|الأبحاث|الابحاث)\b",
)
# أرقام في سياق إنتاج/وصف تقني مش ادعاء عن العالم (مدة، عدد مشاهد، عدد كلمات)
_SPEC_NUMBER_RE = re.compile(r"(ثانية|ثواني|مشهد|مشاهد|كلمة|كلمات|حرف|حروف|سطر|أسطر)")
# رقم لوحده مش ادعاء: لازم يكون رقم **مُدّعى** (نسبة، سنة، كمية مقارنة، أو كمية بوحدة كبرى).
_NUM_CLAIM_RE = re.compile(
    r"(\d+\s*%|\d+\s*(في المئة|بالمئة)"
    r"|\b(1[0-9]{3}|20[0-2][0-9])\b"
    r"|\d+\s*(مليون|مليار|ألف|الف|أضعاف|ضعف|درجة|كيلو|متر|كم|طن)"
    r"|(أكثر|أقل|نحو|حوالي|يزيد|يقل)\s+(من\s+)?\d+)"
)
# V4.70 (عيب ٣): «عام» و«سنة» لوحدهم مش دليل تاريخ — «معرفة عامة» و«الشكل العام» كانوا بيتصنفوا
# ادعاءً تاريخياً بلا سبب. العلامة التاريخية بقت: كلمة سنة/عام + رقم سنة بعدها (أرقام عربية أو هندية)،
# أو «القرن» / «قبل الميلاد» / «بعد الميلاد» / «هجري» / «ميلادي».
DATE_CUES = ("القرن", "قبل الميلاد", "بعد الميلاد", "هجري", "ميلادي")
_YEAR_NUMBER_RE = re.compile(r"(?:^|\s)(?:عام|سنة|سنه)\s*[0-9\u0660-\u0669]{3,4}\b")
# V4.70 (عيب ٣): جملة بتوصف مصدر النص أو نوعه = تحريرية، مش ادعاء واقعي عن العالم.
EDITORIAL_SOURCE_PHRASES = (
    "معرفه عامه", "معرفة عامة", "من التراث", "التراث الشعبي", "من تقليد", "تقليد حكايات",
    "إعادة صياغة", "اعادة صياغه", "صياغة أصلية", "صياغه اصليه", "حكاية شعبية", "حكايه شعبي",
    "فولكلور", "الفولكلور", "مأخوذة عن", "ماخوذه عن", "مقتبسة من فكرة",
)
# النسبة لازم تكون لعلم/جهة مسمّاة بصيغة «قال فلان إن…» — مش أي «قال» في مثل أو حكمة.
# V4.71 (بند ٧): الأسماء المركّبة كانت بتفلت — «قال ابن خلدون إن» و«قال عبد الله بن عمر إن»
# و«قال الإمام الغزالي إن». الحل: بادئة اسم (ابن/بن/أبو/أم/عبد/الإمام/الشيخ…) اختيارية قبل كل كلمة،
# حتى ٣ مقاطع اسم. الأسماء لسه ٣ حروف على الأقل، فـ«قال في كتابه إن» مش هيتحسب نسبة.
_ATTRIBUTION_PARTICLE = r"(?:ابن|بن|أبو|ابو|أبي|ابي|أم|ام|عبد|الإمام|الامام|الشيخ|شيخ)"
_ATTRIBUTION_NAME = r"(?:ال)?[\u0621-\u064A]{3,}"
_ATTRIBUTION_RE = re.compile(
    r"\b(قال|ذكر|أكد|اكد|أشار|اشار|كتب|روى|يروى)\s+"
    r"(?:" + _ATTRIBUTION_PARTICLE + r"\s+)?" + _ATTRIBUTION_NAME
    + r"(?:\s+(?:" + _ATTRIBUTION_PARTICLE + r"\s+)?" + _ATTRIBUTION_NAME + r"){0,2}"
    + r"\s+(إن|ان|أن)\b"
)
# نتيجة سببية مؤكدة: فعل مؤثر + مفعول (وده اللي بيميز «العلم بيقول» عن الحكمة/النصيحة)
CAUSAL_VERBS = (
    "يرفع", "ترفع", "يخفض", "تخفض", "يزيد", "تزيد", "يقلل", "تقلل", "يجعل", "تجعل",
    "يسبب", "تسبب", "يؤدي", "تؤدي", "يحسن", "تحسن", "يضعف", "تضعف", "يؤثر", "تؤثر",
    "يسرع", "تسرع", "يبطئ", "تبطئ", "يحمي", "تحمي", "ينشط", "تنشط", "يثبط", "تثبط",
)
# كلام تأملي/رأي/مثل — مش ادعاء واقعي
REFLECTIVE_CUES = (
    "اظن", "أظن", "في رايي", "في رأيي", "ربما", "لعل", "قد يكون", "قد تكون", "يبدو ان", "يبدو أن",
    "اشعر", "أشعر", "اعتقد", "أعتقد", "المثل", "مثل ", "كما يقال", "يقال", "حكمة", "قاعدة",
)
_REFLECTIVE_RE = re.compile(r"\b(" + "|".join(re.escape(c.strip()) for c in (
    "اظن", "أظن", "في رايي", "في رأيي", "ربما", "لعل", "قد يكون", "قد تكون", "يبدو ان", "يبدو أن",
    "اشعر", "أشعر", "اعتقد", "أعتقد", "المثل", "مثل", "كما يقال", "يقال", "حكمة", "قاعدة",
)) + r")\b")
ADVICE_STARTS = (
    "خذ", "جرّب", "جرب", "لا ت", "لا تن", "ابتسم", "اصمت", "استمع", "توقف", "تذكر", "تذكّر",
    "اعلم", "اختر", "اجعل", "ابدأ", "اكتب", "راجع", "خصص", "تعلم", "تعلّم", "حاول", "كن ",
)
CONDITIONAL_STARTS = ("لو ", "إذا ", "اذا ", "إن ", "ان ", "من ", "عندما ", "حين ")

_STOPWORDS = {
    "في", "من", "على", "عن", "الى", "إلى", "مع", "هذا", "هذه", "ذلك", "التي", "الذي", "الذين",
    "كان", "كانت", "يكون", "تكون", "هو", "هي", "هم", "انت", "أنت", "انا", "أنا", "نحن", "ما",
    "لا", "لم", "لن", "قد", "كل", "بعض", "اي", "أي", "ثم", "لكن", "حتى", "بين", "عند", "بعد",
    "قبل", "اذا", "إذا", "ان", "أن", "إن", "او", "أو", "و", "ف", "ب", "ل", "ك", "انها", "أنها",
    "the", "and", "for", "with", "that", "this", "are", "was", "were", "from", "have", "has",
}


def _norm(text: str) -> str:
    s = _TASHKEEL_RE.sub("", str(text or ""))
    s = re.sub(r"[أإآٱ]", "ا", s)
    s = re.sub(r"[ىي]", "ي", s)
    s = s.replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    s = re.sub(r"[^\w\u0600-\u06FF]+", " ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _content_words(text: str) -> list[str]:
    out = []
    for w in _WORD_RE.findall(_norm(text)):
        if len(w) < 3 or w in _STOPWORDS:
            continue
        if w not in out:
            out.append(w)
    return out


def _sentences(text: str) -> list[str]:
    return [p.strip() for p in _SENT_SPLIT_RE.split(str(text or "")) if len(p.strip()) >= 12]


def _is_advice_or_reflective(sentence: str) -> bool:
    """نصيحة/تأمل/مثل/سؤال — مش ادعاء واقعي (بند و)."""
    s = str(sentence or "").strip()
    if not s:
        return True
    if s.endswith(("؟", "?")):
        return True
    norm = _norm(s)
    if any(norm.startswith(c) for c in ADVICE_STARTS):
        return True
    if _REFLECTIVE_RE.search(norm):
        return True
    # تعريف/حكمة بأسلوب «ليس X بل Y» أو «من يفعل… فهو…» = كلام تأملي مش ادعاء تجريبي
    if norm.startswith(("ليس", "ليست")) or " بل " in f" {norm} ":
        return True
    # V4.70: أي جملة بتوصف مصدر النص/نوعه (معرفة عامة، من التراث، من تقليد، صياغة أصلية، فولكلور)
    # تحريرية — مش ادعاء عن العالم يحتاج مصدراً.
    if any(phrase in norm for phrase in EDITORIAL_SOURCE_PHRASES):
        return True
    # «لو … فاصمت» = نصيحة مشروطة
    if any(norm.startswith(c) for c in CONDITIONAL_STARTS):
        words = norm.split()
        if any(w in ADVICE_STARTS for w in words):
            return True
    return False


def _claim_kind(sentence: str) -> tuple[str, list[str]]:
    """نوع الادعاء الواقعي + الأسباب. سلسلة فاضية = مش ادعاء (تأمل/نصيحة/مثل)."""
    if _is_advice_or_reflective(sentence):
        return "", []
    norm = _norm(sentence)
    reasons: list[str] = []
    science_hit = any(re.search(pat, norm) for pat in _SCIENCE_PATTERNS)
    if _NUM_CLAIM_RE.search(norm) or _NUM_CLAIM_RE.search(sentence):
        # رقم مُدّعى (نسبة/سنة/كمية بوحدة) — ولو وصف تقني (45-60 ثانية / 7 مشاهد) مش ادعاء
        if not (_SPEC_NUMBER_RE.search(norm) and not science_hit):
            reasons.append("رقم")
    if any(c in norm for c in (_norm(c) for c in DATE_CUES)) or _YEAR_NUMBER_RE.search(norm):
        reasons.append("تاريخ")
    if science_hit:
        reasons.append("مؤشر علمي")
    if _ATTRIBUTION_RE.search(norm):
        reasons.append("نسبة لجهة")
    words = norm.split()
    if any(w in CAUSAL_VERBS for w in words):
        reasons.append("نتيجة سببية")
    if not reasons:
        return "", []
    # النتيجة السببية لوحدها بلا أي مؤشر تاني لازم تكون جملة تقريرية عن ظاهرة (مش عن شخص)
    kind = reasons[0]
    if kind == "نتيجة سببية" and len(words) < 4:
        return "", []
    return kind, reasons


def detect_factual_claims(content: dict, *, extra_texts: list[str] | None = None) -> list[dict]:
    """كل الادعاءات الواقعية في الحزمة (رقم/تاريخ/علم/نسبة/نتيجة سببية) بعد استثناء التأمل والنصيحة."""
    claims: list[dict] = []
    seen: set[str] = set()

    def _add(text: str, field: str):
        for sent in _sentences(text):
            # شيل لافتات بنية الكابشن («• الفكرة:» / «• الدليل والمصدر:») — الادعاء نفسه مش اللافتة
            sent = re.sub(r"^[\s•\-*✨🎬📚🖼️📖✍️💬]*(?:الفكرة|الدليل والمصدر|التطبيق العملي)\s*:\s*", "", sent).strip()
            if not sent:
                continue
            kind, reasons = _claim_kind(sent)
            if not kind:
                continue
            key = _norm(sent)
            if not key or key in seen:
                continue
            seen.add(key)
            claims.append({"text": sent[:300], "field": field, "kind": kind, "reasons": reasons})

    if isinstance(content, dict):
        for key in ("title", "core_concept", "quote", "reflection", "caption", "post_body",
                    "cover_hook", "cover_subtitle", "closing_takeaway", "body_excerpt"):
            if isinstance(content.get(key), str):
                _add(content[key], key)
        for sl in (content.get("slides") or []):
            if isinstance(sl, dict):
                _add(str(sl.get("heading") or ""), "slides.heading")
                _add(str(sl.get("body") or ""), "slides.body")
            elif isinstance(sl, str):
                _add(sl, "slides")
        for sc in (content.get("scenes") or []):
            if isinstance(sc, dict):
                _add(str(sc.get("narration") or ""), "scenes.narration")
    for txt in (extra_texts or []):
        _add(str(txt or ""), "editorial_review")
    return claims[:8]


# ==================== جلب المصادر (شبكة حقيقية مجانية) ====================
def _http_json(url: str, params: dict, *, timeout: float = 8.0) -> dict:
    r = config.HTTP_GET.get(url, params=params, headers={"User-Agent": WIKIMEDIA_USER_AGENT}, timeout=timeout)
    if not getattr(r, "ok", False):
        raise RuntimeError(f"HTTP {getattr(r, 'status_code', '?')} لـ{url}")
    return r.json() or {}


def _wikipedia_search(query: str, lang: str = "ar", *, limit: int = 2) -> list[dict]:
    data = _http_json(f"https://{lang}.wikipedia.org/w/api.php", {
        "action": "query", "list": "search", "srsearch": query[:160], "srlimit": limit, "format": "json",
    })
    hits = ((data.get("query") or {}).get("search") or [])
    out = []
    for h in hits:
        title = str(h.get("title") or "").strip()
        if not title:
            continue
        extract = ""
        try:
            d2 = _http_json(f"https://{lang}.wikipedia.org/w/api.php", {
                "action": "query", "prop": "extracts", "exintro": "1", "explaintext": "1",
                "titles": title, "format": "json",
            }, timeout=7.0)
            for pg in ((d2.get("query") or {}).get("pages") or {}).values():
                if isinstance(pg, dict) and pg.get("extract"):
                    extract = str(pg["extract"])
                    break
        except Exception:
            extract = ""
        text = extract or re.sub(r"(?s)<[^>]+>", " ", str(h.get("snippet") or ""))
        out.append({
            "provider": f"wikipedia_{lang}",
            "title": title,
            "url": f"https://{lang}.wikipedia.org/wiki/{title.replace(' ', '_')}",
            "text": text,
        })
    return out


def _book_or_study_sources(claim: str) -> list[dict]:
    """كتب ودراسات عبر نفس المزوّدين المجانيين الموجودين في المشروع (OpenLibrary/Crossref)."""
    norm = _norm(claim)
    out: list[dict] = []
    try:
        from core import brain  # lazy: brain بيستورد الوحدة دي
        if any(k in norm for k in ("كتاب", "مؤلف", "ديوان", "رواية")):
            out.extend(brain._query_openlibrary_source(claim))
        if any(k in norm for k in ("دراسه", "دراسة", "جامعه", "جامعة", "مجله", "مجلة", "بحث")):
            out.extend(brain._query_crossref_source(claim))
    except Exception:
        pass
    return out


def fetch_sources_for_claim(claim: str, *, max_docs: int = 6) -> tuple[list[dict], int]:
    """
    بيجيب مستندات حقيقية للادعاء. بيرجع (docs, network_errors).
    كل مستند لازم يكون فيه نص فعلي (بند هـ) — النص الفاضي/القصير بيترفض.
    """
    words = _content_words(claim)
    query = " ".join(words[:7])
    docs: list[dict] = []
    errors = 0
    if not query:
        return [], 0
    for lang in ("ar", "en"):
        try:
            docs.extend(_wikipedia_search(query, lang))
        except Exception:
            errors += 1
    try:
        docs.extend(_book_or_study_sources(claim))
    except Exception:
        errors += 1
    clean: list[dict] = []
    for d in docs:
        text = str(d.get("text") or "").strip()
        url = str(d.get("url") or "").strip()
        if not url or not url.startswith("http"):
            continue
        if len(text) < 200:
            continue
        clean.append({**d, "text": text[:6000]})
        if len(clean) >= max_docs:
            break
    return clean, errors


def claim_support_score(claim: str, source_text: str) -> dict:
    """
    (ج) هل النص المرجعي بيدعم الادعاء؟ مطابقة معنى/مصطلحات مش حرفية:
    نسبة كلمات الادعاء الأساسية اللي موجودة في المصدر + شرط إن رقم الادعاء (لو فيه) موجود.
    """
    claim_words = _content_words(claim)
    if not claim_words:
        return {"supported": False, "score": 0.0, "matched": [], "reason": "الادعاء بلا كلمات أساسية"}
    src_norm = _norm(source_text)
    src_words = set(_WORD_RE.findall(src_norm))
    matched = [w for w in claim_words if w in src_words]
    score = len(matched) / float(len(claim_words))
    claim_nums = set(_DIGIT_RE.findall(claim))
    nums_ok = True
    if claim_nums:
        src_nums = set(_DIGIT_RE.findall(source_text))
        nums_ok = claim_nums.issubset(src_nums)
    supported = score >= float(config.SOURCE_GROUNDING_MIN_SUPPORT) and len(matched) >= 2 and nums_ok
    reason = (
        f"تطابق {len(matched)}/{len(claim_words)} من كلمات الادعاء"
        + ("" if nums_ok else " — الأرقام مش موجودة في المصدر")
    )
    return {"supported": supported, "score": round(score, 3), "matched": matched[:12], "reason": reason}


def _source_label(doc: dict) -> str:
    provider = str(doc.get("provider") or "")
    title = str(doc.get("title") or "").strip()
    if provider.startswith("wikipedia_ar"):
        return f"{title} — ويكيبيديا العربية"
    if provider.startswith("wikipedia_en"):
        return f"{title} — Wikipedia (EN)"
    if provider == "openlibrary":
        return f"{title} — OpenLibrary"
    if provider == "crossref":
        return f"{title} — Crossref"
    return title or provider


SOURCE_LINE_PREFIX = "📚 المصدر:"

# V4.78 (بند ٩٣): عبدالله رفض «صياغة أصلية» كمصدر. المصدر إما اسم حقيقي أو **فاضي**،
# والفاضي معناه: مفيش سطر مصدر خالص في الكابشن ولا المعاينة (ولا أي بديل مكانه).
SOURCE_PLACEHOLDERS = ("صياغة أصلية", "بدون مصدر", "بلا مصدر", "غير محدد", "مصدر غير معروف")


def is_placeholder_source(value) -> bool:
    """هل النص ده مجرد علامة «مفيش مصدر» بدل اسم مصدر حقيقي؟"""
    text = str(value or "").strip()
    if not text:
        return True
    return any(text.startswith(p) or p in text for p in SOURCE_PLACEHOLDERS)


def attach_source_to_caption(content: dict) -> bool:
    """(ب) المصدر بيظهر في الكابشن — سطر واحد، بلا تكرار، وبلا كسر قالب الكابشن."""
    if not isinstance(content, dict):
        return False
    ref = str(content.get("source_reference") or "").strip()
    url = str(content.get("source_url") or "").strip()
    caption = str(content.get("caption") or "")
    if not ref or not caption or is_placeholder_source(ref):
        # V4.78 (بند ٩٣): مصدر فاضي/علامة = مفيش سطر مصدر خالص.
        return False
    if SOURCE_LINE_PREFIX in caption:
        return False
    line = f"{SOURCE_LINE_PREFIX} {ref}" + (f"\n{url}" if url else "")
    # بعد سطر «الدليل والمصدر» لو موجود، وإلا قبل الهاشتاجات
    marker = "• الدليل والمصدر:"
    if marker in caption:
        idx = caption.index(marker)
        end = caption.find("\n", idx)
        end = len(caption) if end == -1 else end
        content["caption"] = caption[:end] + "\n" + line + caption[end:]
    else:
        parts = caption.split("\n\n")
        if parts and parts[-1].strip().startswith("#"):
            content["caption"] = "\n\n".join(parts[:-1] + [line, parts[-1]])
        else:
            content["caption"] = caption.rstrip() + "\n\n" + line
    return True


# ==================== البوابة ====================
# ==================== V4.73 (بند ٢): البوابتان لازم يتفقوا ====================
# العيب المرصود (حزمة 9cd8e0e3): بوابة التحقق قالت «المرجع موجود: نعم | يُسند الادعاء: نعم» و«صيغة
# تحريرية داخلية لا تتطلب مرجعاً خارجياً»، وفي نفس الرسالة بوابة المصدر قالت «ادعاء واقعي بلا مصدر
# متحقق — محتاج مراجعة يدوية» ووقفت النشر. السبب: بوابة المصدر كانت بتشتغل **قبل** بوابة التحقق،
# فمكانش عندها `source_verification` وتعاملت مع النص الداخلي كأنه ادعاء بلا مصدر.
# الحل: تصنيف واحد مشترك للمصدر الداخلي + قرار مراجعة واحد تستخدمه كل البوابات.
INTERNAL_EDITORIAL_MARKERS = (
    "بيان التأسيس", "تعليق المتابع", "أرشيف حكاية", "أرشيف حكاية وفكرة", "صياغة أصلية",
)


def is_internal_editorial_source(text) -> bool:
    """هل ده مصدر تحريري داخلي (بيان التأسيس/صياغة أصلية/أرشيف حكاية)؟ — تصنيف واحد للبوابتين."""
    src = str(text or "")
    return bool(src.strip()) and any(k in src for k in INTERNAL_EDITORIAL_MARKERS)


def grounding_review_needed(content: dict) -> bool:
    """V4.73 (بند ٢): هل الحزمة محتاجة مراجعة يدوية بسبب بوابة المصدر؟

    مفيش مراجعة لو: التحقق صنّفها تحريري داخلي، أو المرجع موجود **وبيُسند** الادعاء، أو بوابة
    المصدر نفسها قبلت الحزمة (تحريري داخلي/مفيش ادعاء/متحقق). غير كده، القرار بيرجع لفلاج
    `source_grounding_manual_review` اللي الحزمة شايلاه.
    """
    if not isinstance(content, dict):
        return False
    sv = content.get("source_verification") if isinstance(content.get("source_verification"), dict) else {}
    if str(sv.get("status") or "") in ("editorial_internal", "advice_only_no_claim"):
        return False
    if bool(sv.get("source_exists")) and bool(sv.get("claim_supported")):
        return False
    ground = content.get("source_grounding") if isinstance(content.get("source_grounding"), dict) else {}
    if str(ground.get("status") or "") in ("editorial_internal", "no_factual_claim", "verified"):
        return False
    return bool(content.get("source_grounding_manual_review"))


def ground_content(content: dict, *, allow_network: bool | None = None, extra_claims: list[str] | None = None) -> dict:
    """
    البوابة الكاملة. بترجع تقرير وبتعدّل الحزمة في مكانها لو لقيت مصدراً حقيقياً يدعم الادعاء.
    status:
      no_factual_claim | verified | unsupported | network_error | offline | disabled | skipped
    """
    report = {
        "status": "skipped", "checked": False, "claims": [], "supported": [], "unsupported": [],
        "source_reference": "", "source_url": "", "provider": "", "network_errors": 0,
        "reason": "", "at": int(time.time()),
        # V4.73 (بند ٢): القبول صريح في التقرير — «مقبول» وسببه، مش مجرد غياب رسالة رفض.
        "accepted": False, "review_required": False, "accepted_reason": "",
    }
    if not isinstance(content, dict):
        return report
    if not config.SOURCE_GROUNDING_ENABLED:
        report.update(status="disabled", reason="SOURCE_GROUNDING_ENABLED=false")
        return report
    # مسودة الاختبار المحلي المعزول (offline fixture) مش بتتنشر — مفيش بوابة مصدر عليها.
    if str(content.get("evo_tag") or "") == "local_test_fixture":
        report.update(status="local_fixture_skipped", checked=False,
                      reason="مسودة اختبار محلي معزولة — مش بتتنشر.")
        content["source_grounding"] = report
        return report
    # V4.70 (توحيد البوابتين): لو بوابة التحقق من المصدر قالت «تحريري داخلي» (بيان التأسيس/صياغة أصلية/
    # أرشيف حكاية)، يبقى مفيش مصدر خارجي مطلوب — وممنوع نضيف فلاج «ادعاء واقعي بلا مصدر» على نفس الحزمة.
    _sv = content.get("source_verification") if isinstance(content.get("source_verification"), dict) else {}
    # V4.73 (بند ٢): التصنيف جاي من بوابة التحقق نفسها (مصدر واحد للحقيقة) — مش تخمين من نص المصدر،
    # عشان الحزمة اللي فيها ادعاء واقعي حقيقي تفضل محتاجة مصدر حتى لو مكتوب «صياغة أصلية».
    _internal_ed = str(_sv.get("status") or "") in ("editorial_internal", "advice_only_no_claim")
    claims = detect_factual_claims(content, extra_texts=extra_claims)
    # V4.73 (بند ٢): التصنيف التحريري الداخلي بيعفي من المصدر الخارجي **لما مفيش ادعاء واقعي**.
    # لو فيه ادعاء واقعي، الفحص بيكمل عادي (المصدر بيتجاب ويتحقق) — التصنيف مش تصريح بلا مصدر.
    if _internal_ed and not claims:
        report.update(
            status="editorial_internal", checked=False, accepted=True, review_required=False,
            accepted_reason="مقبول — صيغة تحريرية داخلية لا تتطلب مرجعاً خارجياً (البوابتان متسقتان).",
            reason="تحريري داخلي (بيان التأسيس/صياغة أصلية/أرشيف حكاية) — مفيش مصدر خارجي مطلوب.",
        )
        content["source_grounding"] = report
        content["source_grounding_accepted_reason"] = report["accepted_reason"]
        return report
    report["claims"] = claims
    if not claims:
        report.update(status="no_factual_claim", checked=True, accepted=True, review_required=False,
                      accepted_reason="مقبول — مفيش ادعاء واقعي محتاج مصدر.",
                      reason="مفيش ادعاء واقعي في الحزمة (تأمل/نصيحة/مثل) — مفيش حاجة تحتاج مصدر.")
        content["source_grounding"] = report
        return report
    if config.offline_mode():
        report.update(status="offline", reason="وضع أوفلاين/اختبار محلي — ممنوع أي نداء شبكة.")
        content["source_grounding"] = report
        return report
    if allow_network is False:
        report.update(status="skipped", reason="allow_network=False")
        content["source_grounding"] = report
        return report

    existing_url = str(content.get("source_url") or "").strip()
    existing_ref = str(content.get("source_reference") or "").strip()
    docs: list[dict] = []
    network_errors = 0

    # 1) لو الحزمة عندها رابط مصدر متحقق، بيتفحص الأول
    if existing_url and _URL_RE.match(existing_url):
        try:
            r = config.HTTP_GET.get(existing_url, headers={"User-Agent": WIKIMEDIA_USER_AGENT}, timeout=8)
            if getattr(r, "ok", False):
                txt = re.sub(r"(?s)<[^>]+>", " ", str(getattr(r, "text", "") or ""))
                if len(txt.strip()) >= 200:
                    docs.append({"provider": "declared_url", "title": existing_ref, "url": existing_url, "text": txt[:6000]})
                else:
                    network_errors += 1
            else:
                network_errors += 1
        except Exception:
            network_errors += 1

    # 2) بحث حقيقي عن مصدر لكل ادعاء (أول 3 ادعاءات)
    for claim in claims[:3]:
        if docs:
            break
        found, errs = fetch_sources_for_claim(claim["text"])
        network_errors += errs
        docs.extend(found)
    report["network_errors"] = network_errors

    if not docs:
        status = "network_error" if network_errors else "unsupported"
        report.update(
            status=status, checked=True, accepted=False, review_required=True,
            reason=("تعذر جلب أي مصدر حقيقي (الشبكة/الخدمة) — الادعاء غير مدعوم." if network_errors
                    else "مفيش مصدر حقيقي بيدعم الادعاء الواقعي ده."),
        )
        content["source_grounding"] = report
        return report

    # 3) التحقق الفعلي: كل ادعاء لازم يتسند من نفس المصدر
    best = None
    for claim in claims:
        best_doc, best_score = None, 0.0
        for doc in docs:
            sup = claim_support_score(claim["text"], doc["text"])
            if sup["supported"] and sup["score"] > best_score:
                best_doc, best_score = doc, sup["score"]
        if best_doc is None:
            report["unsupported"].append({"claim": claim["text"], "kind": claim["kind"], "reason": "مفيش مصدر بيسند الادعاء"})
        else:
            report["supported"].append({
                "claim": claim["text"], "kind": claim["kind"], "provider": best_doc.get("provider", ""),
                "url": best_doc.get("url", ""), "title": best_doc.get("title", ""), "score": best_score,
            })
            if best is None:
                best = best_doc

    if report["unsupported"]:
        report.update(
            status="unsupported", checked=True, accepted=False, review_required=True,
            reason=f"ادعاء واقعي غير مدعوم بمصدر حقيقي ({len(report['unsupported'])} ادعاء): "
                   f"«{report['unsupported'][0]['claim'][:80]}»",
        )
        content["source_grounding"] = report
        return report

    label = _source_label(best)
    content["source_reference"] = label
    content["source_url"] = str(best.get("url") or "")
    attach_source_to_caption(content)
    report.update(
        status="verified", checked=True, accepted=True, review_required=False,
        accepted_reason=f"مقبول — الادعاء مدعوم بمصدر حقيقي ({best.get('provider')}).",
        source_reference=label, source_url=content["source_url"],
        provider=str(best.get("provider") or ""),
        reason=f"الادعاء مدعوم بنص مصدر حقيقي ({best.get('provider')}) — الرابط والنص اتجلبوا فعلاً.",
    )
    content["source_grounding"] = report
    return report


def describe_for_report(report: dict) -> str:
    """سطر مختصر لتقرير الحزمة/التليجرام."""
    if not isinstance(report, dict):
        return "🔎 المصدر: لا يوجد تقرير"
    status = report.get("status")
    label = {
        "no_factual_claim": "مفيش ادعاء واقعي (تأمل/نصيحة) — مش محتاج مصدر",
        "verified": "ادعاء متحقق من مصدر حقيقي",
        "unsupported": "ادعاء غير مدعوم بمصدر — محتاج مراجعة/إعادة صياغة",
        "network_error": "تعذر جلب مصدر (شبكة) — الادعاء غير مدعوم",
        "offline": "أوفلاين — البوابة متخطاة",
        "disabled": "البوابة مقفولة في الإعدادات",
        "skipped": "متخطاة",
        "editorial_internal": "مقبول — صيغة تحريرية داخلية لا تتطلب مرجعاً خارجياً",
    }.get(status, str(status or ""))
    parts = [f"🔎 المصدر: {label}"]
    if report.get("source_reference"):
        parts.append(f"المصدر: {report['source_reference']}")
    if report.get("source_url"):
        parts.append(f"الرابط: {report['source_url']}")
    if report.get("claims"):
        parts.append(f"ادعاءات: {len(report['claims'])}")
    return " | ".join(parts)
