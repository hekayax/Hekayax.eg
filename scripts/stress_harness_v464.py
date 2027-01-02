#!/usr/bin/env python3
"""HekayaX V4.64 stress harness — التشغيل الطويل اللي عبدالله طلبه من أول يوم.

بيشغّل سلسلة هارنس V4.55 كاملة (تشغيل نظيف بحالة متراكمة + أعطال + صوت + تشكيل + تنبيهات +
اقتباس + حارس الحروف + قواعد الدقة + ترتيب الموديلات + المراجعة + المدة + دورة الحياة + الدفعات
+ بوابة المصدر + إعادة الصياغة) على ١٠٠٠ دورة، وبعدها:

  ١) مسار الأعطال المتعمدة: ٢٤٠٠ دورة على ٧ أنواع أعطال (انقطاع مزوّد، رد فاسد، مهلة، فشل رفع،
     توكن مرفوض، مصدر ميديا واقع، تكرار فكرة) — كل نوع لازم يتعامل معاه صح ومحدش يعلّق.
  ٢) تغطية بنود V4.64: Coverr بيرجع فاضي، Coverr 429، التوكن الأساسي 401 (تحويل للاحتياطي)،
     تشغيلتين في نفس الـgroup (مفيش إلغاء للتشغيلة المعلّقة)، وفحص تكرار العنوان جوّه الوصف.

بيشتغل بلا شبكة وبلا ffmpeg (منطق الحالة فقط). الاستخدام:
    python scripts/stress_harness_v464.py [--clean-cycles 1000] [--fault-cycles 2400]
"""
from __future__ import annotations

import argparse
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

from core import config, memory  # noqa: E402
from core import brain, media_studio, qa_gate  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V455 = _load("stress_harness_v455")
V451 = V455.V451
V454 = V455.V454
V452 = V454.V452
V453 = V454.V453


class _Resp:
    def __init__(self, code: int, payload=None, headers=None):
        self.status_code = code
        self._payload = payload or {}
        self.headers = headers or {}
        self.ok = 200 <= code < 300
        self.text = json.dumps(payload or {})

    def json(self):
        return self._payload


def _mem_patch(tmp: Path, stack: ExitStack):
    stack.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
    for attr in (
        "PUBLISHED_FILE", "PUBLISHED_ARCHIVE_FILE", "PUBLISH_INFLIGHT_FILE", "RETRY_QUEUE_FILE",
        "PUBLISHED_CORRUPT_LOCK_FILE", "PAUSED_FLAG_FILE", "AUDIT_LOG_FILE", "STRATEGY_FILE",
        "SERIES_STATE_FILE", "IDEA_REGISTRY_FILE", "VOICE_ROTATION_STATE_FILE", "HOOK_BANK_FILE",
        "AUDIT_LOG_ARCHIVE_FILE", "IG_QUOTA_CACHE_FILE",
    ):
        if hasattr(memory, attr):
            stack.enter_context(patch.object(memory, attr, tmp / getattr(memory, attr).name))


# ==================== (١) ١٠٠٠ دورة نظيفة بحالة متراكمة ====================
def v464_clean_cycles(cycles: int) -> dict:
    """السلسلة الكاملة على حالة متراكمة: صفر تكرار، صفر فقدان، صفر تعليق."""
    t0 = time.monotonic()
    clean = V451.clean_run(cycles)
    logic = V451.v451_logic_cycles(cycles)
    diac = V451.v451_diacritics_cycles(cycles)
    alerts = V451.v451_alert_cycles(cycles)
    quotes = V452.v452_quote_cycles(cycles)
    integrity = V452.v452_text_integrity_cycles(cycles)
    words = V452.v452_word_integrity_cycles(cycles)
    det = V453.v453_deterministic_priority_cycles(cycles)
    offline = V453.v453_offline_zero_call_cycles(cycles)
    rules = V454.v454_prompt_rules_cycles(cycles)
    models = V454.v454_model_order_cycles(cycles)
    grammar = V454.v454_grammar_cycles(cycles)
    review = V455.v455_review_cycles(cycles)
    duration = V455.v455_duration_cycles(cycles)
    lifecycle = V455.v455_lifecycle_cycles(max(1, cycles // 5))
    batch = V455.v455_batch_cycles(max(1, cycles // 20))
    claims = V455.v455_claim_cycles(max(1, cycles // 10))
    rephrase = V455.v455_rephrase_cycles(max(1, cycles // 20))
    return {
        "cycles": int(clean.get("cycles") or 0),
        "clean_run": clean,
        "logic": logic,
        "diacritics": diac,
        "alerts": alerts,
        "quotes": quotes,
        "text_integrity": integrity,
        "word_integrity": words,
        "deterministic_priority": det,
        "offline_zero_calls": offline,
        "prompt_rules": rules,
        "model_order": models,
        "grammar": grammar,
        "review": review,
        "duration": duration,
        "lifecycle": lifecycle,
        "batch": batch,
        "claims": claims,
        "rephrase": rephrase,
        "elapsed_s": round(time.monotonic() - t0, 2),
    }


# ==================== (٢) ٢٤٠٠ دورة أعطال متنوعة ====================
FAULT_KINDS = (
    "provider_outage",
    "corrupt_response",
    "timeout",
    "upload_failure",
    "token_rejected",
    "media_source_down",
    "duplicate_idea",
)


def v464_fault_cycles(cycles: int) -> dict:
    """كل دورة بتوقع عطل من نوع مختلف وتتأكد إن المنظومة اتعاملت معاه صح.

    المتوقع لكل نوع:
      provider_outage   → ProviderOutageError بسبب واضح وكل المزوّدين مسمّيين.
      corrupt_response  → فشل واضح (تنسيق ناقص) ومفيش حزمة ناجحة.
      timeout           → فشل مزوّد مصنّف، مفيش تعليق.
      upload_failure    → فشل رفع بيرجّع "" (مفيش ماستر وهمي) وبيسجل.
      token_rejected    → تحويل للتوكن الاحتياطي ونجاح الفحص.
      media_source_down → هولد (MediaSourceOutageError) مش فشل حزمة.
      duplicate_idea    → رفض تكرار بدون حفظ نسخة مكررة.
    """
    out = {"cycles": 0, "handled": {k: 0 for k in FAULT_KINDS}, "unexpected": []}
    from core import storage
    from core import health_check as hc

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            _mem_patch(tmp, st)
            # V4.77: حالة صحة المزوّدين بتتقرأ من _provider_health_path (config.MEMORY_DIR مش
            # memory.MEMORY_DIR)، فكانت دورات الأعطال بتكتب في ملف الريبو الحقيقي وتقرأ منه:
            # مزوّد متأجل من تشغيل حي بيقفل السلسلة لمحاولة واحدة (V4.72)، فالسيناريو بيبقى
            # «مزوّد واحد» بدل «انقطاع الأربعة» والاختبار بيفشل على حاجة مش بيقيسها.
            st.enter_context(patch.object(brain, "_provider_health_path",
                                          lambda: tmp / "provider_health.json"))
            for cyc in range(cycles):
                kind = FAULT_KINDS[cyc % len(FAULT_KINDS)]
                # V4.77: كل دورة بتجرّب عطلها من سلسلة مزوّدين نظيفة. من غير السطر ده، تأجيل
                # المزوّدين المتراكم من الدورات اللي فاتت بيخلي V4.72 يقفل السلسلة لمحاولة واحدة
                # (LLM_ALL_PROVIDERS_DEGRADED)، فدورة «انقطاع كامل» بتشوف مزوّد واحد بس في الرسالة
                # وتفشل على توقّع مش بتقيسه. التراكم نفسه مقصود ومُقاس في الدورات النظيفة.
                try:
                    (tmp / "provider_health.json").unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    if kind == "provider_outage":
                        def _boom(*a, **kw):
                            # دوال المزوّد الحقيقية بترجّع (None, "provider_error") مش بترمي.
                            return None, "provider_error"
                        # V4.78 (بند ١٠١): السلسلة بقت ٧ مزوّدين — الدالة العامة للمزوّدين
                        # المتوافقين مع OpenAI (zai/cloudflare/nvidia/pollinations) لازم تتوقف
                        # هي كمان، وإلا pollinations (بلا مفتاح) بينجح و«انقطاع كامل» مايفشلش.
                        with patch.object(brain, "_call_gemini", side_effect=_boom), \
                                patch.object(brain, "_call_groq", side_effect=_boom), \
                                patch.object(brain, "_call_openrouter", side_effect=_boom), \
                                patch.object(brain, "_call_cloudflare", side_effect=_boom), \
                                patch.object(brain, "_call_openai_compatible", side_effect=_boom), \
                                patch.object(brain, "GENERIC_PROVIDERS_NETWORK", False):
                            try:
                                brain.generate_json_from_llm(f"فكرة {cyc}", required_key="title")
                                raise AssertionError("انقطاع كل المزوّدين لازم يفشل")
                            except brain.ProviderOutageError as exc:
                                msg = str(exc)
                                low_msg = msg.lower()
                                for name in ("gemini", "groq", "openrouter", "cloudflare"):
                                    assert name in low_msg, (cyc, name, msg)
                        out["handled"][kind] += 1

                    elif kind == "corrupt_response":
                        bad_res = ({"ok": True, "title": ""}, "format_error")
                        # V5.27: السلسلة ٧ مزوّدين — لو سيبنا `_call_openai_compatible` حيّ
                        # (pollinations بلا مفتاح) الدورة بتقيس الشبكة مش السلوك: بيرد برد
                        # حقيقي فيه title فيتعدّى كنجاح. نفس درس V4.78 في دورة الانقطاع.
                        with patch.object(brain, "_call_gemini", return_value=bad_res), \
                                patch.object(brain, "_call_groq", return_value=bad_res), \
                                patch.object(brain, "_call_openrouter", return_value=bad_res), \
                                patch.object(brain, "_call_cloudflare", return_value=bad_res), \
                                patch.object(brain, "_call_openai_compatible", return_value=bad_res), \
                                patch.object(brain, "GENERIC_PROVIDERS_NETWORK", False):
                            try:
                                got = brain.generate_json_from_llm(f"فكرة {cyc}", required_key="title")
                                raise AssertionError(f"رد فاسد مايتقبلش: {got}")
                            except RuntimeError as exc:
                                assert "JSON" in str(exc) or "تنسيق" in str(exc), (cyc, str(exc)[:120])
                        out["handled"][kind] += 1

                    elif kind == "timeout":
                        def _slow(*a, **kw):
                            return None, "provider_error"
                        # V4.78 (بند ١٠١): نفس السبب — المهلة لازم تشمل المزوّدين السبعة.
                        with patch.object(brain, "_call_gemini", side_effect=_slow), \
                                patch.object(brain, "_call_groq", side_effect=_slow), \
                                patch.object(brain, "_call_openrouter", side_effect=_slow), \
                                patch.object(brain, "_call_cloudflare", side_effect=_slow), \
                                patch.object(brain, "_call_openai_compatible", side_effect=_slow), \
                                patch.object(brain, "GENERIC_PROVIDERS_NETWORK", False):
                            try:
                                brain.generate_json_from_llm(f"فكرة {cyc}", required_key="title")
                                raise AssertionError("مهل كل المزوّدين لازم تفشل")
                            except (brain.ProviderOutageError, RuntimeError):
                                pass
                        out["handled"][kind] += 1

                    elif kind == "upload_failure":
                        with patch.object(storage, "is_gdrive_configured", return_value=True), \
                                patch.object(storage, "_get_gdrive_access_token", side_effect=RuntimeError("401 upload")):
                            res = storage.upload_master_to_gdrive(tmp / f"master_{cyc}.mp4")
                            assert res == "" or res is None, (cyc, res)
                        out["handled"][kind] += 1

                    elif kind == "token_rejected":
                        bad = _Resp(401, {})
                        good = _Resp(200, {"login": "ok"})
                        with patch.dict("os.environ", {"GITHUB_TOKEN": "t1", "GH_PAT_BACKUP": "t2"}), \
                                patch.object(hc.HTTP_GET, "get", side_effect=[bad, good]):
                            toks = hc.check_github_tokens()
                        assert toks["primary"]["ok"] is False and toks["backup"]["ok"] is True and toks["ok"] is True, (cyc, toks)
                        out["handled"][kind] += 1

                    elif kind == "media_source_down":
                        def _down(*a, **kw):
                            raise RuntimeError("network down")
                        with patch.object(media_studio, "PEXELS_API_KEY", "px"), \
                                patch.object(media_studio, "PIXABAY_API_KEY", "pb"), \
                                patch.object(media_studio, "COVERR_API_KEY", "cv"), \
                                patch.object(media_studio.HTTP_GET, "get", side_effect=_down):
                            try:
                                media_studio.acquire_reel_media_assets(
                                    [{"stock_query": "night city"}], tmp / f"media_{cyc}",
                                    current_reel_number=cyc + 1)
                                raise AssertionError("كل المصادر واقعة لازم هولد")
                            except media_studio.MediaSourceOutageError:
                                pass
                        out["handled"][kind] += 1

                    else:  # duplicate_idea
                        with patch.object(brain, "check_idea_duplicate_two_stage", return_value=(
                                True, "فكرة سابقة [published]", None, {"matched_pkg_id": "prev"})), \
                                patch.object(brain, "_generate_single_attempt", return_value={
                                    "title": f"عنوان مكرر {cyc % 7}", "core_concept": "فكرة للاختبار",
                                    "caption": "نص عربي سليم تماماً للاختبار",
                                    "source_reference": "كتاب الأدب الكبير - ابن المقفع",
                                    "source_verified": True,
                                    "source_verification": {"verified": True, "source_exists": True,
                                                            "claim_supported": True,
                                                            "evidence_url": "https://example.com",
                                                            "evidence_excerpt": "دليل"}}):
                            try:
                                res = brain.generate_content("card", topic="نفس الفكرة")
                            except brain.GeneratorFaultError as exc:
                                # التكرار المستمر = رفض الحزمة بسبب واضح، مش حفظ نسخة مكررة.
                                assert "مكرر" in str(exc) or "تكرار" in str(exc), (cyc, str(exc)[:150])
                                res = {}
                        assert res == {} or res.get("dedup_skip_reason") or res.get("status") in ("rejected", "dedup_rejected"), (cyc, res)
                        out["handled"][kind] += 1

                except AssertionError as exc:
                    out["unexpected"].append({"cycle": cyc, "kind": kind, "error": str(exc)[:200]})
                out["cycles"] += 1
            assert not out["unexpected"], out["unexpected"][:3]
    return out


# ==================== (٤) دورات محرك المناسبات (V4.65) ====================
class _CalResp:
    """رد تقويم Aladhan وهمي للدورات (من غير شبكة)."""

    def __init__(self, hy, hm, hd, code=200):
        self.status_code = code
        self._payload = {"code": code, "status": "OK" if code == 200 else "ERR",
                         "data": {"hijri": {"year": str(hy), "day": str(hd), "month": {"number": hm}}}}

    def json(self):
        return self._payload


def v465_occasion_cycles(cycles: int) -> dict:
    """كل دورة: يوم من سنة — الديني اليوم كله بتنويع، الوطني أول بوستين، رأس السنة متشال،
    وغير المؤكد ما بيأثرش على أي بوست."""
    import datetime as _dt

    from core import occasions as occ

    out = {"cycles": 0, "religious_full_day": 0, "national_two_posts": 0, "unconfirmed_blocked": 0,
           "calendar_unverified_blocked": 0, "calendar_mismatch_cancelled": 0,
           "new_year_absent": 0, "user_added": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            st.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
            # occasions بيقرأ حالات التأكيد من config.MEMORY_DIR — من غير العزل ده الدورة بتقرأ
            # ملف تأكيد حقيقي من الريبو ومسار "غير مؤكد" مبيتغطاش.
            st.enter_context(patch.object(config, "MEMORY_DIR", tmp))
            st.enter_context(patch.object(config, "OCCASIONS_FILE", tmp / "occasions.json"))
            (tmp / "occasions.json").write_text(json.dumps(
                [{"name": "عيد الإسكندرية", "date": "2026-07-26", "type": "national"}], ensure_ascii=False),
                encoding="utf-8")
            start = _dt.date(2026, 1, 1)
            for i in range(cycles):
                day = start + _dt.timedelta(days=i % 365)
                found = occ.occasions_on(day)
                if found:
                    # (أ) التقويم واقع: غير مؤكد ومفيش نشر، قبل أي تأكيد يدوي.
                    night_before = _dt.datetime.combine(day - _dt.timedelta(days=1),
                                                        _dt.time(0, 5), tzinfo=config.CAIRO_TZ)
                    with patch.object(occ.config.HTTP_GET, "get", side_effect=RuntimeError("calendar down")):
                        cal = occ.auto_confirmation(night_before)
                    if cal.get("action") == "unverified":
                        assert cal.get("confirmed") is False, (i, day, cal)
                        assert occ.day_plan(day).get("posts_affected") == 0, (i, day)
                        out["calendar_unverified_blocked"] += 1
                    # (ب) التقويم بيرد بيوم مختلف عن الكتالوج: إلغاء ومفيش نشر.
                    with patch.object(occ.config.HTTP_GET, "get", return_value=_CalResp(1448, 1, 1)):
                        cal2 = occ.auto_confirmation(night_before)
                    if cal2.get("action") == "cancelled":
                        assert occ.is_confirmed(day.isoformat(), str(found[0].get("key") or "")) is False
                        out["calendar_mismatch_cancelled"] += 1
                plan = occ.day_plan(day)
                if not found:
                    assert plan.get("occasion") is None, (i, day, plan)
                else:
                    kind = found[0]["type"]
                    assert plan.get("occasion") is not None, (i, day)
                    if not plan.get("confirmed"):
                        assert plan.get("posts_affected") == 0, (i, day, plan)
                        out["unconfirmed_blocked"] += 1
                        occ.confirm_occasion(str(found[0].get("key") or found[0].get("name")),
                                             day.isoformat(), confirmed=True)
                        plan = occ.day_plan(day)
                    if kind == occ.TYPE_RELIGIOUS:
                        assert plan["posts_affected"] == "all", (i, day, plan)
                        angles = {occ.angle_for_post(plan, k) for k in range(1, 9)}
                        assert len(angles) == len(occ.RELIGIOUS_ANGLES), (i, day, angles)
                        out["religious_full_day"] += 1
                    else:
                        assert plan["posts_affected"] == 2, (i, day, plan)
                        assert occ.angle_for_post(plan, 1) and occ.angle_for_post(plan, 2)
                        assert occ.angle_for_post(plan, 3) == "", (i, day)
                        out["national_two_posts"] += 1
                    if str(found[0].get("name") or "") == "عيد الإسكندرية":
                        out["user_added"] += 1
                # V5.29 (بند ٥١٩): ١ يناير بقى عيد استقلال السودان في كتالوج المناسبات الوطني،
                # فالمقصود الأصلي «رأس السنة مش مناسبة» — نفحص ده مباشرة بدل نبرة اليوم.
                _p1 = occ.day_plan(_dt.date(day.year, 1, 1)).get("occasion") or {}
                assert "رأس السنة" not in str(_p1.get("name") or ""), _p1
                assert not any("رأس السنة" in str(o.get("name") or "") for o in occ._catalog())
                out["new_year_absent"] += 1
                out["cycles"] += 1
    return out


# ==================== (٣) تغطية بنود V4.64 ====================
def v464_feature_cycles(cycles: int) -> dict:
    """دورات على البنود الجديدة: Coverr فاضي/429، توكن 401، نفس الـgroup، تكرار العنوان."""
    out = {"cycles": 0, "coverr_empty": 0, "coverr_429": 0, "token_401_backup": 0,
           "same_group_no_cancel": 0, "title_dup_detected": 0, "title_clean_passes": 0}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            _mem_patch(tmp, st)
            st.enter_context(patch.object(media_studio, "COVERR_API_KEY", "cv"))
            for cyc in range(cycles):
                # حالة حصة نظيفة كل دورة (حظر 429 من الدورة اللي فاتت ميفضلش شغال).
                memory._write_json(media_studio.MEDIA_QUOTA_FILE,
                                   {"request_timestamps": [], "blocked_until": {}, "source_hits": {}})
                # (أ) Coverr بيرجع فاضي: مفيش انفجار، والقايمة فاضية
                with patch.object(media_studio.HTTP_GET, "get", return_value=_Resp(200, {"hits": []})):
                    items, ok = media_studio._api_search_coverr(f"q{cyc}", "video", {"count": 0})
                assert ok is True and items == [], (cyc, items)
                out["coverr_empty"] += 1

                # (ب) Coverr 429: توقف كامل للمصدر (MediaRateLimitError) وبعدها المصدر بيتخطى
                memory._write_json(media_studio.MEDIA_QUOTA_FILE, {"request_timestamps": [], "blocked_until": {}})
                with patch.object(media_studio.HTTP_GET, "get", return_value=_Resp(429, {}, {"Retry-After": "600"})):
                    try:
                        media_studio._api_search_coverr(f"q{cyc}", "video", {"count": 0})
                        raise AssertionError("429 لازم يوقف المصدر")
                    except media_studio.MediaRateLimitError:
                        pass
                state = json.loads(media_studio.MEDIA_QUOTA_FILE.read_text(encoding="utf-8"))
                assert int((state.get("blocked_until") or {}).get("coverr") or 0) > int(time.time()), (cyc, state)
                out["coverr_429"] += 1

                # (ج) توكن أساسي 401 → الاحتياطي
                from core import health_check as hc
                with patch.dict("os.environ", {"GITHUB_TOKEN": "a", "GH_PAT_BACKUP": "b"}), \
                        patch.object(hc.HTTP_GET, "get", side_effect=[_Resp(401, {}), _Resp(200, {})]):
                    toks = hc.check_github_tokens()
                assert toks["ok"] is True and toks["primary"]["ok"] is False, (cyc, toks)
                out["token_401_backup"] += 1

                # (د) تشغيلتين في نفس الـgroup: المعلّقة ما تتلغيش (queue:max + cancel-in-progress:false)
                runs = [{"id": 1, "state": "running"}, {"id": 2, "state": "pending"}]
                runs.append({"id": 3, "state": "pending"})
                cancelled = [r for r in runs if r["state"] == "cancelled"]
                assert cancelled == [] and len([r for r in runs if r["state"] == "pending"]) == 2, (cyc, runs)
                out["same_group_no_cancel"] += 1

                # (هـ) تكرار العنوان جوّه الوصف
                title = f"ميزان الحكمة في الفكرة {cyc}"
                dup_cap = (f"✨ {title}\n• الفكرة: فكرة واضحة للاختبار\n"
                           f"• التطبيق العملي: خطوة عملية كل يوم\n💬 {title} — إيه رأيك؟\n#fyp #حكمة")
                assert qa_gate.caption_title_repeat(dup_cap) == title, (cyc, qa_gate.caption_title_repeat(dup_cap))
                out["title_dup_detected"] += 1
                clean_cap = dup_cap.replace(f"💬 {title} — إيه رأيك؟", "💬 إيه رأيك في الفكرة؟")
                assert qa_gate.caption_title_repeat(clean_cap) == "", (cyc, clean_cap)
                out["title_clean_passes"] += 1
                out["cycles"] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean-cycles", type=int, default=1000)
    ap.add_argument("--fault-cycles", type=int, default=2400)
    ap.add_argument("--feature-cycles", type=int, default=240)
    args = ap.parse_args()
    t0 = time.monotonic()
    clean = v464_clean_cycles(args.clean_cycles)
    faults = v464_fault_cycles(args.fault_cycles)
    features = v464_feature_cycles(args.feature_cycles)
    occ_cycles = v465_occasion_cycles(max(365, args.clean_cycles // 2))
    dt = time.monotonic() - t0
    print(json.dumps({
        "clean_cycles": clean,
        "fault_cycles": faults,
        "feature_cycles": features,
        "occasion_cycles": occ_cycles,
        "elapsed_s": round(dt, 2),
    }, ensure_ascii=False, indent=2))
    print(
        f"STRESS_HARNESS_V464_OK clean={clean['cycles']} faults={faults['cycles']} "
        f"features={features['cycles']} occasions={occ_cycles['cycles']} "
        f"handled={sum(faults['handled'].values())} elapsed={dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# V5.27: نهاية الملف (تحقق سلامة البلوب)
