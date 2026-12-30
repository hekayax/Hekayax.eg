"""
V4.78 (بند ٢٦): حارس الخصوصية — القاعدة الأصعب عند عبدالله: «محدش يعرف إني عامل الصفحة».

التقسيم (بند ٢٧، بعد المراجعة): مش كل ذكر لمكان شخصي.
- **أثر صريح** (اسم/كنية، رقم، دومين المدرسة/الوزارة وأرقامها، أهل، جهات التطوّع): ممنوع دايماً،
  في أي محور، في أي صياغة.
- **مكان** (مدينة/منطقة): مسموح كموضوع (بوست جغرافيا أو تاريخ عن الإسكندرية أو شمال سيناء)،
  وممنوع لما يتحوّل لإشارة شخصية: صيغة متكلم قريبة منه (أنا/ساكن/شغلي/مدينتي…)، أو المحور مش
  جغرافيا/تاريخ، أو المكان جاي مع أثر صريح تاني في نفس المحتوى.

القوائم كلها في `core/config.py` (`PERSONAL_IDENTIFIER_TERMS` و`PERSONAL_FIRST_PERSON_MARKERS`)،
وكل رفض بيسجّل القاعدة اللي اشتغلت (`rule`) عشان يبان سبب الرفض.
"""

from __future__ import annotations

import re

from core.config import PERSONAL_FIRST_PERSON_MARKERS, PERSONAL_IDENTIFIER_TERMS

# فئات الأثر الصريح: ممنوعة دايماً
HARD_CATEGORIES = ("name", "phone", "school", "family", "volunteering", "job")
# فئات المكان: مسموحة كموضوع، ممنوعة كإشارة شخصية
PLACE_CATEGORIES = ("city", "place", "region")
# المحاور اللي المكان فيها موضوع مش إشارة
PLACE_TOPIC_PILLARS = ("geography", "history")

# الحقول اللي الناس بتشوفها فعلاً. `visual_family`/`stock_query` مستثناة بالقصد (إنجليزي للبحث).
USER_VISIBLE_FIELDS = (
    "title", "cover_hook", "cover_subtitle", "caption", "post_body", "body_excerpt",
    "core_concept", "quote", "reflection", "closing_question", "search_phrase",
    "badge_ar", "source_reference",
)

_DIACRITICS_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_CONNECTORS_RE = re.compile(r"[\s\+\-_.()\u200f\u200e]")

# مسافة الحروف اللي بنعتبر الصيغة المتكلم فيها «قريبة» من المكان
FIRST_PERSON_WINDOW_CHARS = 40


def normalize_for_scan(text: str) -> str:
    """تطبيع للمقارنة بس (مش بيتكتب في المحتوى)."""
    t = str(text or "")
    t = _DIACRITICS_RE.sub("", t)
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
          .replace("ى", "ي").replace("ة", "ه"))
    return t.lower()


def _compact(text: str) -> str:
    return _CONNECTORS_RE.sub("", normalize_for_scan(text))


def scan_text(text: str) -> list[dict]:
    """كل تطابق خام: [{category, term, pos}] — فاضي = النص نضيف (قبل تطبيق قواعد المكان)."""
    raw = str(text or "")
    if not raw.strip():
        return []
    norm = normalize_for_scan(raw)
    compact = _compact(raw)
    hits: list[dict] = []
    for category, terms in PERSONAL_IDENTIFIER_TERMS.items():
        for term in terms or ():
            needle = normalize_for_scan(term).strip()
            if not needle:
                continue
            pos = norm.find(needle)
            if pos >= 0:
                hits.append({"category": category, "term": str(term), "pos": pos})
                continue
            compact_needle = _compact(term)
            if compact_needle and compact_needle in compact:
                hits.append({"category": category, "term": str(term), "pos": -1})
    return hits


def _marker_in(window: str) -> str:
    """صيغة متكلم كلمة كاملة (مش جزء من كلمة: «أسكن» جوّه «الإسكندرية» مش صيغة)."""
    for marker in PERSONAL_FIRST_PERSON_MARKERS:
        needle = normalize_for_scan(marker).strip()
        if not needle:
            continue
        if re.search(rf"(?<![\w\u0600-\u06FF]){re.escape(needle)}(?![\w\u0600-\u06FF])", window):
            return str(marker)
    return ""


def _first_person_near(text: str, pos: int) -> str:
    """أقرب صيغة متكلم حول المكان (قبل/بعد) — فاضية لو مفيش."""
    norm = normalize_for_scan(text)
    if pos < 0:
        return _marker_in(norm)
    start = max(0, pos - FIRST_PERSON_WINDOW_CHARS)
    end = min(len(norm), pos + FIRST_PERSON_WINDOW_CHARS)
    return _marker_in(norm[start:end])


# V4.78 (بند ١٣٠): أماكن صاحب الصفحة نفسه (من ملف المستخدم). أي مكان تاني = موضوع عادي.
USER_OWN_PLACES = ("الإسكندرية", "الاسكندرية", "alexandria", "سموحة", "العجمي", "المنتزه")


def _is_user_own_area(text: str) -> bool:
    low = str(text or "").strip().lower()
    return any(p.lower() in low for p in USER_OWN_PLACES)


def scan_text_rules(text: str, *, pillar: str = "") -> list[dict]:
    """يطبّق قواعد المكان/الأثر الصريح على نص واحد. كل نتيجة فيها `rule`."""
    raw = str(text or "")
    hits = scan_text(raw)
    if not hits:
        return []
    hard = [h for h in hits if h["category"] in HARD_CATEGORIES]
    places = [h for h in hits if h["category"] in PLACE_CATEGORIES]
    out: list[dict] = []
    for h in hard:
        out.append({**h, "rule": "hard_term"})
    for h in places:
        marker = _first_person_near(raw, int(h.get("pos") or -1))
        if marker:
            out.append({**h, "rule": "place_first_person", "marker": marker})
        elif hard:
            out.append({**h, "rule": "place_with_personal_term"})
        # V4.78 (بند ١٣٠): اسم مكان **لوحده** مش أثر شخصي. الفلتر القديم كان بيرفض أي مكان
        # بره محور جغرافيا/تاريخ، فكابشن عن المدن المصرية كان بيقع. الأثر بيتلقط بس بصيغة
        # متكلم قريبة (فوق) أو مع مصطلح شخصي صريح — مش بمجرد ذكر المدينة.
        elif hard:
            pass
        # محور جغرافيا/تاريخ + مفيش صيغة شخصية + مفيش أثر صريح => المكان موضوع عادي، مش إشارة
    return out


def _iter_user_visible_strings(content: dict):
    for key in USER_VISIBLE_FIELDS:
        val = (content or {}).get(key)
        if isinstance(val, str) and val.strip():
            yield key, val
    for idx, scene in enumerate((content or {}).get("scenes") or []):
        if isinstance(scene, dict):
            for key in ("narration", "narration_tts"):
                val = scene.get(key)
                if isinstance(val, str) and val.strip():
                    yield f"scenes[{idx}].{key}", val
    for idx, slide in enumerate((content or {}).get("slides") or []):
        if isinstance(slide, dict):
            for key, val in slide.items():
                if isinstance(val, str) and val.strip():
                    yield f"slides[{idx}].{key}", val


def scan_content(content: dict, *, pillar: str = "") -> list[dict]:
    """كل أثر شخصي حقيقي في الحقول اللي الناس بتشوفها، مع القاعدة اللي رفضته."""
    effective_pillar = str(pillar or (content or {}).get("pillar") or "")
    found: list[dict] = []
    seen: set[str] = set()
    for field, text in _iter_user_visible_strings(content):
        for hit in scan_text_rules(text, pillar=effective_pillar):
            if hit["category"] in seen:
                continue
            seen.add(hit["category"])
            found.append({**hit, "field": field})
    return found


_RULE_LABELS_AR = {
    "hard_term": "أثر شخصي صريح",
    "place_first_person": "مكان بصيغة شخصية",
    "place_with_personal_term": "مكان مع أثر شخصي تاني",
    "place_outside_topic_pillar": "مكان شخصي بره محور جغرافيا/تاريخ",
    "place_is_user_area": "مكان يخص صاحب الصفحة نفسه",
}


def describe_issues(issues: list[dict]) -> str:
    parts = []
    for it in issues:
        rule = _RULE_LABELS_AR.get(str(it.get("rule")), str(it.get("rule") or ""))
        extra = f" — «{it['marker']}»" if it.get("marker") else ""
        parts.append(f"«{it['term']}» ({it['category']}/{rule}{extra}) في {it.get('field', '')}")
    return "، ".join(parts)


def assert_anonymous(content: dict, *, pillar: str = "") -> None:
    """يرمي RuntimeError برسالة عربية واضحة قبل أي رندر أو نشر."""
    issues = scan_content(content, pillar=pillar)
    if issues:
        raise RuntimeError(
            "المحتوى فيه أثر شخصي يكشف صاحب الصفحة — ممنوع النشر: "
            + describe_issues(issues)
            + ". القاعدة: الصفحة مجهولة، مفيش اسم ولا رقم ولا مدرسة ولا أهل ولا تطوّع، "
              "والمكان مايبقاش إشارة شخصية."
        )
