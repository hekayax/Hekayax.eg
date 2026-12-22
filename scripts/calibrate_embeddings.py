#!/usr/bin/env python3
"""
أداة معايرة عتبات التشابه الدلالي على منشوراتك الحقيقية (موصى بها بعد نشر 20 منشوراً):
  - تحسب التشابه بين كل زوجين من المنشورات في memory/published.json (بعد التطبيع اليدوي L2).
  - تطبع النسب المئوية (p50, p75, p90, p95, max) وأعلى 10 أزواج لتعاين بنفسك الحد الفاصل الحقيقي.
  - لتثبيت العتبات المعايرة في memory/strategy.json:
      python scripts/calibrate_embeddings.py --reembed --apply
      أو بقيم مخصصة بعد المعاينة:
      python scripts/calibrate_embeddings.py --apply --low 0.78 --high 0.89
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.memory import (
    calibrate_semantic_thresholds_from_history,
    current_embedding_space_key,
    reembed_mismatched_history,
)


def main():
    parser = argparse.ArgumentParser(description="Calibrate semantic duplicate thresholds on real published posts")
    parser.add_argument("--reembed", action="store_true", help="Re-embed any posts missing or mismatched with current model")
    parser.add_argument("--apply", action="store_true", help="Save calibrated thresholds into memory/strategy.json")
    parser.add_argument("--low", type=float, default=None, help="Custom gray-zone lower threshold")
    parser.add_argument("--high", type=float, default=None, help="Custom hard-duplicate upper threshold")
    args = parser.parse_args()

    if args.reembed:
        r = reembed_mismatched_history()
        print(f"Re-embed ({r['model']}/{r['dim']}d): updated={r['reembedded']}, ok={r['already_ok']}, failed={r['failed']}")

    rep = calibrate_semantic_thresholds_from_history(apply=args.apply, custom_low=args.low, custom_high=args.high)
    if not rep.get("ok"):
        print(rep.get("message"))
        sys.exit(1)

    p = rep["percentiles"]
    print(f"\n=== معايرة المتجهات ({rep['model']} | {rep['dim']}d | فضاء {current_embedding_space_key()} | {rep['count']} منشوراً | {rep['pairs_count']} زوجاً) ===")
    print(f"التوزيع: min={p['min']} | p50={p['p50']} | p75={p['p75']} | p90={p['p90']} | p95={p['p95']} | max={p['max']}")
    print("\nأقرب 10 أزواج في منشوراتك الفعلية:")
    for idx, pair in enumerate(rep["top_pairs"], 1):
        print(f"  {idx:02d}. [{pair['sim']:.4f}] «{pair['a']}»  <-->  «{pair['b']}»")
    print(f"\nالمقترح من بياناتك: low={rep['suggested_low']} | high={rep['suggested_high']}")
    if rep["applied"]:
        print(f"✅ تم حفظ العتبات المعايرة في memory/strategy.json: low={rep['chosen_low']} | high={rep['chosen_high']}")
    else:
        print("ℹ️ للموافقة والحفظ أعد التشغيل مع --apply (أو --apply --low X --high Y).")


if __name__ == "__main__":
    main()
