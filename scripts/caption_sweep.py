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
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import brain as _brain  # noqa: E402
from core import qa_gate as _qa  # noqa: E402

ITEMS = ROOT / "assets" / "library" / "items.json"

# هيدر الحلقة زي الإنتاج: العنوان + (الموسم - الحلقة). سطر مفيد ممنوع المنظّف يشيله.
EP_LABEL = "الموسم 1 - الحلقة 03"
CAPTION_VARIANTS = ("plain", "episode")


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
    header = f"🎬 {title} ({EP_LABEL})" if variant == "episode" else f"🎬 {title}"
    seo_phrase = _brain.normalize_search_phrase(item.get("search_phrase"), title)
    cap = _brain.build_structured_caption(
        header, fields["idea"], fields["evidence"], fields["application"],
        fields["closing_question"], hashtags, pillar, seo_line=seo_phrase,
        evidence_trusted=bool(fields["evidence"]))
    return cap, fields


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
            if ok:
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
