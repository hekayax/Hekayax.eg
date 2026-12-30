#!/usr/bin/env python3
"""HekayaX V4.52 stress harness (امتداد لهارنس V4.51 + دورات على بندي V4.52).

بيشغّل نفس المسارات القديمة زي ما هي (تشغيل نظيف 1000 دورة، أعطال متعمدة، دورات صوت،
دورات تشكيل، دورات تنبيهات) وبيضيف مسارين جداد:

  1) دورات تحقق الاقتباس (V4.52 بند 1): اقتباس مطابق حرفياً (بتشكيل عشوائي مختلف) -> يعدي؛
     اقتباس محرّف -> يترفض؛ عنوان مصدر مخترع -> يترفض؛ الشبكة واقعة -> يترفض (fail-closed)؛
     وإعادة التوليد بلا اقتباس -> نص من غير علامات تنصيص ومن غير نسبة.
  2) دورات حارس الحروف الغريبة (V4.52 بند 2): حقن حروف عبرية/فارسية في الكابشن والشرائح والسرد
     -> بتتصحح كلها للبديل العربي؛ وحرف مش قابل للتصحيح -> رفض الحزمة بكلمة وموضع.
  3) دورات فحص الكلمات (V4.52 بند 3): كلمة عربية مشوّهة (زي «أحدهق») في الكابشن/الشرائح/السرد
     -> بتتصحح للكلمة الصح؛ الكلام السليم (مشكّل/أعلام) مابيتلمسش؛ والكلمة المشوّهة اللي
     التصحيح مش واضح فيها -> رفض الحزمة بكلمة وموضع (مع حكم لغوي محاكى).

بيشتغل بلا شبكة وبلا ffmpeg (منطق الحالة فقط). الاستخدام:
    python scripts/stress_harness_v452.py [--cycles 1000] [--audio-cycles 200]
"""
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

import main as app_main  # noqa: E402
from core import brain, config, quote_guard as qg, text_integrity as ti, word_integrity as wi  # noqa: E402


def _load_v451():
    spec = importlib.util.spec_from_file_location("stress_harness_v451", str(ROOT / "scripts" / "stress_harness_v451.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V451 = _load_v451()


class _Resp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.ok = 200 <= status_code < 300
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def json(self):
        return self._payload


NEJAH_TEXT = (
    "خَالِطُوا النَّاسَ مُخَالَطَةً إِنْ مِتّمْ مَعَهَا بَكَوْا عَلَيْكُمْ، وَإِنْ عِشْتُمْ حَنُّوا إِلَيْكُمْ"
)
NEJAH_PAGE = (
    "<html><head><title>شرح الحكمة من نهج البلاغة</title></head><body>"
    f"<h1>الحكمة من نهج البلاغة</h1><p>{NEJAH_TEXT}</p><p>شرح ابن أبي الحديد</p></body></html>"
)
WIKI_EXTRACT = "نهج البلاغة كتاب جمع فيه الشريف الرضي كلام الإمام علي بن أبي طالب"


def _fake_get(url, **kw):
    if "albalagha.org" in url:
        return _Resp(200, NEJAH_PAGE)
    if "wikipedia.org" in url:
        if (kw.get("params") or {}).get("prop") == "extracts":
            return _Resp(200, {"query": {"pages": {"1": {"title": "نهج البلاغة", "extract": WIKI_EXTRACT}}}})
        return _Resp(200, {"query": {"search": []}})
    if "openlibrary.org" in url:
        return _Resp(200, {"docs": []})
    if "crossref.org" in url:
        return _Resp(200, {"message": {"items": []}})
    raise AssertionError(f"نداء غير متوقع: {url}")


def _jitter_diacritics(text: str, rng: random.Random) -> str:
    """تشكيل عشوائي مختلف (فتحة/ضمة/كسرة/سكون) — لازم يفضل مطابق بعد تطبيع التشكيل."""
    marks = "\u064e\u064f\u0650\u0652\u0651"
    out = []
    for ch in text:
        out.append(ch)
        if "\u0621" <= ch <= "\u064a" and rng.random() < 0.45:
            out.append(rng.choice(marks))
    return "".join(out)


def _quote_content(caption: str, source_ref: str, attribution: str = "الإمام علي") -> dict:
    return {
        "format": "carousel", "pillar": "wisdom", "badge_ar": "ميزان الحكمة",
        "hook_style": "paradox", "evo_tag": "stress_v452", "title": "لا تعطِ كلّك",
        "core_concept": "التوازن", "source_reference": source_ref, "source_attribution": attribution,
        "caption": caption, "slides": [{"heading": "أ", "body": "ب"}],
        "hashtags_list": ["#fyp", "#HekayaX"],
    }


def v452_quote_cycles(cycles: int) -> dict:
    out = {"cycles": cycles, "verbatim_ok": 0, "distorted_rejected": 0, "invented_source_rejected": 0,
           "network_down_rejected": 0, "no_quote_free": 0, "regenerated_ok": 0}
    rng = random.Random(452)
    distorted = "خالطوا الناس مخلطة إن ماتيتم معها بكو عليكم وإن غبتم عشتم إليك"
    with patch.object(qg.HTTP_GET, "get", side_effect=_fake_get):
        for cyc in range(cycles):
            n = 1 + (cyc % 300)
            src = f"نهج البلاغة - الحكمة {n}"
            quoted = _jitter_diacritics(NEJAH_TEXT, rng)
            rec = qg.verify_content_quotes(_quote_content(f"• الدليل والمصدر: «{quoted}» — الإمام علي", src))
            assert rec["status"] == "verified" and rec["verbatim_match"] is True, (cyc, rec)
            assert rec["url"] == f"https://albalagha.org/ar/hikma/{n}/", (cyc, rec["url"])
            out["verbatim_ok"] += 1

            bad = qg.verify_content_quotes(_quote_content(f"• الدليل والمصدر: «{distorted}» — الإمام علي", src))
            assert bad["status"] == "quote_mismatch" and bad["ok"] is False, (cyc, bad)
            out["distorted_rejected"] += 1

            inv = qg.verify_content_quotes(_quote_content("• الدليل والمصدر: «من عرف نفسه فقد عرف ربه»", "كتاب الحكمة لأرسطو", "أرسطو"))
            assert inv["status"] == "source_not_found" and inv["ok"] is False, (cyc, inv)
            out["invented_source_rejected"] += 1

            plain = qg.verify_content_quotes({"caption": "نص أصلي بلا اقتباس ولا نسبة", "title": "ت"})
            assert plain["status"] == "no_quote" and plain["ok"] is True, (cyc, plain)
            out["no_quote_free"] += 1

    with patch.object(qg.HTTP_GET, "get", side_effect=ConnectionError("offline")):
        for cyc in range(cycles):
            rec = qg.verify_content_quotes(_quote_content(f"«{NEJAH_TEXT}»", "نهج البلاغة - الحكمة 10"))
            assert rec["status"] == "network_error" and rec["ok"] is False, (cyc, rec)
            out["network_down_rejected"] += 1

    # إعادة التوليد بلا اقتباس عبر دالة الإنتاج نفسها
    for cyc in range(cycles):
        def regen(*a, **kw):
            # V4.78 (بند ١١٧): المصدر الفاضي هو علامة «مفيش مصدر» — العبارة القديمة مرفوضة.
            c = _quote_content("الفكرة بصياغتنا بلا اقتباس.", "", "")
            c["quote"] = "لا تعطِ كلّك لمن لا يقدر على حمل الأمانة"
            return c

        rejected = {"status": "quote_mismatch", "reason": "غير مطابق", "quotes": [{"text": distorted}]}
        with patch.object(brain, "_generate_single_attempt", side_effect=regen), \
             patch.object(brain, "append_audit_log", side_effect=lambda *a, **k: None), \
             patch.object(qg.HTTP_GET, "get", side_effect=_fake_get):
            res, ver, err = brain._regenerate_without_quote(
                "carousel", "الاقتباس", {}, [], None,
                multiplied_from=None, series_ctx=None, rejected=rejected, original_title="لا تعطِ كلّك",
            )
        assert res is not None and err == "", (cyc, err)
        assert ver["status"] == "regenerated_without_quote" and ver["ok"] is True, (cyc, ver)
        assert "«" not in res["caption"] and "»" not in res["caption"], (cyc, res["caption"])
        assert res.get("source_attribution") == "" and res.get("source_url") == "", (cyc, res)
        assert not str(res["source_reference"]).strip(), (cyc, res["source_reference"])
        out["regenerated_ok"] += 1
    return out


HEBREW_CHARS = "סדהחלמנעפרשתאבגזטכיצק"
PERSIAN_CHARS = "کگیپچژ"


def v452_text_integrity_cycles(cycles: int) -> dict:
    out = {"cycles": cycles, "hebrew_fixed": 0, "persian_fixed": 0, "clean_untouched": 0, "rejected": 0}
    rng = random.Random(4520)
    uncorrectable = ["ሀ", "ሰ", "中", "あ", "अ", "Ω", "ж", "ⵣ"]
    # V4.63: الرموز الزخرفية (✨ وغيره) بتتشال من النص — فالـ«نص النظيف» بقى من غيرها.
    clean_sample = "نص عربي سليم 100% «اقتباس» — HekayaX | حكاية وفكرة #fyp ١٢٣"
    for cyc in range(cycles):
        base = ["الهدوء", "الصمت", "الكلمة", "القرار", "الوقت", "الحكمة"]
        h = rng.choice(HEBREW_CHARS)
        p = rng.choice(PERSIAN_CHARS)
        word_h = base[cyc % len(base)] + h + "د"
        word_p = p + base[(cyc + 1) % len(base)]
        content = {
            "title": f"عنوان {cyc}", "quote": "حكمة", "caption": f"كابشن فيه {word_h} و{word_p}",
            "slides": [{"heading": "شريحة", "body": f"نص فيه {word_h}"}],
            "scenes": [{"narration": f"سرد فيه {word_p}", "narration_tts": f"سَرْدٌ فِيهِ {word_p}"}],
            "hashtags_list": ["#fyp"],
        }
        report = ti.sanitize_content(content)
        assert report["ok"] and len(report["corrections"]) >= 4, (cyc, report)
        blob = json.dumps(content, ensure_ascii=False)
        assert not any(ch in blob for ch in HEBREW_CHARS + PERSIAN_CHARS), (cyc, blob)
        assert ti.sanitize_text(clean_sample)[0] == clean_sample, cyc
        out["hebrew_fixed"] += sum(1 for c in report["corrections"] if c["codepoint"].startswith("U+05"))
        out["persian_fixed"] += sum(1 for c in report["corrections"] if 0x0600 <= int(c["codepoint"][2:], 16) <= 0x06FF)
        out["clean_untouched"] += 1

        bad_char = uncorrectable[cyc % len(uncorrectable)]
        # V4.63: حرف أجنبي واحد بيتشال بصمت (مش رفض) — الرفض بس لما نسبة الحروف الأجنبية
        # تتعدى TEXT_FOREIGN_RATIO_MAX ومعاها 3 حروف على الأقل.
        stripped_txt, _rep = ti.sanitize_text(f"نص فيه {bad_char} غريب")
        assert bad_char not in stripped_txt, (cyc, stripped_txt)
        msg = ""
        try:
            ti.sanitize_text("نص عربي " + (bad_char * 8))
        except ti.TextIntegrityError as exc:
            msg = str(exc)
        assert bad_char in msg and "موضع" in msg and "الحزمة اتلغت" in msg, (cyc, msg)
        out["rejected"] += 1
    return out


WORD_NOISE_CASES = (
    ("أحدهق", "أحد"), ("أحدجق", "أحد"), ("قالهق", "قال"), ("هذاجق", "هذا"),
    ("يومذخ", "يوم"), ("عملظق", "عمل"), ("شيءهق", "شيء"), ("نفسثج", "نفس"), ("رجلهق", "رجل"),
)
CLEAN_WORDS = (
    "قال ابن المقفع في كليلة ودمنة إن الأدب نور",
    "وفي الأندلس بنى عبد الرحمن الداخل قرطبة",
    "خَالِطُوا النَّاسَ مُخَالَطَةً إِنْ مِتّمْ مَعَهَا بَكَوْا عَلَيْكُمْ",
    "مش كل حاجة تتقال خلاص كده",
    "هذا مناقض للصواب",   # إيجابية كاذبة سابقة (Tatoeba) — ممنوع تتلمس
    "اسمه أماجغ",          # اسم علم
    "لقد اكنشف الأجوبة بنفسه",  # تسلسل عربي موجود — ممنوع تتلمس
)


def v452_word_integrity_cycles(cycles: int) -> dict:
    out = {"cycles": cycles, "fixed": 0, "clean_untouched": 0, "rejected": 0, "diacritized_protected": 0}
    wi._reset_caches_for_tests()
    bad_verdict = {"status": "ok", "reason": "", "verdicts": {
        "تقهقرناط": {"verdict": "garbled", "confidence": "high", "suggestion": "", "reason": "حروف مخترعة"}}}
    for cyc in range(cycles):
        bad_word, expected = WORD_NOISE_CASES[cyc % len(WORD_NOISE_CASES)]
        content = {
            "title": f"عنوان {cyc}", "core_concept": "فكرة",
            "caption": f"«حكاية وفكرة»\n\nلو حاول {bad_word} إحراجك علناً فاصمت",
            "slides": [{"heading": "شريحة", "body": f"نص فيه {bad_word} غريب"}],
            "scenes": [{"narration": f"سرد فيه {bad_word}", "narration_tts": "سَرْدٌ فِيهِ أَحَدٌ"}],
            "hashtags_list": ["#fyp"],
        }
        report = wi.check_content(content, allow_llm=False)
        assert report["ok"], (cyc, report)
        assert bad_word not in content["caption"] and expected in content["caption"], (cyc, content["caption"])
        assert expected in content["slides"][0]["body"], (cyc, content["slides"][0])
        assert expected in content["scenes"][0]["narration"], (cyc, content["scenes"][0])
        assert content["scenes"][0]["narration_tts"] == "سَرْدٌ فِيهِ أَحَدٌ", (cyc, content["scenes"][0])
        assert len(report["corrections"]) == 3, (cyc, report["corrections"])
        out["fixed"] += 3
        out["diacritized_protected"] += 1

        clean = CLEAN_WORDS[cyc % len(CLEAN_WORDS)]
        out_clean, rep_clean = wi.check_text(clean, field="caption", allow_llm=False)
        assert out_clean == clean and rep_clean["corrections"] == [], (cyc, out_clean, rep_clean["corrections"])
        out["clean_untouched"] += 1

        with patch.object(wi, "_providers_configured", return_value=True), \
             patch.object(wi, "_llm_adjudicate", return_value=bad_verdict):
            msg = ""
            try:
                wi.check_text(f"نص فيه تقهقرناط غريب {cyc}", field="caption")
            except wi.WordIntegrityError as exc:
                msg = str(exc)
        assert "تقهقرناط" in msg and "موضع" in msg and "الحزمة اتلغت" in msg, (cyc, msg)
        out["rejected"] += 1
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
    quotes = v452_quote_cycles(args.cycles)
    integrity = v452_text_integrity_cycles(args.cycles)
    words = v452_word_integrity_cycles(args.cycles)
    dt = time.monotonic() - t0
    print(json.dumps({
        "clean_run": clean, "fault_injection": faults, "audio_cycles": audio, "logic_cycles": logic,
        "diacritics_cycles": diac, "alert_success_cycles": alerts,
        "quote_cycles": quotes, "text_integrity_cycles": integrity, "word_integrity_cycles": words,
        "elapsed_s": round(dt, 2),
    }, ensure_ascii=False, indent=2))
    print(
        f"STRESS_HARNESS_V452_OK cycles={clean['cycles']} faults={len(faults)} audio_cycles={audio['cycles']} "
        f"quote_cycles={quotes['cycles']} integrity_cycles={integrity['cycles']} "
        f"word_cycles={words['cycles']} elapsed={dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
