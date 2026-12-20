#!/usr/bin/env python3
"""HekayaX V4.55 stress harness (امتداد لهارنس V4.54 + دورات على بنود V4.55 الستة).

بيشغّل كل دورات V4.54 زي ما هي (تشغيل نظيف، أعطال متعمدة، صوت، تشكيل، تنبيهات، اقتباس،
حارس الحروف، فحص الكلمات، أولوية الحتمي، الأوفلاين، قواعد الدقة، ترتيب الموديلات، الفحص اللغوي)
وبيضيف دورات على بنود V4.55:

  1) المرورين: المرور الحتمي بيصحح/بيرفض صح في كل دورة بلا أي شبكة، والمراجعة التحريرية بتعمل
     نداء واحد بس وبترجع مشاكل منظمة وتطبق القاطع فقط.
  2) إعادة الصياغة: إعفاء التكرار للأصل بس + الحزمة تتشال والفكرة تفضل حية ورقم الحلقة يرجع.
  3) المدة بره النطاق: كل دورة مدة عشوائية بره 44.5–60.5 -> محاولة تعديل واحدة تدخل النطاق.
  4) دورة حياة الحزمة: كل حزمة بدأت بتطلع لها رسالة واحدة بالظبط، والسحب ما يكررش التنبيه.
  5) عزل الحزم: فشل حزمة من N ما يوقفش الـjob؛ كل الحزم تفشل = فشل حقيقي.
  6) بوابة المصدر: ادعاء واقعي -> مصدر حقيقي أو إعادة صياغة/مراجعة يدوية، والنصيحة/التأمل بلا مصدر.

بيشتغل بلا شبكة وبلا ffmpeg (منطق الحالة فقط). الاستخدام:
    python scripts/stress_harness_v455.py [--cycles 1000]
"""
import argparse
import asyncio
import importlib.util
import json
import random
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as app_main  # noqa: E402
from core import brain, config, memory, video_studio  # noqa: E402
from core import package_lifecycle as pl  # noqa: E402
from core import source_grounding as sg  # noqa: E402
from core import text_review as tr  # noqa: E402
from core import word_integrity as wi  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V454 = _load("stress_harness_v454")
V451 = V454.V451


class _Resp:
    def __init__(self, code, payload=None):
        self.status_code = code
        self._payload = payload or {}
        self.ok = 200 <= code < 300
        self.text = json.dumps(payload or {})

    def json(self):
        return self._payload


def _pkg(caption: str, **extra) -> dict:
    base = {
        "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
        "evo_tag": "harness_v455", "title": "عنوان تجريبي", "core_concept": "فكرة واضحة",
        "source_reference": "كتاب الأدب الكبير - ابن المقفع", "caption": caption, "quote": "",
        "reflection": "تأمل قصير", "hashtags_list": ["#fyp"], "source_attribution": "",
    }
    base.update(extra)
    return base


def v455_review_cycles(cycles: int) -> dict:
    """كل دورة: مرور حتمي (حروف/همزات/كلمة) بلا شبكة + مراجعة تحريرية بنداء واحد بس."""
    out = {"cycles": 0, "deterministic_fixes": 0, "editorial_single_call": 0, "reject_preserved": 0}
    net: list = []

    def _block(*a, **kw):
        net.append(1)
        raise AssertionError("ممنوع شبكة")

    def _adjudicate(items, **kwargs):
        return {"status": "ok", "issues": [
            {"type": "grammar", "field": "caption", "before": "الاطفال", "after": "الأطفال",
             "confidence": "high", "reason": "همزة"}], "verdicts": {}}

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            st.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
            for attr in ("HOOK_BANK_FILE", "STRATEGY_FILE", "PUBLISHED_FILE", "AUDIT_LOG_FILE",
                         "SERIES_STATE_FILE", "IDEA_REGISTRY_FILE", "VOICE_ROTATION_STATE_FILE",
                         "PUBLISHED_ARCHIVE_FILE", "PUBLISH_INFLIGHT_FILE", "RETRY_QUEUE_FILE"):
                if hasattr(memory, attr):
                    st.enter_context(patch.object(memory, attr, tmp / getattr(memory, attr).name))
            st.enter_context(patch.object(config.HTTP_GET, "get", side_effect=_block))
            st.enter_context(patch.object(config.HTTP_POST, "post", side_effect=_block))
            st.enter_context(patch.object(wi, "_providers_configured", return_value=True))
            for cyc in range(cycles):
                calls = []

                def _adj(items, **kwargs):
                    calls.append(1)
                    return _adjudicate(items, **kwargs)

                st.enter_context(patch.object(wi, "_llm_adjudicate", side_effect=_adj))
                pkg = _pkg(f"لو حاول أحدهق إحراجك علناً {cyc}، والاطفال يقرأون كالازرق لاكن يفסד.")
                det = tr.deterministic_review(pkg)
                assert det["offline"] is True and det["corrections"], cyc
                assert "أحدهق" not in pkg["caption"] and "يفسد" in pkg["caption"], (cyc, pkg["caption"])
                ed = tr.editorial_review(pkg)
                assert len(calls) == 1, (cyc, calls)
                assert "الأطفال" in pkg["caption"], (cyc, pkg["caption"])
                out["editorial_single_call"] += 1
                out["deterministic_fixes"] += 1
                if cyc % 50 == 0:
                    try:
                        tr.deterministic_review(_pkg(f"حرف غريب Ⰰ في نص {cyc}"))
                    except Exception as exc:
                        assert "حرف غريب" in str(exc)
                        out["reject_preserved"] += 1
                out["cycles"] += 1
            assert net == [], net
    return out


def v455_duration_cycles(cycles: int) -> dict:
    """كل دورة: مدة عشوائية بره النطاق -> محاولة تعديل واحدة بتدخل النطاق أو قص مشهد."""
    out = {"cycles": 0, "speed_adjust": 0, "scene_removed": 0, "impossible": 0}
    rnd = random.Random(455)
    scenes = [{"narration": "نص مشهد عربي سليم للاختبار " * 3} for _ in range(8)]
    for _ in range(cycles):
        too_short = rnd.random() < 0.5
        dur = rnd.uniform(30.0, 44.4) if too_short else rnd.uniform(60.6, 80.0)
        err = video_studio.DurationOutOfRangeError(dur, config.MIN_REEL_SEC, config.MAX_REEL_SEC)
        plan = video_studio.plan_duration_retry({"scenes": scenes}, err)
        assert plan["ok"] is True, (dur, plan)
        if plan["adjust"] == "narration_speed":
            projected = dur * (1.0 / plan["voice_speed"])
            if not plan.get("best_effort"):
                assert config.MIN_REEL_SEC <= projected <= config.MAX_REEL_SEC, (dur, plan, projected)
            else:
                # أفضل محاولة ممكنة: السرعة على حدها (0.75/1.80) والمدة لسه بره — المحاولة بتتعمل مرة وبعدها رسالة واضحة
                assert plan["voice_speed"] in (0.75, 1.8), (dur, plan)
            out["speed_adjust"] += 1
        else:
            assert len(plan["scenes"]) >= config.MIN_REEL_SCENES
            out["scene_removed"] += 1
        out["cycles"] += 1
    # حالة مستحيلة: قصير جداً والسرعة على حدها -> مفيش تعديل آمن (بترجع ok=False برسالة)
    imp = video_studio.plan_duration_retry({"scenes": scenes}, video_studio.DurationOutOfRangeError(
        30.0, config.MIN_REEL_SEC, config.MAX_REEL_SEC), voice_speed=0.75)
    assert imp["ok"] is False and "محتاج تعديل نص" in imp["reason"], imp
    out["impossible"] = 1
    return out


def v455_lifecycle_cycles(cycles: int) -> dict:
    """كل دورة: حزمة بدأت -> رسالة واحدة بالظبط؛ والسحب ما يكررش التنبيه."""
    out = {"cycles": 0, "one_message": 0, "sweep_once": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with patch.object(memory, "MEMORY_DIR", tmp), \
                patch.object(config, "CHAT_ID", "1"):
            from core import telegram_ui
            for cyc in range(cycles):
                sent: list = []
                with patch.object(telegram_ui, "notify",
                                  side_effect=lambda m, **kw: sent.append(m) or {"ok": True}):
                    pid = f"h_{cyc}"
                    pl.mark_package_started(pid, fmt="reel")
                    pl.finish_package(pid, "failed", reason=f"سبب {cyc}", notify_failure=True, chat_id="1")
                    pl.finish_package(pid, "failed", reason="تاني", notify_failure=True, chat_id="1")
                    assert len(sent) == 1, (cyc, sent)
                    out["one_message"] += 1
                    dead = f"d_{cyc}"
                    pl.mark_package_started(dead, fmt="card")
                    s1 = pl.sweep_dead_packages(chat_id="1")
                    s2 = pl.sweep_dead_packages(chat_id="1")
                    assert s1["count"] == 1 and s2["count"] == 0, (cyc, s1["count"], s2["count"])
                    out["sweep_once"] += 1
                out["cycles"] += 1
    return out


def v455_batch_cycles(cycles: int) -> dict:
    """كل دورة: فشل حزمة من 3 ما يوقفش الـjob (مفيش SystemExit)، وكل الحزم تفشل = exit 3."""
    out = {"cycles": 0, "partial_green": 0, "all_failed_exit": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with patch.object(memory, "MEMORY_DIR", tmp), patch.object(config, "CHAT_ID", "1"):
            from core import telegram_ui
            for cyc in range(cycles):
                with patch.object(telegram_ui, "notify", return_value={"ok": True}), \
                        patch.object(app_main, "notify", return_value={"ok": True}):
                    app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
                    app_main._RUN_BATCH_STATS.update({"attempted": 0, "succeeded": 0, "failed": 0, "skipped": 0})
                    n = {"i": 0}

                    async def _gen(**kw):
                        n["i"] += 1
                        if n["i"] == 2:
                            raise RuntimeError(f"فشل حزمة {cyc}")
                        return f"p{cyc}_{n['i']}"

                    with patch.object(app_main, "run_generate_one", side_effect=_gen):
                        ids = asyncio.run(app_main._run_generate_batch(
                            3, content_format="card", topic="", theme_pref="auto", auto_publish=False,
                            defer_buttons=True, dry_run=False, is_scheduled=False, scheduled_slot_name="",
                            active_slot_cfg=None, local_out_dir=""))
                    assert len(ids) == 2, (cyc, ids)
                    app_main._raise_if_unexpected_package_exceptions()
                    out["partial_green"] += 1
                    # كل الحزم تفشل
                    app_main._RUN_UNEXPECTED_EXCEPTIONS.clear()
                    app_main._RUN_BATCH_STATS.update({"attempted": 0, "succeeded": 0, "failed": 0, "skipped": 0})

                    async def _bad(**kw):
                        raise RuntimeError("فشل")

                    with patch.object(app_main, "run_generate_one", side_effect=_bad):
                        asyncio.run(app_main._run_generate_batch(
                            2, content_format="card", topic="", theme_pref="auto", auto_publish=False,
                            defer_buttons=True, dry_run=False, is_scheduled=False, scheduled_slot_name="",
                            active_slot_cfg=None, local_out_dir=""))
                    code = None
                    try:
                        app_main._raise_if_unexpected_package_exceptions()
                    except SystemExit as se:
                        code = int(se.code or 0)
                    assert code == 3, (cyc, code)
                    out["all_failed_exit"] += 1
                out["cycles"] += 1
    return out


def v455_claim_cycles(cycles: int) -> dict:
    """كل دورة: ادعاء واقعي -> مصدر حقيقي مدعوم أو unsupported؛ والنصيحة/التأمل بلا أي نداء."""
    out = {"cycles": 0, "verified": 0, "unsupported": 0, "safe_no_claim": 0}
    wiki = (
        "علم النفس اللوني يدرس أثر الألوان على المشاعر. الألوان الدافئة ترفع الحماس وتجعل الدقائق تمر ببطء "
        "حسب ما تشير دراسات في هذا المجال، وتستخدم في تصميم المساحات والإعلانات. " * 3
    )
    unrelated = "كرة القدم رياضة جماعية تُلعب بين فريقين على ملعب مستطيل بأهداف في كل طرف. " * 4

    def _get(url, params=None, headers=None, timeout=None, **kw):
        p = params or {}
        if p.get("list") == "search":
            return _Resp(200, {"query": {"search": [{"title": "علم النفس اللوني", "snippet": wiki}]}})
        if p.get("prop") == "extracts":
            return _Resp(200, {"query": {"pages": {"1": {"title": "علم النفس اللوني", "extract": wiki}}}})
        return _Resp(404, {})

    def _get_unrelated(url, params=None, headers=None, timeout=None, **kw):
        p = params or {}
        if p.get("list") == "search":
            return _Resp(200, {"query": {"search": [{"title": "كرة القدم", "snippet": unrelated}]}})
        if p.get("prop") == "extracts":
            return _Resp(200, {"query": {"pages": {"1": {"title": "كرة القدم", "extract": unrelated}}}})
        return _Resp(404, {})

    claim = "الألوان الدافئة ترفع الحماس وتجعل الدقائق تمر ببطء"
    safe_texts = [
        "لو حاول أحد إحراجك علناً فاصمت وابتسم.",
        "الهدوء عند الغضب يحفظ قرارك وهيبتك في كل موقف.",
        "ليس القوي من يرفع صوته حين يغضب، بل من يملك نفسه.",
        "في رأيي أن الصبر أنفع من العجلة.",
    ]
    for cyc in range(cycles):
        c = _pkg(f"• الفكرة: {claim}.\n• الدليل والمصدر: صياغة أصلية.\n• التطبيق العملي: لاحظ.\n\n#fyp")
        c["source_reference"] = "صياغة أصلية — حكاية X"
        with patch.object(config.HTTP_GET, "get", side_effect=_get):
            rep = sg.ground_content(c)
        assert rep["status"] == "verified" and sg.SOURCE_LINE_PREFIX in c["caption"], (cyc, rep["status"])
        out["verified"] += 1
        c2 = _pkg(f"• الفكرة: {claim}.\n• التطبيق العملي: لاحظ.\n\n#fyp")
        c2["source_reference"] = "صياغة أصلية — حكاية X"
        with patch.object(config.HTTP_GET, "get", side_effect=_get_unrelated):
            rep2 = sg.ground_content(c2)
        assert rep2["status"] == "unsupported", (cyc, rep2["status"])
        out["unsupported"] += 1
        safe = safe_texts[cyc % len(safe_texts)]
        net: list = []

        def _block(*a, **kw):
            net.append(1)
            raise AssertionError("ممنوع نداء")

        with patch.object(config.HTTP_GET, "get", side_effect=_block):
            rep3 = sg.ground_content(_pkg(safe))
        assert rep3["status"] == "no_factual_claim" and net == [], (cyc, rep3["status"], net)
        out["safe_no_claim"] += 1
        out["cycles"] += 1
    return out


def v455_rephrase_cycles(cycles: int) -> dict:
    """كل دورة: إعادة صياغة نفس الفكرة معفاة من التكرار ضد الأصل بس، والعنوان المطابق مرفوض."""
    out = {"cycles": 0, "exempt": 0, "same_title_rejected": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            st.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
            for attr in ("HOOK_BANK_FILE", "STRATEGY_FILE", "PUBLISHED_FILE", "AUDIT_LOG_FILE",
                         "SERIES_STATE_FILE", "IDEA_REGISTRY_FILE", "VOICE_ROTATION_STATE_FILE"):
                if hasattr(memory, attr):
                    st.enter_context(patch.object(memory, attr, tmp / getattr(memory, attr).name))
            st.enter_context(patch.object(brain, "verify_content_quotes", return_value={"ok": True, "status": "no_quote"}))
            st.enter_context(patch.object(brain, "verify_content_claims", return_value={
                "verified": True, "source_exists": True, "claim_supported": True, "status": "verified",
                "label_ar": "موثّق", "evidence_url": "https://x", "evidence_excerpt": "د"}))
            st.enter_context(patch.object(brain, "_text_review", tr))
            for cyc in range(cycles):
                attempts = []

                def _attempt(fmt, topic, strategy, avoid, ep, retry_feedback="", **kw):
                    attempts.append(retry_feedback)
                    title = "عنوان أصلي" if len(attempts) == 1 else f"عنوان جديد {cyc}"
                    return _pkg("نص عربي سليم تماماً للاختبار.", title=title, core_concept="فكرة أصلية للاختبار")

                st.enter_context(patch.object(brain, "_generate_single_attempt", side_effect=_attempt))
                st.enter_context(patch.object(brain, "check_idea_duplicate_two_stage", return_value=(
                    True, "عنوان أصلي [pending_review]", None, {"matched_pkg_id": "orig_pkg"})))
                out_gen = brain.generate_content("card", topic="نفس الفكرة", rephrase_of="orig_pkg",
                                                 rephrase_title="عنوان أصلي")
                assert len(attempts) == 2 and "العنوان لسه نفسه" in attempts[1], (cyc, attempts)
                assert out_gen.get("dedup_skip_reason") == "rephrase_same_idea", (cyc, out_gen.get("dedup_skip_reason"))
                out["exempt"] += 1
                out["same_title_rejected"] += 1
                out["cycles"] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1000)
    ap.add_argument("--audio-cycles", type=int, default=200)
    args = ap.parse_args()
    t0 = time.monotonic()
    clean = V451.clean_run(args.cycles)
    faults = V451.fault_injection()
    audio = V451.v451_audio_cycles(args.audio_cycles)
    logic = V451.v451_logic_cycles(args.cycles)
    diac = V451.v451_diacritics_cycles(args.cycles)
    alerts = V451.v451_alert_cycles(args.cycles)
    quotes = V454.V452.v452_quote_cycles(args.cycles)
    integrity = V454.V452.v452_text_integrity_cycles(args.cycles)
    words = V454.V452.v452_word_integrity_cycles(args.cycles)
    det = V454.V453.v453_deterministic_priority_cycles(args.cycles)
    offline = V454.V453.v453_offline_zero_call_cycles(args.cycles)
    rules = V454.v454_prompt_rules_cycles(args.cycles)
    models = V454.v454_model_order_cycles(args.cycles)
    grammar = V454.v454_grammar_cycles(args.cycles)
    review = v455_review_cycles(args.cycles)
    duration = v455_duration_cycles(args.cycles)
    lifecycle = v455_lifecycle_cycles(max(1, args.cycles // 5))
    batch = v455_batch_cycles(max(1, args.cycles // 20))
    claims = v455_claim_cycles(max(1, args.cycles // 10))
    rephrase = v455_rephrase_cycles(max(1, args.cycles // 20))
    dt = time.monotonic() - t0
    print(json.dumps({
        "clean_run": clean, "fault_injection": faults, "audio_cycles": audio, "logic_cycles": logic,
        "diacritics_cycles": diac, "alert_success_cycles": alerts, "quote_cycles": quotes,
        "text_integrity_cycles": integrity, "word_integrity_cycles": words,
        "deterministic_priority_cycles": det, "offline_zero_call_cycles": offline,
        "prompt_rules_cycles": rules, "model_order_cycles": models, "grammar_cycles": grammar,
        "v455_review_cycles": review, "v455_duration_cycles": duration,
        "v455_lifecycle_cycles": lifecycle, "v455_batch_cycles": batch,
        "v455_claim_cycles": claims, "v455_rephrase_cycles": rephrase,
        "elapsed_s": round(dt, 2),
    }, ensure_ascii=False, indent=2))
    print(
        f"STRESS_HARNESS_V455_OK clean={clean['cycles']} faults={len(faults)} review={review['cycles']} "
        f"duration={duration['cycles']} lifecycle={lifecycle['cycles']} batch={batch['cycles']} "
        f"claims={claims['cycles']} rephrase={rephrase['cycles']} elapsed={dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
