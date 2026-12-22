#!/usr/bin/env python3
"""HekayaX V4.54 stress harness (امتداد لهارنس V4.53 + دورات على بنود V4.54).

بيشغّل كل مسارات V4.53 زي ما هي (تشغيل نظيف، أعطال متعمدة، صوت، تشكيل، تنبيهات، اقتباس،
حارس الحروف، فحص الكلمات، أولوية الحتمي، الأوفلاين) وبيضيف تلات مسارات جداد:

  1) دورات قواعد الدقة (بند 1): كل دورة تبني دستور التوليد وتلتقط البرومبت المرسل فعلاً،
     وتتأكد إن الـ17 قاعدة (11 + 6) والتحذير الصريح والاسم الجديد موجودين، والقديم مش موجود.
  2) دورات ترتيب الموديلات (بند 3): helium بيرجع 404/429 في كل دورة، والكود لازم ينتقل
     لـ3.8-flash وبعده flash-lite بالترتيب، والـoverride بيتجرب الأول.
  3) دورات الفحص اللغوي (بند 4): تصحيح حتمي للأخطاء المرصودة، صفر تصحيحات على نص سليم/
     مشكّل/مقتبس، طبقة الـLLM بتطبق الوثيق الصغير بس، والأوفلاين بصفر نداءات.

بيشتغل بلا شبكة وبلا ffmpeg (منطق الحالة فقط). الاستخدام:
    python scripts/stress_harness_v454.py [--cycles 1000] [--audio-cycles 200]
"""
import argparse
import importlib.util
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
from core import brain, config, grammar_guard as gg, memory  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V453 = _load("stress_harness_v453")
V452 = V453.V452
V451 = V453.V451


def v454_prompt_rules_cycles(cycles: int) -> dict:
    """كل دورة: البرومبت المرسل فعلاً فيه 17 قاعدة + الاسم الجديد + التحذير الصريح."""
    out = {"cycles": cycles, "rules_checked": 0, "brand_ok": 0, "old_brand_absent": 0}
    fake = {
        "core_concept": "فكرة", "source_reference": "كتاب الأدب الكبير - ابن المقفع",
        "title": "عنوان", "quote": "الوقت هو الحياة فلا تضيعه في ما لا ينفعك أبداً",
        "reflection": "سطر تأمل واقعي قصير هنا", "source_attribution": "",
        "caption_idea": "فكرة واضحة", "caption_evidence": "دليل", "caption_application": "خطوة",
        "caption": "سؤال؟", "closing_question": "سؤال؟", "hashtags": ["#أ", "#ب"],
        "search_phrase": "جملة بحث طبيعية فيها كلمات حقيقية",
    }
    rules = [ln.strip() for ln in brain.ACCURACY_RULES_AR.splitlines() if ln[:1].isdigit() and ". " in ln[:4]]
    assert len(rules) == 17, len(rules)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            st.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
            for attr in ("HOOK_BANK_FILE", "STRATEGY_FILE", "PUBLISHED_FILE", "AUDIT_LOG_FILE"):
                st.enter_context(patch.object(memory, attr, tmp / getattr(memory, attr).name))
            seen: list = []
            st.enter_context(patch.object(brain, "generate_json_from_llm",
                                          side_effect=lambda p, k, **kw: (seen.append(p), fake)[1]))
            rounds = min(cycles, 200)
            for cyc in range(rounds):
                seen.clear()
                brain._generate_wisdom_card("wisdom", "ميزان الحكمة", "paradox", "value_70",
                                            f"اختبار {cyc}", brain._deep_writing_constitution([]))
                prompt = seen[0]
                assert "قواعد الدقة — إلزامية في كل حزمة" in prompt, cyc
                for rule in rules:
                    assert rule in prompt, (cyc, rule[:40])
                out["rules_checked"] += 1
                assert "حكاية X" in prompt, cyc
                out["brand_ok"] += 1
                assert "حكاية وفكرة" not in prompt, cyc
                out["old_brand_absent"] += 1
    return out


def v454_model_order_cycles(cycles: int) -> dict:
    """كل دورة: helium بيفشل (404/429 بالتناوب) -> 3.8-flash -> flash-lite بالترتيب."""
    out = {"cycles": cycles, "fallback_to_38": 0, "full_chain": 0, "override_first": 0}

    class _Resp:
        def __init__(self, code, payload=None):
            self.status_code = code
            self._payload = payload or {}
            self.text = ""

        def json(self):
            return self._payload

    calls: list = []

    def _post(url, headers=None, json=None, timeout=None, **kw):
        calls.append(url)
        name = url.split("/models/")[1].split(":")[0]
        if name == "gemini-helium":
            return _Resp(404 if len(calls) % 2 else 429, {})
        if name in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
            # flash-lite بيرجع 200 كمان عشان سيناريو الـoverride (اللي بيبدأ بيه) ما يضيّعش وقت
            # في مسار إعادة المحاولة على 500 — القياس هنا للترتيب مش لسلوك الشبكة.
            return _Resp(200, {"candidates": [{"content": {"parts": [{"text": '{"ok": 1}'}]}}]})
        return _Resp(500, {})

    with patch.object(brain, "GEMINI_API_KEY", "dummy"), \
            patch.object(brain, "PREFERRED_GEMINI_MODEL", "auto"), \
            patch.object(brain, "HTTP_POST", type("H", (), {"post": staticmethod(_post)})):
        for cyc in range(cycles):
            calls.clear()
            res, kind = brain._call_gemini("دورة")
            order = [u.split("/models/")[1].split(":")[0] for u in calls]
            assert res == {"ok": 1} and kind == "none", (cyc, res, kind)
            assert order == ["gemini-helium", "gemini-3.8-flash"], (cyc, order)
            out["fallback_to_38"] += 1
            # السلسلة الكاملة عند فشل الكل
            calls.clear()
            with patch.object(brain, "HTTP_POST", type("H", (), {"post": staticmethod(lambda *a, **k: (calls.append(a[0]), _Resp(429, {}))[1])})):
                res2, kind2 = brain._call_gemini("دورة")
            order2 = [u.split("/models/")[1].split(":")[0] for u in calls]
            assert res2 is None and kind2 == "provider_error", (cyc, res2, kind2)
            assert order2 == ["gemini-helium", "gemini-3.8-flash", "gemini-3.5-flash-lite"], (cyc, order2)
            out["full_chain"] += 1
            # الـoverride بيتجرب الأول
            calls.clear()
            with patch.object(brain, "PREFERRED_GEMINI_MODEL", "gemini-3.5-flash-lite"):
                brain._call_gemini("دورة")
            assert "gemini-3.5-flash-lite" in calls[0], (cyc, calls[:1])
            out["override_first"] += 1
    return out


def v454_grammar_cycles(cycles: int) -> dict:
    """دورات الفحص اللغوي: تصحيح حتمي + حماية النص السليم + طبقة LLM + أوفلاين صفر نداءات."""
    out = {"cycles": cycles, "agreement_fixed": 0, "hamza_fixed": 0, "spelling_fixed": 0,
           "clean_untouched": 0, "llm_applied": 0, "llm_rejected": 0, "offline_zero_calls": 0}
    clean_samples = [
        "الألوان الباردة بتغيّر المزاج",
        "قال ابن المقفع في كليلة ودمنة إن الأدب نور",
        "خَالِطُوا النَّاسَ مُخَالَطَةً إِنْ مِتّمْ مَعَهَا بَكَوْا عَلَيْكُمْ",
        "«الألوان البارد» اقتباس حرفي متحقق من المصدر",
        "معرض الدينصورات الجديد جيد",
    ]
    net: list = []

    def _block(*a, **kw):
        net.append(a)
        raise ConnectionError("OFFLINE_MUST_NOT_CALL")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            st.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
            for cyc in range(cycles):
                t1 = f"الألوان البارد بتغيّر المزاج، جملة {cyc}"
                o1, r1 = gg.check_text(t1, field="caption", allow_llm=False)
                assert o1.startswith("الألوان الباردة"), (cyc, o1)
                assert r1["corrections"][0]["before"] == "البارد", (cyc, r1["corrections"])
                out["agreement_fixed"] += 1

                t2 = f"أحب كالازرق في السما، جملة {cyc}"
                o2, r2 = gg.check_text(t2, field="caption", allow_llm=False)
                assert o2.startswith("أحب كالأزرق"), (cyc, o2)
                out["hamza_fixed"] += 1

                t3 = f"هاذا الكلام صحيح ولاكن مش دايماً، جملة {cyc}"
                o3, _ = gg.check_text(t3, field="caption", allow_llm=False)
                assert o3.startswith("هذا الكلام صحيح ولكن"), (cyc, o3)
                out["spelling_fixed"] += 1

                sample = clean_samples[cyc % len(clean_samples)]
                o4, r4 = gg.check_text(sample, field="caption", allow_llm=False)
                assert o4 == sample and r4["corrections"] == [], (cyc, sample, r4["corrections"])
                out["clean_untouched"] += 1

            # طبقة الـLLM: الوثيق الصغير بس
            rows = [{"field": "caption", "before": "مفيد.", "after": "مفيداً.", "confidence": "high"},
                    {"field": "caption", "before": "هذه فكرة جميلة", "after": "هذه فكرة رائعة جداً",
                     "confidence": "high"},
                    {"field": "caption", "before": "قرأت", "after": "قرأتُ", "confidence": "medium"}]
            with patch.object(gg, "_llm_review", return_value={"status": "ok", "corrections": rows,
                                                              "unsure": [], "reason": ""}):
                for cyc in range(min(cycles, 200)):
                    o5, r5 = gg.check_text("قرأت كتاباً مفيد. هذه فكرة جميلة.", field="caption")
                    assert "مفيداً." in o5 and "رائعة" not in o5 and "قرأتُ" not in o5, (cyc, o5)
                    assert r5["llm"]["applied"] == 1 and r5["llm"]["rejected"] == 2, (cyc, r5["llm"])
                    out["llm_applied"] += 1
                    out["llm_rejected"] += 2

            # الأوفلاين: مفاتيح موجودة + شبكة محظورة = صفر نداءات
            for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "CLOUDFLARE_API_TOKEN"):
                st.enter_context(patch.object(brain, key, "dummy"))
                st.enter_context(patch.object(config, key, "dummy"))
            st.enter_context(patch.object(config.HTTP_GET, "get", side_effect=_block))
            st.enter_context(patch.object(config.HTTP_POST, "post", side_effect=_block))
            prev = config.set_offline_mode(True)
            try:
                for cyc in range(min(cycles, 200)):
                    o6, r6 = gg.check_text(f"الألوان البارد وكالازرق معاً {cyc}", field="caption")
                    assert r6["llm"]["status"] == "offline", (cyc, r6["llm"])
                    assert o6.startswith("الألوان الباردة وكالأزرق"), (cyc, o6)
                    out["offline_zero_calls"] += 1
                assert net == [], net
            finally:
                config.set_offline_mode(prev)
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
    quotes = V452.v452_quote_cycles(args.cycles)
    integrity = V452.v452_text_integrity_cycles(args.cycles)
    words = V452.v452_word_integrity_cycles(args.cycles)
    det = V453.v453_deterministic_priority_cycles(args.cycles)
    offline = V453.v453_offline_zero_call_cycles(args.cycles)
    rules = v454_prompt_rules_cycles(args.cycles)
    models = v454_model_order_cycles(args.cycles)
    grammar = v454_grammar_cycles(args.cycles)
    dt = time.monotonic() - t0
    print(json.dumps({
        "clean_run": clean, "fault_injection": faults, "audio_cycles": audio, "logic_cycles": logic,
        "diacritics_cycles": diac, "alert_success_cycles": alerts,
        "quote_cycles": quotes, "text_integrity_cycles": integrity, "word_integrity_cycles": words,
        "deterministic_priority_cycles": det, "offline_zero_call_cycles": offline,
        "prompt_rules_cycles": rules, "model_order_cycles": models, "grammar_cycles": grammar,
        "elapsed_s": round(dt, 2),
    }, ensure_ascii=False, indent=2))
    print(
        f"STRESS_HARNESS_V454_OK cycles={clean['cycles']} faults={len(faults)} audio_cycles={audio['cycles']} "
        f"quote_cycles={quotes['cycles']} integrity_cycles={integrity['cycles']} word_cycles={words['cycles']} "
        f"deterministic_cycles={det['cycles']} offline_cycles={offline['cycles']} "
        f"prompt_rules={rules['rules_checked']} model_order={models['fallback_to_38']} "
        f"grammar_cycles={grammar['cycles']} elapsed={dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
