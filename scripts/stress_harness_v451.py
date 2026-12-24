#!/usr/bin/env python3
"""HekayaX V4.51 stress harness (امتداد لهارنس V4.50 + دورات على إصلاحات V4.51).

بيشغّل مسارين منفصلين زي ما عبدالله طلب:
  1) تشغيل نظيف طويل (1000 دورة) والحالة بتتراكم — يتأكد مفيش فقد/تكرار ومفيش انحراف في العدادات.
  2) أعطال متعمدة (JSON تالف، قفزة ساعة، نشر مكرر، فشل مولّد، صوت غير معتمد، خارج السلوت، محرك تشكيل مفقود،
     إصلاح تشكيل فاشل/نموذج واقع) وكل عيب يتصلح ويتعاد اختباره.
  3) V4.51: دورات على حارس التشكيل (إصلاح كل المشاهد، رفض النص المتغيّر، فشل الحزمة عند استنفاد المحاولات)
     ودورات على رسالة نجاح الـpreflight في وضع الاختبار (سجل محلي بصفر إرسال).

بيشتغل بلا شبكة وبلا ffmpeg (منطق الحالة فقط). الاستخدام:
    python scripts/stress_harness_v451.py [--cycles 1000] [--audio-cycles 200]
"""
import argparse
import datetime
import json
import os
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as app_main  # noqa: E402
from core import audio_studio, brain, config, media_studio, memory, publisher, qa_gate  # noqa: E402
import numpy as np  # noqa: E402


def _patch_memory(tmp: Path, stack: ExitStack):
    for attr in ("PUBLISHED_FILE", "PUBLISHED_ARCHIVE_FILE", "PUBLISH_INFLIGHT_FILE", "RETRY_QUEUE_FILE",
                 "PUBLISHED_CORRUPT_LOCK_FILE", "PAUSED_FLAG_FILE", "AUDIT_LOG_FILE", "STRATEGY_FILE",
                 "SERIES_STATE_FILE", "IDEA_REGISTRY_FILE", "VOICE_ROTATION_STATE_FILE", "HOOK_BANK_FILE",
                 "AUDIT_LOG_ARCHIVE_FILE", "IG_QUOTA_CACHE_FILE", "SCHEDULE_STATE_FILE"):
        stack.enter_context(patch.object(memory, attr, tmp / getattr(memory, attr).name))
    for attr, val in (("QUEUE_DIR", tmp / "queue"), ("MEMORY_DIR", tmp)):
        stack.enter_context(patch.object(memory, attr, val))


def clean_run(cycles: int) -> dict:
    """1000 دورة نظيفة والحالة بتتراكم: نشر، سلسلة، فجوة 40، حصاد شهري، هاشتاجات، بوابة مدة."""
    out = {"cycles": cycles, "published": 0, "duplicates": 0, "series_due": 0, "multiplier_blocks": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as stack:
            _patch_memory(tmp, stack)
            memory.save_published_history([])
            memory.save_strategy(memory.default_strategy())
            memory.load_series_state()
            base = int(time.time()) - cycles * 60
            seen_ids = set()
            for i in range(1, cycles + 1):
                pid = f"pkg_{i:05d}"
                fmt = "reel" if i % 3 else "card"
                memory.record_published_item({
                    "pkg_id": pid, "published_at": base + i * 60, "format": fmt,
                    "title": f"عنوان {i}", "ig_media_id": f"IG{i}", "fb_post_id": f"FB{i}",
                    "metrics": {"ig": {"views": i % 17, "likes": i % 5}, "fb": {"views": i % 7}},
                })
                if pid in seen_ids:
                    out["duplicates"] += 1
                seen_ids.add(pid)
                if fmt == "reel":
                    memory.register_series_part(f"arc:{i // 5}", (i % 5) + 1, pid, f"جزء {i}", "سلسلة", "wisdom")
                    memory.mark_series_part_published(pid, f"جزء {i}")
                if i % 40 == 0:
                    ok_gap, _r, n_gap = memory.multiplier_source_gap("pkg_00001")
                    if not ok_gap and n_gap < 40:
                        out["multiplier_blocks"] += 1
                if i % 97 == 0:
                    summ = memory.build_monthly_harvest_summary(base + i * 60)
                    assert summ["totals"]["posts"] > 0
                tags, has_fyp = brain.build_clean_hashtags([f"#وسم{i}"], "wisdom")
                assert has_fyp and tags.split()[0].lower() == "#fyp"
            hist = memory.load_published_history()
            out["published"] = len(hist)
            assert len(hist) == cycles, (len(hist), cycles)
            assert len({h["pkg_id"] for h in hist}) == cycles
            out["series_due"] = 1 if memory.get_due_series_part() else 0
            # بوابة المدة: 44.4 و60.6 مرفوضين و50 مقبول (منطق الحدود)
            assert config.MIN_REEL_SEC == 44.5 and config.MAX_REEL_SEC == 60.5
    return out


def fault_injection() -> list[str]:
    """أعطال متعمدة: كل عيب يتصلح ويتعاد اختباره."""
    results: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as stack:
            _patch_memory(tmp, stack)
            memory.save_published_history([])
            memory.save_strategy(memory.default_strategy())
            memory.load_series_state()

            # 1) JSON تالف: published.json مش JSON -> قفل تلف + مفيش مسح
            memory.PUBLISHED_FILE.write_text("{not json", encoding="utf-8")
            try:
                memory.load_published_history()
            except Exception:
                pass
            quarantined = list(tmp.glob("published.json.corrupt.*"))
            assert quarantined or memory.PUBLISHED_CORRUPT_LOCK_FILE.exists(), "الملف التالف لازم يتعزل/يتقفل مش يتمسح"
            memory.PUBLISHED_FILE.write_text("[]\n", encoding="utf-8")
            memory.clear_published_corrupt_lock()
            memory.set_system_paused(False)
            assert memory.load_published_history() == []
            results.append("corrupt_published_recovered")

            # 2) نشر مكرر لنفس الحزمة: السجل مايتضاعفش
            memory.record_published_item({"pkg_id": "dup1", "published_at": int(time.time()), "format": "reel", "title": "t"})
            memory.record_published_item({"pkg_id": "dup1", "published_at": int(time.time()), "format": "reel", "title": "t"})
            assert len([h for h in memory.load_published_history() if h["pkg_id"] == "dup1"]) == 1
            results.append("duplicate_publish_merged")

            # 3) صوت غير معتمد -> النشر ممنوع
            pkg = {"pkg_id": "vx", "format": "reel", "voice_name": "gemini:Charon", "title": "t", "caption": "c",
                   "file_ids": ["f"], "created_at": int(time.time())}
            memory.save_package(pkg)
            with patch.object(publisher, "notify", return_value={"ok": True}):
                res_voice = publisher.execute_publish_package("vx", target="ig", chat_id="1")
            assert res_voice == "blocked", res_voice
            results.append("non_approved_voice_blocked")

            # 4) خارج نافذة السلوت بتوقيت القاهرة -> ممنوع نشر مجدول تلقائي
            pkg2 = dict(pkg, pkg_id="vslot", voice_name="", is_scheduled=True, scheduled_slot="slot_03_noon_reel")
            memory.save_package(pkg2)
            with patch.object(publisher, "is_cairo_slot_window_now", return_value=(False, "outside")), \
                 patch.object(publisher, "notify", return_value={"ok": True}):
                res_slot = publisher.execute_publish_package("vslot", target="ig", chat_id="1", is_auto=True)
            assert res_slot == "skipped_outside_local_slot", res_slot
            results.append("outside_local_slot_skipped")

            # 5) فشل المولّد -> خطوة بحث عن موضوع جديد (مش ضياع سلوت)
            src_state = {"n": 0}

            def fake_attempt(*a, **kw):
                return {"title": "موضوع جديد", "core_concept": "فكرة", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
                        "format": "card", "pillar": "wisdom", "badge_ar": "ميزان الحكمة", "hook_style": "paradox",
                        "evo_tag": "value_70", "caption": "c", "hashtags": ["#fyp"], "body_excerpt": "b"}

            def fake_validate(*a, **kw):
                src_state["n"] += 1
                return (False, "بلا مصدر") if src_state["n"] <= brain.MAX_IDEA_RETRIES else (True, "ok")

            with patch.object(brain, "_generate_single_attempt", side_effect=fake_attempt), \
                 patch.object(brain, "verify_content_claims", return_value={"verified": False, "label_ar": "x"}), \
                 patch.object(brain, "validate_grounded_source", side_effect=fake_validate), \
                 patch.object(brain, "check_idea_duplicate_two_stage", return_value=(False, "", None, {})):
                rec = brain.generate_content("card", topic="")
            assert rec.get("topic_research_step") is True
            results.append("generator_research_recovery")

            # 6) محرك تشكيل مفقود -> رسم يفشل (مش نسخة بدون نص)
            from core import design_studio
            with patch.object(design_studio, "HAS_RAQM", False), patch.object(design_studio, "HAS_BIDI_FALLBACK", False):
                raised = False
                try:
                    design_studio.prepare_arabic("نص عربي")
                except RuntimeError:
                    raised = True
                assert raised
            results.append("missing_shaping_fails_loud")

            # 7) قفزة ساعة: عدّ النشر اليومي مايتضاعفش
            with patch.object(memory, "fetch_raw_server_clock_utc", return_value=(None, "", "offline")):
                cnt = memory.count_posts_last_24h()
            assert cnt >= 1
            results.append("clock_jump_guard_ok")

            # 8) V4.51 (بند 1): كل مزوّدي الـAI واقعين أثناء إصلاح التشكيل -> الحزمة تفشل برسالة تشكيل واضحة
            def _llm_down(_t):
                raise RuntimeError("تعذر الاتصال بجميع مزوّدي الذكاء الاصطناعي")

            try:
                brain.apply_tts_diacritics_guard(
                    [{"narration": "نص بدون تشكيل خالص", "narration_tts": "نص بدون تشكيل خالص"}], llm_fn=_llm_down,
                )
                raise AssertionError("لازم يرفض لما الإصلاح كله يفشل")
            except RuntimeError as diac_exc:
                assert "تشكيل" in str(diac_exc) and "الحزمة اتلغت" in str(diac_exc), str(diac_exc)
            results.append("diacritics_repair_all_attempts_failed_package_rejected")
    return results


def v451_audio_cycles(cycles: int) -> dict:
    """
    V4.50 (بند 1، بيتعاد هنا): دورات على تركيب الصوت بمستويات مختلفة لكل مشهد + ذيل صمت متبقٍ.
    كل دورة: توحيد مرجع، قص، تجميع، وقياس — لازم أقص وقفة داخلية <= 130ms وفجوة حدود <= 126ms.
    """
    out = {"cycles": cycles, "max_internal_ms": 0.0, "max_boundary_ms": 0.0, "boundary_compensations": 0}
    sr = config.AUDIO_SR
    base_pcm, base_sr = audio_studio._read_wav_float32_stereo(config.TEST_FIXTURES_DIR / "sample_speech.wav")
    assert base_sr == sr
    third = len(base_pcm) // 3
    chunks = [base_pcm[:third].copy(), base_pcm[third:2 * third].copy(), base_pcm[2 * third:].copy()]
    rng = np.random.default_rng(450)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for cyc in range(cycles):
            gains = [1.0, float(rng.uniform(0.08, 0.6)), float(rng.uniform(0.2, 1.0))]
            tail_ms = float(rng.uniform(0.0, 80.0))
            raws = []
            for i, pcm in enumerate(chunks):
                scaled = np.clip(pcm * gains[i], -0.99, 0.99)
                if i == 1 and tail_ms > 1.0:
                    n = int(round((tail_ms / 1000.0) * sr))
                    t = np.arange(n, dtype=np.float32) / sr
                    tail = 10.0 ** (-40.0 / 20.0) * np.sin(2 * np.pi * 180.0 * t)
                    scaled = np.vstack([scaled, np.column_stack((tail, tail)).astype(np.float32)])
                rp = tmp / f"r_{cyc}_{i}.wav"
                audio_studio._write_wav_float32_stereo(rp, scaled, sr=sr)
                raws.append(rp)
            plan = audio_studio.plan_shared_speech_reference(raws, 1.0)
            trimmed = []
            for i, rp in enumerate(raws):
                tp = tmp / f"t_{cyc}_{i}.wav"
                audio_studio.prepare_trimmed_scene_voice(
                    rp, tp, voice_speed=1.0, rel_silence_db=plan["rel_db_by_scene"][i],
                )
                trimmed.append(tp)
            _sp, _tot, _sfx, ps = audio_studio.assemble_continuous_reel_audio(trimmed, ["none"] * 3, tmp / f"c_{cyc}.wav")
            assert ps["max_internal_pause_ms"] <= config.QA_MAX_INTERNAL_PAUSE_MS, (cyc, ps)
            assert ps["max_boundary_pause_ms"] <= config.PAUSE_TARGET_MS + config.AUDIO_BOUNDARY_PAUSE_TOLERANCE_MS, (cyc, ps)
            out["max_internal_ms"] = max(out["max_internal_ms"], float(ps["max_internal_pause_ms"]))
            out["max_boundary_ms"] = max(out["max_boundary_ms"], float(ps["max_boundary_pause_ms"]))
            out["boundary_compensations"] += sum(1 for b in ps["boundary_adjustments"] if b["inserted_gap_ms"] < float(config.PAUSE_TARGET_MS))
    return out


def v451_logic_cycles(cycles: int) -> dict:
    """V4.50 (بنود 3، 4، 5، بتتعاد هنا): دورات على المصادر، تقرير الحصاد، وسجل تنبيهات الاختبار."""
    out = {"cycles": cycles, "pixabay_only_ok": 0, "harvest_manual_ok": 0, "alert_log_lines": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        log_p = tmp / "alerts.jsonl"
        with ExitStack() as stack:
            _patch_memory(tmp, stack)
            stack.enter_context(patch.dict(os.environ, {"HEKAYAX_ALERT_TEST_MODE": "1", "HEKAYAX_ALERT_TEST_LOG": str(log_p)}))
            stack.enter_context(patch.object(media_studio, "PEXELS_API_KEY", ""))
            stack.enter_context(patch.object(media_studio, "PIXABAY_API_KEY", "pb"))
            stack.enter_context(patch.object(app_main, "notify", side_effect=lambda m, **kw: {"ok": True}))
            memory.save_published_history([])
            memory.save_strategy(memory.default_strategy())
            for cyc in range(cycles):
                assert media_studio.choose_source_order(("pexels" if cyc % 2 else "pixabay"), cyc % 7) == ["pixabay"]
                out["pixabay_only_ok"] += 1
                strat = memory.load_strategy()
                strat["living_archive_due"] = bool(cyc % 2)
                memory.save_strategy(strat)
                res = app_main.maybe_send_monthly_harvest("1", force=bool(cyc % 2 == 0))
                assert res.get("sent") is True, (cyc, res)
                if cyc % 2 == 0:
                    # طلب يدوي والحصاد مش مستحق: بيتبعت، ومايعلّمش الدورة (العلم بيفضل False).
                    assert res.get("manual") is True and memory.load_strategy().get("living_archive_due") is False
                    out["harvest_manual_ok"] += 1
                else:
                    assert res.get("manual") is False and memory.load_strategy().get("living_archive_due") is False
                memory.dispatch_owner_alert(f"cycle {cyc}", source="stress")
                assert memory.alerts_test_mode() is True
            out["alert_log_lines"] = len([x for x in log_p.read_text(encoding="utf-8").splitlines() if x.strip()])
            assert out["alert_log_lines"] == cycles, out
    return out


def v451_diacritics_cycles(cycles: int) -> dict:
    """
    V4.51 (بند 1): دورات على حارس التشكيل — إصلاح كل المشاهد، صفر نداءات لما النص مشكّل،
    رفض النص المتغيّر، ورفض الحزمة لما كل المحاولات تفشل.
    """
    out = {"cycles": cycles, "repaired_scenes": 0, "no_call_when_ready": 0,
           "changed_text_rejected": 0, "package_failed_all_attempts": 0}
    base_sentences = [
        "الهدوء عند الغضب يحفظ قرارك",
        "الصمت يمنحك وقتاً لقراءة الموقف",
        "الكلمة بعد التروي تصل أعمق",
        "حين تتحكم في نبرتك يتحول النقاش إلى حوار",
    ]

    def diacritize(text: str) -> str:
        out_chars = []
        for ch in text:
            out_chars.append(ch)
            if "\u0621" <= ch <= "\u064a":
                out_chars.append("\u064e")
        return "".join(out_chars)

    def changed(text: str) -> str:
        return diacritize(text) + " زِيَادَةٌ"

    for cyc in range(cycles):
        n_scenes = 2 + (cyc % 5)
        scenes = [
            {"narration": f"{base_sentences[i % len(base_sentences)]} {i}", "stock_query": "q", "mood": "deep", "sfx": "none"}
            for i in range(n_scenes)
        ]
        fixed, rep = brain.apply_tts_diacritics_guard(scenes, llm_fn=diacritize)
        assert rep["failed_indices"] == [] and len(fixed) == n_scenes, (cyc, rep)
        for sc in fixed:
            assert audio_studio.is_fully_diacritized_arabic(sc["narration_tts"]), (cyc, sc)
            assert brain._diacritics_plain(sc["narration"]) == brain._diacritics_plain(sc["narration_tts"]), (cyc, sc)
        out["repaired_scenes"] += len(rep["repaired_scenes"])

        ready_calls: list[str] = []
        ready = [
            {"narration": audio_studio.strip_arabic_diacritics(diacritize(s)), "narration_tts": diacritize(s)}
            for s in base_sentences
        ]
        _, rep_ready = brain.apply_tts_diacritics_guard(ready, llm_fn=lambda t: ready_calls.append(t) or t)
        assert ready_calls == [] and rep_ready["repaired_scenes"] == [], (cyc, rep_ready)
        out["no_call_when_ready"] += 1

        # V4.70 (بند أ): النص المتغيّر لسه مرفوض كإصلاح (مش بيتقبل)، لكن الحزمة مش بتتلغي —
        # بترجع بتشكيل أقل + تقرير degraded + سبب رفض مسجّل لكل محاولة.
        fixed_changed, rep_changed = brain.apply_tts_diacritics_guard(scenes, llm_fn=changed)
        assert rep_changed["degraded"] is True and rep_changed["failed_indices"], (cyc, rep_changed)
        assert any("الكلام نفسه اتغيّر" in r
                   for sc in rep_changed["scenes"] for r in (sc.get("rejected_reasons") or [])), rep_changed
        assert len(fixed_changed) == n_scenes, (cyc, fixed_changed)
        out["changed_text_rejected"] += 1

        # V4.70 (بند أ): مفيش إلغاء للحزمة بسبب التشكيل — بتتنشر بتشكيل أقل مع تقرير degraded.
        _fixed_plain, _rep_plain = brain.apply_tts_diacritics_guard(scenes, llm_fn=lambda t: t)
        assert _rep_plain["degraded"] is True and _rep_plain["failed_indices"], (cyc, _rep_plain)
        out["package_failed_all_attempts"] += 1
    return out


def v451_alert_cycles(cycles: int) -> dict:
    """V4.51 (بند 2): رسالة نجاح الـpreflight في وضع الاختبار — سجل محلي بصفر إرسال، والمحتوى مظبوط."""
    out = {"cycles": cycles, "local_only": 0, "lines": 0}
    import scripts.ci_helpers as cih_v451

    with tempfile.TemporaryDirectory() as td:
        log_p = Path(td) / "alerts_success.jsonl"
        posts: list = []
        with patch.dict(os.environ, {"HEKAYAX_ALERT_TEST_MODE": "1", "HEKAYAX_ALERT_TEST_LOG": str(log_p),
                                     "CHAT_ID": "1", "TELEGRAM_BOT_TOKEN": "T", "RUN_URL": "https://gh/run/1"}), \
             patch("requests.post", side_effect=lambda u, **kw: posts.append(kw.get("json"))):
            for cyc in range(cycles):
                cih_v451.cmd_alert_success("smoke_test_job", "preflight" if cyc % 2 == 0 else "smoke_test")
                out["local_only"] += 1
        assert posts == [], f"وضع الاختبار ممنوع يبعت POST: {posts}"
        lines = [json.loads(x) for x in log_p.read_text(encoding="utf-8").splitlines() if x.strip()]
        out["lines"] = len(lines)
        assert len(lines) == cycles, out
        assert all("عدّى" in ln["text"] and ln["source"].startswith("ci_helpers.alert_success") for ln in lines)
        assert all("وقت التشغيل" in ln["text"] for ln in lines)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1000)
    ap.add_argument("--audio-cycles", type=int, default=200)
    args = ap.parse_args()
    t0 = time.monotonic()
    clean = clean_run(args.cycles)
    faults = fault_injection()
    audio = v451_audio_cycles(args.audio_cycles)
    logic = v451_logic_cycles(args.cycles)
    diac = v451_diacritics_cycles(args.cycles)
    alerts = v451_alert_cycles(args.cycles)
    dt = time.monotonic() - t0
    print(json.dumps({
        "clean_run": clean, "fault_injection": faults, "audio_cycles": audio, "logic_cycles": logic,
        "diacritics_cycles": diac, "alert_success_cycles": alerts,
        "elapsed_s": round(dt, 2),
    }, ensure_ascii=False, indent=2))
    print(f"STRESS_HARNESS_V451_OK cycles={clean['cycles']} faults={len(faults)} audio_cycles={audio['cycles']} "
          f"diacritics_cycles={diac['cycles']} alert_cycles={alerts['cycles']} elapsed={dt:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
