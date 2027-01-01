"""
V4.52 (بند 3): فحص على مستوى **الكلمة** للنص العربي المولّد — قبل الرندر/النشر.

العيب المرصود في تشغيل حي (20 ديسمبر 2026، 8:02 ص، ريل الحلقة 02): كابشن اتولد فيه
«لو حاول أحدهق إحراجك علناً» — «أحدهق» مش كلمة عربية (المقصود «أحد»). فلتر الحروف في
`core/text_integrity.py` مش بيمسكها لأن كل حروفها داخل النطاق العربي، فالمشكلة محتاجة
فحص على مستوى الكلمة نفسها مش الحرف.

الطبقات (بالترتيب، وكل طبقة بتسجّل نتيجتها في تقرير الحزمة):

  1) **قايمة كلمات عربية** (`assets/lexicon/ar_words.txt`، أعلى 150 ألف كلمة من
     FrequencyWords) + اشتقاق خفيف (بادئات ولواحق) + قايمة مسموحة يدوية للكلمات
     المستخدمة في المحتوى (أسماء أعلام وكتب وأماكن وكلمات عامية). الكلمة المعروفة
     بتعدي من غير أي نداء شبكة.

  2) **تصحيح حتمي للكلمة اللي آخرها «ضجيج»**: كلمة آخرها حرفين مش نهاية كلمة عربية
     معروفة، ومن غيرهم تطلع كلمة شائعة جداً (ترتيب ≤ 1200) = «أحدهق» ← «أحد».
     الشروط ضيقة بقصد (مفيش بادئة معروفة، الكلمة 5 حروف أو أكتر، الحرفين مش لاحقة
     معروفة، ومش كلمة عربية بنفسها، ونهايتهم نادرة في القايمة) عشان **مايلمسش كلام سليم**:
     الإيجابية الكاذبة هنا أغلى من تفويت خطأ — كل رفض = بوست ضايع.
     **V4.53: أولوية مطلقة** — الكلمة اللي الحتمي لقى لها تصحيحاً واثقاً ما بتتبعتش للموديل
     خالص، والموديل ما ينفعش يغيّرها؛ الموديل بيتسأل بس عن الكلمات اللي الحتمي مالقهاش حل.

  3) **حكم لغوي من نفس مزوّدي الـLLM المجانيين في المشروع** (Groq/Gemini/OpenRouter/
     — مفيش أي مزوّد مدفوع ولا مفتاح جديد): نداء واحد لكل حزمة للكلمات اللي
     التصحيح الحتمي **مالقهاش** حل بس، والنتيجة بتتكاش في `memory/word_lexicon.json` عشان
     الكلمة تتعلم مرة واحدة. في وضع الأوفلاين/الاختبار المحلي مفيش أي نداء LLM خالص.
     الحكم «مشوّهة» مش بيتنفّذ إلا بثقة `high`؛ «مش متأكد» أو تعذّر النداء = الكلمة بتعدي
     (fail-open) وبتتسجل في التقرير كـ«غير متحقق منها» — لأن تفويت خطأ أرخص من رفض نص سليم.

  4) **الكلمة المشوّهة اللي التصحيح مش واضح فيها**: إعادة توليد واحدة للنص كله
     (في `brain.generate_content`)، ولو لسه موجودة الحزمة بتفشل برسالة واضحة فيها
     الكلمة والموضع.

كل تصحيح بيتسجّل: الكلمة قبل/بعد + الموضع + الحقل + طريقة التصحيح + السبب.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from core import config
from core.text_integrity import (CONTENT_TEXT_FIELDS, NESTED_TEXT_FIELDS,
                                LATIN_CHECK_EXEMPT_FIELDS, USER_FACING_TEXT_FIELDS)

# ==================== تطبيع وتقطيع ====================
_TASHKEEL_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED]")
_TATWEEL = "\u0640"
# كلمات عربية (حروف + تشكيل + تطويل). التشكيل جزء من الكلمة عشان مايتقطّعش («مشوّهة» مش «مشو» + «ّهة»).
# الأرقام واللاتيني مش كلمات عربية فمش بتتفحص هنا.
_NON_ARABIC_IN_WORD_RE = re.compile(r"[A-Za-z0-9]|[\u0660-\u0669\u06F0-\u06F9]")
_LATIN_RUN_RE = re.compile(r"[A-Za-z]{2,}")
_WORD_RE = re.compile(r"[\u0621-\u064A\u064B-\u065F\u0670\u0640]+")

# بادئات/سوابق صرفية شائعة — كلمة بتبدأ بواحدة منهم مش بتتصحح حتمياً
# (لو قطعناها ممكن نلمس فعل عامي سليم زي «بيترفض» أو «يتمسح»).
_PROCLITICS = (
    "وال", "بال", "كال", "فال", "لل", "ال", "و", "ف", "ب", "ل", "ك",
    "بي", "بت", "بن", "هي", "هت", "حت", "ما", "لا", "إن", "أن", "يا", "يت", "تت", "نت", "ست",
)
# لواحق صرفية معروفة (ضمائر وملكية وجمع وتأنيث) — لو آخر حرفين لاحقة معروفة يبقى الكلمة
# سليمة بنيوياً ومش «ضجيج».
_SUFFIXES = (
    "هما", "هم", "هن", "ها", "كم", "كن", "نا", "يه", "ات", "ون", "ين", "ان",
    "ة", "ه", "ك", "ي", "ت", "و", "ا", "م", "ن", "ء",
)

_LEXICON_CACHE: dict[str, dict] = {}
_LEARNED_CACHE: dict | None = None
_KNOWN_CACHE: dict[str, bool] = {}


class WordIntegrityError(RuntimeError):
    """حزمة فيها كلمة عربية مشوّهة التصحيح مش واضح فيها — الرسالة فيها الكلمة والموضع."""


# ==================== تطبيع ====================
def normalize_word(word: str) -> str:
    """تطبيع للبحث بس (تشكيل/تطويل/همزات/ياء/تاء مربوطة). التصحيح نفسه بيرجع للحروف الأصلية."""
    w = _TASHKEEL_RE.sub("", str(word or "")).replace(_TATWEEL, "")
    w = w.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ٱ", "ا")
    w = w.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return w


def _has_tashkeel(text: str) -> bool:
    return bool(_TASHKEEL_RE.search(str(text or "")))


def _stem_variants(norm_word: str) -> set[str]:
    """اشتقاق خفيف: الكلمة من غير بادئة و/أو لاحقة معروفة."""
    out: set[str] = set()
    if len(norm_word) < 4:
        return out
    bases = {norm_word}
    for p in _PROCLITICS:
        if norm_word.startswith(p) and len(norm_word) - len(p) >= 2:
            bases.add(norm_word[len(p):])
    for base in list(bases):
        for s in _SUFFIXES:
            if base.endswith(s) and len(base) - len(s) >= 2:
                out.add(base[: -len(s)])
    out |= {b for b in bases if b != norm_word}
    return out


# ==================== القايمة ====================
def _lexicon_path() -> Path:
    return Path(config.WORD_LEXICON_FILE)


def _allowlist_path() -> Path:
    return Path(config.WORD_LEXICON_ALLOW_FILE)


def _load_lexicon() -> dict:
    path = _lexicon_path()
    key = str(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    cached = _LEXICON_CACHE.get(key)
    if cached and cached["mtime"] == mtime:
        return cached

    ranks: dict[str, int] = {}
    tail_freq: dict[str, int] = {}
    total = 0
    rank = 0
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("#"):
                    continue
                parts = line.rstrip("\n").rsplit(" ", 1)
                if len(parts) != 2 or not parts[1].isdigit():
                    continue
                word = parts[0]
                if not word:
                    continue
                nw = normalize_word(word)
                if not nw:
                    continue
                rank += 1
                count = int(parts[1])
                total += count
                if nw not in ranks:
                    ranks[nw] = rank
                    if len(nw) >= 2:
                        tail_freq[nw[-2:]] = tail_freq.get(nw[-2:], 0) + count

    # القايمة المسموحة اليدوية: كلمات المحتوى نفسها (أسماء كتب/أعلام/أماكن/عامية)
    allow_path = _allowlist_path()
    allow_count = 0
    if allow_path.exists():
        with allow_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("#"):
                    continue
                for token in line.split():
                    nw = normalize_word(token)
                    if nw and nw not in ranks:
                        ranks[nw] = 1
                        allow_count += 1
                        total += 1
                        if len(nw) >= 2:
                            tail_freq[nw[-2:]] = tail_freq.get(nw[-2:], 0) + 1

    data = {
        "mtime": mtime, "ranks": ranks, "tail_freq": tail_freq,
        "total": max(total, 1), "size": len(ranks), "allow_count": allow_count,
        "available": bool(ranks),
    }
    _LEXICON_CACHE[key] = data
    _KNOWN_CACHE.clear()
    return data


def lexicon_stats() -> dict:
    lex = _load_lexicon()
    return {"available": lex["available"], "words": lex["size"], "allowlist": lex["allow_count"]}


def _tail_share(tail: str) -> float:
    lex = _load_lexicon()
    return lex["tail_freq"].get(tail, 0) / lex["total"]


def _trigram_attested(trigram: str) -> bool:
    """هل التسلسل الثلاثي ده موجود في أي كلمة عربية معروفة؟ (كاش — بيتحسب مرة لكل تسلسل)."""
    lex = _load_lexicon()
    cache = lex.setdefault("trigram_cache", {})
    if trigram in cache:
        return cache[trigram]
    hit = any(trigram in w for w in lex["ranks"])
    cache[trigram] = hit
    return hit


# ==================== الحالة المتعلَّمة (كاش) ====================
def _learned_path() -> Path:
    """ملف الكاش المتعلَّم — جوه memory/ الحالية (بيتحول لمجلد مؤقت في الاختبارات)."""
    base = None
    try:
        from core import memory as _mem
        base = getattr(_mem, "MEMORY_DIR", None)
    except Exception:
        base = None
    if base is None:
        return Path(config.WORD_LEXICON_LEARNED_FILE)
    return Path(base) / Path(config.WORD_LEXICON_LEARNED_FILE).name


def _empty_learned() -> dict:
    return {"version": 1, "updated_at": 0, "known": {}, "corrections": {},
            "stats": {"checks": 0, "corrections": 0, "rejected": 0, "llm_calls": 0, "unverified": 0}}


def _learned() -> dict:
    global _LEARNED_CACHE
    path = _learned_path()
    key = str(path)
    if _LEARNED_CACHE is not None and _LEARNED_CACHE.get("path") == key:
        return _LEARNED_CACHE["state"]
    state = _empty_learned()
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for field, default in (("known", {}), ("corrections", {}), ("stats", {})):
                    if not isinstance(loaded.get(field), dict):
                        loaded[field] = default
                state.update(loaded)
        except Exception:
            state = _empty_learned()
    _LEARNED_CACHE = {"path": key, "state": state}
    return state


def _save_learned() -> None:
    state = _learned()
    state["updated_at"] = int(time.time())
    cap = int(config.WORD_INTEGRITY_LEARNED_MAX)
    for key in ("known", "corrections"):
        bucket = state.get(key) or {}
        if len(bucket) > cap:
            newest = sorted(bucket.items(), key=lambda kv: int((kv[1] or {}).get("at") or 0), reverse=True)[:cap]
            state[key] = dict(newest)
    try:
        from core.memory import atomic_write_text
        atomic_write_text(_learned_path(), json.dumps(state, ensure_ascii=False, indent=1) + "\n")
    except Exception as exc:  # الكاش مش حرج — الحزمة مش هتتوقف عشانه
        try:
            from core.memory import log_warning
            log_warning("word_integrity", "save_learned", exc)
        except Exception:
            pass


def learned_stats() -> dict:
    state = _learned()
    return {"known": len(state.get("known") or {}), "corrections": len(state.get("corrections") or {}),
            "stats": dict(state.get("stats") or {})}


def _reset_caches_for_tests() -> None:
    global _LEARNED_CACHE
    _LEARNED_CACHE = None
    _KNOWN_CACHE.clear()


# ==================== الفحص ====================
def is_known_word(word: str) -> bool:
    """هل الكلمة معروفة (قايمة + اشتقاق خفيف + المتعلَّم)؟"""
    nw = normalize_word(word)
    if not nw:
        return True
    cached = _KNOWN_CACHE.get(nw)
    if cached is not None:
        return cached
    lex = _load_lexicon()
    if not lex["available"]:
        return True  # مفيش قايمة = مفيش فحص (fail-open)
    known = nw in lex["ranks"] or nw in (_learned().get("known") or {})
    if not known:
        known = any(v in lex["ranks"] for v in _stem_variants(nw))
    _KNOWN_CACHE[nw] = known
    return known


# ==================== V4.73 (بند ٣): كلمة مش في المعجم = «مراجعة مطلوبة» ====================
# العيب المرصود (تصحيح صاحب المشروع): «لماذا يندم العجلان قبل أن تبدأ معركته؟» — «العجلان» مش
# كلمة مستخدمة في العربية المعاصرة، وعدّت لأن الاشتقاق القديم كان بيشيل لاحقة «ان» فيلاقي «العجل»
# في القايمة. الاشتقاق هنا **منتِج** بس (تاء مربوطة/ضمائر/جمع سالم/تأنيث): «ان» مش لاحقة اشتقاق
# معروفة، فالكلمة اللي بتعتمد عليها لوحدها = «غير معروفة».
# السياسة: الكلمة دي مش بتوقف النشر — بتتسجل «مراجعة مطلوبة» بسبب «كلمة غير معروفة» في التقرير،
# وبتتعمل إعادة صياغة واحدة في brain.generate_content.
_PRODUCTIVE_SUFFIXES = (
    "هما", "هم", "هن", "ها", "كم", "كن", "نا", "يه", "ات", "ون", "ين",
    "ة", "ه", "ك", "ي", "ت", "و", "ا", "م", "ن",
)


# V4.77 (بند ١١): المثنّى «ان» اشتقاق منتِج، بس **بشرط**: الجذع ٤ حروف أو أكتر.
# «الكتابان/المسلمان/الطالبان/المدينتان» كلام عربي سليم وكان بيتسجل «كلمة غير معروفة» = ضوضاء
# مراجعة بلا سبب. أما الجذع ٣ حروف فوزنه فَعْلان (صفة) زي «العجلان» — وده بالظبط العيب اللي
# V4.73 (بند ٣) قفل عليه، فبيفضل «مراجعة مطلوبة» زي ما هو. القاعدة ضيقة بقصد: الإيجابية الكاذبة
# هنا (كلمة مشوّهة تعدّي) أغلى من ضوضاء مراجعة.
_DUAL_MIN_STEM = 4
_DUAL_ENDINGS = ("ان",)


def _dual_stem_known(norm_word: str) -> bool:
    """مثنّى: «...ان» بجذع ٤ حروف أو أكتر موجود في المعجم (و«ت/ي» التأنيث بترجع «ه»/للجذر).

    أداة التعريف بتتشال الأول وقبل أي حساب: «العجلان» لازم تتحسب «عجل + ان» (٣ حروف = وزن
    فَعْلان صفة) مش «العجل + ان» — «العجل» موجود في القايمة لوحده فكانت بتعدّي مثنّى غلط،
    وده بالظبط العيب اللي V4.73 (بند ٣) قفل عليه.
    """
    lex = _load_lexicon()
    ranks = lex["ranks"]
    cands = {norm_word}
    for p in ("وال", "بال", "كال", "فال", "لل", "ال"):
        if norm_word.startswith(p) and len(norm_word) - len(p) >= 3:
            cands.add(norm_word[len(p):])
    forms = {(c[2:] if c.startswith("ال") and len(c) > 3 else c) for c in cands}
    for form in forms:
        for end in _DUAL_ENDINGS:
            if not form.endswith(end):
                continue
            stem = form[: -len(end)]
            if len(stem) < _DUAL_MIN_STEM:
                continue
            if stem in ranks:
                return True
            # مثنّى المؤنث: مدينتان ⟵ مدينت + ان ⟵ مدينة، وبعيدتان ⟵ بعيدت + ان ⟵ بعيد
            if stem[-1] in "تي":
                if (stem[:-1] + "ه") in ranks:
                    return True
                if len(stem) - 1 >= _DUAL_MIN_STEM and stem[:-1] in ranks:
                    return True
    return False


def strict_known_word(word: str) -> bool:
    """هل الكلمة معروفة في المعجم أو مشتقة منه اشتقاقاً منتِجاً معروف؟ (بلا «ان» قصير ولا همزة)."""
    nw = normalize_word(word)
    if not nw:
        return True
    lex = _load_lexicon()
    if not lex["available"]:
        return True  # مفيش قايمة = مفيش فحص (fail-open)
    if nw in lex["ranks"] or nw in (_learned().get("known") or {}):
        return True
    for p in _PROCLITICS:
        if not nw.startswith(p):
            continue
        base = nw[len(p):]
        if len(base) < 3:
            continue
        if base in lex["ranks"]:
            return True
        for s in _PRODUCTIVE_SUFFIXES:
            if base.endswith(s) and len(base) - len(s) >= 3 and base[: -len(s)] in lex["ranks"]:
                return True
    for s in _PRODUCTIVE_SUFFIXES:
        if nw.endswith(s) and len(nw) - len(s) >= 3 and nw[: -len(s)] in lex["ranks"]:
            return True
    if _dual_stem_known(nw):
        return True
    return False


def unknown_word_review(content: dict, *, limit: int | None = None) -> list[dict]:
    """كلمات عربية في الحزمة مش في المعجم ومش مشتقة اشتقاقاً منتِجاً.

    V4.96 (بند ٢٥٥): القاعدة القديمة كانت «أي كلمة مش في القائمة ⇒ حجب نشر» — فحجبت عربيًا
    سليمًا زي «مزية، أضباب، الكثيب، المستدام، تقسيط» وقفلت ٩ من ١٠ حزم. القاعدة الجديدة:
      • الكلمة العربية السليمة اللي عدّت النسبة **بتتعلّم** في الكاش وبتوسّع القاموس؛
      • الحجب بنسبة الكلمات المجهولة (config.WORD_UNKNOWN_MAX_RATIO)، مش بكلمة واحدة؛
      • أي كلمة فيها حروف لاتينية/أرقام/رموز = عطل حقيقي وبتتحجب فورًا بغض النظر عن النسبة.
    """
    out: list[dict] = []
    if not isinstance(content, dict) or not config.WORD_INTEGRITY_ENABLED:
        return out
    if not _load_lexicon()["available"]:
        return out
    cap = int(limit if limit is not None else config.WORD_UNKNOWN_REVIEW_MAX)
    # V4.96: حروف لاتينية جوه نص عربي = عطل قاطع (هاشتاج/رابط مستثنى).
    _latin_rows: list[dict] = []
    for container, key, field in _iter_text_fields(content):
        text = str(container[key])
        for m in _LATIN_RUN_RE.finditer(text):
            _prev = text[m.start() - 1] if m.start() else ""
            if _prev in "#@" or text[max(0, m.start() - 4):m.start()].lower().endswith("http"):
                continue
            _latin_rows.append({"field": field, "word": m.group(0), "start": m.start(),
                                "context": _sentence_around(text, m.start(), m.end()),
                                "reason": "حروف لاتينية في نص عربي"})
    if _latin_rows:
        print(f"WORD_UNKNOWN_HARD: latin={len(_latin_rows)} words=" +
              "، ".join(str(r["word"]) for r in _latin_rows[:5]), flush=True)
        return _latin_rows[:cap]
    seen: set[str] = set()
    total = 0
    for container, key, field in _iter_text_fields(content):
        text = str(container[key])
        for m in _WORD_RE.finditer(text):
            word = m.group(0)
            if len(normalize_word(word)) < 3 or _has_tashkeel(word):
                continue
            if word in seen:
                continue
            seen.add(word)
            total += 1
            if strict_known_word(word):
                continue
            out.append({
                "field": field, "word": word, "start": m.start(),
                "context": _sentence_around(text, m.start(), m.end()),
                "reason": "كلمة غير معروفة",
            })
    if not out:
        return []
    # عطل حقيقي: الكلمة نفسها فيها لاتيني/أرقام ⇒ مفيش نسبة تنفعها.
    hard = [row for row in out if _NON_ARABIC_IN_WORD_RE.search(str(row.get("word") or ""))]
    if hard:
        print(f"WORD_UNKNOWN_HARD: count={len(hard)} words=" +
              "، ".join(str(r["word"]) for r in hard[:5]), flush=True)
        return hard[:cap]
    ratio = len(out) / float(max(1, total))
    limit_ratio = float(config.WORD_UNKNOWN_MAX_RATIO)
    if ratio <= limit_ratio:
        print(f"WORD_UNKNOWN_RATIO_OK: unknown={len(out)} total={total} ratio={ratio:.3f} "
              f"<={limit_ratio:.2f} words=" + "، ".join(str(r["word"]) for r in out[:5]), flush=True)
        if config.WORD_UNKNOWN_AUTOLEARN:
            try:
                state = _learned()
                known = state.setdefault("known", {})
                now = int(time.time())
                for row in out:
                    nw = normalize_word(str(row.get("word") or ""))
                    if nw and nw not in known:
                        known[nw] = {"at": now, "source": "usage"}
                _save_learned()
                print(f"WORD_UNKNOWN_LEARNED: count={len(out)}", flush=True)
            except Exception as exc:  # noqa: BLE001 - الكاش مش حرج
                try:
                    log_warning("word_integrity", "unknown_autolearn", exc)
                except Exception:  # noqa: BLE001
                    pass
        return []
    return out[:cap]


_REPHRASE_RULES = """أنت محرر عربي. النص ده فيه كلمة عربية **غير معروفة** (مش من مفردات العربية المعاصرة).
أعد صياغة النص كله بنفس المعنى والمعلومة، بكلمات عربية فصحى معروفة، بنفس الطول تقريباً.
ممنوع: تغيير المعنى، إضافة معلومة جديدة، أو استخدام الكلمة غير المعروفة أو أي صيغة منها.

رجّع JSON بس بالشكل ده (من غير أي كلام تاني):
{"text": "النص بعد إعادة الصياغة"}"""


def _unknown_words_in_text(text: str, *, limit: int = 5) -> list[str]:
    """الكلمات غير المعروفة في نص واحد (بلا حدود حقول الحزمة)."""
    out: list[str] = []
    if not _load_lexicon()["available"]:
        return out
    for m in _WORD_RE.finditer(str(text or "")):
        word = m.group(0)
        if len(normalize_word(word)) < 3 or _has_tashkeel(word):
            continue
        if strict_known_word(word):
            continue
        if word not in out:
            out.append(word)
        if len(out) >= limit:
            break
    return out


def rephrase_unknown_words(content: dict, words: list[dict], *, allow_llm: bool = True) -> dict:
    """V4.73 (بند ٣): إعادة صياغة **الجملة** مرة واحدة للكلمات غير المعروفة (مش إعادة توليد الحزمة).

    القبول مشروط: النص الجديد لازم يكون بنفس الحجم تقريباً، عربي، ومفيهوش الكلمة غير المعروفة
    ولا أي كلمة غير معروفة تانية. غير كده مفيش تعديل خالص (fail-open) والحزمة تكمّل بتنبية في التقرير.
    """
    out = {"applied": False, "reason": "", "field": "", "text": "", "words": []}
    if not isinstance(content, dict) or not words:
        out["reason"] = "no_words"
        return out
    if not allow_llm:
        out["reason"] = "allow_llm=False"
        return out
    if config.offline_mode():
        out["reason"] = "offline"
        return out
    if not _providers_configured():
        out["reason"] = "no_provider"
        return out
    # V4.74 (بند ١): إعادة الصياغة نداء **اختياري** — لو سقف نداءات الحزمة مافيش فيه مساحة بنسجل
    # «مراجعة مطلوبة» بس (ممنوع توقف النشر) ونسيب النداء للمراجعة/الإصلاح.
    try:
        from core import brain as _brain_cap
        if not _brain_cap.llm_optional_call_allowed():
            out["reason"] = "no_llm_budget"
            return out
    except Exception:  # noqa: BLE001
        pass
    field = str(words[0].get("field") or "")
    target = None
    for container, key, fname in _iter_text_fields(content):
        if fname == field:
            target = (container, key)
            break
    if target is None:
        out["reason"] = "field_not_found"
        return out
    container, key = target
    original = str(container[key])
    bad = [str(w.get("word") or "") for w in words if str(w.get("word") or "")]
    try:
        from core import brain  # lazy: brain بيستورد الحراس
        prompt = (_REPHRASE_RULES + "\n\nالنص:\n" + original[:2000]
                  + ("\n\nالكلمات غير المعروفة: " + "، ".join(bad[:5]) if bad else ""))
        raw = brain.generate_json_from_llm(
            prompt, "text", temperature=0.4,
            deadline_mono=time.monotonic() + float(config.WORD_INTEGRITY_TIMEOUT_SEC),
        )
    except Exception as exc:  # noqa: BLE001
        out["reason"] = str(exc)[:200]
        return out
    new_text = str((raw or {}).get("text") or "").strip()
    if not new_text or new_text == original:
        out["reason"] = "empty_or_same"
        return out
    if not (0.6 * len(original) <= len(new_text) <= 1.4 * len(original)):
        out["reason"] = "length_out_of_range"
        return out
    if any(w and w in new_text for w in bad):
        out["reason"] = "same_unknown_word"
        return out
    still = _unknown_words_in_text(new_text)
    if still:
        out["reason"] = "still_unknown:" + "،".join(still[:3])
        return out
    container[key] = new_text
    out.update(applied=True, field=field, text=new_text, words=bad)
    return out


def deterministic_correction(word: str) -> dict | None:
    """
    تصحيح حتمي ضيق جداً: «أحدهق» ← «أحد».
    الشروط: 5 حروف أو أكتر، مش بادئة معروفة، مش مشكّلة، آخر حرفين مش لاحقة معروفة
    ومش كلمة عربية بنفسهم ونهايتهم نادرة، والكلمة من غيرهم شائعة جداً (ترتيب ≤ 1200).
    """
    raw = str(word or "")
    if _has_tashkeel(raw) or _TATWEEL in raw:
        return None
    nw = normalize_word(raw)
    if len(nw) < 5:
        return None
    if nw.startswith(_PROCLITICS):
        return None
    lex = _load_lexicon()
    if not lex["available"]:
        return None
    stem, tail = nw[:-2], nw[-2:]
    if tail in lex["ranks"]:
        return None
    if tail in _SUFFIXES or any(tail.endswith(s) for s in _SUFFIXES):
        return None
    if _tail_share(tail) > float(config.WORD_INTEGRITY_TAIL_MAX_SHARE):
        return None
    # «دهق» في «أحدهق» تسلسل مش موجود في أي كلمة عربية معروفة؛ «نشف» في «اكنشف» موجود.
    if _trigram_attested(stem[-1] + tail):
        return None
    rank = lex["ranks"].get(stem)
    if rank is None or rank > int(config.WORD_INTEGRITY_AUTOFIX_MAX_RANK):
        return None
    orig_stem = raw[:-2]
    if normalize_word(orig_stem) != stem or len(orig_stem) < 3:
        return None
    return {
        "replacement": orig_stem,
        "method": "suffix_noise",
        "reason": f"آخر حرفين «{tail}» مش نهاية كلمة عربية معروفة، والكلمة من غيرهم «{orig_stem}» شائعة (ترتيب {rank})",
    }


def _iter_text_fields(content: dict):
    """كل الحقول النصية اللي بتتفحص (نفس حقول حارس الحروف).

    V5.09 (بند ٢٧٩): الحقول الإنجليزية بالتصميم (`visual_family`، `stock_query`…) مستثناة زي ما هي
    مستثناة في حارس الحروف. قبل كده `visual_family="cinematic calm arabic interior"` كان بيدخل فحص
    الحروف اللاتينية فـ«calm» تطلع «حروف لاتينية في نص عربي» ⇒ PACKAGE_QA_FAILED: publish_blocked
    على حزمة كابشنها سليم ١٠٠٪.
    """
    if not isinstance(content, dict):
        return
    for key in USER_FACING_TEXT_FIELDS:
        if key in LATIN_CHECK_EXEMPT_FIELDS:
            continue
        val = content.get(key)
        if isinstance(val, str) and val.strip():
            yield content, key, key
    for list_key in ("slides", "scenes", "hashtags_list"):
        items = content.get(list_key)
        if not isinstance(items, list):
            continue
        for i, item in enumerate(items):
            if isinstance(item, str):
                if item.strip():
                    yield items, i, f"{list_key}[{i}]"
            elif isinstance(item, dict):
                for sub in NESTED_TEXT_FIELDS:
                    if isinstance(item.get(sub), str) and item[sub].strip():
                        yield item, sub, f"{list_key}[{i}].{sub}"


def _scan_text(text: str) -> list[dict]:
    found = []
    for m in _WORD_RE.finditer(text):
        word = m.group(0)
        nw = normalize_word(word)
        if len(nw) < 3:
            continue
        if is_known_word(word):
            continue
        found.append({"word": word, "norm": nw, "start": m.start(), "end": m.end()})
    return found


def _sentence_around(text: str, start: int, end: int, limit: int = 160) -> str:
    left = max(0, start - limit)
    right = min(len(text), end + limit)
    return text[left:right].replace("\n", " ").strip()


# ==================== الحكم اللغوي (LLM مجاني موجود في المشروع) ====================
_ADJUDICATION_RULES = """أنت مدقّق لغوي عربي صارم بتراجع نصوص عربية مولّدة قبل النشر.

عندك قايمة عناصر، كل عنصر فيه كلمة وردت في نص عربي + الجملة اللي حوالينها. المطلوب تحدد
لو الكلمة **مشوّهة/مخترعة** (زي «أحدهق» بدل «أحد»، أو حروف زيادة بتخرّب الكلمة).

قواعد الحكم:
- «correct» = كلمة عربية سليمة. ده بيشمل: أسماء الأعلام والأماكن والكتب، الكلمات النادرة،
  الكلمات المشكّلة، الكلمات العامية المفهومة، والأسماء المعرّبة/الدخيلة المستخدمة عربياً
  (زي «كابشن»، «إنستجرام»، «كاروسيل»).
- «garbled» = مش كلمة عربية (حروف مضافة/ناقصة/مبدّلة خرّبت الكلمة) أو كلمة مخترعة مالها معنى.
- «unsure» = مش متأكد. **«unsure» أفضل من حكم غلط** — رفض نص سليم أغلى من تفويت خطأ.
- لو «garbled» وانت متأكد: حط التصحيح الأقرب من سياق الجملة في «suggestion» بكلمة عربية واحدة،
  و«confidence» = «high». لو التصحيح مش واضح خالص: سيب «suggestion» فاضية و«confidence» = «low».
- ممنوع تخترع تصحيح مش واضح من السياق، وممنوع تغيّر معنى الجملة.

رجّع JSON بس بالشكل ده (من غير أي كلام تاني):
{"words":[{"word":"الكلمة زي ما جت","verdict":"correct|garbled|unsure","suggestion":"","confidence":"high|medium|low","reason":"سبب قصير"}]}"""

# ==================== V4.55 (بند 1): المراجعة التحريرية الموحّدة في نفس النداء ====================
# بدل ما كل فحص يعمل نداء لوحده، النداء الواحد بياخد الكلمات المجهولة **و** الحقول النصية،
# وبيرجع قايمة مشاكل منظمة (نوع/موضع/نص/اقتراح/ثقة) بتمشي على قواعد الدقة كلها مرة واحدة.
_EDITORIAL_RULES = """وبعدين راجع نفس الحقول دي تحريرياً مرة واحدة، بقواعد الدقة الإلزامية دي:

قواعد الدقة (مصدرها صاحب المشروع — 11 + 6):
1. لو مش متأكد من معلومة أو مصدر أو نسبة قول: ما تكتبهاش كحقيقة.
2. كل ادعاء علمي أو تاريخي أو رقمي لازم يبان نوع دليله: منقول من مصدر مسمّى، أو استنتاج، أو معرفة عامة.
3. ممنوع «اتأكدت/اتجربت/حصلت فعلاً» إلا بمصدر أو واقعة موثّقة.
4. ممنوع ادعاء إنك شغّلت أداة أو فحصت موقع أو قريت كتاب.
5. ممنوع رقم صفحة/باب/فقرة من كتاب إلا لو النص منقول حرفياً.
6. ممنوع «دراسة أكدت» أو «مثبت علمياً» إلا بمرجع حقيقي مذكور.
7. ممنوع اختراع رابط أو DOI أو ISBN.
8. فرّق بين اللي اتجرب واللي محاكاة واللي متذكر من معرفة عامة.
9. ممنوع نسبة مصدر مش موجود، والاقتباس الحرفي لازم يتحقق.
10. عند الغموض اختار الصياغة الآمنة اللي ما تدّعيش معرفة.
11. أي ادعاء بلا مصدر: حوّله لصياغة أصلية أو احذفه.
12. ممنوع نسبة كلام لشخص أو كتاب إلا باقتباس حرفي متحقق ورابطه.
13. كل كلمة عربية صحيحة، ممنوع كلمة مخترعة أو مشوّهة.
14. النحو: طابق الصفة والموصف، واضبط الهمزات.
15. أي ادعاء علمي أو رقم أو تاريخ لازم مصدر — من غيره يبقى ملاحظة أو سؤال.
16. لو مش متأكد اكتب «مش متأكد» بدل التخمين.

أنواع المشاكل المسموحة في «issues»:
- «grammar»: خطأ نحو/إملاء قاطع. لازم before (النص الغلط حرفياً زي ما هو في الحقل) وafter (تصحيح
  بنفس عدد الكلمات) وconfidence = «high». أي تصحيح مش متأكد منه 100% ما تحطهوش هنا.
- «accuracy»: جملة بتخالف قواعد الدقة (ادعاء بلا دليل، نسبة مش متحققة، رقم/تاريخ بلا مصدر،
  «العلم بيقول/ثبت أن» بلا مرجع). حط نص الجملة في «text» والاقتراح في «suggestion» و«low» لو مش متأكد.
- «unsupported_claim»: ادعاء واقعي صريح (رقم/تاريخ/سبب علمي/نتيجة مؤكدة) بلا أي مصدر في الحقل.
- «meaning»: كلمة صحيحة إملائياً لكنها **غلط في السياق** (لبس بين كلمتين متشابهتين زي «التاني»/«التأني»،
  «العدل»/«العقل»). لازم before (الكلمة الغلط زي ما هي) وafter (الكلمة الصح) وconfidence = «high».
- «other»: أي مخالفة تحريرية تانية.

قواعد صارمة:
- النصيحة الخالصة والأمثال والكلام التأملي والرأي («في رأيي»، «أظن»، «ربما») **مش** ادعاءات —
  ممنوع تحطها في issues خالص.
- الأسئلة والجُمل التفاعلية مش ادعاءات.
- أي شك = ما تحطهوش. الإيجابية الكاذبة أغلى من تفويت خطأ.

رجّع JSON بس بالشكل ده (من غير أي كلام تاني):
{"words":[...نفس الشكل فوق...],"issues":[{"type":"grammar|accuracy|unsupported_claim|other","field":"caption","text":"الجملة","before":"","after":"","suggestion":"","confidence":"high|medium|low","reason":"سبب قصير"}]}"""


def _providers_configured() -> bool:
    return bool(config.GROQ_API_KEY or config.GEMINI_API_KEY or config.OPENROUTER_API_KEY)


def _build_adjudication_prompt(items: list[dict], editorial: list[dict] | None = None) -> str:
    lines = [_ADJUDICATION_RULES]
    if editorial:
        lines.append("")
        lines.append(_EDITORIAL_RULES)
    if items:
        lines += ["", "العناصر:"]
        for i, it in enumerate(items, 1):
            lines.append(f'{i}. الكلمة: «{it["word"]}» — الجملة: «{it["context"]}»')
    if editorial:
        lines += ["", "الحقول النصية للمراجعة التحريرية:"]
        for it in editorial:
            lines.append(f'[{it["field"]}] {it["text"]}')
    return "\n".join(lines)


def _local_adjudicate(items: list[dict], *, editorial: list[dict] | None = None) -> dict:
    """V4.78 (بند ١٢٠): الحكم على الكلمات المجهولة بقى **محلي بالكامل** — صفر نداء LLM.

    السبب: كل نداء LLM زيادة في الدورة = نقطة فشل زيادة وسقف بيتاكل. الحكم المحلي:
      • كلمة مش عربية أصلاً أو فيها حروف غريبة ⇒ "garbled" بثقة عالية (نفس منطق الحارس الحتمي).
      • كلمة عربية سليمة الشكل ⇒ "correct" (اسم علم/كلمة نادرة — ممنوع نرفض كلام سليم).
    المراجعة التحريرية بالموديل اتشالت من المسار ده — بقت على بوابة المراجعة (text_review).
    """
    verdicts: dict[str, dict] = {}
    for it in items or []:
        word = str(it.get("word") or "")
        norm = normalize_word(word)
        if not norm:
            continue
        if not re.fullmatch(r"[\u0621-\u064A\u064B-\u065F\u0670]+", word):
            verdicts[norm] = {"verdict": "garbled", "suggestion": "", "confidence": "high",
                              "reason": "حروف غير عربية داخل الكلمة"}
        else:
            verdicts[norm] = {"verdict": "correct", "suggestion": "", "confidence": "medium",
                              "reason": "كلمة عربية سليمة الشكل — محلي بلا نداء"}
    return {"status": "local_only", "verdicts": verdicts, "issues": [],
            "reason": "حكم محلي (بند ١٢٠) — صفر نداء LLM"}


def _llm_adjudicate(items: list[dict], *, editorial: list[dict] | None = None) -> dict:
    """اسم متوافق للخلف: بينادي الحكم المحلي (مفيش أي نداء شبكة)."""
    return _local_adjudicate(items, editorial=editorial)


def _llm_adjudicate_legacy(items: list[dict], *, editorial: list[dict] | None = None) -> dict:
    """
    (مهجور — بند ١٢٠) نداء LLM واحد لكل الكلمات المجهولة + المراجعة التحريرية.
    """
    if not items and not editorial:
        return {"status": "skipped", "verdicts": {}, "issues": [], "reason": ""}
    if not config.WORD_INTEGRITY_LLM_ENABLED:
        return {"status": "disabled", "verdicts": {}, "issues": [], "reason": "WORD_INTEGRITY_LLM_ENABLED=false"}
    if config.offline_mode():
        return {"status": "offline", "verdicts": {}, "issues": [],
                "reason": "وضع أوفلاين/اختبار محلي — ممنوع أي نداء LLM "}
    if not _providers_configured():
        return {"status": "no_provider", "verdicts": {}, "issues": [], "reason": "مفيش مفاتيح مزوّد AI مضبوطة"}
    try:
        from core import brain  # lazy: brain نفسه بيستورد حراس النص
    except Exception as exc:
        return {"status": "unavailable", "verdicts": {}, "issues": [], "reason": str(exc)[:200]}

    prompt = _build_adjudication_prompt(items, editorial)
    deadline = time.monotonic() + float(config.WORD_INTEGRITY_TIMEOUT_SEC)
    try:
        raw = brain.generate_json_from_llm(prompt, "words", temperature=0.0, deadline_mono=deadline)
    except Exception as exc:
        return {"status": "unavailable", "verdicts": {}, "issues": [], "reason": str(exc)[:300]}

    verdicts: dict[str, dict] = {}
    rows = raw.get("words") if isinstance(raw, dict) else None
    issues = raw.get("issues") if isinstance(raw, dict) else None
    if not isinstance(issues, list):
        issues = []
    if not isinstance(rows, list):
        if editorial:
            # V4.55: نداء تحريري ممكن يرجّع issues بس من غير words
            return {"status": "ok", "verdicts": {}, "issues": issues, "reason": ""}
        return {"status": "bad_format", "verdicts": {}, "issues": [], "reason": "الرد مش فيه قايمة words"}
    wanted = {it["norm"] for it in items}
    for row in rows:
        if not isinstance(row, dict):
            continue
        word = normalize_word(str(row.get("word") or ""))
        if not word or word not in wanted:
            continue
        verdict = str(row.get("verdict") or "").strip().lower()
        if verdict not in ("correct", "garbled", "unsure"):
            continue
        suggestion = str(row.get("suggestion") or "").strip()
        confidence = str(row.get("confidence") or "").strip().lower()
        if confidence not in ("high", "medium", "low"):
            confidence = "low"
        verdicts[word] = {"verdict": verdict, "suggestion": suggestion,
                          "confidence": confidence, "reason": str(row.get("reason") or "")[:200]}
    return {"status": "ok", "verdicts": verdicts, "issues": issues, "reason": ""}


def _clean_suggestion(suggestion: str) -> str:
    """التصحيح المقترح لازم يكون كلمة عربية واحدة سليمة (مفيش ترقيم/لاتيني/مسافات)."""
    s = str(suggestion or "").strip().strip("«»\"'()[]،.:؛")
    if not s or " " in s or "\n" in s:
        return ""
    if not re.fullmatch(r"[\u0621-\u064A\u064B-\u065F\u0670]+", s):
        return ""
    if len(s) < 2:
        return ""
    return s


# ==================== الحل: تصحيح متعلَّم/حتمي ثم حكم لغوي واحد ====================
def _scan_occurrences(text: str, field: str, container=None, key=None) -> list[dict]:
    out = []
    for m in _WORD_RE.finditer(text):
        word = m.group(0)
        if len(normalize_word(word)) < 3:
            continue
        # الكلمة المشكّلة محمية بقصد (قاعدة: ممنوع نرفض كلام سليم — التشكيل مش تشويه).
        if _has_tashkeel(word):
            out.append({"protected": True, "word": word, "norm": normalize_word(word),
                        "start": m.start(), "end": m.end(), "field": field,
                        "container": container, "key": key, "text": text, "context": ""})
            continue
        if is_known_word(word):
            continue
        out.append({
            "word": word, "norm": normalize_word(word), "start": m.start(), "end": m.end(),
            "field": field, "container": container, "key": key, "text": text,
            "context": _sentence_around(text, m.start(), m.end()),
        })
    return out


def _resolve_occurrences(occurrences: list[dict], *, allow_llm: bool) -> dict:
    """
    ترتيب الحسم (V4.53 — التصحيح الحتمي له الأولوية المطلقة):
      1) التصحيح الحتمي (suffix noise): لو لقى تصحيحاً واثقاً للكلمة، الكلمة **ما بتتبعتش للموديل
         خالص** وما ينفعش الموديل (ولا تصحيح متعلَّم قديم من الموديل) يغيّرها.
      2) تصحيح متعلَّم من تشغيل سابق — للكلمات اللي الحتمي مالقهاش حل بس.
      3) الحكم اللغوي من الـLLM للباقي فقط (لو مسموح ومتاح) — بيفرّق بين كلمة نادرة/اسم علم وبين تشويه.
    في وضع الأوفلاين/الاختبار المحلي مفيش أي نداء LLM خالص (config.offline_mode()).
    """
    state = _learned()
    learned_corrections = state.get("corrections") or {}
    pending: list[dict] = []
    dirty = False
    deterministic_used = 0

    # 1) التصحيح الحتمي أولاً وقبل أي حاجة — أولوية مطلقة، والكلمة اللي اتصلحت هنا مابتتبعتش للـLLM.
    for occ in occurrences:
        if occ.get("protected"):
            continue
        auto = deterministic_correction(occ["word"])
        if auto:
            occ["replacement"] = auto["replacement"]
            occ["method"] = auto["method"]
            occ["reason"] = auto["reason"]
            occ["deterministic"] = True
            deterministic_used += 1
            # تصحيح متعلَّم قديم بيخالف الحتمي = بيتصحح ويتكتب صح (الموديل مايغيّرش حكم الحتمي).
            learned = learned_corrections.get(occ["norm"])
            if learned and learned.get("to") and normalize_word(str(learned["to"])) != normalize_word(auto["replacement"]):
                learned_corrections[occ["norm"]] = {
                    "to": auto["replacement"], "src": "suffix_noise", "at": int(time.time()), "word": occ["word"]}
                dirty = True
            continue
        pending.append(occ)

    # 2) التصحيح المتعلَّم (من تشغيل سابق) للكلمات اللي الحتمي مالقهاش حل.
    llm_pending: list[dict] = []
    for occ in pending:
        learned = learned_corrections.get(occ["norm"])
        if learned and learned.get("to"):
            occ["replacement"] = str(learned["to"])
            occ["method"] = "learned"
            occ["reason"] = "تصحيح متعلَّم من تشغيل سابق"
            continue
        llm_pending.append(occ)

    # 3) الحكم اللغوي على الكلمات اللي لسه محتاجة حكم بس.
    llm_meta = {"status": "not_needed",
                "reason": "التصحيح الحتمي/المتعلَّم حسم كل الكلمات المجهولة — الموديل مااتسألش"}
    if llm_pending:
        if not allow_llm:
            llm_meta = {"status": "skipped", "reason": "allow_llm=False"}
        elif config.offline_mode():
            llm_meta = {"status": "offline",
                        "reason": "وضع أوفلاين/اختبار محلي — ممنوع أي نداء LLM "}
        elif not config.WORD_INTEGRITY_LLM_ENABLED:
            llm_meta = {"status": "disabled", "reason": "WORD_INTEGRITY_LLM_ENABLED=false"}
        elif not _providers_configured():
            llm_meta = {"status": "no_provider", "reason": "مفيش مفاتيح مزوّد AI مضبوطة"}
        else:
            unique: dict[str, dict] = {}
            for occ in llm_pending:
                if occ["norm"] not in unique:
                    unique[occ["norm"]] = {"word": occ["word"], "norm": occ["norm"], "context": occ["context"]}
            items = list(unique.values())[: int(config.WORD_INTEGRITY_MAX_LLM_WORDS)]
            res = _llm_adjudicate(items)
            llm_meta = {"status": res["status"], "reason": res.get("reason", "")}
            verdicts = res.get("verdicts") or {}
            for occ in llm_pending:
                v = verdicts.get(occ["norm"])
                if not v:
                    continue
                if v["verdict"] == "correct":
                    state.setdefault("known", {})[occ["norm"]] = {
                        "word": occ["word"], "verdict": "correct", "src": "llm", "at": int(time.time())}
                    dirty = True
                elif v["verdict"] == "garbled" and v["confidence"] == "high":
                    suggestion = _clean_suggestion(v["suggestion"])
                    if suggestion and normalize_word(suggestion) != occ["norm"]:
                        occ["replacement"] = suggestion
                        occ["method"] = "llm"
                        occ["reason"] = v["reason"] or "حكم لغوي: كلمة مشوّهة"
                        state.setdefault("corrections", {})[occ["norm"]] = {
                            "to": suggestion, "src": "llm", "at": int(time.time()), "word": occ["word"]}
                        dirty = True
                    else:
                        occ["garbled"] = True
                        occ["reason"] = v["reason"] or "كلمة مشوّهة بلا تصحيح واضح"
                elif v["verdict"] == "garbled":
                    # ثقة متوسطة/منخفضة = ممنوع نلمس النص (تفويت خطأ أرخص من رفض نص سليم)
                    occ["unsure"] = True
                else:
                    occ["unsure"] = True

    return {"pending": pending, "llm": llm_meta, "dirty": dirty,
            "deterministic_used": deterministic_used, "llm_pending": len(llm_pending)}


def apply_llm_verdicts(occurrences: list[dict], verdicts: dict) -> tuple[dict, list[dict]]:
    """
    V4.55 (بند 1): يطبّق أحكام الموديل (من نداء المراجعة التحريرية الموحّد) على المواضع اللي
    التصحيح الحتمي/المتعلَّم ما حسمهاش. بيرجع (new_texts, unresolved):
      - new_texts: {id(النص الأصلي): النص بعد التصحيح}
      - unresolved: كلمات الموديل أكد إنها مشوّهة بثقة عالية من غير تصحيح واضح (نفس رفض V4.52).
    """
    state = _learned()
    dirty = False
    learned_corrections = state.get("corrections") or {}
    pending: list[dict] = []
    for occ in occurrences:
        if occ.get("protected") or occ.get("replacement"):
            continue
        learned = learned_corrections.get(occ["norm"])
        if learned and learned.get("to"):
            occ["replacement"] = str(learned["to"])
            occ["method"] = "learned"
            occ["reason"] = "تصحيح متعلَّم من تشغيل سابق"
            continue
        pending.append(occ)

    unresolved: list[dict] = []
    for occ in pending:
        v = (verdicts or {}).get(occ["norm"])
        if not v:
            continue
        if v.get("verdict") == "correct":
            state.setdefault("known", {})[occ["norm"]] = {
                "word": occ["word"], "verdict": "correct", "src": "llm", "at": int(time.time())}
            dirty = True
        elif v.get("verdict") == "garbled" and v.get("confidence") == "high":
            suggestion = _clean_suggestion(v.get("suggestion") or "")
            if suggestion and normalize_word(suggestion) != occ["norm"]:
                occ["replacement"] = suggestion
                occ["method"] = "llm"
                occ["reason"] = v.get("reason") or "حكم لغوي: كلمة مشوّهة"
                state.setdefault("corrections", {})[occ["norm"]] = {
                    "to": suggestion, "src": "llm", "at": int(time.time()), "word": occ["word"]}
                dirty = True
            else:
                occ["garbled"] = True
                occ["reason"] = v.get("reason") or "كلمة مشوّهة بلا تصحيح واضح"
                unresolved.append({
                    "field": occ.get("field", ""), "word": occ["word"], "start": occ.get("start", -1),
                    "context": occ.get("context", ""), "reason": occ.get("reason", ""),
                })
        else:
            occ["unsure"] = True

    if dirty:
        _save_learned()
    new_texts, _corrections = _apply_corrections(occurrences)
    return new_texts, unresolved


def _raise_unresolved(unresolved: list[dict], corrections: list[dict]) -> None:
    first = unresolved[0]
    extra = f" (+{len(unresolved) - 1} كلمة تانية)" if len(unresolved) > 1 else ""
    if first.get("word"):
        exc = WordIntegrityError(
            f"كلمة عربية مشوّهة في «{first.get('field') or 'نص'}»: «{first['word']}» موضع {first['start']}{extra} — "
            f"التصحيح مش واضح من السياق ({first.get('reason') or 'بلا سبب'}) والحزمة اتلغت."
        )
    else:
        exc = WordIntegrityError(
            f"نص الحزمة فيه كلمات عربية مشوّهة كتير ({len(corrections)}) — الحزمة اتلغت ومحتاجة إعادة توليد."
        )
    exc.unresolved = list(unresolved)
    raise exc


def _apply_corrections(occurrences: list[dict]) -> tuple[dict, list[dict]]:
    """تطبيق التصحيحات على كل نص (من الآخر للأول عشان المواضع) + تقرير التصحيحات."""
    by_text: dict[int, list[dict]] = {}
    for occ in occurrences:
        if occ.get("replacement"):
            by_text.setdefault(id(occ["text"]), []).append(occ)
    new_texts: dict[int, str] = {}
    corrections: list[dict] = []
    for _, group in by_text.items():
        text = group[0]["text"]
        out = text
        for occ in sorted(group, key=lambda o: o["start"], reverse=True):
            out = out[: occ["start"]] + occ["replacement"] + out[occ["end"]:]
            corrections.append({
                "field": occ["field"], "word": occ["word"], "replacement": occ["replacement"],
                "start": occ["start"], "method": occ["method"], "reason": occ["reason"],
            })
        new_texts[id(text)] = out
    return new_texts, corrections


# ==================== الفحص على نص واحد ====================
def check_text(text: str, *, field: str = "", allow_llm: bool = True) -> tuple[str, dict]:
    """فحص نص واحد (كابشن/شريحة/سرد...) — بيرجع (النص بعد التصحيح، تقرير)."""
    src = "" if text is None else str(text)
    report = {"field": field, "corrections": [], "unresolved": [], "unknown": [],
              "unverified": [], "llm": {"status": "not_called", "reason": ""}, "ok": True}
    if not config.WORD_INTEGRITY_ENABLED or not src.strip():
        report["llm"]["status"] = "disabled" if not config.WORD_INTEGRITY_ENABLED else "empty"
        return src, report
    if not _load_lexicon()["available"]:
        report["llm"] = {"status": "no_lexicon", "reason": "قايمة الكلمات مش موجودة — الفحص متخطى (fail-open)"}
        return src, report

    occs = _scan_occurrences(src, field)
    report["unknown"] = [{"word": o["word"], "start": o["start"]} for o in occs if not o.get("protected")]
    resolved = _resolve_occurrences(occs, allow_llm=allow_llm)
    new_texts, corrections = _apply_corrections(occs)
    out = new_texts.get(id(src), src)
    report["corrections"] = corrections
    report["llm"] = resolved["llm"]
    for occ in resolved["pending"]:
        if occ.get("garbled"):
            report["unresolved"].append({
                "field": field, "word": occ["word"], "start": occ["start"],
                "context": occ["context"], "reason": occ.get("reason", ""),
            })
        elif not occ.get("replacement"):
            report["unverified"].append(occ["word"])
    report["ok"] = not report["unresolved"]
    report["learned_dirty"] = resolved["dirty"]
    if resolved["dirty"]:
        _save_learned()
    if not report["ok"]:
        _raise_unresolved(report["unresolved"], report["corrections"])
    return out, report


# ==================== الفحص على الحزمة ====================
def check_content(content: dict, *, allow_llm: bool = True) -> dict:
    """
    يفحص الكابشن والشرائح والسرد والنص المنطوق (وكل الحقول النصية) قبل الرندر/النشر،
    بيصحح في مكانه، وبيرفع WordIntegrityError لو فيه كلمة مشوّهة التصحيح مش واضح فيها.
    """
    report = {
        "ok": True, "enabled": bool(config.WORD_INTEGRITY_ENABLED),
        "fields_checked": 0, "words_checked": 0, "unknown_words": 0,
        "corrections": [], "unresolved": [], "unverified": [],
        "llm": {"status": "not_called", "reason": ""},
        "lexicon": lexicon_stats(),
    }
    if not config.WORD_INTEGRITY_ENABLED or not isinstance(content, dict):
        return report
    if not _load_lexicon()["available"]:
        report["llm"] = {"status": "no_lexicon", "reason": "قايمة الكلمات مش موجودة — الفحص متخطى (fail-open)"}
        return report

    occurrences: list[dict] = []
    for container, key, field in list(_iter_text_fields(content)):
        text = container[key]
        report["fields_checked"] += 1
        report["words_checked"] += len(_WORD_RE.findall(text))
        occurrences.extend(_scan_occurrences(text, field, container, key))

    report["unknown_words"] = len([o for o in occurrences if not o.get("protected")])
    resolved = _resolve_occurrences(occurrences, allow_llm=allow_llm)
    new_texts, corrections = _apply_corrections(occurrences)
    for occ in occurrences:
        if occ.get("replacement") and occ.get("container") is not None:
            occ["container"][occ["key"]] = new_texts[id(occ["text"])]
    report["corrections"] = corrections
    report["llm"] = resolved["llm"]
    for occ in resolved["pending"]:
        if occ.get("garbled"):
            report["unresolved"].append({
                "field": occ["field"], "word": occ["word"], "start": occ["start"],
                "context": occ["context"], "reason": occ.get("reason", ""),
            })
        elif not occ.get("replacement"):
            if occ["word"] not in report["unverified"]:
                report["unverified"].append(occ["word"])

    # V4.73 (بند ٣): طبقة «كلمة غير معروفة» — تنبيه/مراجعة مطلوبة، وممنوع ترفض الحزمة لوحدها.
    report["unknown_review"] = unknown_word_review(content)
    report["review_required"] = bool(report["unknown_review"])

    state = _learned()
    stats = state.setdefault("stats", {})
    stats["checks"] = int(stats.get("checks") or 0) + 1
    stats["corrections"] = int(stats.get("corrections") or 0) + len(corrections)
    if report["unresolved"]:
        stats["rejected"] = int(stats.get("rejected") or 0) + 1
    if report["llm"].get("status") == "ok":
        stats["llm_calls"] = int(stats.get("llm_calls") or 0) + 1
    if report["unverified"]:
        stats["unverified"] = int(stats.get("unverified") or 0) + 1

    too_many = len(corrections) > int(config.WORD_INTEGRITY_MAX_CORRECTIONS)
    if too_many:
        report["unresolved"].append({
            "field": "package", "word": "", "start": -1,
            "reason": f"عدد الكلمات المشوّهة كبير ({len(corrections)}) — النص كله محتاج إعادة توليد",
        })
    report["ok"] = not report["unresolved"]

    if resolved["dirty"]:
        _save_learned()
    if not report["ok"]:
        _raise_unresolved(report["unresolved"], corrections)
    return report


def describe_report(report: dict) -> str:
    """سطر مختصر لتقرير الحزمة/التليجرام."""
    if not isinstance(report, dict) or not report.get("enabled"):
        return "فحص الكلمات: متوقف"
    corr = report.get("corrections") or []
    llm = (report.get("llm") or {}).get("status", "")
    parts = [f"كلمات مفحوصة: {report.get('words_checked', 0)}"]
    if corr:
        samples = "، ".join(f"«{c['word']}» ← «{c['replacement']}»" for c in corr[:3])
        parts.append(f"تصحيحات: {len(corr)} ({samples})")
    else:
        parts.append("تصحيحات: 0")
    if report.get("unknown_review"):
        _samples = "، ".join(f"«{w.get('word')}»" for w in report["unknown_review"][:3])
        parts.append(f"كلمات غير معروفة (مراجعة مطلوبة): {len(report['unknown_review'])} ({_samples})")
    if report.get("unverified"):
        parts.append(f"غير متحقق منها: {len(report['unverified'])}")
    if llm:
        parts.append(f"الحكم اللغوي: {llm}")
    return " | ".join(parts)
