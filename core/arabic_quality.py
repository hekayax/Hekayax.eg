"""V4.93 (بند ٢٤١): بوابة جودة للنص العربي **المولّد** قبل النطق.

المشكلة الحقيقية: جرّوب `openai/gpt-oss-120b` طلّع جُمل عربية بلا معنى
(«يسنخرج سقراط خطوة قديمة لتأخير العدو…»). البوابة بتمسك النص ده قبل ما يتنطق.

الطريقة: معجم مرجعي مبني من نصوص **المكتبة** (١١٩٦ عنصر مكتوبين ومتحقَّق منهم) + قايمة
كلمات وظيفية عربية. النص المكسور بيطلع نسبة كلمات غريبة عالية جدًا، وبتكرر كلمات بلا سبب.
مفيش أي نداء LLM هنا — الفحص محلي وحتمي.
"""
from __future__ import annotations

import re
from functools import lru_cache

AR_LETTERS = re.compile(r"[\u0621-\u064A]")
_TOKEN = re.compile(r"[\u0621-\u064A]{2,}")
_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u0640]")
# V4.95 (بند ٢٤٨): كلمة لاتينية جوه نص عربي = تسريب من الموديل («ي beggedه الهروب»،
# «انتهاك laws»). أرخص وأدق مؤشر من نسبة OOV.
LATIN_RUN = re.compile(r"[A-Za-z]{2,}")

# كلمات وظيفية شائعة — لو النص ما فيهاش أغلبها يبقى مش عربي طبيعي
FUNCTION_WORDS = {
    "من", "في", "على", "إلى", "عن", "أن", "إن", "كان", "كانت", "هو", "هي", "ما", "لا",
    "لم", "لن", "قد", "كل", "بعد", "قبل", "بين", "هذا", "هذه", "ذلك", "التي", "الذي",
    "مع", "أو", "ثم", "لكن", "حتى", "إذا", "كما", "بها", "به", "له", "لها", "نحن",
}

# حدود عملية (مبنية على قياس على المكتبة نفسها)
OOV_MAX_RATIO = 0.35        # أكتر من كده = نص مش عربي سليم
REPEAT_MAX = 4              # نفس الكلمة (غير الوظيفية) أكتر من كده في مشهد = حشو/توليد مكسور
MIN_ARABIC_RATIO = 0.75
# V4.95 (بند ٢٥١): نسبة OOV لسه **مش معايَرة** على مخرج مزوّد حقيقي (كل عيّنات المعايرة كانت
# نصًا مقتبسًا يدويًا). فبنت قيسها ونطبعها، ومش بنرفض بيها لحد ما تتعاير على probe حقيقي —
# الرفض دلوقتي بالحروف اللاتينية ونسبة الحروف العربية والتكرار، ودي مؤشرات قاطعة.
OOV_REJECTS = False


def _norm(word: str) -> str:
    w = _DIACRITICS.sub("", str(word or ""))
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه")):
        w = w.replace(a, b)
    return w.strip()


@lru_cache(maxsize=1)
def reference_vocab() -> frozenset:
    """معجم من نصوص المكتبة — corpus عربي متحقَّق منه ومتاح دايمًا."""
    words: set[str] = set(FUNCTION_WORDS)
    try:
        from core import library
        for it in library.items("items") or []:
            # المشاهد في المكتبة نصوص مباشرة (str) مش dicts
            for sc in it.get("scenes") or []:
                text = sc.get("narration") if isinstance(sc, dict) else sc
                for tok in _TOKEN.findall(_DIACRITICS.sub("", str(text or ""))):
                    words.add(_norm(tok))
            for key in ("title", "angle", "hook", "body", "closing_question", "source_note"):
                for tok in _TOKEN.findall(_DIACRITICS.sub("", str(it.get(key) or ""))):
                    words.add(_norm(tok))
    except Exception:  # noqa: BLE001 - لو المكتبة مش متاحة، المعجم بيقلّ للكلمات الوظيفية
        pass
    return frozenset(words)


def scene_quality(text: str) -> dict:
    raw = str(text or "")
    plain = _DIACRITICS.sub("", raw)
    toks = [_norm(t) for t in _TOKEN.findall(plain)]
    letters = len(AR_LETTERS.findall(plain))
    total_chars = max(1, len(plain.replace(" ", "")))
    arabic_ratio = letters / float(total_chars)
    vocab = reference_vocab()
    # V4.93: لو المعجم صغير (المكتبة مش متاحة) مفيش دليل ⇒ ممنوع نرفض نص سليم.
    _vocab_usable = len(vocab) >= 2000
    oov = [t for t in toks if t not in vocab] if _vocab_usable else []
    oov_ratio = (len(oov) / float(len(toks))) if toks else 0.0
    counts: dict[str, int] = {}
    for t in toks:
        if t in FUNCTION_WORDS:
            continue
        counts[t] = counts.get(t, 0) + 1
    worst_word, worst_n = ("", 0)
    if counts:
        worst_word, worst_n = max(counts.items(), key=lambda kv: kv[1])
    latin = LATIN_RUN.findall(plain)
    reasons: list[str] = []
    _runon = runon_kana_break(plain)
    if _runon:
        reasons.append(f"تركيب مكسور (فعلين بلا رابط): «{_runon}»")
    if latin:
        reasons.append("حروف لاتينية داخل نص عربي: " + "، ".join(sorted(set(latin))[:4]))
    if arabic_ratio < MIN_ARABIC_RATIO:
        reasons.append(f"نسبة الحروف العربية {arabic_ratio:.2f} < {MIN_ARABIC_RATIO}")
    if OOV_REJECTS and len(toks) >= 6 and oov_ratio > OOV_MAX_RATIO:
        reasons.append(f"كلمات خارج المعجم {oov_ratio:.2f} > {OOV_MAX_RATIO}")
    if worst_n > REPEAT_MAX:
        reasons.append(f"تكرار «{worst_word}» {worst_n} مرات")
    return {"ok": not reasons, "reasons": reasons, "latin": latin[:6],
            "oov_ratio": round(oov_ratio, 3),
            "arabic_ratio": round(arabic_ratio, 3), "tokens": len(toks),
            "worst_word": worst_word, "worst_count": worst_n,
            "sample_oov": oov[:6]}


# V5.04 (بند ٢٧١): قاعدة تركيبية ضيقة لمكسور شائع: «[فعل] [اسم معرّف] أصبح/صار …»
# («الحرارة القائمة تحول الحجر أصبح إحساسا») — فعلين بلا رابط. عيّنة حقيقية من ريل منشور.
_KANA_VERBS = {"اصبح", "اصبحت", "صار", "صارت", "امسي", "امست", "اضحي", "اضحت"}
_VERB_LIKE_PREFIX = ("ي", "ت", "ا", "ن")


def runon_kana_break(text: str) -> str:
    """بيرجّع الجملة الجزئية المكسورة أو "" — فعل + اسم معرّف + فعل كان بلا رابط."""
    toks = [_norm(t) for t in _TOKEN.findall(_DIACRITICS.sub("", str(text or "")))]
    raw = [t for t in _TOKEN.findall(_DIACRITICS.sub("", str(text or "")))]
    for i in range(len(toks) - 2):
        first = toks[i]
        if len(first) < 3 or not first.startswith(_VERB_LIKE_PREFIX):
            continue
        if not toks[i + 1].startswith("ال"):
            continue
        if toks[i + 2] in _KANA_VERBS:
            return f"{raw[i]} {raw[i + 1]} {raw[i + 2]}"
    return ""


_SENT_SPLIT = re.compile(r"(?<=[.!؟?؛;])\s+")


def sentences_of(text: str) -> list[str]:
    """تقسيم النص لجُمل — الفحص على مستوى الجملة مش النص كله."""
    parts = [p.strip() for p in _SENT_SPLIT.split(str(text or "")) if p.strip()]
    return parts or ([str(text).strip()] if str(text or "").strip() else [])


def script_quality(scenes: list[dict]) -> dict:
    """فحص كل مشاهد السكريبت **جملة جملة** — جملة واحدة مكسورة = المشهد مكسور.

    V5.04 (بند ٢٧٠): كان الفحص على النص كله بنسبة واحدة، فجملة مكسورة وسط مشهد طويل بتعدّي
    (عيّنة حقيقية: «الحرارة القائمة تحول الحجر أصبح إحساسا لأن التبريد يحصل» جوه مشهد سليم).
    دلوقتي كل جملة بتتقاس لوحدها، وأي جملة تفشل بتترجع بنصها في التقرير.
    """
    bad: list[dict] = []
    checked = 0
    for i, sc in enumerate(scenes or [], 1):
        text = str((sc or {}).get("narration") or "")
        for sent in sentences_of(text):
            checked += 1
            rep = scene_quality(sent)
            if not rep["ok"]:
                bad.append({"scene": i, "sentence": sent[:160], **rep})
    return {"ok": not bad, "bad_scenes": bad, "count": len(bad), "sentences_checked": checked}
