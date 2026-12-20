#!/usr/bin/env python3
"""HekayaX V4.53 stress harness (امتداد لهارنس V4.52 + دورات على بندي V4.53).

بيشغّل كل مسارات V4.52 زي ما هي (تشغيل نظيف، أعطال متعمدة، صوت، تشكيل، تنبيهات، اقتباس،
حارس الحروف، فحص الكلمات) وبيضيف مسارين جداد:

  1) دورات أولوية التصحيح الحتمي (V4.53 بند أ): مزوّدين مضبوطين + موديل بيرجّع «أحدهم» —
     «أحدهق» لازم تتصحح «أحد» بالطريقة الحتمية، والموديل ما يتسألش عنها أصلاً، وتصحيح
     متعلَّم قديم من الموديل لنفس الكلمة بيتصحح للحتمي.
  2) دورات الوضع الأوفلاين (V4.53 بند ب/ج): مفاتيح موجودة + شبكة محظورة + وضع أوفلاين من
     إعدادات المشروع — صفر نداءات LLM/شبكة في فحص الكلمات وتوليد الـLLM والـembeddings.

بيشتغل بلا شبكة وبلا ffmpeg (منطق الحالة فقط). الاستخدام:
    python scripts/stress_harness_v453.py [--cycles 1000] [--audio-cycles 200]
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
from core import brain, config, memory, word_integrity as wi  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V452 = _load("stress_harness_v452")
V451 = V452.V451


def v453_deterministic_priority_cycles(cycles: int) -> dict:
    out = {"cycles": cycles, "fixed": 0, "model_never_asked": 0, "learned_overridden": 0, "clean_untouched": 0}
    wi._reset_caches_for_tests()
    seen: list = []

    def _spy(items):
        seen.append([it["word"] for it in items])
        return {"status": "ok", "reason": "", "verdicts": {
            "أحدهق": {"verdict": "garbled", "confidence": "high", "suggestion": "أحدهم", "reason": "حكم موديل"}}}

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            st.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
            st.enter_context(patch.object(wi, "_providers_configured", return_value=True))
            st.enter_context(patch.object(wi, "_llm_adjudicate", side_effect=_spy))
            for cyc in range(cycles):
                text = f"لو حاول أحدهق إحراجك علناً فاصمت وابتسم، جملة {cyc}"
                out_t, rep = wi.check_text(text, field="caption")
                assert "أحدهق" not in out_t and "أحد" in out_t, (cyc, out_t)
                assert rep["corrections"][0]["method"] == "suffix_noise", (cyc, rep["corrections"])
                assert rep["corrections"][0]["replacement"] == "أحد", (cyc, rep["corrections"])
                assert rep["llm"]["status"] == "not_needed", (cyc, rep["llm"])
                assert seen == [], (cyc, seen)
                out["fixed"] += 1
                out["model_never_asked"] += 1

            # تصحيح متعلَّم قديم من الموديل لنفس الكلمة ما يقدرش يغيّر الحتمي
            learned_path = tmp / "word_lexicon.json"
            for cyc in range(min(cycles, 50)):
                learned_path.write_text(json.dumps({
                    "version": 1, "known": {},
                    "corrections": {"احدهق": {"to": "أحدهم", "src": "llm", "at": cyc + 1, "word": "أحدهق"}},
                    "stats": {}}, ensure_ascii=False), encoding="utf-8")
                wi._reset_caches_for_tests()
                out_l, rep_l = wi.check_text("لو حاول أحدهق إحراجك علناً", field="caption")
                assert out_l.startswith("لو حاول أحد إحراجك"), (cyc, out_l)
                assert rep_l["corrections"][0]["method"] == "suffix_noise", (cyc, rep_l["corrections"])
                saved = json.loads(learned_path.read_text(encoding="utf-8"))
                assert saved["corrections"]["احدهق"]["to"] == "أحد", (cyc, saved)
                out["learned_overridden"] += 1

            # كلام سليم ما بيتلمسش (أعلام/كتب/مشكّل/عامي) حتى والموديل متاح
            clean_samples = [
                "قال ابن المقفع في كليلة ودمنة إن الأدب نور",
                "وفي الأندلس بنى عبد الرحمن الداخل قرطبة",
                "خَالِطُوا النَّاسَ مُخَالَطَةً إِنْ مِتّمْ مَعَهَا بَكَوْا عَلَيْكُمْ",
                "مش كل حاجة تتقال خلاص كده",
            ]
            for cyc in range(cycles):
                sample = clean_samples[cyc % len(clean_samples)]
                out_c, rep_c = wi.check_text(sample, field="caption")
                assert out_c == sample and rep_c["corrections"] == [], (cyc, sample, rep_c["corrections"])
                out["clean_untouched"] += 1
    return out


def v453_offline_zero_call_cycles(cycles: int) -> dict:
    out = {"cycles": cycles, "word_checks": 0, "llm_blocks": 0, "embeddings_blocked": 0, "network_calls": 0}
    calls: list = []

    def _block(*a, **kw):
        calls.append(a)
        raise ConnectionError("OFFLINE_MUST_NOT_CALL")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with ExitStack() as st:
            st.enter_context(patch.object(memory, "MEMORY_DIR", tmp))
            for mod in (brain, config):
                for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "POLLINATIONS_API_KEY"):
                    st.enter_context(patch.object(mod, key, "dummy_key_present"))
            st.enter_context(patch.object(memory, "GEMINI_API_KEY", "dummy_key_present"))
            st.enter_context(patch.object(config.HTTP_GET, "get", side_effect=_block))
            st.enter_context(patch.object(config.HTTP_POST, "post", side_effect=_block))
            prev = config.set_offline_mode(True)
            try:
                wi._reset_caches_for_tests()
                for cyc in range(cycles):
                    out_t, rep = wi.check_text(f"نص فيه تقهقرناط غريب، جملة {cyc}", field="caption")
                    assert out_t.startswith("نص فيه تقهقرناط غريب"), (cyc, out_t)
                    assert rep["llm"]["status"] == "offline", (cyc, rep["llm"])
                    assert rep["ok"] is True, (cyc, rep)
                    out["word_checks"] += 1
                    if cyc % 10 == 0:
                        err = ""
                        try:
                            brain.generate_json_from_llm("اختبار أوفلاين", "words")
                        except RuntimeError as exc:
                            err = str(exc)
                        assert "أوفلاين" in err, (cyc, err)
                        assert memory.compute_idea_embedding("نص اختبار") is None
                        out["llm_blocks"] += 1
                        out["embeddings_blocked"] += 1
                assert calls == [], calls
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
    det = v453_deterministic_priority_cycles(args.cycles)
    offline = v453_offline_zero_call_cycles(args.cycles)
    dt = time.monotonic() - t0
    print(json.dumps({
        "clean_run": clean, "fault_injection": faults, "audio_cycles": audio, "logic_cycles": logic,
        "diacritics_cycles": diac, "alert_success_cycles": alerts,
        "quote_cycles": quotes, "text_integrity_cycles": integrity, "word_integrity_cycles": words,
        "deterministic_priority_cycles": det, "offline_zero_call_cycles": offline,
        "elapsed_s": round(dt, 2),
    }, ensure_ascii=False, indent=2))
    print(
        f"STRESS_HARNESS_V453_OK cycles={clean['cycles']} faults={len(faults)} audio_cycles={audio['cycles']} "
        f"quote_cycles={quotes['cycles']} integrity_cycles={integrity['cycles']} word_cycles={words['cycles']} "
        f"deterministic_cycles={det['cycles']} offline_cycles={offline['cycles']} elapsed={dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
