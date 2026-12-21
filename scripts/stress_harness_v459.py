#!/usr/bin/env python3
"""HekayaX V4.59 stress harness (امتداد لهارنس V4.58 + دورات على بنود V4.59).

  1) تقدير المدة وتخطيط التطويل: كل دورة تبني سكربت بطول عشوائي وتتأكد إن التصنيف (قصير/داخل/طويل)
     والاحتياج للتطويل والسرعة الدقيقة كلهم متسقين، وإن السرعة مش بتستخدم لنص بعيد عن النطاق.
  2) حلقة المحاولات: كل دورة تحاكي رندر عشوائي بره النطاق وتتأكد إن العلاج الوحيد هو **إعادة توليد كاملة
     للسكريبت** (V4.61: مفيش تطويل بعد الرندر ومفيش تعديل سرعة صامت)، وإن المحاولات محدودة
     بـMAX_DURATION_ATTEMPTS، وإن الفشل النهائي QualityGateError برسالة فيها المدد.

  ملاحظة: `duration_guard.plan_extension`/`fine_speed_for` لسه موجودين في الموديول ومختبرين في الدورة (1)،
  بس خط إنتاج الريل مابقاش يستخدمهم من V4.61.
  3) بوابة الجودة: كل دورة تتأكد إن فشل بوابة جودة مايفشّلش الـjob وإن عطل الكود بيفشّله.

الاستخدام:
    python scripts/stress_harness_v459.py [--cycles 1000]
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
from core import config, duration_guard as dg, video_studio as vs  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V458 = _load("stress_harness_v458")

_WORDS = ["الصبر", "الهدوء", "الكلمة", "الموقف", "التجربة", "العادة", "النية", "الأثر", "الوقت", "الحكمة"]


def _scene(rng, target_chars):
    out = []
    while sum(len(x) for x in out) < target_chars:
        out.append(f"{rng.choice(_WORDS)} {rng.choice(_WORDS)} {rng.choice(_WORDS)} ")
    return {"narration": "".join(out).strip()}


def v459_estimator_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "short": 0, "in_range": 0, "long": 0, "speed_used_far": 0}
    rng = random.Random(4590)
    for _ in range(cycles):
        n_scenes = rng.randint(3, 12)
        per_scene = rng.randint(60, 320)
        scenes = [_scene(rng, per_scene) for _ in range(n_scenes)]
        rep = dg.duration_report(scenes)
        est = rep["estimated_s"]
        assert rep["status"] == ("short" if est < config.MIN_REEL_SEC else ("long" if est > config.MAX_REEL_SEC else "in_range")), rep
        out[rep["status"]] += 1
        if rep["status"] == "short":
            plan = dg.plan_extension(scenes, max(1.0, est))
            assert plan["ok"] and plan["extra_chars"] >= 60, plan
            assert plan["target_s"] >= config.MIN_REEL_SEC
        # السرعة الدقيقة مسموحة فقط قريب من النطاق
        sp = dg.fine_speed_for(max(1.0, est - 1.0))
        if sp is not None:
            assert dg.FINE_SPEED_MIN <= sp <= dg.FINE_SPEED_MAX, sp
            projected = max(1.0, est - 1.0) * (1.0 / sp)
            assert config.MIN_REEL_SEC - 0.01 <= projected <= config.MAX_REEL_SEC + 0.01, (est, sp, projected)
        elif est < config.MIN_REEL_SEC - 3.0:
            out["speed_used_far"] += 1  # صح: بعيد عن النطاق ومفيش سرعة
        out["cycles"] += 1
    return out


def v459_attempt_cycles(cycles: int) -> dict:
    """V4.61: العلاج الوحيد عند الخروج من النطاق = إعادة توليد كاملة للسكريبت من الأول.

    مفيش `extend_reel_script` خالص ومفيش تعديل سرعة صامت — ولو إعادة التوليد نفسها فشلت (مزوّد/شبكة)
    المحاولة اللي بعدها بتكمل، والحلقة بتقف عند MAX_DURATION_ATTEMPTS.
    """
    out = {"cycles": 0, "regenerated_then_ok": 0, "failed_after_max": 0,
           "regen_failed_continue": 0, "silent_speed": 0}
    rng = random.Random(4591)
    for _ in range(cycles):
        mode = rng.choice(["regen_ok", "always_fail", "regen_ok", "regen_failed"])
        calls: list = []
        regens: list = []
        base_scenes = [{"narration": "نص عربي للاختبار " * 6} for _ in range(8)]
        longer = base_scenes + [{"narration": "مشهد إضافي يوضّح نفس الفكرة بمثال عملي " * 4}]

        def _regen(content, duration_s, **kw):
            regens.append({"duration_s": duration_s, "min_s": kw.get("min_s"), "max_s": kw.get("max_s")})
            return None if mode == "regen_failed" else {"scenes": longer}

        async def _once(content, work_dir, pkg_id, **kw):
            calls.append({"n": len(content.get("scenes") or []), "speed": kw.get("voice_speed")})
            if mode == "regen_ok" and len(calls) == 2:
                return (Path("m"), Path("p"), Path("a"), None, {"duration_s": 46.0})
            if mode == "regen_failed" and len(calls) == 2:
                return (Path("m"), Path("p"), Path("a"), None, {"duration_s": 45.0})
            raise vs.DurationOutOfRangeError(33.0, 44.5, 60.5)

        with patch.object(vs, "_build_editorial_reel_once", side_effect=_once), \
             patch.object(vs.brain, "regenerate_reel_script_for_duration", side_effect=_regen):
            if mode == "always_fail":
                try:
                    asyncio.run(vs.build_editorial_reel({"format": "reel", "scenes": base_scenes},
                                                        Path("."), f"p{rng.randint(1, 999)}"))
                    raise AssertionError("لازم يفشل")
                except vs.QualityGateError as exc:
                    msg = str(exc)
                assert "محاولات" in msg and "44.5" in msg, msg
                assert len(calls) == dg.MAX_DURATION_ATTEMPTS, calls
                assert len(regens) == dg.MAX_DURATION_ATTEMPTS - 1, regens
                assert all(r["min_s"] == 44.5 and r["max_s"] == 60.5 for r in regens), regens
                out["failed_after_max"] += 1
            elif mode == "regen_ok":
                res = asyncio.run(vs.build_editorial_reel({"format": "reel", "scenes": base_scenes},
                                                          Path("."), f"p{rng.randint(1, 999)}"))
                assert len(calls) == 2 and calls[1]["n"] == len(longer) > calls[0]["n"], calls
                assert res[4]["duration_retry"]["attempts"][0]["adjust"] == "full_regeneration", res[4]
                assert res[4]["duration_retry"]["final_duration_s"] == 46.0, res[4]
                assert all(c["speed"] is None for c in calls), calls
                out["regenerated_then_ok"] += 1
            else:  # إعادة التوليد فشلت -> المحاولة اللي بعدها بتحصل برضه
                res = asyncio.run(vs.build_editorial_reel({"format": "reel", "scenes": base_scenes},
                                                          Path("."), f"p{rng.randint(1, 999)}"))
                assert len(regens) == 1 and len(calls) == 2, (regens, calls)
                assert res[4]["duration_retry"]["attempts"][0]["adjust"] == "regeneration_failed", res[4]
                assert all(c["speed"] is None for c in calls), calls
                out["regen_failed_continue"] += 1
        out["cycles"] += 1
    return out


def v459_quality_gate_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "quality_green": 0, "code_fails_job": 0}
    for _ in range(cycles):
        app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
        app_main._RUN_QUALITY_GATE_FAILURES.clear()
        app_main._RUN_BATCH_STATS.update({"attempted": 1, "succeeded": 0, "failed": 1, "skipped": 0})
        with patch.object(app_main, "append_audit_log"), patch.object(app_main, "notify", return_value={"ok": True}):
            app_main.record_quality_gate_failure("p", "reel", vs.QualityGateError("المدة بره النطاق"), stage="g")
            app_main._raise_if_unexpected_package_exceptions()  # ممنوع SystemExit
        out["quality_green"] += 1
        app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
        with patch.object(app_main, "append_audit_log"), patch.object(app_main, "notify", return_value={"ok": True}):
            app_main.record_unexpected_package_exception("p", "reel", RuntimeError("code bug"), stage="g")
            try:
                app_main._raise_if_unexpected_package_exceptions()
            except SystemExit as se:
                assert int(se.code or 0) == app_main.UNEXPECTED_EXCEPTION_EXIT_CODE
                out["code_fails_job"] += 1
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
    sys.argv = ["stress_harness_v458.py", "--cycles", str(args.cycles)]
    try:
        rc458 = V458.main()
    finally:
        sys.argv = old_argv
    assert rc458 == 0, rc458
    est = v459_estimator_cycles(args.cycles)
    att = v459_attempt_cycles(max(1, args.cycles // 5))
    qg = v459_quality_gate_cycles(max(1, args.cycles // 5))
    dt = time.monotonic() - t0
    print(json.dumps({"v459_estimator": est, "v459_attempts": att, "v459_quality_gate": qg, "elapsed_s": round(dt, 2)},
                     ensure_ascii=False, indent=2))
    print(f"STRESS_HARNESS_V459_OK estimator={est['cycles']} (short={est['short']} in_range={est['in_range']} "
          f"long={est['long']}) attempts={att['cycles']} (regenerated_ok={att['regenerated_then_ok']} "
          f"regen_failed_continue={att['regen_failed_continue']} failed_after_max={att['failed_after_max']}) "
          f"quality_gate={qg['cycles']} (green={qg['quality_green']} code_fails={qg['code_fails_job']}) elapsed={dt:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
