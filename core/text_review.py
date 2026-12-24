"""
V4.55 (بند 1): دمج فحوصات النص في **مرورين** بدل أربع فحوصات متفرقة.

الوضع قبل V4.55: أربع وحدات منفصلة (`quote_guard`، `text_integrity`، `word_integrity`،
`grammar_guard`) وكل واحدة فيها جزء بالموديل، فالحزمة الواحدة كانت بتعمل أكتر من نداء
LLM لنفس النص وبتطلع أربع تقارير مختلفة الشكل.

الوضع بعد V4.55:

  1) **مرور حتمي واحد** (`deterministic_review`) — بيغطي الميكانيكا كلها بلا أي شبكة:
     حروف غريبة/شبه عربية، همزات القطع والوصل، أخطاء إملائية قاطعة، كلمات عربية مشوّهة
     (التصحيح الحتمي + المتعلَّم)، ومطابقة الصفة والموصف. بيشتغل أوفلاين بالكامل.

  2) **مراجعة تحريرية واحدة بالموديل** (`editorial_review`) — نداء واحد لكل حزمة بيمشي على
     قواعد الدقة كلها مرة واحدة، وبيرجع **قايمة مشاكل منظمة** (نوع المشكلة/الموضع/النص/
     الاقتراح/الثقة)، وبيستخدم نفس نداء الحكم اللغوي للكلمات المجهولة اللي الحتمي مالقهاش حل.

أي عيب جديد في المستقبل بيتضاف لقايمة الأنواع دي جوه المرورين، مش كفحص خامس.

السياسة (زي ما هي، ومطبَّقة هنا حرفياً): **الإيجابية الكاذبة أغلى من تفويت خطأ** —
أي شك = النص يعدي ويتسجل «غير متحقق منه»، مش يترفض. الرفض باقي بس للحالات المؤكدة اللي
كانت بترفض قبل V4.55: حرف غريب غير قابل للتصحيح، وكلمة مشوّهة بثقة عالية من غير تصحيح
واضح بعد إعادة توليد واحدة.
"""
from __future__ import annotations

from core import config
from core import grammar_guard as gg
from core import text_integrity as ti
from core import word_integrity as wi

# أنواع المشاكل المسموحة في القايمة الموحّدة (أي عيب جديد يتضاف هنا)
ISSUE_TYPES = (
    "foreign_char",      # حرف خارج النطاقات أو شبه عربي
    "garbled_word",      # كلمة عربية مشوّهة/مخترعة
    "hamza",             # همزة قطع/وصل
    "spelling",          # خطأ إملائي قاطع
    "agreement",         # مطابقة الصفة والموصف
    "grammar",           # نحو من الموديل
    "accuracy",          # مخالفة لقواعد الدقة (ادعاء بلا دليل، نسبة مش متحققة…)
    "unsupported_claim", # ادعاء واقعي بلا مصدر يسنده
    "meaning",           # V4.74: كلمة صحيحة إملائياً بس غلط في السياق
    "other",
)


def _corr(kind: str, field: str, before: str, after: str, position: int, reason: str, method: str) -> dict:
    return {
        "type": kind if kind in ISSUE_TYPES else "other",
        "field": str(field or ""),
        "before": str(before or ""),
        "after": str(after or ""),
        "position": int(position if isinstance(position, int) else -1),
        "reason": str(reason or "")[:240],
        "method": str(method or ""),
    }


def _issue(kind: str, field: str, text: str, suggestion: str = "", *, position: int = -1,
           confidence: str = "", reason: str = "") -> dict:
    return {
        "type": kind if kind in ISSUE_TYPES else "other",
        "field": str(field or ""),
        "text": str(text or "")[:300],
        "suggestion": str(suggestion or "")[:300],
        "position": int(position if isinstance(position, int) else -1),
        "confidence": str(confidence or ""),
        "reason": str(reason or "")[:240],
    }


# ==================== المرور 1: الحتمي (بلا شبكة) ====================
def deterministic_review(content: dict) -> dict:
    """
    مرور حتمي واحد لكل الميكانيكا: حروف + كلمات + همزات/إملاء/مطابقة.
    بيرفع `TextIntegrityError` للحرف الغريب غير القابل للتصحيح (نفس قدرة V4.52 محفوظة).
    ما بيرفعش أي رفض للكلمات هنا — الحكم النهائي للكلمات المشوّهة في المرور التحريري.
    """
    report = {
        "pass": "deterministic", "ok": True, "offline": True,
        "fields_checked": 0, "corrections": [], "issues": [], "unverified": [],
        "engines": {"chars": {}, "words": {}, "grammar": {}},
    }
    if not isinstance(content, dict):
        return report

    # (أ) الحروف الغريبة/شبه العربية — نفس الحارس والقدرة على الرفض
    chars = ti.sanitize_content(content)
    report["engines"]["chars"] = chars
    for c in (chars.get("corrections") or []):
        report["corrections"].append(_corr(
            "foreign_char", c.get("field", ""), str(c.get("char") or ""), str(c.get("replacement") or ""),
            int(c.get("index", -1)), str(c.get("reason") or ""), "confusable_map",
        ))
    report["fields_checked"] = int(chars.get("fields_checked") or 0)

    # (ب) الكلمات — التصحيح الحتمي/المتعلَّم فقط، بلا أي نداء
    words: dict = {}
    if config.WORD_INTEGRITY_ENABLED:
        words = wi.check_content(content, allow_llm=False)
        report["engines"]["words"] = words
        for c in (words.get("corrections") or []):
            report["corrections"].append(_corr(
                "garbled_word", c.get("field", ""), str(c.get("word") or ""), str(c.get("replacement") or ""),
                int(c.get("start", -1)), str(c.get("reason") or ""), str(c.get("method") or ""),
            ))
        report["unverified"].extend([str(w) for w in (words.get("unverified") or [])])
        report["fields_checked"] = max(report["fields_checked"], int(words.get("fields_checked") or 0))

    # (ج) اللغة — الحتمي فقط (همزات/إملاء/مطابقة)، بلا أي نداء
    if config.GRAMMAR_GUARD_ENABLED:
        gram = gg.check_content(content, allow_llm=False)
        report["engines"]["grammar"] = gram
        for c in (gram.get("corrections") or []):
            kind = "hamza" if "همزة" in str(c.get("reason") or "") else (
                "agreement" if "الصفة" in str(c.get("reason") or "") else "spelling"
            )
            report["corrections"].append(_corr(
                kind, c.get("field", ""), str(c.get("before") or ""), str(c.get("after") or ""),
                int(c.get("position", -1)), str(c.get("reason") or ""), "deterministic",
            ))
        report["unverified"].extend([str(u.get("text") or "") for u in (gram.get("unverified") or [])])
        report["fields_checked"] = max(report["fields_checked"], int(gram.get("fields_checked") or 0))

    report["ok"] = True
    return report


# ==================== المرور 2: التحريري (نداء واحد) ====================
def _collect_unknown_occurrences(content: dict) -> tuple[list[dict], list[dict]]:
    """كل المواضع النصية + الكلمات اللي الحتمي/المتعلَّم مالقهاش حل (مش محمية)."""
    occurrences: list[dict] = []
    if not isinstance(content, dict):
        return occurrences, []
    for container, key, field in wi._iter_text_fields(content):
        occurrences.extend(wi._scan_occurrences(container[key], field, container, key))
    learned_corr = (wi._learned().get("corrections") or {})
    pending = [
        o for o in occurrences
        if not o.get("protected") and not o.get("replacement")
        and not wi.deterministic_correction(o["word"])
        and not (learned_corr.get(o["norm"]) or {}).get("to")
    ]
    return occurrences, pending


def _editorial_payload(content: dict) -> list[dict]:
    """الحقول النصية اللي بتتبعت للمراجعة التحريرية (بسقف الحروف المعتمد)."""
    payload: list[dict] = []
    budget = int(config.GRAMMAR_GUARD_MAX_LLM_CHARS)
    used = 0
    for container, key, field in gg._iter_text_fields(content):
        text = str(container[key])
        if used + len(text) > budget:
            break
        used += len(text)
        payload.append({"field": field, "text": text})
    return payload


def _apply_meaning_issues(content: dict, issues: list[dict], report: dict) -> None:
    """V4.74 (بند ١): مشاكل «المعنى» من النداء التحريري الموحّد — بتتصلّح بنفس فلتر النحو
    (ثقة high + مطابقة حرفية + فرق حرفين بالكتير)، والباقي بيتسجل «غير متحقق» ومابيوقفش النشر."""
    if not isinstance(content, dict) or not issues:
        return
    fields = {field: (container, key) for container, key, field in gg._iter_text_fields(content)}
    for row in issues:
        if not isinstance(row, dict) or str(row.get("type") or "") != "meaning":
            continue
        field = str(row.get("field") or "").strip()
        if field not in fields:
            continue
        container, key = fields[field]
        text = str(container[key])
        probe = {
            "before": str(row.get("before") or ""),
            "after": str(row.get("after") or row.get("suggestion") or ""),
            "confidence": str(row.get("confidence") or "low"),
        }
        corr, why = gg._llm_correction_allowed(text, probe, field)
        if corr:
            container[key] = gg._apply(text, [corr])
            report["corrections"].append(_corr(
                "meaning", field, str(probe["before"]), str(probe["after"]),
                int(corr.get("position", -1)), str(row.get("reason") or why), "llm_meaning",
            ))
        else:
            report["unverified"].append(f"meaning:{field}:{str(probe['before'])[:40]}")


def _apply_grammar_issues(content: dict, issues: list[dict], report: dict) -> None:
    """تطبيق تصحيحات النحو من الموديل بنفس فلاتر الأمان القديمة (high + حرفي + فرق حرفين)."""
    if not isinstance(content, dict) or not issues:
        return
    fields = {field: (container, key) for container, key, field in gg._iter_text_fields(content)}
    for row in issues:
        if not isinstance(row, dict):
            continue
        field = str(row.get("field") or "").strip()
        if field not in fields:
            continue
        container, key = fields[field]
        text = str(container[key])
        probe = {
            "before": str(row.get("before") or row.get("text") or ""),
            "after": str(row.get("after") or row.get("suggestion") or ""),
            "confidence": str(row.get("confidence") or "low"),
        }
        corr, why = gg._llm_correction_allowed(text, probe, field)
        if corr:
            container[key] = gg._apply(text, [corr])
            report["corrections"].append(_corr(
                "grammar", field, corr["before"], corr["after"], int(corr.get("position", -1)),
                str(corr.get("reason") or ""), "llm",
            ))
        elif why:
            report["llm"]["rejected"] = int(report["llm"].get("rejected") or 0) + 1


def editorial_review(content: dict, *, deterministic: dict | None = None) -> dict:
    """
    المراجعة التحريرية الواحدة: نداء LLM واحد لكل حزمة، بيمشي على قواعد الدقة كلها ويرجع
    قايمة مشاكل منظمة + أحكام الكلمات المجهولة. «مش متأكد» = مايلمسش النص ويتسجل غير متحقق.
    بيرفع `WordIntegrityError` بس للكلمة المؤكدة مشوّهة من غير تصحيح واضح (نفس سلوك V4.52).
    """
    report = {
        "pass": "editorial", "ok": True, "fields_checked": 0,
        "issues": [], "corrections": [], "unverified": [], "claims_flagged": [],
        "llm": {"status": "not_called", "reason": "", "applied": 0, "rejected": 0},
    }
    if not isinstance(content, dict):
        report["llm"]["status"] = "empty"
        return report
    if not (config.WORD_INTEGRITY_ENABLED or config.GRAMMAR_GUARD_ENABLED):
        report["llm"] = {"status": "disabled", "reason": "الفحوصات مقفولة في الإعدادات", "applied": 0, "rejected": 0}
        return report
    if config.offline_mode():
        report["llm"] = {"status": "offline", "reason": "وضع أوفلاين/اختبار محلي — ممنوع أي نداء LLM", "applied": 0, "rejected": 0}
        return report
    if not wi._providers_configured():
        report["llm"] = {"status": "no_provider", "reason": "مفيش مفاتيح مزوّد AI مضبوطة", "applied": 0, "rejected": 0}
        return report

    occurrences, pending = _collect_unknown_occurrences(content)
    payload = _editorial_payload(content)
    report["fields_checked"] = len(payload)
    if not pending and not payload:
        report["llm"]["status"] = "not_needed"
        return report

    unique: dict[str, dict] = {}
    for occ in pending:
        if occ["norm"] not in unique:
            unique[occ["norm"]] = {"word": occ["word"], "norm": occ["norm"], "context": occ["context"]}
    items = list(unique.values())[: int(config.WORD_INTEGRITY_MAX_LLM_WORDS)]

    res = wi._llm_adjudicate(items, editorial=payload)
    report["llm"] = {
        "status": res.get("status", ""), "reason": str(res.get("reason") or "")[:200],
        "applied": 0, "rejected": 0,
    }
    if res.get("status") != "ok":
        # fail-open: مفيش حكم = الكلمات تعدي وتتسجل «غير متحقق منها»
        report["unverified"].extend([str(it.get("word") or "") for it in items])
        report["ok"] = True
        return report

    # (أ) أحكام الكلمات
    new_texts, unresolved = wi.apply_llm_verdicts(occurrences, res.get("verdicts") or {})
    for occ in occurrences:
        if occ.get("replacement") and occ.get("container") is not None:
            occ["container"][occ["key"]] = new_texts[id(occ["text"])]
            report["corrections"].append(_corr(
                "garbled_word", occ.get("field", ""), occ["word"], occ["replacement"],
                int(occ.get("start", -1)), str(occ.get("reason") or ""), str(occ.get("method") or "llm"),
            ))
    for occ in pending:
        if not occ.get("replacement") and not occ.get("garbled"):
            word = str(occ.get("word") or "")
            if word and word not in report["unverified"]:
                report["unverified"].append(word)

    # (ب) قايمة المشاكل المنظمة (نحو + دقة)
    raw_issues = res.get("issues") or []
    grammar_rows: list[dict] = []
    meaning_rows: list[dict] = []
    for row in raw_issues:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("type") or "other").strip().lower()
        if kind not in ISSUE_TYPES:
            kind = "other"
        if kind == "grammar" and (row.get("before") or row.get("after")):
            grammar_rows.append(row)
        if kind == "meaning" and (row.get("before") or row.get("after")):
            meaning_rows.append(row)
        item = _issue(
            kind, row.get("field", ""), row.get("text", ""), row.get("suggestion", ""),
            position=int(row.get("position") or -1), confidence=str(row.get("confidence") or ""),
            reason=str(row.get("reason") or ""),
        )
        if kind in ("accuracy", "unsupported_claim") and item["text"]:
            report["claims_flagged"].append(item)
        elif kind not in ("grammar", "meaning"):
            report["issues"].append(item)
    _apply_grammar_issues(content, grammar_rows, report)
    # V4.74 (بند ١): مشاكل المعنى جاية من نفس النداء التحريري الموحّد — مش نداء تاني.
    _apply_meaning_issues(content, meaning_rows, report)

    # (ج) سقف التصحيحات: عدد كبير = النص محتاج مراجعة بشرية (مفيش رفض)
    cap = int(config.GRAMMAR_GUARD_MAX_CORRECTIONS) + int(config.WORD_INTEGRITY_MAX_CORRECTIONS)
    if len(report["corrections"]) > cap:
        report["needs_review"] = True
        report["review_reason"] = f"عدد تصحيحات المراجعة كبير ({len(report['corrections'])}) — راجع النص"

    if unresolved:
        # الكلمة المؤكدة مشوّهة من غير تصحيح واضح = نفس رفض V4.52 (بعد إعادة توليد واحدة في brain)
        report["ok"] = False
        wi._raise_unresolved(unresolved, report["corrections"])
    return report


# ==================== الواجهة الموحّدة ====================
def skipped_editorial(reason: str = "editorial=False") -> dict:
    return {
        "pass": "editorial", "ok": True, "issues": [], "corrections": [], "unverified": [],
        "claims_flagged": [], "llm": {"status": "skipped", "reason": reason, "applied": 0, "rejected": 0},
        "fields_checked": 0,
    }


def combine_reports(det: dict, ed: dict) -> dict:
    """يوحّد تقرير المرور الحتمي وتقرير المراجعة التحريرية في تقرير واحد (نفس شكل review_content)."""
    det = det or {}
    ed = ed or {}
    report = {
        "ok": bool(det.get("ok", True) and ed.get("ok", True)),
        "passes": ["deterministic", "editorial"],
        "pass_count": 2,
        "offline": bool(det.get("offline", True)),
        "fields_checked": max(int(det.get("fields_checked") or 0), int(ed.get("fields_checked") or 0)),
        "corrections": list(det.get("corrections") or []) + list(ed.get("corrections") or []),
        "issues": list(ed.get("issues") or []),
        "claims_flagged": list(ed.get("claims_flagged") or []),
        "unverified": list(dict.fromkeys(list(det.get("unverified") or []) + list(ed.get("unverified") or []))),
        "llm": dict(ed.get("llm") or {}),
        "deterministic": det,
        "editorial": ed,
        # توافق خلفي: التقارير القديمة بشكلها
        "text_integrity": det.get("engines", {}).get("chars", {}),
        "word_integrity": det.get("engines", {}).get("words", {}),
        "grammar_guard": det.get("engines", {}).get("grammar", {}),
    }
    return report


def review_content(content: dict, *, editorial: bool = True) -> dict:
    """
    المرورين مع بعض: الحتمي أولاً (بيرفض الحرف الغريب غير القابل للتصحيح)، وبعده التحريري.
    بيرجع تقرير واحد موحّد + التقارير القديمة بشكلها (للتوافق مع التقارير والتليجرام).
    """
    det = deterministic_review(content)
    ed = editorial_review(content, deterministic=det) if editorial else skipped_editorial()
    return combine_reports(det, ed)


def legacy_reports(report: dict) -> dict:
    """ترجع التقارير التلاتة بشكلها القديم (text_integrity / word_integrity / grammar_guard)."""
    if not isinstance(report, dict):
        return {"text_integrity": {}, "word_integrity": {}, "grammar_guard": {}}
    return {
        "text_integrity": report.get("text_integrity") or {},
        "word_integrity": report.get("word_integrity") or {},
        "grammar_guard": report.get("grammar_guard") or {},
    }


def describe_report(report: dict) -> str:
    """سطر مختصر لتقرير الحزمة/التليجرام."""
    if not isinstance(report, dict):
        return "مراجعة النص: متوقفة"
    corr = report.get("corrections") or []
    parts = [f"مرورين (حتمي + تحريري) | حقول: {report.get('fields_checked', 0)}"]
    if corr:
        samples = "، ".join(f"«{c.get('before', '')}» ← «{c.get('after', '')}»" for c in corr[:3])
        parts.append(f"تصحيحات: {len(corr)} ({samples})")
    else:
        parts.append("تصحيحات: 0")
    if report.get("issues"):
        parts.append(f"مشاكل: {len(report['issues'])}")
    if report.get("unverified"):
        parts.append(f"غير متحقق منه: {len(report['unverified'])}")
    status = (report.get("llm") or {}).get("status", "")
    if status:
        parts.append(f"المراجعة التحريرية: {status}")
    return " | ".join(parts)
