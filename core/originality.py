"""V5.28 (بند ٣٦٦): قياس نسبة المحتوى الأصلي في كل حزمة — تتبّع بس، مفيش تغيير في المحتوى.

ليه: سياسة «التعديل الأدنى» في فيسبوك بتقلّل توزيع الفيديو اللي كله stock + TTS + نص على
الشاشة. الرقم ده بيخلّي القرار قابل للقياس بدل التخمين: كل بوست بيطلع بسطر
`ORIGINALITY: ratio=… llm_chars=… total_chars=… elements=…`، وبيتخزن في `build_report`
وتقرير الحصاد الشهري بيجمعه.

التعريف المستخدم (بسيط ومقصود): النص الأصلي = الحروف اللي كتبها الموديل للحزمة دي (سرد
المشاهد، الكابشن، سؤال الإغلاق، العنوان الفرعي، الفكرة/الدليل/التطبيق). النص غير الأصلي =
نص عنصر المكتبة المعاد استخدامه (لو الحزمة مبنية من مكتبة) + نص الوصف الجاهز.
"""

from __future__ import annotations

# الحقول اللي بتتحسب كـ«نص أصلي» في أي صيغة محتوى
_ORIGINAL_FIELDS = (
    "title", "cover_hook", "cover_subtitle", "caption", "caption_idea", "caption_evidence",
    "caption_application", "closing_question", "closing_takeaway", "core_concept",
    "source_reference", "search_phrase",
)


def _txt(value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(_txt(v) for v in value)
    if isinstance(value, dict):
        return " ".join(_txt(v) for v in value.values())
    return str(value or "")


def _content_chars(content: dict) -> int:
    total = 0
    for key in _ORIGINAL_FIELDS:
        total += len(_txt(content.get(key)).strip())
    for sc in (content.get("scenes") or []):
        if isinstance(sc, dict):
            total += len(_txt(sc.get("narration")).strip())
    for sl in (content.get("slides") or []):
        if isinstance(sl, dict):
            total += len(_txt(sl.get("heading")).strip()) + len(_txt(sl.get("body")).strip())
    return total


def measure(content: dict | None, *, from_library: bool = False) -> dict:
    """نسبة المحتوى الأصلي في الحزمة. بيرجّع dict جاهز للطبع والتخزين."""
    content = content if isinstance(content, dict) else {}
    total = _content_chars(content)
    elements = []
    for name, key in (("hook", "cover_hook"), ("caption", "caption"),
                      ("closing_question", "closing_question"),
                      ("script", "scenes"), ("analysis", "caption_evidence"),
                      ("card_text", "slides")):
        if content.get(key):
            elements.append(name)
    if from_library:
        # عنصر المكتبة مكتوب قبل كده بواسطة الموديل، لكنه **مش أصلي للحزمة دي** — بيتحسب
        # ضمن الإجمالي ومش ضمن الأصلي، فالرقم يفضح الاعتماد على المكتبة.
        llm_chars = 0
    else:
        llm_chars = total
    ratio = round((llm_chars / total), 3) if total else 0.0
    return {
        "ratio": ratio,
        "llm_chars": int(llm_chars),
        "total_chars": int(total),
        "elements": elements,
        "from_library": bool(from_library),
    }


def format_line(rep: dict) -> str:
    rep = rep or {}
    return (f"ORIGINALITY: ratio={rep.get('ratio', 0)} llm_chars={rep.get('llm_chars', 0)} "
            f"total_chars={rep.get('total_chars', 0)} "
            f"elements={','.join(rep.get('elements') or []) or '-'} "
            f"source={'library' if rep.get('from_library') else 'llm'}")


def monthly_harvest(entries: list) -> dict:
    """تجميع شهري بسيط: متوسط النسبة وعدد الحزم اللي جاية من المكتبة."""
    vals = [float((e or {}).get("ratio") or 0) for e in (entries or []) if isinstance(e, dict)]
    if not vals:
        return {"packages": 0, "avg_ratio": 0.0, "library_packages": 0}
    lib = sum(1 for e in entries if isinstance(e, dict) and e.get("from_library"))
    return {"packages": len(vals), "avg_ratio": round(sum(vals) / len(vals), 3),
            "library_packages": lib}


# ==================== V5.29: حاجز «التعديل الأدنى» ====================
# قرار المالك: شرط **ثنائي** — كل ريل لازم فيه عنصر أصلي واحد على الأقل من أربعة.
# النسبة الرقمية (0.35) تتطبع كمقترح بس لحد ما تتراجع على ١٠ ريلز حقيقية.

PROPOSED_MIN_RATIO = 0.35

_COMPARISON_MARKERS = ("مقابل", "بينما", "أكثر من", "أقل من", "في حين", " vs ", "بالمقارنة")


def _sentences(text: str) -> list:
    import re as _re
    return [x.strip() for x in _re.split(r"[.!؟?\n]+", str(text or "")) if x.strip()]


def _all_narration(content: dict) -> str:
    parts = []
    for sc in (content.get("scenes") or []):
        if isinstance(sc, dict):
            parts.append(str(sc.get("narration") or ""))
    return " ".join(parts)


def original_elements(content: dict) -> dict:
    """العناصر الأصلية الموجودة في الحزمة (واحد على الأقل مطلوب للنشر).

    العناصر الأربعة (قرار المالك):
      1. `closing_question`: سؤال تفاعل واضح في آخر الكابشن.
      2. `analysis`: تحليل/رأي مكتوب (٢-٣ جمل) مش تكرار للسرد.
      3. `comparison`: مقارنة صريحة بين حاجتين.
      4. `sourced_fact`: رقم/معلومة موثّقة بمصدر، ومش موجودة في التعليق الصوتي.
    """
    content = content if isinstance(content, dict) else {}
    found = []
    narration = _all_narration(content)

    cq = str(content.get("closing_question") or "").strip()
    if cq and ("?" in cq or "؟" in cq):
        found.append("closing_question")

    analysis = " ".join(str(content.get(k) or "") for k in ("caption_analysis", "caption_evidence",
                                                            "caption_application"))
    analysis = analysis.strip()
    if analysis:
        sents = _sentences(analysis)
        if len(sents) >= 2 and narration and analysis[:40] not in narration:
            found.append("analysis")
        elif len(sents) >= 2 and not narration:
            found.append("analysis")

    caption_all = " ".join(str(content.get(k) or "") for k in
                           ("caption", "caption_idea", "caption_evidence", "caption_application"))
    low = caption_all.lower()
    if any(m in low for m in _COMPARISON_MARKERS):
        found.append("comparison")

    src = str(content.get("source_reference") or content.get("source_url") or "").strip()
    import re as _re
    digits = _re.findall(r"\d+", caption_all)
    if src and digits:
        # الرقم لازم يكون في الكابشن ومش موجود في السرد (وإلا فهو مجرد تكرار للصوت)
        if not any(d in narration for d in digits):
            found.append("sourced_fact")

    return {"found": found, "ok": bool(found), "count": len(found)}


def gate_line(rep: dict, elements: dict) -> str:
    measured = float((rep or {}).get("ratio") or 0)
    return (f"ORIGINALITY_GATE: proposed_min={PROPOSED_MIN_RATIO} measured={measured} "
            f"would_block={str(measured < PROPOSED_MIN_RATIO).lower()} "
            f"elements={','.join(elements.get('found') or []) or '-'} "
            f"hard_element_gate={'pass' if elements.get('ok') else 'block'}")
