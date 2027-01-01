"""V5.17 (بند ٣٠٩): قاموس نطق عربي + فحص تغطية التشكيل كلمة بكلمة.

المشكلة الحقيقية: عبدالله سمع «المسام» بتتقال «المِسَم» في ريل عن التعرّق. النص اللي بيروح
للصوت هو اللي غلط، مش الصوت ولا السرعة — فالإصلاح هنا قبل الـTTS.

- `apply_pronunciation(text)` بيستبدل الكلمات المعروفة بالشكل المشكّل الصحيح وبيطبع
  `TTS_PRON_FIX: word=… → …` لكل استبدال.
- `tashkeel_gaps(text)` بيرجّع **كل كلمة** ناقصة التشكيل ويطبع `TASHKEEL_GAPS: n=… words=…`.
- القاموس في `assets/pronunciation_ar.json` — بيتوسّع بلا كود.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from core.config import BASE_DIR
from core.memory import log_warning

_PRON_FILE = Path(str(BASE_DIR)) / "assets" / "pronunciation_ar.json"
_HARAKAT = "\u064B\u064C\u064D\u064E\u064F\u0650\u0651\u0652\u0670"
_HARAKAT_RE = re.compile("[" + _HARAKAT + "]")
# لازم يشمل الحركات (064B–0652) وإلا الكلمة المشكّلة بتتقسم لأجزاء
_ARABIC_WORD_RE = re.compile(r"[\u0621-\u0652\u0670]+")
_CACHE: dict = {"mtime": None, "map": {}}

# V5.18 (بند ٣١١): قواعد حركات **حتمية** بلا أي نموذج — دي اللي بتوصّل التغطية للحد بدون LLM.
# (أ) كلمات وظيفية ثابتة الحركات في العربية (نسبة عالية من كلمات أي جملة).
_RULE_WORDS = {
    "من": "مِنْ", "في": "فِي", "على": "عَلَى", "الى": "إِلَى", "إلى": "إِلَى",
    "عن": "عَنْ", "مع": "مَعَ", "حتى": "حَتَّى", "بين": "بَيْنَ", "عند": "عِنْدَ",
    "هذا": "هَذَا", "هذه": "هَذِهِ", "ذلك": "ذَلِكَ", "التي": "الَّتِي", "الذي": "الَّذِي",
    "الذين": "الَّذِينَ", "كان": "كَانَ", "كانت": "كَانَتْ", "قد": "قَدْ", "ثم": "ثُمَّ",
    "لكن": "لَكِنْ", "لا": "لَا", "ما": "مَا", "هو": "هُوَ", "هي": "هِيَ", "ان": "إِنَّ",
    "إن": "إِنَّ", "أن": "أَنَّ", "كل": "كُلّ", "بعض": "بَعْض", "بعد": "بَعْدَ",
    "قبل": "قَبْلَ", "اليوم": "اليَوْم", "أيضا": "أَيْضًا", "كذلك": "كَذَلِكَ",
    "لكي": "لِكَيْ", "حيث": "حَيْثُ", "بينما": "بَيْنَمَا", "عندما": "عِنْدَمَا",
    "إذا": "إِذَا", "اذا": "إِذَا", "لم": "لَمْ", "لن": "لَنْ", "هل": "هَلْ",
    "نعم": "نَعَمْ", "جدا": "جِدًّا", "دائما": "دَائِمًا", "أبدا": "أَبَدًا",
}
# (ب) التعريف «ال» بتاخد سكون اللام في الأغلب — بتتطبق على الكلمة اللي بلا أي حركة بس.
_RULE_ARTICLE = "الْ"


def _strip_diacritics(word: str) -> str:
    return "".join(ch for ch in str(word or "") if ch not in _HARAKAT)


def load_pronunciation_map() -> dict:
    """يقرا القاموس (مع كاش مرتبط بوقت تعديل الملف عشان التوسيع ياخد مفعول فورًا)."""
    try:
        if not _PRON_FILE.exists():
            return {}
        mtime = _PRON_FILE.stat().st_mtime_ns
        if _CACHE["mtime"] == mtime:
            return dict(_CACHE["map"])
        data = json.loads(_PRON_FILE.read_text(encoding="utf-8"))
        words = data.get("words") if isinstance(data, dict) else {}
        clean = {}
        if isinstance(words, dict):
            for k, v in words.items():
                kk = _strip_diacritics(str(k or "")).strip()
                vv = str(v or "").strip()
                if kk and vv:
                    clean[kk] = vv
        _CACHE["mtime"] = mtime
        _CACHE["map"] = clean
        return dict(clean)
    except Exception as exc:  # noqa: BLE001 - القاموس مش حرج
        log_warning("pronunciation", "pronunciation_map_load_failed", exc)
        return {}


def apply_rules(text: str) -> tuple[str, list[dict]]:
    """V5.18 (بند ٣١١): حركات حتمية بالكامل (بلا أي نداء نموذج): كلمات وظيفية + «ال» التعريف.

    بتتطبق على الكلمات اللي **مفيهاش أي حركة** فقط — ممنوع نلمس كلمة متشكّلة (النموذج أو
    القاموس أولى بيها).
    """
    applied: list[dict] = []

    def _sub(match: re.Match) -> str:
        raw = match.group(0)
        plain = _strip_diacritics(raw)
        if not plain or _HARAKAT_RE.search(raw):
            return raw
        target = _RULE_WORDS.get(plain) or _RULE_WORDS.get(plain.replace("أ", "ا"))
        if not target:
            for pref in ("و", "ف", "ب", "ل", "ك"):
                if plain.startswith(pref) and plain[1:] in _RULE_WORDS:
                    target = pref + _RULE_WORDS[plain[1:]]
                    break
        if not target and plain.startswith("ال") and len(plain) > 3:
            target = _RULE_ARTICLE + plain[2:]
        if not target or target == raw:
            return raw
        applied.append({"word": plain, "spoken": target, "rule": "deterministic"})
        return target

    out = _ARABIC_WORD_RE.sub(_sub, str(text or ""))
    if applied:
        print(f"TTS_RULES_APPLIED: n={len(applied)} sample={'، '.join(a['word'] for a in applied[:5])}", flush=True)
    return out, applied


def apply_pronunciation(text: str) -> tuple[str, list[dict]]:
    """يستبدل كل كلمة في القاموس بالشكل الصحيح، ويطبع سطر لكل استبدال."""
    mapping = load_pronunciation_map()
    if not mapping or not str(text or "").strip():
        return str(text or ""), []
    fixes: list[dict] = []

    def _sub(match: re.Match) -> str:
        raw = match.group(0)
        plain = _strip_diacritics(raw)
        target = mapping.get(plain)
        if not target:
            # مطابقة بلا «ال» التعريف (قاموس فيه الكلمة مجرّدة)
            if plain.startswith("ال"):
                target = mapping.get(plain[2:])
                if target and not target.startswith("ال"):
                    target = "ال" + target
        if not target or target == raw:
            return raw
        fixes.append({"word": plain, "spoken": target})
        print(f"TTS_PRON_FIX: word={plain} → {target}", flush=True)
        return target

    out = _ARABIC_WORD_RE.sub(_sub, str(text))
    # V5.18: بعد القاموس، القواعد الحتمية للكلمات اللي لسه بلا حركة.
    out, _rule_fixes = apply_rules(out)
    fixes.extend(_rule_fixes)
    return out, fixes


def tashkeel_gaps(text: str) -> list[str]:
    """كل كلمة عربية من غير أي حركة — التغطية كلمة بكلمة، مش نسبة على النص كله."""
    gaps: list[str] = []
    for m in _ARABIC_WORD_RE.finditer(str(text or "")):
        w = m.group(0)
        if len(_strip_diacritics(w)) < 2:
            continue
        if not _HARAKAT_RE.search(w):
            gaps.append(w)
    if gaps:
        print(f"TASHKEEL_GAPS: n={len(gaps)} words={'، '.join(gaps[:8])}", flush=True)
    return gaps


def tashkeel_coverage(text: str) -> dict:
    """نسبة الكلمات المشكّلة من إجمالي الكلمات العربية (تغطية، مش متوسط حروف)."""
    words = [m.group(0) for m in _ARABIC_WORD_RE.finditer(str(text or ""))]
    words = [w for w in words if len(_strip_diacritics(w)) >= 2]
    if not words:
        return {"words": 0, "covered": 0, "coverage": 1.0, "gaps": []}
    gaps = tashkeel_gaps(text)
    covered = len(words) - len(gaps)
    return {"words": len(words), "covered": covered,
            "coverage": round(covered / float(len(words)), 3), "gaps": gaps}
