"""
V4.52 (بند 2): حارس الحروف الغريبة في النص العربي المولّد.

العيب المرصود في تشغيل حي: كلمة «يفסד» طلعت في كابشن عربي وفيها حرف عبري (ס U+05E1)
بدل السين. الفحص هنا بيشتغل على النص المولّد **قبل** النشر:
  - أي حرف خارج النطاقات المتوقعة (عربي، لاتيني، أرقام، ترقيم، رموز مسموحة) بيترصد.
  - لو الحرف شبه حرف عربي (زي الحروف العبرية المتشابهة أو الفارسية) بيتصلّح بالبديل العربي المنطقي.
  - غير كده الحزمة بتترفض برسالة فيها الكلمة والموضع.

الفحص بيغطي الكابشن والشرائح والنصوص المنطوقة وكل الحقول النصية في الحزمة.
"""
from __future__ import annotations

import re
import unicodedata

from core.config import TEXT_FOREIGN_MIN_LETTERS, TEXT_FOREIGN_RATIO_MAX

# ==================== النطاقات المسموحة ====================
_ARABIC_RANGES = (
    (0x0600, 0x06FF),   # Arabic (يشمل التشكيل وعلامات الترقيم العربية)
    (0x0750, 0x077F),   # Arabic Supplement
    (0x08A0, 0x08FF),   # Arabic Extended-A
    (0xFB50, 0xFDFF),   # Arabic Presentation Forms-A
    (0xFE70, 0xFEFF),   # Arabic Presentation Forms-B
)
_LATIN_RANGES = (
    (0x0041, 0x005A),   # A-Z
    (0x0061, 0x007A),   # a-z
    (0x00C0, 0x024F),   # Latin-1 Supplement letters + Latin Extended-A/B
    (0x1E00, 0x1EFF),   # Latin Extended Additional
)
_DIGIT_RANGES = (
    (0x0030, 0x0039),   # 0-9
    (0x0660, 0x0669),   # ٠-٩
    (0x06F0, 0x06F9),   # ۰-۹
)
# ترقيم ورموز مسموحة (ASCII + عربي + عام)
_ALLOWED_PUNCT = set(
    " \t\n\r!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
    "\u00a0\u00a1\u00ab\u00ad\u00b7\u00bb\u00bf"
    "\u060c\u061b\u061f\u0640\u066a\u066b\u066c\u066d\u06d4"
    "\u2010\u2011\u2012\u2013\u2014\u2015\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f"
    "\u2020\u2021\u2022\u2026\u2030\u2039\u203a\u2044\u20ac\u2122\u2116"
    "\u2190\u2192\u2193\u2194\u21a9\u21aa\u2212\u2264\u2265\u25a0\u25a1\u25aa\u25ab"
)
# V4.63: الرموز الزخرفية والإيموجي **بتتشال** من الكابشن والعنوان، ومش بتلغي الحزمة.
# العطل المرصود (تشغيل حي، 21 ديسمبر): الموديل حط «ℹ️» (U+2139 + U+FE0F) فاترفضت الحزمة
# خمس مرات ورا بعض وبعدها generator_fault — وكل ده على رمز مالهوش أي معنى في النص.
_SYMBOL_RANGES = (
    (0x25A0, 0x25AB),   # ■ □ ▪ ▫ (علامات تعداد مسموحة)
)
# حروف اتجاه/عرض صفرية: مسموحة كما هي (غير مرئية)
_ALLOWED_INVISIBLE = {0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
                      0x2066, 0x2067, 0x2068, 0x2069, 0xFEFF}
# كل دي بتتشال (مسافة صفرية، ZWJ/ZWNJ، إيموجي، علامات تنويع، رموز زخرفية)
_STRIP_INVISIBLE = {0x200B, 0x200C, 0x200D, 0x2060, 0x180E}
_STRIP_SYMBOL_CHARS = {0x203C, 0x2049, 0x2139, 0x3030, 0x303D, 0x3297, 0x3299, 0x20E3}
_STRIP_SYMBOL_RANGES = (
    (0x20D0, 0x20FF),   # Combining Diacritical Marks for Symbols
    (0x2190, 0x21FF),   # أسهم/رموز — مسموح منها اللي في _ALLOWED_PUNCT بس
    (0x2300, 0x23FF),   # ⌚ ⏰ ⏳ … (فيه 2139 برضه خارج النطاق ده فمتغطي بالset)
    (0x2600, 0x27BF),   # رموز متنوعة + Dingbats (☀ ✅ ❤ ✨ …)
    (0x2B00, 0x2BFF),   # ⬛ ⭐ ⬆ …
    (0xFE00, 0xFE0F),   # Variation Selectors (FE0F = الإيموجي presentation)
    (0x1F000, 0x1FAFF), # الإيموجي كله + ألوان البشرة + أعلام
    (0xE0000, 0xE007F), # Tags (الأعلام المركّبة)
)
_KEEP_SYMBOLS = set("\u2190\u2192\u2193\u2194\u21a9\u21aa\u2212\u2264\u2265")


def _should_strip(ch: str) -> bool:
    """رمز زخرفي/إيموجي/غير مرئي بيتشال من النص — مش سبب لرفض الحزمة."""
    cp = ord(ch)
    if ch in _KEEP_SYMBOLS:
        return False
    if cp in _STRIP_INVISIBLE or cp in _STRIP_SYMBOL_CHARS:
        return True
    if _in_ranges(cp, _STRIP_SYMBOL_RANGES):
        return True
    if cp in _ALLOWED_INVISIBLE:
        return False
    # أي محرف تحكم/تنسيق/خاص/غير معيّن (Cf/Cs/Co/Cn) بيتشال
    if unicodedata.category(ch) in ("Cf", "Cs", "Co", "Cn"):
        return True
    return False

# ==================== الحروف شبه العربية -> البديل العربي المنطقي ====================
# عبرية: كل حرف له أقرب شكل/منطق عربي. أي حرف عبري خارج الجدول -> رفض.
HEBREW_CONFUSABLES = {
    0x05D0: "ا",  # א alef
    0x05D1: "ب",  # ב bet
    0x05D2: "ج",  # ג gimel
    0x05D3: "د",  # ד dalet
    0x05D4: "ه",  # ה he
    0x05D5: "و",  # ו vav
    0x05D6: "ز",  # ז zayin
    0x05D7: "ح",  # ח het
    0x05D8: "ط",  # ט tet
    0x05D9: "ي",  # י yod
    0x05DB: "ك",  # כ kaf
    0x05DC: "ل",  # ל lamed
    0x05DE: "م",  # מ mem
    0x05E0: "ن",  # נ nun
    0x05E1: "س",  # ס samekh — الحالة المرصودة: «يفסד» بدل «يفسد»
    0x05E2: "ع",  # ע ayin
    0x05E4: "ف",  # פ pe
    0x05E6: "ص",  # צ tsadi
    0x05E7: "ق",  # ק qof
    0x05E8: "ر",  # ר resh
    0x05E9: "ش",  # ש shin
    0x05EA: "ت",  # ת tav
    0x05DA: "ك",  # ך kaf sofit
    0x05DD: "م",  # ם mem sofit
    0x05DF: "ن",  # ן nun sofit
    0x05E3: "ف",  # ף pe sofit
    0x05E5: "ص",  # ץ tsadi sofit
}
# فارسية/أردية داخل نطاق العربي: بتترصد وبتتصلّح للبديل العربي القياسي
PERSIAN_CONFUSABLES = {
    0x067E: "ب",  # پ
    0x0686: "ج",  # چ
    0x0698: "ز",  # ژ
    0x06A9: "ك",  # ک
    0x06AF: "ك",  # گ
    0x06CC: "ي",  # ی
    0x06C0: "ه",  # ۀ
    0x06C1: "ه",  # ہ
    0x06D2: "ي",  # ے
    0x06A4: "ف",  # ڤ
    0x0688: "د",  # ڈ
    0x0691: "ر",  # ڑ
    0x0679: "ت",  # ٹ
    0x06BA: "ن",  # ں
    0x06C3: "ة",  # ۃ
    0x06BE: "ه",  # ھ
    0x06D5: "ه",  # ە
}
CONFUSABLE_REPLACEMENTS: dict[int, str] = {**HEBREW_CONFUSABLES, **PERSIAN_CONFUSABLES}

# الحقول النصية اللي بتتفحص في الحزمة (الحقول النصية المباشرة)
CONTENT_TEXT_FIELDS = (
    "title", "quote", "reflection", "caption", "post_body", "core_concept",
    "source_reference", "source_attribution", "cover_hook", "cover_subtitle",
    "closing_takeaway", "closing_question", "body_excerpt", "badge_ar",
    "caption_idea", "caption_evidence", "caption_application", "story_caption",
    "search_phrase", "preview_caption", "visual_family",
)
# V4.75 (بند ١): حقول **إنجليزية بالتصميم** (مش كلام بيوصل للمشاهد) — ممنوع تدخل فحص «عربي فقط»،
# وإلا كل ريل بيتولد ويترفض وبيتعاد توليده ويستهلك سقف النداءات ويموت.
# `visual_family` البرومبت نفسه بيطلبها إنجليزية (brain) والكود بيحطها "cinematic dark portrait" افتراضياً.
LATIN_CHECK_EXEMPT_FIELDS = ("visual_family", "stock_query", "visual_query", "search_query_en")
# V5.09 (بند ٢٧٩): بوابة الكلمات بتفحص **الحقول اللي بتوصل للمستخدم** بس. قبل كده كانت بتفحص
# `visual_family` وغيره من الحقول الإنجليزية بالتصميم، فـ«calm» في عبارة بحث ميديا قديمة قفلت
# حزمة كابشنها عربي سليم ١٠٠٪ (PACKAGE_QA_FAILED: publish_blocked على d0b50b20).
USER_FACING_TEXT_FIELDS = (
    "title", "caption", "preview_caption", "post_body", "closing_question",
    "closing_takeaway", "cover_hook", "cover_subtitle", "quote", "reflection",
    "core_concept", "story_caption", "badge_ar",
    "caption_idea", "caption_evidence", "caption_application",
)
# حقول داخلية/تشخيصية — ممنوع تدخل بوابة الكلمات.
INTERNAL_ONLY_FIELDS = (
    "source_reference", "source_attribution", "body_excerpt", "search_phrase",
    "visual_family", "stock_query", "visual_query", "search_query_en",
)
# الحقول داخل العناصر المتداخلة (شرائح / مشاهد)
NESTED_TEXT_FIELDS = ("heading", "body", "text", "content", "narration", "narration_tts",
                      "cover_hook", "subtitle", "quote")


class TextIntegrityError(RuntimeError):
    """حزمة فيها حرف غريب مش قابل للتصحيح — الرسالة فيها الكلمة والموضع."""


def _in_ranges(cp: int, ranges) -> bool:
    return any(lo <= cp <= hi for lo, hi in ranges)


def is_allowed_char(ch: str) -> bool:
    cp = ord(ch)
    if cp in _ALLOWED_INVISIBLE:
        return True
    if ch in _ALLOWED_PUNCT:
        return True
    if _in_ranges(cp, _ARABIC_RANGES) or _in_ranges(cp, _LATIN_RANGES):
        return True
    if _in_ranges(cp, _DIGIT_RANGES) or _in_ranges(cp, _SYMBOL_RANGES):
        return True
    return False


def _word_at(text: str, index: int) -> str:
    start = index
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    end = index
    while end < len(text) and not text[end].isspace():
        end += 1
    return text[start:end]


def _char_label(ch: str) -> str:
    try:
        name = unicodedata.name(ch)
    except ValueError:
        name = "UNKNOWN"
    return f"«{ch}» (U+{ord(ch):04X} {name})"


def sanitize_text(text: str, *, field: str = "") -> tuple[str, dict]:
    """
    يفحص نص واحد ويرجع (النص بعد التصحيح، تقرير).
    بيرفع TextIntegrityError لو فيه حرف غريب مش قابل للتصحيح.
    """
    src = "" if text is None else str(text)
    out_chars: list[str] = []
    corrections: list[dict] = []
    errors: list[dict] = []
    foreign_letters: list[dict] = []
    total_letters = sum(1 for ch in src if unicodedata.category(ch).startswith("L"))
    for idx, ch in enumerate(src):
        cp = ord(ch)
        if _should_strip(ch):
            corrections.append({
                "index": idx, "char": ch, "codepoint": f"U+{cp:04X}", "replacement": "",
                "word": _word_at(src, idx), "field": field,
                "reason": "رمز زخرفي/إيموجي أو حرف غير مرئي — اتشال من النص",
            })
            continue
        if cp in CONFUSABLE_REPLACEMENTS:
            replacement = CONFUSABLE_REPLACEMENTS[cp]
            corrections.append({
                "index": idx, "char": ch, "codepoint": f"U+{cp:04X}", "replacement": replacement,
                "word": _word_at(src, idx), "field": field, "reason": "حرف شبه حرف عربي — اتصحّح للبديل العربي",
            })
            out_chars.append(replacement)
            continue
        if is_allowed_char(ch):
            out_chars.append(ch)
            continue
        # V4.63: حرف من سكربت تاني (صيني/هندي/سيريلي…) بيتشال ويتسجل — والقرار النهائي بنسبة
        # الحروف الأجنبية من إجمالي الحروف (تحت العتبة = نص عربي سليم فيه شوية حروف غريبة).
        if unicodedata.category(ch).startswith("L"):
            foreign_letters.append({"index": idx, "char": ch, "codepoint": f"U+{cp:04X}", "word": _word_at(src, idx)})
            corrections.append({
                "index": idx, "char": ch, "codepoint": f"U+{cp:04X}", "replacement": "",
                "word": _word_at(src, idx), "field": field,
                "reason": "حرف من سكربت آخر (مش عربي/لاتيني) — اتشال من النص",
            })
            continue
        corrections.append({
            "index": idx, "char": ch, "codepoint": f"U+{cp:04X}", "replacement": "",
            "word": _word_at(src, idx), "field": field,
            "reason": "رمز غير معروف (مش حرف) — اتشال من النص",
        })

    foreign_n = len(foreign_letters)
    foreign_ratio = (foreign_n / float(total_letters)) if total_letters else 0.0
    if foreign_n >= int(TEXT_FOREIGN_MIN_LETTERS) and foreign_ratio > float(TEXT_FOREIGN_RATIO_MAX):
        # النص فعلاً بلغة تانية: النسبة عدّت العتبة — الحزمة تتلغي.
        for fl in foreign_letters:
            errors.append({**fl, "field": field})
    report = {
        "field": field,
        "corrections": corrections,
        "errors": errors,
        "foreign_letters": foreign_n,
        "foreign_ratio": round(foreign_ratio, 4),
        "ok": not errors,
    }
    if errors:
        first = errors[0]
        more = f" (+{len(errors) - 1} حرف آخر)" if len(errors) > 1 else ""
        ratio_note = ""
        if foreign_n >= int(TEXT_FOREIGN_MIN_LETTERS) and foreign_ratio > float(TEXT_FOREIGN_RATIO_MAX):
            ratio_note = (f" — الحروف الأجنبية {foreign_n} من {total_letters} "
                          f"({foreign_ratio * 100:.1f}%) عدّت الحد المسموح ({TEXT_FOREIGN_RATIO_MAX * 100:.0f}%) "
                          "يعني النص مش عربي")
        raise TextIntegrityError(
            f"حرف غريب غير قابل للتصحيح في «{first['field'] or 'نص'}»: "
            f"{_char_label(first['char'])} جوه كلمة «{first['word']}» موضع {first['index']}{more}{ratio_note} — الحزمة اتلغت."
        )
    fixed = "".join(out_chars)
    if any(str(c.get("replacement") or "") == "" for c in corrections):
        # مسافة مزدوجة نتجت عن شيل رمز: نلمّها لمسافة واحدة (مش بنلمس المسافات لو مفيش شيل)
        fixed = re.sub(r"[ \t]{2,}", " ", fixed)
    return fixed, report


def sanitize_content(content: dict) -> dict:
    """
    يفحص كل الحقول النصية في الحزمة (كابشن/شرائح/نصوص منطوقة/عناوين...) ويصلّح الحروف شبه العربية.
    بيرفع TextIntegrityError لو فيه حرف غريب مش قابل للتصحيح. بيرجع تقرير كامل.
    """
    if not isinstance(content, dict):
        return {"fields_checked": 0, "corrections": [], "errors": [], "ok": True}
    all_corrections: list[dict] = []
    fields_checked = 0

    for key in CONTENT_TEXT_FIELDS:
        if key in content and isinstance(content.get(key), str):
            fixed, rep = sanitize_text(content[key], field=key)
            content[key] = fixed
            fields_checked += 1
            all_corrections.extend(rep["corrections"])

    for list_key in ("slides", "scenes", "hashtags_list"):
        items = content.get(list_key)
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items):
            if isinstance(item, str):
                fixed, rep = sanitize_text(item, field=f"{list_key}[{i}]")
                items[i] = fixed
                fields_checked += 1
                all_corrections.extend(rep["corrections"])
            elif isinstance(item, dict):
                for sub in NESTED_TEXT_FIELDS:
                    if isinstance(item.get(sub), str):
                        fixed, rep = sanitize_text(item[sub], field=f"{list_key}[{i}].{sub}")
                        item[sub] = fixed
                        fields_checked += 1
                        all_corrections.extend(rep["corrections"])

    return {
        "fields_checked": fields_checked,
        "corrections": all_corrections,
        "errors": [],
        "ok": True,
    }



# ==================== V4.63: عربي فقط في النص ====================
# الكابشن والسكريبت والشرائح عربي فقط. اللاتيني مسموح في الهاشتاجات والأرقام والروابط بس
# (وكلمة العلامة «HekayaX» نفسها). أي كلمة لاتينية في الكلام = إعادة توليد واحدة، وبعدها تتشال.
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\u2019-]*")
LATIN_ALLOWED_TOKENS = {"hekayax"}


def _token_is_allowed_latin(tok: str) -> bool:
    t = tok.strip()
    if not t:
        return True
    if t.startswith("#") or t.startswith("@") or t.startswith("http") or "://" in t:
        return True
    if "/" in t or "." in t:      # روابط/دومينات (hekayax.eg)
        return True
    core_t = t.strip(".,;:!?()[]{}«»\"'\u2018\u2019\u201c\u201d…—–-")
    if not core_t:
        return True
    if core_t.lower() in LATIN_ALLOWED_TOKENS:
        return True
    if not _LATIN_WORD_RE.fullmatch(core_t):
        return True                # مش كلمة لاتينية خالصة (أرقام/رموز)
    # حرف لاتيني واحد (X، Y) مش «كلمة إنجليزية» — مسموح
    if len(re.sub(r"[^A-Za-z]", "", core_t)) < 2:
        return True
    return False


def find_latin_words(text: str) -> list[str]:
    """كلمات لاتينية في الكلام (من غير هاشتاجات/روابط/أرقام/اسم العلامة)."""
    out: list[str] = []
    for tok in str(text or "").split():
        if not _token_is_allowed_latin(tok):
            out.append(tok)
    return out


def find_latin_words_in_content(content: dict) -> list[str]:
    """كل الكلمات اللاتينية في الحقول النصية للحزمة."""
    found: list[str] = []
    if not isinstance(content, dict):
        return found
    for key in CONTENT_TEXT_FIELDS:
        if key in LATIN_CHECK_EXEMPT_FIELDS:
            continue  # V4.75: حقل إنجليزي بالتصميم — مش مخالفة «عربي فقط»
        val = content.get(key)
        if isinstance(val, str):
            found.extend(find_latin_words(val))
    for list_key in ("slides", "scenes", "hashtags_list"):
        items = content.get(list_key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str):
                found.extend(find_latin_words(item))
            elif isinstance(item, dict):
                for sub in NESTED_TEXT_FIELDS:
                    if isinstance(item.get(sub), str):
                        found.extend(find_latin_words(item[sub]))
    return found


def strip_latin_words(text: str) -> tuple[str, list[str]]:
    """يشيل الكلمات اللاتينية من نص واحد (بعد فشل إعادة التوليد).

    V4.78 (بند ١٤٩): سطر بسطر — كان بيبني الناتج بـ`" ".join(text.split())` فبيدمّج
    الكابشن كله في سطر واحد، وبوابة الكابشن ترفضه («سطرين فقط»). الأسطر الجديدة محفوظة.
    """
    removed: list[str] = []
    out_lines: list[str] = []
    for line in str(text or "").splitlines():
        kept: list[str] = []
        for tok in line.split():
            if _token_is_allowed_latin(tok):
                kept.append(tok)
            else:
                removed.append(tok)
        out_lines.append(" ".join(kept))
    out = "\n".join(out_lines)
    if removed:
        out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip("\n"), removed


def strip_latin_words_from_content(content: dict) -> list[str]:
    """يشيل الكلمات اللاتينية من كل الحقول النصية للحزمة ويرجع اللي اتشال."""
    removed_all: list[str] = []
    if not isinstance(content, dict):
        return removed_all
    for key in CONTENT_TEXT_FIELDS:
        if isinstance(content.get(key), str):
            fixed, removed = strip_latin_words(content[key])
            if removed:
                content[key] = fixed
                removed_all.extend(removed)
    for list_key in ("slides", "scenes", "hashtags_list"):
        items = content.get(list_key)
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items):
            if isinstance(item, str):
                fixed, removed = strip_latin_words(item)
                if removed:
                    items[i] = fixed
                    removed_all.extend(removed)
            elif isinstance(item, dict):
                for sub in NESTED_TEXT_FIELDS:
                    if isinstance(item.get(sub), str):
                        fixed, removed = strip_latin_words(item[sub])
                        if removed:
                            item[sub] = fixed
                            removed_all.extend(removed)
    return removed_all

def summarize_sanitized(report: dict) -> list[dict]:
    """V4.63: ملخص الرموز اللي اتشالت — حرف/عدده/الحقول — للتسجيل في audit."""
    counts: dict[str, dict] = {}
    for c in (report or {}).get("corrections") or []:
        if str(c.get("replacement") or "") != "":
            continue
        cp = str(c.get("codepoint") or "")
        if not cp:
            continue
        ent = counts.setdefault(cp, {"codepoint": cp, "char": c.get("char") or "", "count": 0, "fields": []})
        ent["count"] += 1
        fld = str(c.get("field") or "")
        if fld and fld not in ent["fields"]:
            ent["fields"].append(fld)
    return list(counts.values())


def audit_sanitized(report: dict, *, content_format: str = "") -> list[dict]:
    """V4.63: يسجّل action=text_sanitized لكل رمز اتشال (الحرف وعدده والحقول)."""
    entries = summarize_sanitized(report)
    if not entries:
        return []
    try:
        from core.memory import append_audit_log
    except Exception:
        return entries
    for e in entries:
        try:
            append_audit_log({
                "action": "text_sanitized", "format": str(content_format or ""),
                "char": e["char"], "codepoint": e["codepoint"], "count": int(e["count"]),
                "fields": e["fields"][:6],
            })
        except Exception:
            continue
    return entries


def content_has_foreign_chars(content: dict) -> bool:
    """فحص سريع بلا تعديل: هل فيه أي حرف خارج النطاقات المتوقعة؟"""
    for key in CONTENT_TEXT_FIELDS:
        val = content.get(key) if isinstance(content, dict) else None
        if isinstance(val, str) and any((not is_allowed_char(ch)) and not _should_strip(ch) for ch in val):
            return True
    for list_key in ("slides", "scenes", "hashtags_list"):
        for item in (content.get(list_key) or []) if isinstance(content, dict) else []:
            vals = [item] if isinstance(item, str) else [item.get(k) for k in NESTED_TEXT_FIELDS] if isinstance(item, dict) else []
            for val in vals:
                if isinstance(val, str) and any((not is_allowed_char(ch)) and not _should_strip(ch) for ch in val):
                    return True
    return False
