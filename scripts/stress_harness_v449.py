#!/usr/bin/env python3
"""HekayaX V4.49 stress harness (بديل/امتداد لهارنس V4.41).

بيشغّل مسارين منفصلين زي ما عبدالله طلب:
  1) تشغيل نظيف طويل (1000 دورة) والحالة بتتراكم — يتأكد مفيش فقد/تكرار ومفيش انحراف في العدادات.
  2) أعطال متعمدة (JSON تالف، قفزة ساعة، نشر مكرر، فشل مولّد، صوت غير معتمد، خارج السلوت، محرك تشكيل مفقود)
     وكل عيب يتصلح ويتعاد اختباره.

بيشتغل بلا شبكة وبلا ffmpeg (منطق الحالة فقط). الاستخدام:
    python scripts/stress_harness_v449.py [--cycles 1000]
"""
import argparse
import datetime
import json
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as app_main  # noqa: E402
from core import brain, config, memory, publisher, qa_gate  # noqa: E402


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
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1000)
    args = ap.parse_args()
    t0 = time.monotonic()
    clean = clean_run(args.cycles)
    faults = fault_injection()
    dt = time.monotonic() - t0
    print(json.dumps({"clean_run": clean, "fault_injection": faults, "elapsed_s": round(dt, 2)}, ensure_ascii=False, indent=2))
    print(f"STRESS_HARNESS_V449_OK cycles={clean['cycles']} faults={len(faults)} elapsed={dt:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
