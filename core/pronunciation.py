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



def _morph_rule(plain: str) -> str:
    """V5.25 (بند ٣٢٧): قواعد صرفية حتمية للكلمات بلا حركة."""
    w = str(plain or "")
    if len(w) < 3:
        return ""
    # (١) جمع تكسير أفعال: أ + ٣ حروف + ا + حرف  ⇒ أَفْعَال (أنهار/أمطار)
    if w.startswith("أ") and len(w) == 5 and w[3] == "ا":
        return "أَ" + w[1] + "\u0652" + w[2] + "\u064e" + "ا" + w[4]
    # (٢) أفعل: أ + ٣ حروف ⇒ أَفْعُل (أنهر)
    if w.startswith("أ") and len(w) == 4:
        return "أَ" + w[1] + "\u0652" + w[2] + "\u064f" + w[3]
    # (٣) مؤنث ة: حركة قبل ة، وشدة لو قبلها مد (جافة ⇒ جَافَّة)
    if w.endswith("ة") and len(w) >= 4:
        if len(w) >= 4 and w[-3] in "اوىي":
            return w[:-1] + "\u0651\u064e" + "ة"
        return w[:-1] + "\u064e" + "ة"
    # (٤) ألف مقصورة: فتحة على الحرف قبلها
    if w.endswith("ى") and len(w) >= 3:
        return w[:-1] + "\u064e" + "ى"
    # (٥) مضعّف (حرفين متكررين في الآخر) أو مهموز: شدة على الآخر
    if len(w) >= 3 and w[-1] == w[-2]:
        return w[:-1] + "\u0651"
    return ""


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
        if not target:
            # V5.25 (بند ٣٢٧): قواعد حتمية أوسع — جمع تكسير (أفعال/أفعل)، مؤنث ة، ألف مقصورة.
            target = _morph_rule(plain)
        if not target:
            # ممنوع كلمة تروح للصوت بلا أي حركة: حركة افتراضية محافظة (سكون على الآخر).
            if len(plain) >= 2:
                target = plain[:-1] + plain[-1] + "\u0652"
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
        # V5.29 (بند ٥٠٥): نص مفيهوش كلمات عربية = **مفيش قياس**، مش تغطية 100%.
        # (1.0 هنا كانت بتخلي بوابة التشكيل تفتح على نص فاضي/إنجليزي بالغلط.)
        return {"words": 0, "covered": 0, "coverage": None, "gaps": []}
    gaps = tashkeel_gaps(text)
    covered = len(words) - len(gaps)
    return {"words": len(words), "covered": covered,
            "coverage": round(covered / float(len(words)), 3), "gaps": gaps}

def unify_tashkeel(texts: list[str]) -> list[str]:
    """V5.25 (بند ٣٢٩): شكل واحد لكل كلمة في الريل كله — القاموس + القواعد الحتمية مرة واحدة
    على الكلمات الفريدة، وبعدها نفس الشكل يتطبق في كل مشهد. بيطبع TASHKEEL_CONSISTENCY."""
    mapping = load_pronunciation_map()
    canonical: dict[str, str] = {}
    for t in (texts or []):
        for m in _ARABIC_WORD_RE.finditer(str(t or "")):
            w = m.group(0)
            plain = _strip_diacritics(w)
            if len(plain) < 2:
                continue
            if plain in canonical:
                continue
            if _HARAKAT_RE.search(w):
                canonical[plain] = w
                continue
            target = mapping.get(plain)
            if not target and plain.startswith("ال"):
                target = mapping.get(plain[2:])
                if target and not target.startswith("ال"):
                    target = "ال" + target
            if not target:
                target = _RULE_WORDS.get(plain) or _morph_rule(plain)
            if not target and len(plain) >= 2:
                target = plain + "\u0652"
            canonical[plain] = target or w
    variants: dict[str, set] = {}
    out_texts = []
    for t in (texts or []):
        def _sub(m):
            w = m.group(0)
            plain = _strip_diacritics(w)
            canon = canonical.get(plain)
            if not canon:
                return w
            variants.setdefault(plain, set()).add(canon)
            return canon
        out_texts.append(_ARABIC_WORD_RE.sub(_sub, str(t or "")))
    multi = {k: sorted(v) for k, v in variants.items() if len(v) > 1}
    print(f"TASHKEEL_CONSISTENCY: words={len(canonical)} variants={len(multi)}"
          + (f" sample={list(multi.items())[:3]}" if multi else ""), flush=True)
    return out_texts


def diagnose_variants(texts: list[str]) -> list[dict]:
    """V5.25 (بند ٣٣١): نفس الكلمة بشكلين مختلفين في نفس الريل = إشارة تخمين للمراجعة (مش حجب)."""
    forms: dict[str, dict[str, int]] = {}
    for i, t in enumerate(texts or [], 1):
        for m in _ARABIC_WORD_RE.finditer(str(t or "")):
            w = m.group(0)
            plain = _strip_diacritics(w)
            if len(plain) < 2 or not _HARAKAT_RE.search(w):
                continue
            forms.setdefault(plain, {})
            forms[plain].setdefault(w, i)
    suspects = []
    for plain, fmap in forms.items():
        if len(fmap) > 1:
            items = list(fmap.items())
            suspects.append({"word": plain, "form_a": items[0][0], "form_b": items[1][0],
                             "scene_a": items[0][1], "scene_b": items[1][1]})
            print(f"TASHKEEL_VARIANT_SUSPECT: word={plain} form_a={items[0][0]} form_b={items[1][0]} "
                  f"scene_a={items[0][1]} scene_b={items[1][1]}", flush=True)
    return suspects
