"""V4.69 (عيب ٢): حارس المعنى — كلمات صحيحة إملائياً وغلط في السياق.

الحزمة #24434ec4 فيها «التاني في الكلام» والمقصود «التأني في الكلام». الفحص الإملائي مش بيمسكها
لأن «التاني» كلمة عربية سليمة (بمعنى الثاني). الطبقة هنا بتقرا السياق:

  1. مسح حتمي بلا شبكة: أنماط ضيقة (كلمة + اللي بعدها) بتميّز الاستخدام الغلط من السليم.
     مثال: «التاني في الكلام/القول/الرد/الفعل» = التأني، بينما «اليوم التاني» سليم ومش بيتلمس.
     - النوع "spelling": خطأ رسم/همزة/تاء مربوطة -> بيتصلّح ويتسجل.
     - النوع "meaning": الكلمة صحيحة إملائياً بس غلط في المعنى -> ممنوع يتصلّح باليد؛ الحزمة تتعاد توليدها.
  2. مراجعة معنى رخيصة بالموديل (اختيارية): سؤال واحد قصير هل فيه كلمة غلط في السياق، وبترجع
     المشاكل الواضحة بس. لو النداء فشل أو مفيش مفاتيح، الحارس بيسجّل «مفيش حكم» ويمشي (fail-open):
     النداء مش حاجز دائم، والمسح الحتمي فوق هو الحاجز.
"""
from __future__ import annotations

import re
import time

from core import config

# (نمط، التصحيح، السبب، النوع) — كل نمط ضيق عمداً: كلمة + سياق يخلّي الاستخدام الغلط مؤكد.
CONTEXT_RULES = (
    (re.compile(r"التاني\s+(?:في|فى)\s+(الكلام|القول|الرد|الفعل|القراءة|التفكير|الحكم|العمل|الخطوة)"),
     "التأني", "«التاني» بمعنى الثاني مش التأني — السياق هنا تأنٍّ في الكلام/الفعل", "meaning"),
    (re.compile(r"التمهل\s+و\s*التاني\b"), "التمهل والتأني", "«التاني» بمعنى الثاني مش التأني", "meaning"),
    (re.compile(r"(?:إنشاء|انشاء|ان شاء)\s+الله"), "إن شاء الله", "«إن شاء الله» تُكتب منفصلة", "spelling"),
    (re.compile(r"\bالأن\b"), "الآن", "«الأن» همزة وصل غلط — الصحيح «الآن»", "spelling"),
    (re.compile(r"\bهاذا\b"), "هذا", "«هاذا» زيادة ألف — الصحيح «هذا»", "spelling"),
    (re.compile(r"\bهاذه\b"), "هذه", "«هاذه» زيادة ألف — الصحيح «هذه»", "spelling"),
    (re.compile(r"\bالذى\b"), "الذي", "ياء في آخر «الذي» — الصحيح بالياء المهملة", "spelling"),
    (re.compile(r"\bإبن\b"), "ابن", "«ابن» بهمزة وصل", "spelling"),
    (re.compile(r"\bشئ\b"), "شيء", "«شئ» ناقصة — الصحيح «شيء»", "spelling"),
    (re.compile(r"\bمسؤل\b"), "مسؤول", "«مسؤل» ناقصة واو — الصحيح «مسؤول»", "spelling"),
    (re.compile(r"\bإمرأة\b"), "امرأة", "«امرأة» بهمزة وصل", "spelling"),
    (re.compile(r"\bحكايه\b"), "حكاية", "تاء مربوطة مش هاء", "spelling"),
)

TEXT_FIELDS = ("title", "caption", "hook", "script", "post_text", "body")
LIST_FIELDS = ("interaction_questions", "questions", "key_points")


def scan_text(text: str) -> list[dict]:
    """كل الأخطاء السياقية في نص واحد (بلا أي نداء شبكة)."""
    body = str(text or "")
    found: list[dict] = []
    if not body.strip():
        return found
    for pattern, suggested, reason, kind in CONTEXT_RULES:
        for match in pattern.finditer(body):
            found.append({
                "found": match.group(0),
                "suggested": suggested,
                "reason": reason,
                "kind": kind,
                "position": match.start(),
                "excerpt": body[max(0, match.start() - 30):match.end() + 30],
            })
    return found


def scan_content(content: dict) -> list[dict]:
    """مسح كل الحقول النصية اللي بتتنشر: العنوان، الكابشن، الخطاف، السكريبت، أسئلة التفاعل."""
    if not isinstance(content, dict):
        return []
    found: list[dict] = []
    for field in TEXT_FIELDS:
        val = content.get(field)
        if isinstance(val, str) and val.strip():
            for item in scan_text(val):
                item["field"] = field
                found.append(item)
    for key in LIST_FIELDS:
        vals = content.get(key)
        if isinstance(vals, list):
            for idx, val in enumerate(vals):
                if isinstance(val, str):
                    for item in scan_text(val):
                        item["field"] = f"{key}[{idx}]"
                        found.append(item)
    return found


def apply_fixes(content: dict, findings: list[dict] | None = None) -> list[dict]:
    """تصحيح أخطاء الرسم الواضحة في مكانها وتسجيلها. مشاكل المعنى مش بتتصلّح هنا أبداً."""
    if not isinstance(content, dict):
        return []
    items = findings if findings is not None else scan_content(content)
    applied: list[dict] = []
    for item in items:
        if str(item.get("kind") or "spelling") != "spelling":
            continue  # مشكلة معنى: ممنوع تتصلّح باليد — الحزمة تتعاد توليدها
        field = str(item.get("field") or "")
        found = str(item.get("found") or "")
        suggested = str(item.get("suggested") or "")
        if not field or not found or not suggested or found == suggested:
            continue
        if field.endswith("]") and "[" in field:
            key, idx_raw = field[:-1].split("[", 1)
            try:
                idx = int(idx_raw)
            except ValueError:
                continue
            vals = content.get(key)
            if isinstance(vals, list) and 0 <= idx < len(vals) and isinstance(vals[idx], str) and found in vals[idx]:
                vals[idx] = vals[idx].replace(found, suggested, 1)
                applied.append({"field": field, "before": found, "after": suggested, "reason": item.get("reason", "")})
            continue
        cur = content.get(field)
        if isinstance(cur, str) and found in cur:
            content[field] = cur.replace(found, suggested, 1)
            applied.append({"field": field, "before": found, "after": suggested, "reason": item.get("reason", "")})
    return applied


# V4.81 (بند ١٨٩): كاش لمراجعة المعنى — نفس النص مايتدفعش للموديل مرتين.
# ٧٠ رسالة quota في تشغيلة واحدة كانت بتضيع على نداءات متكررة لنفس النص.
_CACHE_FILE_NAME = "meaning_review_cache.json"
_CACHE_MAX = 300


def _cache_path():
    from pathlib import Path
    return Path(str(config.MEMORY_DIR)) / _CACHE_FILE_NAME


def _cache_load() -> dict:
    try:
        import json
        p = _cache_path()
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _cache_save(data: dict) -> None:
    try:
        import json
        p = _cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        if len(data) > _CACHE_MAX:
            for k in list(data)[: len(data) - _CACHE_MAX]:
                data.pop(k, None)
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def llm_meaning_review(content: dict) -> dict:
    """مراجعة معنى رخيصة قبل الإرسال/النشر: سؤال واحد قصير للموديل.

    بترجع {"checked": bool, "issues": [...]}. أي فشل (أوفلاين، مفيش مفاتيح، مهلة، رد مش مفهوم)
    معناه checked=False وissues=[] — يعني مفيش حكم، ومفيش حجب بلا دليل.
    """
    out: dict = {"checked": False, "issues": []}
    if not bool(getattr(config, "MEANING_LLM_REVIEW_ENABLED", True)):
        return out
    # V4.88 (بند ٢٢٨): مراجعة المعنى اختيارية — ممنوعة تلمس الوقت المحجوز للتوليد.
    try:
        from core import brain as _brain
        if not _brain.llm_optional_time_allowed():
            out["reason"] = "time_reserved_for_generation"
            return out
    except Exception:  # noqa: BLE001
        pass
    text = "\n".join(str(content.get(k) or "") for k in TEXT_FIELDS if content.get(k))
    if not text.strip():
        return out
    import hashlib as _hashlib
    _key = _hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]
    _cache = _cache_load()
    if _key in _cache:
        _hit = _cache[_key]
        print("MEANING_REVIEW_CACHE_HIT: مش نداء جديد", flush=True)
        return {"checked": bool(_hit.get("checked")), "issues": list(_hit.get("issues") or []),
                "cached": True}
    try:
        from core import brain

        prompt = (
            "راجع النص العربي ده بصرامة لغوية واحدة بس: هل فيه كلمة صحيحة إملائياً بس غلط في السياق "
            "(زي «التاني في الكلام» والمقصود «التأني في الكلام»)؟\n"
            "ممنوع تقترح تحسينات أسلوبية أو تغيّر المعنى. لو النص سليم رجّع قايمة فاضية.\n"
            'رجّع JSON بالشكل: {"issues": [{"found": "...", "suggested": "...", "why": "..."}]}\n\n'
            f"النص:\n{text[:2500]}"
        )
        _deadline = time.monotonic() + float(getattr(config, "MEANING_REVIEW_TIMEOUT_SEC", 25.0))
        res = brain.generate_json_from_llm(prompt, required_key="issues", temperature=0.1,
                                           deadline_mono=_deadline, task="meaning_review")
        issues = res.get("issues") if isinstance(res, dict) else None
        if isinstance(issues, list):
            clean = []
            for item in issues[:6]:
                if isinstance(item, dict) and item.get("found") and item.get("suggested"):
                    clean.append({"found": str(item.get("found"))[:60], "suggested": str(item.get("suggested"))[:60],
                                  "why": str(item.get("why") or "")[:160], "field": "caption", "kind": "meaning"})
            out.update(checked=True, issues=clean)
            _cache[_key] = {"checked": True, "issues": clean}
            _cache_save(_cache)
    except Exception:  # noqa: BLE001 - مفيش حكم، مش حجب
        return out
    return out


def guard_content(content: dict, *, allow_llm: bool | None = None) -> dict:
    """الحارس الكامل: تصحيح رسم حتمي، ثم مسح معنى، ثم مراجعة الموديل لو متاحة.

    بيرجّع {"ok": bool, "corrected": [...], "issues": [...], "unfixed_spelling": [...], "llm_checked": bool}.
    ok=False معناه: فيه مشكلة معنى مش قابلة للتصحيح الآمن -> الحزمة تتعاد توليدها، مش تتبعت.
    """
    corrected = apply_fixes(content)
    remaining = scan_content(content)
    # V4.74 (بند ١): فحص المعنى بالـLLM نداء **اختياري**. النداء التحريري الموحّد بيغطي نفس القاعدة
    # (نوع issue = «meaning»)، فالحارس هنا بيعمل الحتمي بس لو مفيش مساحة نداء في سقف الحزمة.
    if allow_llm is None:
        try:
            from core import brain as _brain_cap
            allow_llm = _brain_cap.llm_optional_call_allowed()
        except Exception:  # noqa: BLE001
            allow_llm = True
    llm = llm_meaning_review(content) if allow_llm else {"checked": False, "issues": [], "reason": "no_llm_budget"}
    issues = [i for i in remaining if str(i.get("kind") or "spelling") == "meaning"]
    issues += list(llm.get("issues") or [])
    leftover_spelling = [i for i in remaining if str(i.get("kind") or "spelling") == "spelling"]
    return {"ok": not issues, "corrected": corrected, "issues": issues,
            "unfixed_spelling": leftover_spelling, "llm_checked": bool(llm.get("checked"))}
