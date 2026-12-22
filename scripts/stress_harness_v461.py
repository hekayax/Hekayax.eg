#!/usr/bin/env python3
"""HekayaX V4.61 stress harness (امتداد لهارنس V4.60 + دورات على عقد V4.61).

  1) مفيش تطويل: كل دورة تتأكد إن `extend_reel_script` مش موجود في `brain` ولا `video_studio`،
     وإن مسار الريل بيستخدم إعادة توليد كاملة بس.
  2) إعادة التوليد الكاملة: كل دورة تعمل رندر بره النطاق وتتأكد إن إعادة التوليد اتنفذت وبتعليمة تصحيحية،
     وإن الرندر التاني بياخد النص الجديد، وإن المحاولات محدودة بـMAX_DURATION_ATTEMPTS.
  3) بوابة الجودة: رفض حزمة واحدة مايفشّلش الـjob، وعطل الكود بيفشّله.

الاستخدام:
    python scripts/stress_harness_v461.py [--cycles 1000]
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


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V460 = _load("stress_harness_v460")


def v461_no_extension_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "clean": 0}
    src_br = (ROOT / "core" / "brain.py").read_text(encoding="utf-8")
    src_vs = (ROOT / "core" / "video_studio.py").read_text(encoding="utf-8")
    assert "def extend_reel_script" not in src_br
    assert "extend_reel_script" not in src_vs and "pre_extension" not in src_vs
    for _ in range(cycles):
        assert "regenerate_reel_script_for_duration" in src_br
        assert "regenerate_reel_script_for_duration" in src_vs
        out["clean"] += 1
        out["cycles"] += 1
    return out


def v461_regeneration_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "regenerated_ok": 0, "exhausted": 0}
    rng = random.Random(4610)
    for _ in range(cycles):
        mode = rng.choice(["ok", "ok", "exhausted"])
        short = [{"narration": "نص قصير " * 5} for _ in range(6)]
        new_scenes = short + [{"narration": "مشهد جديد " * 6}]
        calls: list = []
        regen: list = []

        def _regen(content, duration_s, **kw):
            regen.append(round(float(duration_s), 2))
            return {"scenes": new_scenes}

        async def _once(content, work_dir, pkg_id, **kw):
            calls.append(len(content.get("scenes") or []))
            if mode == "exhausted" or len(calls) == 1:
                raise vs.DurationOutOfRangeError(rng.choice([28.0, 33.12, 70.0]), 44.5, 60.5)
            return (Path("m"), Path("p"), Path("a"), None, {"duration_s": 47.0})

        with patch.object(vs, "_build_editorial_reel_once", side_effect=_once), \
             patch.object(vs.brain, "regenerate_reel_script_for_duration", side_effect=_regen), \
             patch.object(vs, "append_audit_log"):
            if mode == "exhausted":
                try:
                    asyncio.run(vs.build_editorial_reel({"format": "reel", "scenes": short}, Path("."), "x"))
                    raise AssertionError("لازم يفشل")
                except vs.QualityGateError as exc:
                    assert "محاولات" in str(exc) and "44.5" in str(exc), str(exc)
                assert len(calls) == dg.MAX_DURATION_ATTEMPTS, calls
                out["exhausted"] += 1
            else:
                res = asyncio.run(vs.build_editorial_reel({"format": "reel", "scenes": short}, Path("."), "x"))
                att = res[4]["duration_retry"]["attempts"]
                assert att[0]["adjust"] == "full_regeneration" and regen, att
                assert calls[-1] == len(new_scenes), calls
                out["regenerated_ok"] += 1
        out["cycles"] += 1
    return out


def v461_job_green_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "green": 0, "code_fails": 0}
    for _ in range(cycles):
        app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
        app_main._RUN_QUALITY_GATE_FAILURES.clear()
        app_main._RUN_BATCH_STATS.update({"attempted": 1, "succeeded": 0, "failed": 1, "skipped": 0})
        with patch.object(app_main, "append_audit_log"), patch.object(app_main, "notify", return_value={"ok": True}):
            app_main.record_quality_gate_failure("p", "reel", vs.QualityGateError("مدة/تشكيل"), stage="g")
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
    sys.argv = ["stress_harness_v460.py", "--cycles", str(args.cycles)]
    try:
        rc460 = V460.main()
    finally:
        sys.argv = old_argv
    assert rc460 == 0, rc460
    noext = v461_no_extension_cycles(args.cycles)
    regen = v461_regeneration_cycles(args.cycles)
    job = v461_job_green_cycles(max(1, args.cycles // 5))
    dt = time.monotonic() - t0
    print(json.dumps({"v461_no_extension": noext, "v461_regeneration": regen, "v461_job_green": job,
                      "elapsed_s": round(dt, 2)}, ensure_ascii=False, indent=2))
    print(f"STRESS_HARNESS_V461_OK no_extension={noext['cycles']} regeneration={regen['cycles']} "
          f"(ok={regen['regenerated_ok']} exhausted={regen['exhausted']}) job_green={job['cycles']} "
          f"(green={job['green']} code_fails={job['code_fails']}) elapsed={dt:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
