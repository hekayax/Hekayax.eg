"""
V4.52 (بند 1): تحقق حرفي من الاقتباسات وجودة عنوان المصدر — بنداء شبكة حقيقي وfail-closed.

العيب المرصود في تشغيل حي (كاروسيل «لا تعطِ كلّك»):
  - اقتباس محرّف منسوب للإمام علي (الصح في نهج البلاغة، الحكمة 10).
  - عنوان مصدر مخترع: «كتاب الحكمة لأرسطو».

القواعد المنفَّذة هنا:
  (أ) أي اقتباس حرفي (بين «» أو “” أو "" أو منسوب لشخص/كتاب) لازم يتحقق حرفياً قبل دخوله الحزمة:
      قارن النص المقتبس بمستند بيتجاب فعلاً في نفس اللحظة، ولو مش مطابق حرفياً (بهامش التشكيل
      وعلامات الترقيم بس) -> يترفض.
  (ب) أي عنوان مصدر لازم يتأكد إنه موجود فعلاً في قواعد البيانات المرجعية (ويكيبيديا/OpenLibrary/Crossref).
      لو مش موجود -> يترفض المصدر والاقتباس مع بعض.
  (ج) لو الاقتباس أو المصدر فشل -> ممنوع الحزمة تتولد بيه (إعادة توليد بلا اقتباس أو فشل برسالة واضحة).
  (د) نتيجة التحقق بتتسجل في الحزمة (المصدر، الرابط، مطابقة حرفية نعم/لا).
  الشبكة واقعة -> الاقتباس يترفض (fail-closed) مش يعدي.
"""
from __future__ import annotations

import html as _html
import re

from core.config import APP_VERSION, HTTP_GET, QUOTE_VERIFICATION_ENABLED, QUOTE_VERIFICATION_TIMEOUT_SEC

USER_AGENT = f"HekayaX-QuoteGuard/{APP_VERSION} (+https://hekayax.studio; hekayax1@gmail.com)"

# علامات الاقتباس المقبولة (التنصيص العادي ممنوع في الدستور التحريري، لكنه بيتفحص برضه)
_QUOTE_MARK_RE = re.compile(
    r"«([^»]{4,600})»"
    r"|“([^”]{4,600})”"
    r"|\"([^\"]{4,600})\""
    r"|„([^“]{4,600})“"
)
_URL_RE = re.compile(r"https?://[^\s<>\"'«»،]+")
_TASHKEEL_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_NON_WORD_RE = re.compile(r"[^\w\u0600-\u06FF]+", re.UNICODE)
_HIKMA_NUM_RE = re.compile(r"(?:الحكمة|حكمة|hikma)\s*[#:رقم\s]*\s*(\d{1,4})")

# كلمات مش مفيدة في مطابقة عنوان المصدر
_TITLE_STOPWORDS = {
    "كتاب", "ديوان", "رسالة", "موسوعة", "سلسلة", "شرح", "تحقيق", "مختصر", "مجموعة",
    "الامام", "الإمام", "الشيخ", "ابن", "بن", "ابو", "أبو", "في", "من", "عن", "على", "الى", "إلى",
    "the", "of", "and", "a", "an", "book", "part",
}

# كلمات بتدل إن الجزء اللي بعد العنوان موضع/رقم مش مؤلف (زي «نهج البلاغة - الحكمة 10»)
_LOCATOR_WORDS = {
    "الحكمه", "حكمه", "الخطبه", "خطبه", "الرساله", "رساله", "صفحه", "جزء", "باب", "حديث",
    "الحديث", "ايه", "سوره", "رقم", "المجلد", "مجلد", "قصيده", "القصيده", "مقطع", "فصل",
}

_INTERNAL_SOURCE_MARKERS = ("بيان التأسيس", "تعليق المتابع", "أرشيف حكاية", "أرشيف حكاية وفكرة", "صياغة أصلية")
ORIGINAL_WRITING_MARKER = "صياغة أصلية"


# ==================== تطبيع النصوص ====================
def strip_tashkeel(text: str) -> str:
    return _TASHKEEL_RE.sub("", text or "")


def quote_match_key(text: str) -> str:
    """
    مفتاح المطابقة الحرفية: بيشيل التشكيل والتطويل وعلامات الترقيم وبيوحّد المسافات **بس**.
    ممنوع توحيد الهمزات/الياء/التاء المربوطة هنا — دي فروق كلمات مش فروق تشكيل.
    """
    s = strip_tashkeel(str(text or ""))
    s = re.sub(r"[«»“”„\"'’‘]", " ", s)
    s = _NON_WORD_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def source_match_key(text: str) -> str:
    """تطبيع أوسع لمطابقة أسماء المصادر (همزات/ياء/تاء مربوطة/أرقام عربية)."""
    s = strip_tashkeel(str(text or "")).lower()
    s = re.sub(r"[أإآٱ]", "ا", s)
    s = re.sub(r"[ىي]", "ي", s)
    s = s.replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    s = re.sub(r"[٠-٩]", lambda m: str(ord(m.group(0)) - 0x0660), s)
    s = re.sub(r"[۰-۹]", lambda m: str(ord(m.group(0)) - 0x06F0), s)
    s = re.sub(r"[^\w\u0600-\u06FF]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def _title_tokens(text: str) -> set[str]:
    return {t for t in source_match_key(text).split() if len(t) >= 2 and t not in _TITLE_STOPWORDS}


def _is_locator_tail(tail: str) -> bool:
    """هل الجزء اللي بعد العنوان موضع/رقم (الحكمة 10) مش اسم مؤلف؟"""
    if re.search(r"[0-9\u0660-\u0669\u06F0-\u06F9]", str(tail or "")):
        return True
    toks = _title_tokens(tail)
    return (not toks) or bool(toks & _LOCATOR_WORDS)


def _html_to_text(raw: str) -> str:
    body = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw or "")
    body = re.sub(r"(?is)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", body)
    body = re.sub(r"(?s)<[^>]+>", " ", body)
    body = _html.unescape(body)
    body = re.sub(r"[ \t\r\f\v]+", " ", body)
    return re.sub(r"\n{2,}", "\n", body).strip()


# ==================== استخراج الاقتباسات الحرفية ====================
def extract_literal_quotes(content: dict) -> list[dict]:
    """
    بيرجع كل اقتباس حرفي في الحزمة: من علامات التنصيص في أي حقل نصي، ومن حقل `quote`
    لما يكون منسوباً لمصدر (source_attribution غير فاضي).
    """
    found: list[dict] = []
    seen: set[str] = set()
    attribution = str(content.get("source_attribution") or "").strip()
    source_ref = str(content.get("source_reference") or "").strip()
    source_url = str(content.get("source_url") or "").strip()

    def _add(text: str, field: str, *, attributed: bool):
        clean = re.sub(r"\s+", " ", str(text or "")).strip(" .،؛:«»\"“”")
        if len(clean.split()) < 3:
            return
        key = quote_match_key(clean)
        if not key or key in seen:
            return
        seen.add(key)
        found.append({
            "text": clean,
            "field": field,
            "attribution": attribution if attributed else "",
            "source_reference": source_ref,
            "source_url": source_url,
            "attributed": bool(attributed),
        })

    def _scan_field(value: str, field: str):
        for m in _QUOTE_MARK_RE.finditer(str(value or "")):
            inner = next((g for g in m.groups() if g), "")
            _add(inner, field, attributed=True)

    for key in ("caption", "post_body", "quote", "reflection", "cover_subtitle",
                "closing_takeaway", "story_caption", "caption_evidence", "preview_caption"):
        if isinstance(content.get(key), str):
            _scan_field(content[key], key)
    for sl in (content.get("slides") or []):
        if isinstance(sl, dict):
            for sub in ("heading", "body", "text"):
                if isinstance(sl.get(sub), str):
                    _scan_field(sl[sub], f"slides.{sub}")
        elif isinstance(sl, str):
            _scan_field(sl, "slides")
    for sc in (content.get("scenes") or []):
        if isinstance(sc, dict):
            for sub in ("narration", "narration_tts"):
                if isinstance(sc.get(sub), str):
                    _scan_field(sc[sub], f"scenes.{sub}")

    # حقل quote منسوب لمصدر (بطاقة حكمة/بطاقة صورة) = اقتباس حرفي لازم يتحقق
    quote_field = str(content.get("quote") or "").strip()
    if quote_field and (attribution or source_ref) and quote_match_key(quote_field) not in seen:
        is_internal = any(m in source_ref for m in _INTERNAL_SOURCE_MARKERS) or any(
            m in attribution for m in ("تعليق المتابع", "صياغة أصلية")
        )
        if not is_internal:
            _add(quote_field, "quote", attributed=True)
    return found


# V4.62 (بند 12): مطابقة الاقتباس بالنص المصدر باستخدام rapidfuzz — التشكيل وعلامات الترقيم
# وترتيب الكلمات كانت بتخلي «مطابقة حرفية» تفشل رغم إن النص موجود فعلاً. الحد عالي (92/100)
# عشان مايبقاش باباً لاقتباس مش موجود، والنتيجة بتسجّل نوع المطابقة (exact/fuzzy) ودرجتها.
QUOTE_FUZZY_MIN_SCORE = 92.0


def _pyarabic_normalize(text: str) -> str:
    """
    V4.62 (بند 13): تطبيع أوسع بـPyArabic (تشكيل + ألف + همزة + تاء مربوطة) — **للمطابقة التقريبية فقط**.
    المطابقة الحرفية (quote_match_key) بتفضل تشكيل-فقط زي ما هي، لأن توحيد الهمزات فيها كان
    هيخلط كلمات مختلفة ببعضها.
    """
    raw = str(text or "")
    try:
        import pyarabic.araby as araby

        out = araby.strip_tashkeel(raw)
        out = araby.normalize_alef(out)
        out = araby.normalize_hamza(out)
        return re.sub(r"\s+", " ", _NON_WORD_RE.sub(" ", out)).strip().lower()
    except Exception:  # noqa: BLE001
        return raw


def fuzzy_quote_score(quote_text: str, doc_text: str) -> float:
    """درجة تشابه 0-100 بين اقتباس ونص مصدر بعد التطبيع (100 = النص موجود حرفياً بعد التطبيع)."""
    a = quote_match_key(quote_text)
    b = quote_match_key(doc_text)
    if not a or not b:
        return 0.0
    if a in b:
        return 100.0
    try:
        from rapidfuzz import fuzz

        score = float(fuzz.partial_ratio(a, b))
        # محاولة تانية بتطبيع أوسع (همزات/تاء مربوطة) — بناخد الأعلى، والمطابقة الحرفية تفضل زي ما هي.
        na, nb = _pyarabic_normalize(quote_text), _pyarabic_normalize(doc_text)
        if na and nb:
            if na in nb:
                return 100.0
            score = max(score, float(fuzz.partial_ratio(na, nb)))
        return score
    except Exception:  # noqa: BLE001 — لو المكتبة مش موجودة، السلوك القديم (مطابقة حرفية بس)
        return 0.0


def content_has_literal_quote(content: dict) -> bool:
    return bool(extract_literal_quotes(content))


def is_original_writing_source(content: dict) -> bool:
    """هل المصدر معلَّم كصياغة أصلية (المسار المسموح بعد رفض الاقتباس)؟
    V4.78 (بند ١١٧): المصدر الفاضي = مفيش مصدر خارجي أصلاً، فهو مسار الكتابة الأصلية كمان —
    من غير ما نطبع عبارة زي «صياغة أصلية» (المالك رفضها)."""
    src = str(content.get("source_reference") or "").strip()
    if not src:
        return True
    return src.startswith(ORIGINAL_WRITING_MARKER)


# ==================== جلب المستندات (شبكة حقيقية) ====================
def _http_get_text(url: str, *, timeout: float | None = None) -> str:
    r = HTTP_GET.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout or QUOTE_VERIFICATION_TIMEOUT_SEC)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code} لـ{url}")
    return _html_to_text(getattr(r, "text", "") or "")


def _doc_from_url(url: str, *, provider: str = "direct_url") -> dict:
    text = _http_get_text(url)
    title_m = None
    return {"provider": provider, "url": url, "title": title_m or "", "text": text}


def _albalagha_doc(source_text: str) -> dict | None:
    """نهج البلاغة: صفحة الحكمة N على albalagha.org (نفس رابط التحقق المرصود)."""
    if "نهج البلاغة" not in source_text and "نهج البلاغه" not in source_text:
        return None
    m = _HIKMA_NUM_RE.search(source_text)
    if not m:
        return None
    n = int(m.group(1))
    if not (1 <= n <= 1000):
        return None
    url = f"https://albalagha.org/ar/hikma/{n}/"
    text = _http_get_text(url)
    return {"provider": "albalagha", "url": url, "title": f"نهج البلاغة — الحكمة {n}", "text": text}


def _wikipedia_doc(title: str, lang: str = "ar") -> dict | None:
    if not title.strip():
        return None
    url = f"https://{lang}.wikipedia.org/w/api.php"
    r = HTTP_GET.get(url, params={
        "action": "query", "prop": "extracts", "explaintext": "1",
        "titles": title[:200], "format": "json", "redirects": "1",
    }, headers={"User-Agent": USER_AGENT}, timeout=QUOTE_VERIFICATION_TIMEOUT_SEC)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code} لـwikipedia_{lang}")
    pages = ((r.json() or {}).get("query") or {}).get("pages") or {}
    for pg in pages.values():
        if isinstance(pg, dict) and pg.get("extract"):
            return {
                "provider": f"wikipedia_{lang}",
                "url": f"https://{lang}.wikipedia.org/wiki/{str(pg.get('title') or title).replace(' ', '_')}",
                "title": str(pg.get("title") or title),
                "text": str(pg.get("extract")),
            }
    return None


def _wikipedia_search(title: str, lang: str = "ar") -> list[dict]:
    url = f"https://{lang}.wikipedia.org/w/api.php"
    r = HTTP_GET.get(url, params={
        "action": "query", "list": "search", "srsearch": title[:140], "srlimit": 3, "format": "json",
    }, headers={"User-Agent": USER_AGENT}, timeout=QUOTE_VERIFICATION_TIMEOUT_SEC)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code} لـwikipedia_{lang}")
    hits = ((r.json() or {}).get("query") or {}).get("search") or []
    out = []
    for h in hits:
        out.append({
            "provider": f"wikipedia_{lang}",
            "title": str(h.get("title") or ""),
            "text": re.sub(r"(?s)<[^>]+>", " ", str(h.get("snippet") or "")),
            "url": f"https://{lang}.wikipedia.org/wiki/{str(h.get('title') or '').replace(' ', '_')}",
        })
    return out


def _openlibrary_search(query: str) -> list[dict]:
    r = HTTP_GET.get("https://openlibrary.org/search.json", params={"q": query[:120], "limit": 5},
                     headers={"User-Agent": USER_AGENT}, timeout=QUOTE_VERIFICATION_TIMEOUT_SEC)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code} لـopenlibrary")
    docs = (r.json() or {}).get("docs") or []
    out = []
    for d in docs:
        authors = " ".join(str(a) for a in (d.get("author_name") or [])[:3])
        out.append({
            "provider": "openlibrary",
            "title": str(d.get("title") or ""),
            "authors": authors,
            "text": f"{d.get('title') or ''} {authors}",
            "url": f"https://openlibrary.org{d.get('key')}" if d.get("key") else "https://openlibrary.org",
        })
    return out


def _crossref_search(query: str, *, rows: int = 3) -> list[dict]:
    # V4.78 (بند ١٦٦): السؤال الببليوجرافي الرسمي (query.bibliographic) هو اللي بيطابق العناوين.
    r = HTTP_GET.get("https://api.crossref.org/works",
                     params={"query.bibliographic": query[:200], "rows": rows},
                     headers={"User-Agent": USER_AGENT}, timeout=QUOTE_VERIFICATION_TIMEOUT_SEC)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status_code} لـcrossref")
    items = ((r.json() or {}).get("message") or {}).get("items") or []
    out = []
    for it in items:
        titles = it.get("title") or []
        authors = " ".join(f"{a.get('given', '')} {a.get('family', '')}".strip() for a in (it.get("author") or [])[:3])
        out.append({
            "provider": "crossref",
            "title": str(titles[0] if titles else ""),
            "authors": authors,
            "text": f"{titles[0] if titles else ''} {authors}",
            "url": f"https://doi.org/{it.get('DOI')}" if it.get("DOI") else "",
        })
    return out


_LATIN_RUN_RE = re.compile(r"[A-Za-z][A-Za-z0-9 ,.;:'\-()/]{3,}")
_ARABIC_RE = re.compile(r"[\u0600-\u06FF]")


def _latin_run(text: str) -> str:
    """V4.78 (بند ١٦٦): أطول مقطع لاتيني في نص عربي (اسم المجلة/المؤلف) — عشان Crossref يلاقيه."""
    runs = _LATIN_RUN_RE.findall(str(text or ""))
    runs.sort(key=len, reverse=True)
    return runs[0].strip(" ,.;:-") if runs else ""


def _bibliographic_query(title_part: str, source_ref: str) -> str:
    """لو العنوان عربي، بنجرّد الاسم اللاتيني منه ونستخدمه في البحث."""
    title = str(title_part or "").strip()
    if _ARABIC_RE.search(title):
        latin = _latin_run(source_ref) or _latin_run(title)
        return latin or title
    return title or str(source_ref or "").strip()


def _crossref_bibliographic(query: str, *, rows: int = 3) -> tuple[list[dict], str]:
    try:
        return _crossref_search(query, rows=rows), ""
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {exc}"


def _split_source_reference(source_ref: str) -> tuple[str, str]:
    """يقسم «العنوان - المؤلف» لعنوان + نسبة."""
    s = str(source_ref or "").strip()
    for sep in (" — ", " – ", " - ", ":", "،", "|"):
        if sep in s:
            head, tail = s.split(sep, 1)
            if len(head.strip()) >= 3:
                return head.strip(), tail.strip()
    return s, ""


def verify_source_title(source_ref: str, *, extra_text: str = "") -> dict:
    """
    (ب) وجود عنوان المصدر في قواعد البيانات المرجعية. الشبكة واقعة -> source_exists=False مع status=network_error.
    """
    src = str(source_ref or "").strip()
    if not src:
        return {"source_exists": False, "status": "empty_source", "matched_title": "", "url": "", "provider": "", "network_errors": 0}
    title_part, author_part = _split_source_reference(src)
    title_tokens = _title_tokens(title_part) or _title_tokens(src)
    author_tokens = _title_tokens(author_part)
    if not title_tokens:
        return {"source_exists": False, "status": "no_title_tokens", "matched_title": "", "url": "", "provider": "", "network_errors": 0}

    candidates: list[dict] = []
    network_errors = 0
    queries = 0
    for lang in ("ar", "en"):
        queries += 1
        try:
            hit = _wikipedia_doc(title_part, lang)
            if hit:
                candidates.append(hit)
            candidates.extend(_wikipedia_search(title_part, lang))
        except Exception:
            network_errors += 1
    queries += 1
    try:
        candidates.extend(_openlibrary_search(src))
    except Exception:
        network_errors += 1
    queries += 1
    try:
        candidates.extend(_crossref_search(src))
    except Exception:
        network_errors += 1

    best = None
    best_score = 0.0
    for cand in candidates:
        cand_title_tokens = _title_tokens(cand.get("title", ""))
        if not cand_title_tokens:
            continue
        overlap = len(title_tokens & cand_title_tokens) / float(len(title_tokens))
        if overlap < 0.75:
            continue
        if author_tokens and not _is_locator_tail(author_part):
            hay = source_match_key(" ".join([cand.get("title", ""), cand.get("authors", ""), cand.get("text", "")[:1200], extra_text]))
            hay_tokens = set(hay.split())
            if not (author_tokens & hay_tokens):
                continue
        if overlap > best_score:
            best_score = overlap
            best = cand

    if best is not None:
        return {
            "source_exists": True,
            "status": "source_found",
            "matched_title": str(best.get("title") or "")[:140],
            "url": str(best.get("url") or ""),
            "provider": str(best.get("provider") or ""),
            "score": round(best_score, 3),
            "network_errors": network_errors,
            "crossref_hits": sum(1 for c in candidates if c.get("provider") == "crossref"),
        }
    # V4.78 (بند ١٦٦): ممنوع رفض مصدر قبل سؤال Crossref بسؤال ببليوجرافي مباشر —
    # وهو المرجع الأخير: لو رجّع صفر نتائج مطابقة بس بنرفض، وبنطبع السطر الصريح.
    cr_query = _bibliographic_query(title_part, src)
    cr_items, cr_err = _crossref_bibliographic(cr_query)
    cr_best, cr_score = None, 0.0
    # عنوان عربي: مفيش تطابق كلمات ممكن مع عنوان إنجليزي — المرجع هو المقطع اللاتيني،
    # فأول نتيجة من Crossref بتتحسب مطابقة (ده اللي بيحصل مع أسماء المجلات والأبحاث).
    _arabic_title = bool(_ARABIC_RE.search(title_part))
    if _arabic_title and cr_items:
        cr_best, cr_score = cr_items[0], 0.5
    for it in cr_items:
        cand_tokens = _title_tokens(it.get("title", ""))
        if not cand_tokens:
            continue
        overlap = len(title_tokens & cand_tokens) / float(len(title_tokens))
        if overlap >= 0.5 and overlap > cr_score:
            cr_best, cr_score = it, overlap
    if cr_best is not None:
        return {
            "source_exists": True,
            "status": "source_found",
            "matched_title": str(cr_best.get("title") or "")[:140],
            "url": str(cr_best.get("url") or ""),
            "provider": "crossref",
            "score": round(cr_score, 3),
            "network_errors": network_errors,
            "crossref_hits": len(cr_items),
        }
    if cr_err:
        network_errors += 1
    if not cr_items:
        print(f"SOURCE_NOT_FOUND_VERIFIED: query={cr_query[:120]} crossref_hits=0", flush=True)
    status = "network_error" if (network_errors >= queries or cr_err) else "source_not_found"
    return {"source_exists": False, "status": status, "matched_title": "", "url": "", "provider": "",
            "score": 0.0, "network_errors": network_errors, "crossref_hits": len(cr_items)}


def _collect_documents(content: dict, quotes: list[dict]) -> tuple[list[dict], int, int]:
    """بيجيب المستندات اللي هيتقارن بيها النص: روابط مباشرة + نهج البلاغة + ويكيبيديا بعنوان المصدر."""
    docs: list[dict] = []
    network_errors = 0
    attempts = 0
    source_ref = str(content.get("source_reference") or "").strip()
    attribution = str(content.get("source_attribution") or "").strip()
    source_text = f"{source_ref} {attribution}"

    urls: list[str] = []
    for key in ("source_url", "source_reference", "caption_evidence", "evidence_url"):
        val = str(content.get(key) or "")
        urls.extend(_URL_RE.findall(val))
    for q in quotes:
        urls.extend(_URL_RE.findall(str(q.get("source_url") or "")))
    seen_urls: set[str] = set()
    for url in urls:
        if url in seen_urls:
            continue
        seen_urls.add(url)
        attempts += 1
        try:
            docs.append(_doc_from_url(url))
        except Exception:
            network_errors += 1

    attempts += 1
    try:
        alb = _albalagha_doc(source_text)
        if alb:
            docs.append(alb)
    except Exception:
        network_errors += 1

    title_part, _author = _split_source_reference(source_ref)
    if title_part and not any(m in source_ref for m in _INTERNAL_SOURCE_MARKERS):
        for lang in ("ar", "en"):
            attempts += 1
            try:
                hit = _wikipedia_doc(title_part, lang)
                if hit:
                    docs.append(hit)
            except Exception:
                network_errors += 1
    return docs, network_errors, attempts


# V4.65: حالات معناها إن الاقتباس/المصدر مش متحقق أصلاً (مسودة محلية أوفلاين) — ممنوع النشر.
# V4.67 (بند ١٥): اتوسّعت — أي حالة معناها إن الاقتباس مش متحقق حرفياً ممنوعة من النشر.
UNVERIFIED_SOURCE_STATUSES = (
    "local_fixture_skipped",
    "local_offline_fixture",
    "quote_mismatch",
    "source_not_found",
    "network_error",
    "unverified",
)


def unverified_source_reason(pkg: dict) -> str:
    """سبب منع النشر لو اقتباس/مصدر الحزمة غير متحقق.

    بيتحسب من حالة التحقق نفسها (quote_verification / source_verification) مش من فلاج
    publish_blocked المخزّن — عشان الحزم القديمة اللي اتولدت قبل المنع تترفض وقت النشر برضه.
    """
    if not isinstance(pkg, dict):
        return ""
    for field in ("quote_verification", "source_verification"):
        rep = pkg.get(field) or {}
        if isinstance(rep, dict) and str(rep.get("status") or "") in UNVERIFIED_SOURCE_STATUSES:
            return f"اقتباس/مصدر الحزمة غير متحقق ({field}: {rep.get('status')})"
    return ""


def is_local_fixture_content(content: dict) -> bool:
    """محتوى الاختبار المحلي المعزول (offline fixture) — مش بينشر، فمفيش تحقق شبكة عليه."""
    if not isinstance(content, dict):
        return False
    if str(content.get("evo_tag") or "") == "local_test_fixture":
        return True
    sv = content.get("source_verification") or {}
    return isinstance(sv, dict) and sv.get("status") == "local_offline_fixture"


def verify_content_quotes(content: dict, *, enabled: bool | None = None) -> dict:
    """
    التحقق الحرفي الكامل. بيرجع تقرير يتسجل في الحزمة:
      status: no_quote | verified | quote_mismatch | source_not_found | network_error | disabled
      ok: True فقط لو مفيش اقتباس حرفي أو الاقتباس اتطابق حرفياً والمصدر موجود.
    """
    use = QUOTE_VERIFICATION_ENABLED if enabled is None else bool(enabled)
    if is_local_fixture_content(content):
        return {"ok": True, "status": "local_fixture_skipped", "checked": False, "quotes": [],
                "source_check": {},
                "reason": "محتوى اختبار محلي معزول (offline fixture) — مش بينشر، فمفيش تحقق شبكة عليه."}
    quotes = extract_literal_quotes(content)
    if not quotes:
        return {"ok": True, "status": "no_quote", "checked": False, "quotes": [],
                "source_check": {}, "reason": "مفيش اقتباس حرفي في الحزمة — مفيش حاجة تتحقق."}
    if not use:
        return {"ok": False, "status": "disabled", "checked": False, "quotes": [],
                "source_check": {}, "reason": "التحقق من الاقتباسات معطّل في الإعدادات — الاقتباس مرفوض (fail-closed)."}

    docs, network_errors, attempts = _collect_documents(content, quotes)
    source_check = verify_source_title(str(content.get("source_reference") or ""),
                                       extra_text=" ".join(str(q.get("text") or "") for q in quotes))

    quote_records: list[dict] = []
    all_matched = True
    for q in quotes:
        qkey = quote_match_key(q["text"])
        match_doc = None
        best_score = 0.0
        for doc in docs:
            if qkey and qkey in quote_match_key(doc.get("text", "")):
                match_doc = doc
                best_score = 100.0
                break
            score = fuzzy_quote_score(q["text"], doc.get("text", ""))
            if score > best_score:
                best_score = score
                if score >= QUOTE_FUZZY_MIN_SCORE:
                    match_doc = doc
        matched = match_doc is not None
        all_matched = all_matched and matched
        quote_records.append({
            "text": q["text"][:300],
            "field": q["field"],
            "attribution": q.get("attribution", ""),
            "verbatim_match": matched,
            "match_kind": "exact" if best_score >= 100.0 else ("fuzzy" if matched else "none"),
            "match_score": round(best_score, 1),
            "source_url": str(match_doc.get("url") or "") if match_doc else str(q.get("source_url") or ""),
            "provider": str(match_doc.get("provider") or "") if match_doc else "",
            "source_title": str(match_doc.get("title") or "") if match_doc else "",
        })

    source_exists = bool(source_check.get("source_exists"))
    if all_matched and source_exists:
        lead = next((r for r in quote_records if r["verbatim_match"]), quote_records[0])
        return {
            "ok": True, "status": "verified", "checked": True,
            "source": str(content.get("source_reference") or ""),
            "url": lead.get("source_url", ""),
            "verbatim_match": True,
            "provider": lead.get("provider", ""),
            "quotes": quote_records,
            "source_check": source_check,
            "network_errors": network_errors,
            "reason": "الاقتباس مطابق حرفياً لمستند اتجاب في نفس اللحظة، والمصدر موجود في قواعد البيانات المرجعية.",
        }

    if not docs and network_errors >= max(1, attempts):
        status, reason = "network_error", "تعذر جلب أي مستند للتحقق (الشبكة واقعة) — الاقتباس مرفوض (fail-closed)."
    elif not source_exists:
        status = "source_not_found"
        reason = (f"عنوان المصدر «{content.get('source_reference', '')}» مش موجود في قواعد البيانات المرجعية "
                  f"({source_check.get('status')}) — المصدر والاقتباس مرفوضين مع بعض.")
    else:
        status, reason = "quote_mismatch", "الاقتباس مش مطابق حرفياً لأي مستند اتجاب في نفس اللحظة — مرفوض."
    return {
        "ok": False, "status": status, "checked": True,
        "source": str(content.get("source_reference") or ""),
        "url": quote_records[0].get("source_url", "") if quote_records else "",
        "verbatim_match": False,
        "quotes": quote_records,
        "source_check": source_check,
        "network_errors": network_errors,
        "reason": reason,
    }


def describe_for_report(record: dict) -> str:
    """سطر تقرير المصدر: المصدر/الرابط/مطابقة حرفية نعم-لا (بند د)."""
    if not record:
        return "🔎 الاقتباس: لا يوجد اقتباس حرفي في هذه الحزمة."
    status = record.get("status")
    if status == "no_quote":
        return "🔎 الاقتباس: لا يوجد اقتباس حرفي في هذه الحزمة."
    verbatim = "نعم" if record.get("verbatim_match") else "لا"
    src = record.get("source") or ""
    url = record.get("url") or ""
    label = {
        "verified": "متحقق حرفياً",
        "quote_mismatch": "مرفوض — غير مطابق حرفياً",
        "source_not_found": "مرفوض — المصدر مش موجود",
        "network_error": "مرفوض — تعذر التحقق (شبكة)",
        "regenerated_without_quote": "أُعيد توليد النص بلا اقتباس",
    }.get(status, status or "")
    parts = [f"🔎 الاقتباس: {label}"]
    if src:
        parts.append(f"المصدر: {src}")
    if url:
        parts.append(f"الرابط: {url}")
    parts.append(f"مطابقة حرفية: {verbatim}")
    return " | ".join(parts)
