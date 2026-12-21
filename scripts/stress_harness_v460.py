#!/usr/bin/env python3
"""HekayaX V4.60 stress harness (امتداد لهارنس V4.59 + دورات على بنود V4.60).

  1) تشكيل النص وإعادة التوليد: كل دورة تتأكد إن مواصفة التوليد (عدد المشاهد وطول كل مشهد) جوّه النطاق،
     وإن النص المُعاد توليده بيعدي على حارس التشكيل قبل النطق.
  2) إعادة التوليد الكاملة: كل دورة تخرج من النطاق وتتأكد إن العلاج إعادة توليد كاملة للسكريبت وإعادة رندر —
     مفيش تطويل بعد الرندر ومفيش رجوع لنص قديم (V4.61).
  3) بوابة الجودة: فشل حزمة واحدة مايفشّلش الـjob، وعطل الكود بيفشّله.

الاستخدام:
    python scripts/stress_harness_v460.py [--cycles 1000]
"""
import argparse
import asyncio
import importlib.util
import json
import random
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as app_main  # noqa: E402
from core import brain as br  # noqa: E402
from core import config, duration_guard as dg, video_studio as vs  # noqa: E402
from core.audio_studio import compute_arabic_diacritics_ratio  # noqa: E402

VOCAL = "الصَّبْرُ مِفْتَاحُ الْفَرَجِ وَالْهُدُوءُ يَحْفَظُ الْقَرَارَ فِي كُلِّ مَوْقِفٍ صَعْبٍ"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V459 = _load("stress_harness_v459")


def v460_diacritics_cycles(cycles: int) -> dict:
    """V4.61: مفيش تطويل — إعادة التوليد الكاملة لازم تعدي على حارس التشكيل، والتوليد بيستهدف النطاق."""
    out = {"cycles": 0, "spec_ok": 0, "regen_ok": 0}
    rng = random.Random(4600)
    for _ in range(cycles):
        spec = dg.generation_target_spec(rng.randint(config.MIN_REEL_SCENES, config.MAX_REEL_SCENES))
        assert spec["chars_total_min"] >= int(config.MIN_REEL_SEC * dg.ARABIC_CHARS_PER_SEC) - 1
        assert spec["chars_total_max"] <= int(config.MAX_REEL_SEC * dg.ARABIC_CHARS_PER_SEC) + 1
        assert config.MIN_REEL_SCENES <= spec["scenes"] <= config.MAX_REEL_SCENES
        out["spec_ok"] += 1
        guard_calls: list = []
        scenes = [{"narration": "الصبر مفتاح الفرج.", "narration_tts": VOCAL,
                   "stock_query": "x y", "mood": "deep", "sfx": "none"} for _ in range(10)]

        def _guard(sc, **kw):
            guard_calls.append(1)
            return sc, {"failed_indices": [], "repaired_scenes": [], "scenes": [], "min_ratio": 0.48, "attempts_allowed": 3}

        with patch.object(br, "generate_json_from_llm", return_value={"scenes": scenes, "hook_candidates": [], "title": "t"}), \
             patch.object(br, "_llm_rediacritize_text", side_effect=lambda x: VOCAL), \
             patch.object(br, "apply_tts_diacritics_guard", side_effect=_guard), \
             patch.object(br, "append_audit_log"), patch.object(br, "load_strategy", return_value={}), \
             patch.object(br, "save_strategy"), patch.object(br, "pick_reel_duration_variant", return_value="standard"):
            res = br.regenerate_reel_script_for_duration(
                {"format": "reel", "pillar": "p", "badge_ar": "b", "hook_style": "h", "evo_tag": "e",
                 "title": "t", "core_concept": "c", "scenes": [{"narration": "قصير " * 3}]},
                rng.choice([20.0, 33.12, 70.5]),
            )
        assert res and res.get("scenes"), res
        assert guard_calls, "النص المُعاد توليده لازم يعدي على حارس التشكيل"
        out["regen_ok"] += 1
        out["cycles"] += 1
    return out


def v460_revert_cycles(cycles: int) -> dict:
    """V4.61: عند الخروج من النطاق -> إعادة توليد كاملة وإعادة رندر (مفيش رجوع لنص قديم ولا تطويل)."""
    out = {"cycles": 0, "regenerated_then_ok": 0}
    for _ in range(cycles):
        short = [{"narration": "نص قصير " * 5} for _ in range(6)]
        new_scenes = short + [{"narration": "مشهد جديد من إعادة التوليد " * 4}]
        calls: list = []

        async def _once(content, work_dir, pkg_id, **kw):
            calls.append(len(content.get("scenes") or []))
            if len(calls) == 1:
                raise vs.DurationOutOfRangeError(33.0, 44.5, 60.5)
            return (Path("m"), Path("p"), Path("a"), None, {"duration_s": 47.0})

        with patch.object(vs, "_build_editorial_reel_once", side_effect=_once), \
             patch.object(vs.brain, "regenerate_reel_script_for_duration", return_value={"scenes": new_scenes}), \
             patch.object(vs, "append_audit_log"):
            res = asyncio.run(vs.build_editorial_reel({"format": "reel", "scenes": short}, Path("."), "r1"))
        att = res[4]["duration_retry"]["attempts"]
        assert att[0]["adjust"] == "full_regeneration", att
        assert calls[-1] == len(new_scenes), calls
        out["regenerated_then_ok"] += 1
        out["cycles"] += 1
    return out


def v460_job_green_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "green": 0, "code_fails": 0}
    for _ in range(cycles):
        app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
        app_main._RUN_QUALITY_GATE_FAILURES.clear()
        app_main._RUN_BATCH_STATS.update({"attempted": 1, "succeeded": 0, "failed": 1, "skipped": 0})
        with patch.object(app_main, "append_audit_log"), patch.object(app_main, "notify", return_value={"ok": True}):
            app_main.record_quality_gate_failure("7e9c591e", "reel", vs.QualityGateError("تشكيل"), stage="g")
            app_main._raise_if_unexpected_package_exceptions()
        out["green"] += 1
        app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
        with patch.object(app_main, "append_audit_log"), patch.object(app_main, "notify", return_value={"ok": True}):
            app_main.record_unexpected_package_exception("p", "reel", RuntimeError("bug"), stage="g")
            try:
                app_main._raise_if_unexpected_package_exceptions()
            except SystemExit as se:
                assert int(se.code or 0) == app_main.UNEXPECTED_EXCEPTION_EXIT_CODE
                out["code_fails"] += 1
        app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
        app_main._RUN_QUALITY_GATE_FAILURES.clear()
        out["cycles"] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1000)
    args = ap.parse_args()
    t0 = time.monotonic()
    old_argv = sys.argv
    sys.argv = ["stress_harness_v459.py", "--cycles", str(args.cycles)]
    try:
        rc459 = V459.main()
    finally:
        sys.argv = old_argv
    assert rc459 == 0, rc459
    dia = v460_diacritics_cycles(args.cycles)
    rev = v460_revert_cycles(max(1, args.cycles // 5))
    job = v460_job_green_cycles(max(1, args.cycles // 5))
    dt = time.monotonic() - t0
    print(json.dumps({"v460_diacritics": dia, "v460_revert": rev, "v460_job_green": job, "elapsed_s": round(dt, 2)},
                     ensure_ascii=False, indent=2))
    print(f"STRESS_HARNESS_V460_OK diacritics={dia['cycles']} (spec_ok={dia['spec_ok']} regen_ok={dia['regen_ok']}) "
          f"regen={rev['cycles']} (regenerated_then_ok={rev['regenerated_then_ok']}) job_green={job['cycles']} "
          f"(green={job['green']} code_fails={job['code_fails']}) elapsed={dt:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
