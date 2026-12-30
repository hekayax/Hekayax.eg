import json
import re
import time

from core.config import SAFETY_LOG_FILE
from core.memory import atomic_write_text, log_warning

SOFT_LEXICON = [
    ("ابن الكلب", "غير المحترم", "phrase"),
    ("يا كلب", "يا هذا", "phrase"),
    ("يا حمار", "يا متسرع", "phrase"),
    ("يا حيوان", "يا عديم الذوق", "phrase"),
    ("يا حقير", "يا أناني", "phrase"),
    ("يا واطي", "يا متكبر", "phrase"),
    ("يا زبالة", "يا عديم الاحترام", "phrase"),
    ("يا غبي", "يا متسرع", "phrase"),
    ("غباءات", "تسرعات", "noun_fixed"),
    ("غباء", "تسرع", "noun_fixed"),
    ("أغبياء", "سُذّج", "noun_fixed"),
    ("اغبياء", "سُذّج", "noun_fixed"),
    ("غبي", "متسرع", "adj"),
    ("حمقاء", "متسرعة", "noun_fixed"),
    ("حمقى", "جُهلاء", "noun_fixed"),
    ("أحمق", "متسرع", "adj"),
    ("احمق", "متسرع", "adj"),
    ("سفالة", "رداءة", "noun_fixed"),
    ("وقاحة", "فظاظة", "noun_fixed"),
    ("نذالة", "أنانية", "noun_fixed"),
    ("زبالة", "مهزلة", "noun_fixed"),
    ("تافهة", "بسيطة", "noun_fixed"),
    ("تافه", "بسيط", "adj"),
    ("حقير", "أناني", "adj"),
    ("واطي", "متكبر", "adj"),
    ("ملعون", "مؤسف", "adj"),
    ("يلعن", "يُغضب", "verb_pres"),
    ("وسخ", "سيئ", "adj"),
    ("قذر", "رديء", "adj"),
    ("غث", "رديء", "adj"),
    ("سافل", "دنيء", "adj"),
    ("وقح", "فظّ", "adj"),
    ("خسيس", "أناني", "adj"),
    ("نذل", "متنكّر للمعروف", "noun_fixed"),
    ("مغفل", "متسرع", "adj"),
]

RISK_LEXICON = [
    ("اقتل نفسك", "لا تستسلم لليأس", "phrase"),
    ("دماء غزيرة", "جرح عميق", "phrase"),
    ("اكتئاب حاد", "ثقل نفسي", "phrase"),
    ("أمراض نفسية خطيرة", "ضغوط نفسية", "phrase"),
    ("انتحار", "ضيق شديد", "noun_fixed"),
    ("ينتحر", "يفقد الأمل", "verb_pres"),
    ("اقتل", "تجاوز", "verb_pres"),
    ("يقتل", "يُنهي", "verb_pres"),
    ("تقتل", "تُنهي", "verb_pres"),
    ("نقتل", "نُنهي", "verb_pres"),
    ("قتلة", "جناة", "noun_fixed"),
    ("قتيل", "فقيد", "noun_victim"),
    ("مقتل", "مصرع", "noun_fixed"),
    ("قتل", "أنهى", "verb_past_qatl"),
    ("يذبح", "يؤذي", "verb_pres"),
    ("تذبح", "تؤذي", "verb_pres"),
    ("مذبحة", "مأساة", "noun_fixed"),
    ("مخدرات", "عادات مدمرة", "noun_fixed"),
    ("إرهاب", "تطرف", "noun_fixed"),
]

SOFT_WORD_REPLACEMENTS = {k: v for k, v, _ in SOFT_LEXICON}
MONETIZATION_RISK_REPLACEMENTS = {k: v for k, v, _ in RISK_LEXICON}

_TASHKEEL = r"[\u064B-\u065F\u0670]*"
_AR_BOUNDARY_L = r"(?<![\u0600-\u06FF\w])"
_AR_BOUNDARY_R = r"(?![\u0600-\u06FF\w])"
_AR_LETTERS_RE = r"[\u0621-\u064A\u0671-\u06D3\u064B-\u065F\u0670]+"

_AR_PREFIX = (
    rf"((?:(?:[وفبك]{_TASHKEEL}){{0,3}}(?:ال{_TASHKEEL}|ل{_TASHKEEL}ل{_TASHKEEL})"
    rf"|(?:[وف]{_TASHKEEL})?(?:[بلك]{_TASHKEEL})"
    rf"|(?:[وف]{_TASHKEEL}))?)"
)

_AR_SUFFIX_ADJ = rf"((?:ي{_TASHKEEL}ن|و{_TASHKEEL}ن|ا{_TASHKEEL}ت|ا{_TASHKEEL}ن|ة{_TASHKEEL}|ا{_TASHKEEL}){_TASHKEEL})?"
_AR_SUFFIX_VERB_PRES = rf"((?:و{_TASHKEEL}ن|ي{_TASHKEEL}ن|ا{_TASHKEEL}ن|و{_TASHKEEL}ا){_TASHKEEL})?"
_AR_SUFFIX_VERB_PAST = rf"((?:و{_TASHKEEL}ا|ت|ا|ى){_TASHKEEL})?"

_MASDAR_GOVERNORS = {
    "نمنع", "تمنع", "يمنع", "امنع", "منع", "تجنب", "نتجنب", "يتجنب", "ضد", "جريمة", "فكرة",
    "حول", "عن", "في", "من", "على", "إلى", "الى", "بدون", "دون", "بسبب", "هدف", "أوقف", "وقف",
    "إنهاء", "انهاء", "عادة", "خطر", "ظاهرة", "معنى", "طريقة", "أساليب", "اساليب", "حكم",
}
_TIME_OBJECTS = {"الوقت", "وقتك", "وقته", "وقتها", "وقتي", "وقتنا", "أوقاتنا", "الزمن", "العمر", "الفراغ", "ساعات"}


def _strip_tashkeel(s: str) -> str:
    return re.sub(r"[\u064B-\u065F\u0670]", "", s or "")


def _diacritic_insensitive_pattern(phrase: str) -> str:
    return "".join(r"\s+" if ch.isspace() else re.escape(ch) + _TASHKEEL for ch in phrase)


def _prev_word(text: str, pos: int) -> str:
    before = text[:pos].rstrip()
    m = re.search(rf"({_AR_LETTERS_RE})$", before)
    return _strip_tashkeel(m.group(1)) if m else ""


def _next_word(text: str, pos: int) -> str:
    after = text[pos:].lstrip()
    m = re.match(rf"({_AR_LETTERS_RE})", after)
    return _strip_tashkeel(m.group(1)) if m else ""


def _inflect_replacement(
    base: str,
    pref: str,
    suff: str,
    kind: str,
    matched_full: str,
    full_text: str,
    match_start: int,
    match_end: int,
    review_flags: list[str],
) -> str:
    p = _strip_tashkeel(pref or "")
    raw_s = suff or ""
    s = _strip_tashkeel(raw_s)
    has_fath_tanween = "\u064B" in (matched_full[-4:] if matched_full else raw_s)

    if kind in ("phrase", "noun_fixed"):
        return p + base

    if kind == "noun_victim":
        if not s:
            return p + base
        if s == "ا":
            return p + base + ("اً" if has_fath_tanween else "ا")
        return p + base + s

    if kind == "adj":
        if not s:
            return p + base
        stem = base
        if stem.endswith("ء") and len(stem) >= 2 and stem[-2] == "ي":
            stem = stem[:-1] + "ئ"
        elif stem.endswith("ى"):
            stem = stem[:-1] + "ي"
        if s == "ا":
            return p + stem + ("اً" if has_fath_tanween else "ا")
        return p + stem + s

    if kind == "verb_pres":
        if not s or " " in base:
            return p + base
        if base.endswith("ي"):
            if s in ("ون", "ين", "وا"):
                return p + base[:-1] + s
            if s == "ان":
                return p + base + "ان"
        return p + base + s

    if kind == "verb_past_qatl":
        if s == "ى":
            return p + "ضحايا"

        prev_w = _prev_word(full_text, match_start)
        next_w = _next_word(full_text, match_end)
        is_time_idiom = next_w in _TIME_OBJECTS

        if "ال" in p or "لل" in p or any(ch in p for ch in ("ب", "ل", "ك")):
            return p + ("إهدار" if is_time_idiom else "إيذاء")

        if s == "وا":
            return p + ("أهدروا" if is_time_idiom else "أنهوا")

        if s == "ا":
            return p + ("أهدرا" if is_time_idiom else "أنهيا")

        if s == "ت":
            has_damma = "\u064F" in raw_s
            has_fatha = "\u064E" in raw_s
            has_kasra = "\u0650" in raw_s
            has_sukun = "\u0652" in raw_s
            stem_verb = "أهدر" if is_time_idiom else "أنهي"
            stem_3f = "أهدرت" if is_time_idiom else "أنهت"

            if has_damma or prev_w in ("انا", "أنا"):
                return p + stem_verb + "تُ"
            if has_fatha or prev_w in ("انت", "أنت"):
                return p + stem_verb + "تَ"
            if has_kasra:
                return p + stem_verb + "تِ"
            if has_sukun or prev_w == "هي":
                return p + stem_3f + ("ْ" if has_sukun else "")

            review_flags.append("review_required:ambiguous:قتلت")
            return matched_full

        if not s:
            if prev_w in _MASDAR_GOVERNORS:
                return p + ("إهدار" if is_time_idiom else "إيذاء")
            if prev_w == "هو":
                return p + ("أهدر" if is_time_idiom else "أنهى")
            if not prev_w and next_w:
                return p + ("أهدر" if is_time_idiom else "أنهى")
            review_flags.append("review_required:ambiguous:قتل")
            return matched_full

    return p + base + s


def _compile_ar_lexicon(entries: list[tuple[str, str, str]]) -> list[tuple[str, str, str, re.Pattern]]:
    compiled = []
    for bad, good, kind in sorted(entries, key=lambda x: len(x[0]), reverse=True):
        body = _diacritic_insensitive_pattern(bad)
        if kind == "phrase":
            pref = f"([وف]{_TASHKEEL})?"
            suff = "()"
        elif kind in ("adj", "noun_victim"):
            pref = _AR_PREFIX
            suff = _AR_SUFFIX_ADJ
        elif kind == "verb_pres":
            pref = f"((?:[وف]{_TASHKEEL})?)"
            suff = _AR_SUFFIX_VERB_PRES
        elif kind == "verb_past_qatl":
            pref = _AR_PREFIX
            suff = _AR_SUFFIX_VERB_PAST
        else:
            pref = _AR_PREFIX
            suff = "()"
        pat = re.compile(f"{_AR_BOUNDARY_L}{pref}{body}{suff}{_AR_BOUNDARY_R}")
        compiled.append((bad, good, kind, pat))
    return compiled


_SOFT_WORD_COMPILED = _compile_ar_lexicon(SOFT_LEXICON)
_RISK_WORD_COMPILED = _compile_ar_lexicon(RISK_LEXICON)

ENGAGEMENT_BAIT_PATTERNS = [
    (r"(?:اضغط|اعمل|حط)\s+(?:لايك|إعجاب|اعجاب)[^\n.،؛؟!]*", "شاركنا رأيك في التعليقات"),
    (r"لا\s+تنس(?:ى)?\s+(?:اللايك|الإعجاب|الشير|المشاركة|المتابعة)[^\n.،؛؟!]*", "ما رأيك في هذه الفكرة؟"),
    (r"اعمل\s+(?:منشن|تاغ|تاج)\s+لصديق(?:ك)?[^\n.،؛؟!]*", "من أول شخص خطر ببالك عند قراءة هذا؟"),
    (r"شارك\s+(?:المنشور|الفيديو)\s+مع\s+\d+\s+أشخاص[^\n.،؛؟!]*", "أخبرنا بتجربتك في التعليقات"),
    (r"(?:اكتب|اكتبوا|اكتبي|قول|قولوا|علق|علقوا|رد|ردوا)\s+(?:بـ?\s*)?(?:كلمة\s+)?(?:«)?(?:تم|آمين|امين|نعم|لا|صح|حصل|استمر|الجزء\s+الثاني)(?:»)?(?=$|[\s.،؛؟!])[^\n.،؛؟!]*", "ما رأيك أنت؟"),
    (r"(?:اكتب|اكتبوا|اكتبي|علق|علقوا)\s+كلمة\s+\S+[^\n.،؛؟!]*", "شاركنا رأيك في التعليقات"),
    (r"تابع(?:نا|ني)\s+للمزيد[^\n.،؛؟!]*", "احفظ الفكرة للرجوع إليها لاحقاً"),
    (r"لو\s+أعجبك\s+(?:الفيديو|المنشور)\s+اضغط[^\n.،؛؟!]*", "أخبرنا بأكثر نقطة لامستك"),
]


def has_ambiguous_review_flags(flags: list[str] | None) -> bool:
    return any(str(f).startswith("review_required:") for f in (flags or []))


def log_safety_events(flags: list[str], context_title: str = ""):
    if not flags:
        return
    try:
        items = json.loads(SAFETY_LOG_FILE.read_text(encoding="utf-8")) if SAFETY_LOG_FILE.exists() else []
        if not isinstance(items, list):
            items = []
    except Exception as exc:
        log_warning("safety", "read safety_log.json", exc)
        items = []
    items.append({"ts": int(time.time()), "title": (context_title or "")[:100], "flags": sorted(set(flags))})
    atomic_write_text(SAFETY_LOG_FILE, json.dumps(items[-250:], ensure_ascii=False, indent=2) + "\n")


def clean_monetization_safe_arabic(text: str) -> tuple[str, list[str]]:
    flags: list[str] = []
    cleaned = (text or "").strip()
    cleaned = cleaned.replace('"', "").replace("“", "«").replace("”", "»")

    for bad, good, kind, pat in _SOFT_WORD_COMPILED:
        if pat.search(cleaned):
            cur_txt = cleaned
            cleaned = pat.sub(
                lambda m, _g=good, _k=kind, _t=cur_txt: _inflect_replacement(_g, m.group(1), m.group(2), _k, m.group(0), _t, m.start(), m.end(), flags),
                cleaned,
            )
            flags.append(f"word:{bad}")

    for risk, safe, kind, pat in _RISK_WORD_COMPILED:
        if pat.search(cleaned):
            cur_txt = cleaned
            review_before = len(flags)
            new_cleaned = pat.sub(
                lambda m, _s=safe, _k=kind, _t=cur_txt: _inflect_replacement(_s, m.group(1), m.group(2), _k, m.group(0), _t, m.start(), m.end(), flags),
                cleaned,
            )
            if new_cleaned != cleaned:
                flags.append(f"policy:{risk}")
            elif len(flags) == review_before:
                flags.append(f"policy:{risk}")
            cleaned = new_cleaned

    for pat, replacement in ENGAGEMENT_BAIT_PATTERNS:
        if re.search(pat, cleaned):
            cleaned = re.sub(pat, replacement, cleaned)
            flags.append("engagement_bait")

    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, sorted(set(flags))


def tidy_line_spacing(text: str) -> str:
    """V4.78 (بند ١٤١): بعد شيل أي إيموجي/رمز بتفضل مسافة بادئة — بنشيلها من أول كل سطر،
    والمسافات المزدوجة بتتوحّد، والسطور الفاضية الزيادة بتتشال."""
    out: list[str] = []
    for ln in str(text or "").splitlines():
        ln = re.sub(r"[ \t]{2,}", " ", ln).strip()
        if ln or (out and out[-1]):
            out.append(ln)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out).strip("\n")


SFX_CATALOG = {
    "none": {"label_ar": "بدون مؤثر", "type": "none", "gain_db": -99.0},
    "page_turn": {"label_ar": "تقليب صفحة هادئ", "type": "oneshot", "gain_db": -16.5},
    "car_interior": {"label_ar": "صوت طريق/سيارة هادئ", "type": "ambient", "gain_db": -23.0},
    "rain": {"label_ar": "صوت مطر خفيف", "type": "ambient", "gain_db": -23.5},
    "wind": {"label_ar": "نسيم هواء خارجي", "type": "ambient", "gain_db": -24.5},
    "door_knock": {"label_ar": "طرق خفيف على الباب", "type": "oneshot", "gain_db": -15.0},
    "paper_rustle": {"label_ar": "حفيف أوراق/مظروف", "type": "oneshot", "gain_db": -16.5},
    "phone_vibrate": {"label_ar": "اهتزاز هاتف", "type": "oneshot", "gain_db": -17.0},
    "footsteps": {"label_ar": "خطوات هادئة", "type": "oneshot", "gain_db": -17.0},
    "clock_tick": {"label_ar": "دقات ساعة خفيفة", "type": "ambient", "gain_db": -17.0},
    "heartbeat": {"label_ar": "نبض توتر خفيف", "type": "ambient", "gain_db": -17.5},
}

INDOOR_CUES = (
    "مكتب", "محكمة", "مستشفى", "مطعم", "منزل", "غرفة", "قاعة", "فندق", "مقهى", "مكتبة",
    "office", "library", "room", "cafe", "desk", "interior", "house", "meeting",
)


def validate_scene_sfx(requested_sfx: str, narration: str, visual_query: str, mood: str, prev_sfx: str, sfx_count_so_far: int = 0) -> str:
    sfx = (requested_sfx or "none").strip().lower()
    if sfx not in SFX_CATALOG or sfx == "none" or sfx_count_so_far >= 4:
        return "none"

    meta = SFX_CATALOG[sfx]
    nar_low = (narration or "").lower()
    vis_low = (visual_query or "").lower()
    combined = f"{nar_low} {vis_low}"
    is_indoor = any(k in combined for k in INDOOR_CUES)

    if sfx == "door_knock":
        if any(k in nar_low for k in ("سيار", "عربي", "تاكسي")) and not any(k in nar_low for k in ("طرق", "يطرق", "دق")):
            return "none"
        if not any(k in nar_low for k in ("طرق", "يطرق", "دق", "باب", "الباب", "زائر", "دخول")):
            return "none"
    elif sfx == "car_interior":
        if not any(k in combined for k in ("داخل سيار", "سيارة", "تاكسي", "قطار", "طريق", "سفر", "driving", "car", "highway", "train")):
            return "none"
        if is_indoor and not any(k in vis_low for k in ("car", "driving", "road", "train", "taxi")):
            return "none"
    elif sfx == "rain":
        if not any(k in combined for k in ("مطر", "تمطر", "أمطار", "شتاء", "rain", "rainy", "storm")):
            return "none"
    elif sfx == "wind":
        if is_indoor and not any(k in vis_low for k in ("outdoor", "street", "mountain", "sea", "desert", "balcony")):
            return "none"
        if not any(k in combined for k in ("رياح", "هواء", "نسيم", "جبل", "بحر", "صحراء", "wind", "nature", "mountain", "ocean")):
            return "none"
    elif sfx == "paper_rustle":
        if not any(k in combined for k in ("وصي", "مظروف", "ورق", "أوراق", "ملف", "رسالة", "كتاب", "عقد", "صفحة", "book", "paper", "letter", "writing")):
            return "none"
    elif sfx == "page_turn":
        if not any(k in combined for k in ("كتاب", "صفحة", "حكاية", "فصل", "قراءة", "book", "reading", "journal")):
            return "none"
    elif sfx == "phone_vibrate":
        if not any(k in nar_low for k in ("هاتف", "جوال", "موبايل", "مكالم", "اتصال", "اتصل", "رسالة", "تليفون")):
            return "none"
    elif sfx == "footsteps":
        if not any(k in combined for k in ("خطوات", "يمشي", "مشي", "طريق", "غادر", "اقترب", "walking", "footsteps", "corridor")):
            return "none"
    elif sfx == "clock_tick":
        if not any(k in combined for k in ("ساعة", "الوقت", "انتظار", "ثوان", "دقائق", "عمر", "clock", "watch", "hourglass", "time")):
            return "none"
    elif sfx == "heartbeat":
        if mood not in ("tense", "shocked", "deep"):
            return "none"
        if not any(k in nar_low for k in ("قلب", "صدمة", "حقيقة", "الحقيقة", "سر", "لحظة", "مفاجأة", "خوف")):
            return "none"

    if meta["type"] == "oneshot" and sfx == prev_sfx:
        return "none"
    return sfx
