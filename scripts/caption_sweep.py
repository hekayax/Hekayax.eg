"""V4.78 (بند ١٣٧-١٣٩): فحص الكابشن على **كل** عناصر المكتبة (١١٩٦) بنفس مسار الإنتاج.

كل عنصر بيتحوّل لحقول الكابشن بـ`brain.caption_fields_from_raw` — نفس الدالة اللي
`_generate_reel_script` بيستخدمها — وبعدها `build_structured_caption` وبعدها
`qa_gate.enforce_caption_quality` بنفس حقول الحزمة. مفيش نسخة تانية من المنطق هنا.

الشرط: صفر فشل. أي فشل بيطبع الـid + المتغيّر + سبب البوابة بالحرف + الكابشن كامل.
التشغيل: python3 scripts/caption_sweep.py [--limit N]
"""
from __future__ import annotations

import argparse
import json
import re as _re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import brain as _brain  # noqa: E402
from core import qa_gate as _qa  # noqa: E402

ITEMS = ROOT / "assets" / "library" / "items.json"

# هيدر الحلقة زي الإنتاج: العنوان + (الموسم - الحلقة - خريطة المحور). سطر مفيد ممنوع المنظّف يشيله،
# وخريطة المحور لازم تبقى من محور العنصر نفسه (بند ١٤١).
EP_LABEL = "الموسم 1 - الحلقة 03"
CAPTION_VARIANTS = ("plain", "episode")


def ep_label_for(pillar: str) -> str:
    """الليبل المحروق = تصنيف الحلقة نفسها بس (بند ١٤٦) — مفيش موسم ولا حلقة."""
    return _brain.pillar_label_ar(str(pillar or "")) or EP_LABEL


def build_caption_for_item(item: dict, variant: str = "plain", fields: dict | None = None,
                          hashtags: str | None = None) -> tuple[str, dict]:
    """نفس مسار الإنتاج: حقول الحزمة ⟵ هيدر + عبارة بحث ⟵ build_structured_caption."""
    title = str(item.get("title") or "").strip()
    pillar = str(item.get("pillar") or "")
    if fields is None:
        fields, _flags = _brain.caption_fields_from_raw(item, title)
    if hashtags is None:
        hashtags, _has_fyp = _brain.build_clean_hashtags(
            item.get("hashtags"), pillar, evidence=fields["evidence"] or fields["source_reference"])
    header = (f"🎬 {title} ({ep_label_for(pillar)})" if variant == "episode" else f"🎬 {title}")
    seo_phrase = _brain.normalize_search_phrase(item.get("search_phrase"), title)
    cap = _brain.build_structured_caption(
        header, fields["idea"], fields["evidence"], fields["application"],
        fields["closing_question"], hashtags, pillar, seo_line=seo_phrase,
        evidence_trusted=bool(fields["evidence"]))
    return cap, fields


def quality_checks(item: dict, caption: str, variant: str) -> list[str]:
    """V4.78 (بند ١٤١-١٤٥): الخمس حاجات اللي بانوا في الفيديو، متفحوصة على كل عنصر مكتبة.

    ١) العنوان موجود في أول سطر (الليبل المحروق) ومش فاضي.
    ٢) خريطة الليبل من محور العنصر نفسه — ممنوع محور تاني.
    ٣) مفيش سطر بيبدأ بمسافة (مكان إيموجي اتشال).
    ٤) سؤال النهاية مش بيبدأ بمسافة.
    ٥) نص العنصر نفسه سليم (عنوان/مشاهد/هاشتاجات) — ده اللي بيغذّي الليبل والكابشن.
    """
    issues: list[str] = []
    title = str(item.get("title") or "").strip()
    pillar = str(item.get("pillar") or "")
    arc = _brain.pillar_label_ar(pillar)
    lines = [ln for ln in str(caption or "").splitlines() if ln.strip()]
    if not title:
        issues.append("عنوان العنصر فاضي")
    elif not lines or title not in lines[0]:
        issues.append(f"الليبل/أول سطر مفيهوش العنوان: {lines[0][:60]!r}" if lines else "الكابشن فاضي")
    if arc:
        if variant == "episode" and arc not in lines[0]:
            issues.append(f"الليبل مش تصنيف محور العنصر ({pillar} ⟵ {arc!r}): {lines[0][:80]!r}")
    # الليبل نفسه ممنوع فيه موسم/حلقة، والكابشن ممنوع فيه صيغة «الموسم X - الحلقة Y»
    # (كلمة «الموسم» في نص عادي زي «الموسم الزراعي» مش مخالفة).
    _label = lines[0] if lines else ""
    if _re.search(r"الموسم\s*[\d٠-٩]+", _label) or _re.search(r"الحلقة\s*[\d٠-٩]+", _label):
        issues.append(f"الليبل فيه «موسم/حلقة» مرقّمة — ممنوع (بند ١٤٦): {_label[:60]!r}")
    if _re.search(r"الموسم\s*[\d٠-٩]+", caption) or _re.search(r"الحلقة\s*[\d٠-٩]+", caption):
        issues.append("صيغة «الموسم X - الحلقة Y» لسه في الكابشن — ممنوعة (بند ١٤٦)")
    for ln in lines:
        if ln != ln.lstrip():
            issues.append(f"سطر بيبدأ بمسافة: {ln[:40]!r}")
            break
    for ln in lines:
        if ln.lstrip().startswith("💬"):
            q = ln.split("💬", 1)[1]
            # مسافة واحدة بعد الإيموجي عادية؛ المشكلة إن النص نفسه يبدأ بمسافة أو يبقى فاضي.
            if not q.strip() or q.startswith("  "):
                issues.append(f"سؤال النهاية فاضي أو فيه مسافة زيادة: {ln[:40]!r}")
            break
    return issues


def sweep(limit: int | None = None) -> dict:
    data = json.loads(ITEMS.read_text(encoding="utf-8"))
    items = data.get("items") or []
    if limit:
        items = items[: int(limit)]
    passed = 0
    failures: list[dict] = []
    for it in items:
        item_ok = True
        fields, _flags = _brain.caption_fields_from_raw(it, str(it.get("title") or "").strip())
        hashtags, _has_fyp = _brain.build_clean_hashtags(
            it.get("hashtags"), str(it.get("pillar") or ""),
            evidence=fields["evidence"] or fields["source_reference"])
        for variant in CAPTION_VARIANTS:
            cap, fields = build_caption_for_item(it, variant, fields=fields, hashtags=hashtags)
            cleaned, ok, issues = _qa.enforce_caption_quality(
                cap, hashtags_list=it.get("hashtags") or None,
                pillar=str(it.get("pillar") or ""), fields=fields)
            issues = list(issues) + quality_checks(it, cleaned, variant)
            if not issues:
                continue
            item_ok = False
            failures.append({"id": it.get("id"), "variant": variant,
                             "issues": issues, "caption": cleaned})
        if item_ok:
            passed += 1
    return {"total": len(items), "passed": passed, "failed": len(items) - passed,
            "variants": len(CAPTION_VARIANTS), "failures": failures}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    rep = sweep(args.limit or None)
    print(f"LIBRARY_CAPTION_SWEEP: total={rep['total']} pass={rep['passed']} fail={rep['failed']} "
          f"variants={rep['variants']}")
    for f in rep["failures"]:
        print(f"LIBRARY_CAPTION_FAIL: id={f['id']} variant={f['variant']} "
              f"reasons={' | '.join(f['issues'])}")
        print(f"  CAPTION: {f['caption']}")
    return 0 if rep["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
