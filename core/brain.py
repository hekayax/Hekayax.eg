import contextlib
import hashlib
import json
import re
import threading
import os
import time
from pathlib import Path

import core.config as _cfgmod
from core.errors import (PackageLevelError, ProviderOutageError, QualityGateError,
                            LLMRequestInvalid, LLMQuotaExhausted)
from core.config import (
    LLM_OPENAI_COMPATIBLE_PROVIDERS,
    provider_registry_entry,
    provider_credentials_present,
    CF_CALL_TIMEOUT_SEC,
    CF_TEXT_MODELS,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    APP_VERSION,
    BRAND_NAME_AR,
    BRAND_NAME_EN,
    GEMINI_API_KEY,
    GEMINI_TEXT_MODELS,
    GROQ_API_KEY,
    GROQ_MODELS,
    HTTP_GET,
    HTTP_POST,
    OPENROUTER_API_KEY,
    OPENROUTER_TEXT_MODELS,
    EMBEDDING_DIM,
    GEMINI_EMBEDDING_MODEL,
    MAX_HASHTAGS,
    MAX_IDEA_RETRIES,
    LLM_PER_CALL_TIMEOUT_SEC,
    LLM_SCRIPT_ATTEMPT_BUDGET_SEC,
    LLM_PROVIDER_SLICE_MAX_SEC,
    LLM_PROVIDER_SLICE_MIN_SEC,
    LLM_PROVIDER_RETRY_BACKOFF_SEC,
    LLM_DAILY_CALL_CAP,
    LLM_RETRY_AFTER_MAX_SEC,
    LLM_MAX_OUTPUT_TOKENS,
    LLM_TOTAL_BUDGET_SEC,
    LLM_BUDGET_SHORT_REEL_SEC,
    LLM_GUARD_BUDGET_SEC,
    LLM_GENERATION_BUDGET_SEC,
    LLM_REEL_REGEN_MAX,
    LLM_CALLS_PER_PACKAGE_MAX,
    LLM_BAD_JSON_DEFER_THRESHOLD,
    LLM_BAD_JSON_DEFER_SEC,
    LLM_JSON_RETRY_ENABLED,
    LLM_INPUT_TOKEN_LIMITS,
    LLM_MAX_INPUT_TOKENS_DEFAULT,
    LLM_CHARS_PER_TOKEN,
    SHORT_REEL_MIN_SCENES,
    MAX_REEL_SCENES,
    MIN_REEL_SCENES,
    PILLARS,
    PILLAR_BADGE_UNVERIFIED_AR,
    VERIFICATION_CLAIM_MARKERS,
    PREFERRED_GEMINI_MODEL,
    PROTECTED_TASKS,
    FIXED_PROVIDER_CHAIN,
    TASK_PROVIDER_ROUTING,
    PSYCHOLOGY_DISCLAIMER,
    SOURCE_VERIFICATION_ENABLED,
    redact_secrets,
)
from core.memory import (
    get_upcoming_occasion_hint,
    append_audit_log,
    check_idea_duplicate_two_stage,
    is_topic_duplicate_within_30_days,
    load_hook_bank,
    hook_reach_map,
    recently_failed_topics,
    load_published_history,
    load_published_archive,
    load_strategy,
    find_published_item,
    multiplier_source_gap,
    register_series_part,
    get_due_series_part,
    mark_series_part_published,
    log_warning,
    pick_pillar_and_hook,
    pick_reel_duration_variant,
    consume_multiplier_idea,
    peek_multiplier_idea,
    pop_multiplier_idea,
    recent_titles_and_topics,
    normalize_pillar_key,
    peek_next_episode_context,
    release_episode_number,
    reserve_next_episode_context,
    save_scored_hooks_to_bank,
    save_strategy,
    should_include_fyp_hashtag,
)
from core.safety import SFX_CATALOG, clean_monetization_safe_arabic, log_safety_events, validate_scene_sfx
from core.stock_keywords import scene_query_from_narration, is_valid_stock_query as _is_valid_stock_query
# V4.52: حراس النص المولّد (حروف غريبة) والاقتباس الحرفي/عنوان المصدر (شبكة حقيقية، fail-closed).
from core.quote_guard import (
    content_has_literal_quote,
    describe_for_report as describe_quote_verification,
    is_original_writing_source,
    verify_content_quotes,
)
from core import text_integrity as _ti
from core.text_integrity import TextIntegrityError, sanitize_content
from core import text_review as _text_review
from core import word_integrity as _wi
from core import source_grounding as _source_grounding
# V4.52 (بند 3): فحص على مستوى الكلمة — كلمات عربية مشوّهة زي «أحدهق» بدل «أحد».
from core.word_integrity import WordIntegrityError, check_content as check_word_integrity
from core.grammar_guard import check_content as check_grammar_integrity

# V4.44 (بند 3): تعريف واضح لوكيل ويكيميديا (اسم الأداة + رابط + إيميل) — سياسة ويكيميديا الجديدة
# بتحسب الـUA غير المعرّف أبطأ بكتير، والـUA ده بيتحدّث تلقائياً مع APP_VERSION.
WIKIMEDIA_USER_AGENT = f"HekayaX-SourceVerifier/{APP_VERSION} (+https://hekayax.studio; hekayax1@gmail.com)"

# V4.44 (بند 11): جمل الأعطال اللي معناها «كل مزودي الـAI وقعوا» — دي اللي بتفعّل المسودة المحلية.
LLM_OUTAGE_MARKERS = ("تعذر الاتصال بجميع مزوّدي", "تم إيقاف استهلاك كريدت")

# V4.49 (بند 5): المحور يتبع الموضوع — خريطة كلمات مفتاحية لكل محور (بدل الأوزان العشوائية لما يتبعت موضوع).
TOPIC_PILLAR_KEYWORDS = {
    "geography": ["جغرافيا", "خريطة", "خرائط", "نهر", "بحر", "محيط", "مضيق", "قارة", "جبل", "صحراء", "مدينة", "دولة", "مناخ", "حدود", "جزيرة", "ممر"],
    "history": ["تاريخ", "تاريخي", "قرن", "معركة", "حضارة", "ملك", "خليفة", "إمبراطورية", "دولة قديمة", "حرب", "ثورة", "سلالة", "آثار", "فرعون"],
    "wisdom": ["حكمة", "حكم", "مثل", "مقولة", "قول", "نصيحة", "صبر", "حكيم", "فيلسوف", "تأمل", "قاعدة"],
    "society": ["نفس", "نفسي", "اجتماع", "اجتماعي", "علاقة", "أسرة", "زواج", "صديق", "صداقة", "تواصل", "وعي", "سلوك", "تربية", "طفل", "خوف", "قلق"],
    "facts": ["معلومة", "علم", "علمي", "دراسة", "اكتشاف", "اقتصاد", "صحة", "جسم", "دماغ", "فضاء", "كون", "تقنية", "طاقة", "غذاء", "نوم"],
    "story_moral": ["قصة", "حكاية", "عبرة", "موقف", "تجربة", "شخص", "رجل", "امرأة", "واقعة", "حادثة"],
}

# V4.49 (بند 7): بركة مواضيع بحث جاهزة — تُستخدم لما المولّد يستنفد أفكاره بدل إعادة تدوير كروت قديمة.
FRESH_TOPIC_POOL = {
    "wisdom": ["حكمة عربية عن الصبر وأثرها العملي في قرارات اليوم", "فلسفة الهدوء عند الغضب في التراث العربي", "أمثال عالمية عن الوقت وكيف نطبقها"],
    "facts": ["اكتشاف علمي حديث عن الدماغ والنوم", "معلومة اقتصادية عن التضخم تخص البيت المصري", "حقيقة علمية عن الماء والطاقة في الجسم"],
    "geography": ["مضيق مائي صنع مصير التجارة العالمية", "مدينة بُنيت على مياه البحر", "ظاهرة جغرافية نادرة في الصحراء الكبرى"],
    "history": ["واقعة تاريخية من الأندلس ودروسها المعاصرة", "معركة قديمة غيّرتها خيانة واحدة", "مدينة تاريخية اختفت من الخرائط"],
    "society": ["دراسة اجتماعية عن أثر الصداقة على الصحة", "سلوك يومي يفسر مفارقة الثقة", "الفرق العلمي بين العزلة والوحدة"],
    "story_moral": ["قصة واقعية عن قرار صامت غيّر حياة أسرة", "حكاية تراثية عن الأمانة وعاقبة الغش", "موقف إنساني موثّق عن الكرم في الشدة"],
}


def pick_pillar_for_topic(topic: str) -> str | None:
    """V4.49 (بند 5): يختار المحور من نص الموضوع نفسه، ويرجع None لو مفيش تطابق واضح."""
    t = str(topic or "")
    if not t.strip():
        return None
    scores: dict[str, int] = {}
    for pillar, words in TOPIC_PILLAR_KEYWORDS.items():
        hits = sum(1 for w in words if w in t)
        if hits:
            scores[pillar] = hits
    if not scores:
        return None
    return max(scores.items(), key=lambda kv: kv[1])[0]


def _normalize_for_compare(text: str) -> set[str]:
    clean = re.sub(r"[^\w\s\u0600-\u06FF]", " ", str(text or ""))
    return {w for w in clean.split() if len(w) > 2}


def _validate_multiplier_rephrase(res: dict, source_item: dict | None) -> tuple[bool, str]:
    """V4.49 (بند 1): إعادة نشر فكرة ناجحة لازم عنوان جديد وصياغة جديدة (مش نسخة من الأصل)."""
    if not source_item:
        return False, "الأصل مش موجود في سجل النشر"
    src_title = str(source_item.get("title") or "")
    new_title = str(res.get("title") or "")
    if not new_title.strip():
        return False, "عنوان جديد مطلوب"
    src_t = _normalize_for_compare(src_title)
    new_t = _normalize_for_compare(new_title)
    if src_t and new_t and (src_t == new_t or (len(src_t & new_t) / float(len(src_t | new_t))) >= 0.80):
        return False, "العنوان قريب جداً من عنوان الأصل — لازم عنوان جديد"
    src_body = _normalize_for_compare(f"{source_item.get('core_concept','')} {source_item.get('body_excerpt','')}")
    new_body = _normalize_for_compare(f"{res.get('core_concept','')} {res.get('body_excerpt','')}")
    if src_body and new_body and (len(src_body & new_body) / float(len(src_body | new_body))) >= 0.85:
        return False, "الصياغة قريبة جداً من الأصل — لازم صياغة جديدة"
    return True, "عنوان وصياغة جديدان"


def _research_fresh_topic(content_format: str, avoid_titles: list[str]) -> str:
    """V4.49 (بند 7): خطوة بحث عن موضوع جديد لما الأفكار تخلص — بدل pick_evergreen_fallback_card.

    V4.62: المواضيع اللي فشلت قريباً (طابور إعادة التوليد/سجل المواضيع الفاشلة) بتتجنّب —
    «قوة الهدوء» فشلت 3 مرات ورا بعض لأنها كانت بتترجع لنفس الموضوع.
    """
    avoid_norm = set()
    for t in avoid_titles:
        avoid_norm |= _normalize_for_compare(t)
    try:
        for t in recently_failed_topics():
            avoid_norm |= _normalize_for_compare(t)
    except Exception as exc:  # noqa: BLE001
        log_warning("brain", "recently_failed_topics", exc)
    candidates: list[tuple[str, str]] = []
    for pillar, topics in FRESH_TOPIC_POOL.items():
        for tp in topics:
            tokens = _normalize_for_compare(tp)
            overlap = len(tokens & avoid_norm) / float(len(tokens) or 1)
            candidates.append((overlap, tp))
    if not candidates:
        return ""
    candidates.sort(key=lambda x: x[0])
    for overlap, tp in candidates:
        if overlap < 0.6:
            append_audit_log({"action": "topic_research_step", "format": content_format, "topic": tp, "overlap": round(overlap, 2)})
            return tp
    return ""



def _repair_json_text(text: str) -> str:
    text = re.sub(r",\s*([}\]])", r"\1", text)
    text = text.replace("“", "«").replace("”", "»")
    lines = text.splitlines()
    fixed = []
    for ln in lines:
        m = re.match(r'^(\s*"[^"]+"\s*:\s*")(.*)("\s*,?\s*)$', ln)
        if m:
            p, v, s = m.groups()
            if '"' in v:
                v = v.replace('\\"', "'").replace('"', "'")
            fixed.append(f"{p}{v}{s}")
        else:
            fixed.append(ln)
    return "\n".join(fixed)


def extract_json(raw_text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw_text or "").strip(), flags=re.IGNORECASE).strip()
    m = re.search(r"\{[\s\S]*\}", cleaned)
    cand = m.group(0) if m else cleaned
    for txt in (cand, _repair_json_text(cand)):
        try:
            return json.loads(txt, strict=False)
        except json.JSONDecodeError:
            pass
    sanitized = re.sub(r"[\x00-\x1f]+", " ", _repair_json_text(cand))
    return json.loads(sanitized, strict=False)


def _remaining_timeout(deadline_mono: float | None, default_s: float = LLM_PER_CALL_TIMEOUT_SEC) -> float:
    if deadline_mono is None:
        return default_s
    rem = deadline_mono - time.monotonic()
    if rem <= 2.0:
        raise LLMBudgetExhausted("انتهت الميزانية الزمنية الإجمالية لنداءات الذكاء الاصطناعي (حماية زمن الـ Job).")
    return max(5.0, min(default_s, rem - 1.0))


# V4.62: أسماء الموديلات بتتقرأ من /models بتاع كل مزوّد وقت التشغيل بدل ما تكون مكتوبة باليد.
_MODEL_CACHE: dict[str, dict] = {}
MODEL_CACHE_TTL_SEC = 6 * 3600


def _cached_models(provider: str, fetch_fn) -> list[str]:
    rec = _MODEL_CACHE.get(provider) or {}
    if rec.get("models") and (time.time() - float(rec.get("at") or 0)) < MODEL_CACHE_TTL_SEC:
        return list(rec["models"])
    try:
        models = [m for m in (fetch_fn() or []) if m]
    except Exception as exc:  # noqa: BLE001
        log_warning("brain", f"model_list_fetch_failed({provider})", exc)
        models = []
    if models:
        _MODEL_CACHE[provider] = {"models": models, "at": time.time()}
        try:
            append_audit_log({"action": "llm_models_resolved", "provider": provider,
                              "models": models[:6], "count": len(models)})
        except Exception:
            pass
        return models
    return []


# V4.78 (بند ٨٨): حالة آخر فحص لموديلات gemini — "ok" معناها القائمة موثوقة.
_GEMINI_FETCH_STATUS: str = ""


def _fetch_gemini_models() -> list[str]:
    global _GEMINI_FETCH_STATUS
    if not GEMINI_API_KEY:
        _GEMINI_FETCH_STATUS = "no_key"
        return []
    r = HTTP_GET.get("https://generativelanguage.googleapis.com/v1beta/models",
                     headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=6)
    if r.status_code != 200:
        _GEMINI_FETCH_STATUS = f"http_{r.status_code}"
        return []
    _GEMINI_FETCH_STATUS = "ok"
    out = []
    for m in (r.json().get("models") or []):
        name = str(m.get("name") or "").split("/")[-1]
        methods = m.get("supportedGenerationMethods") or []
        if name and "generateContent" in methods and "tts" not in name and "embedding" not in name:
            out.append(name)
    return out


def _fetch_groq_models() -> list[str]:
    if not GROQ_API_KEY:
        return []
    r = HTTP_GET.get("https://api.groq.com/openai/v1/models",
                     headers={"Authorization": f"Bearer {GROQ_API_KEY}"}, timeout=6)
    if r.status_code != 200:
        return []
    return [str(m.get("id")) for m in (r.json().get("data") or []) if m.get("id") and "whisper" not in str(m.get("id"))]


def _fetch_openrouter_models() -> list[str]:
    r = HTTP_GET.get("https://openrouter.ai/api/v1/models?max_price=0", timeout=6)
    if r.status_code != 200:
        return []
    out = []
    for m in (r.json().get("data") or []):
        mid = str(m.get("id") or "")
        if not mid.endswith(":free"):
            continue
        params = [str(x) for x in (m.get("supported_parameters") or [])]
        if params and "response_format" not in params and "structured_outputs" not in params:
            continue
        out.append(mid)
    return out


def _preferred(order: list[str], available: list[str]) -> list[str]:
    low = {m.lower(): m for m in available}
    out = [low[p.lower()] for p in order if p.lower() in low]
    for m in available:
        if m not in out:
            out.append(m)
    return out


def _drop_disabled_models(provider: str, models: list[str]) -> list[str]:
    """V4.63 (بند ١٠): استبعاد أي موديل الفحص الدورى لقاه مدفوع/متشال — ممنوع الانتقال لموديل بفلوس."""
    try:
        from core.model_health import disabled_models

        dead = disabled_models(provider)
    except Exception:
        return models
    if not dead:
        return models
    kept = [m for m in models if m not in dead]
    return kept or models


def provider_chain_for_task(task: str) -> list[str]:
    """V4.64 (بند ٤): سلسلة المزوّدين لمهمة معيّنة.

    المهام المحمية (التحقق من المصادر، التشكيل، محكّم التشابه، كتابة السكريبت) بتاخد السلسلة
    الثابتة دايماً ومستحيل الـrouting يحرّكها. المهام الإبداعية بتاخد ترتيبها الخاص، وأي مزوّد
    مش موجود في الترتيب بيتحط في الآخر عشان السلسلة تفضل كاملة.
    """
    key = str(task or "").strip()
    if key in PROTECTED_TASKS:
        return list(_cfgmod.FIXED_PROVIDER_CHAIN)
    routed = TASK_PROVIDER_ROUTING.get(key)
    if not routed:
        return list(_cfgmod.FIXED_PROVIDER_CHAIN)
    chain = [p for p in routed if p in _cfgmod.FIXED_PROVIDER_CHAIN]
    chain += [p for p in _cfgmod.FIXED_PROVIDER_CHAIN if p not in chain]
    return chain


def resolve_gemini_models() -> list[str]:
    models = _cached_models("gemini", _fetch_gemini_models)
    if not models:
        models = list(GEMINI_TEXT_MODELS)
    return _drop_disabled_models("gemini", _preferred(list(GEMINI_TEXT_MODELS), models))[:3]


def resolve_groq_models() -> list[str]:
    models = _cached_models("groq", _fetch_groq_models)
    if not models:
        models = list(GROQ_MODELS)
    return _drop_disabled_models("groq", _preferred(list(GROQ_MODELS), models))[:2]


def resolve_openrouter_models() -> list[str]:
    models = _cached_models("openrouter", _fetch_openrouter_models)
    if not models:
        models = list(OPENROUTER_TEXT_MODELS)
    return _drop_disabled_models("openrouter", _preferred(list(OPENROUTER_TEXT_MODELS), models))[:2]


# V4.62 (بند 15): إعادة المحاولة بتراجع عبر tenacity بدل الحلقات المكتوبة باليد.
# 429 بس: الأعطال 5xx ليها معالجة موجودة جوه كل مزوّد، وطبقتين إعادة محاولة على نفس
# الطلب بيضاعفوا النداءات بلا فايدة.
TRANSIENT_HTTP_STATUS = (429,)


# ==================== V4.72 (بند ٥): سقف حجم الطلب لكل مزوّد ====================
def provider_input_char_cap(provider: str) -> int:
    """أقصى عدد حروف للـprompt لمزوّد معيّن (من LLM_INPUT_TOKEN_LIMITS)."""
    limit = int(LLM_INPUT_TOKEN_LIMITS.get(str(provider or ""), LLM_MAX_INPUT_TOKENS_DEFAULT))
    return max(1000, limit * int(LLM_CHARS_PER_TOKEN))


def trim_prompt_for_provider(prompt: str, provider: str, *, cap_chars: int | None = None) -> str:
    """يقطع الطلب لحد سقف المزوّد مع الحفاظ على رأس الطلب وذيله (التعليمات وشكل الـJSON في الذيل)."""
    text = str(prompt or "")
    cap = int(cap_chars if cap_chars is not None else provider_input_char_cap(provider))
    if len(text) <= cap:
        return text
    head = int(cap * 0.55)
    tail = max(0, cap - head - 40)
    marker = "\n…[تم اختصار السياق لحد حجم الطلب المسموح عند المزوّد]…\n"
    return text[:head] + marker + (text[-tail:] if tail else "")


def is_request_too_large(status_code: int, body: str = "") -> bool:
    """413 أو رسالة «الطلب كبير/السياق أطول من المسموح» = عطل في حجم طلبنا، مش عطل مزوّد."""
    if int(status_code or 0) == 413:
        return True
    low = str(body or "").lower()
    return any(m in low for m in ("request too large", "too large for model", "context length",
                                 "maximum context", "reduce the length", "input is too long"))


# V4.85 (بند ٢١٤): Groq محجوب ورا Cloudflare وبيرفض User-Agent بتاع السكربت
# (`error code: 1010`). الهيدر بيتبعت مع كل نداء، وممنوع أي مزوّد ياخد UA فاضي.
HTTP_USER_AGENT = f"HekayaX/{_cfgmod.APP_VERSION} (+https://github.com/hekayax/Hekayax.eg)"


def _with_user_agent(headers: dict) -> dict:
    out = dict(headers or {})
    if not any(str(k).lower() == "user-agent" for k in out):
        out["User-Agent"] = HTTP_USER_AGENT
    return out


def _post_with_retry(url: str, *, headers: dict, payload: dict, timeout: float, attempts: int = 3):
    """
    POST مع إعادة محاولة على الأعطال المؤقتة (429/5xx) بتراجع أسّي (1ث → 2ث → 4ث، بحد أقصى 4ث).
    لو tenacity مش متاحة، بيرجع لنداء واحد — الفشل بيظهر كـ provider_error زي الأول.
    """
    headers = _with_user_agent(headers)
    try:
        from tenacity import RetryError, retry, retry_if_result, stop_after_attempt, wait_exponential
    except Exception:  # noqa: BLE001
        return HTTP_POST.post(url, headers=headers, json=payload, timeout=timeout)

    def _is_transient(resp) -> bool:
        return getattr(resp, "status_code", 0) in TRANSIENT_HTTP_STATUS

    @retry(
        retry=retry_if_result(_is_transient),
        stop=stop_after_attempt(max(1, int(attempts))),
        wait=wait_exponential(multiplier=1, max=4),
        reraise=True,
    )
    def _do_post():
        return HTTP_POST.post(url, headers=headers, json=payload, timeout=timeout)

    try:
        return _do_post()
    except RetryError as exc:
        # استنفدت المحاولات على نتيجة عابرة: بنرجّع آخر استجابة بدل ما نعيد النداء من برّه.
        try:
            return exc.last_attempt.result()
        except Exception:  # noqa: BLE001
            return HTTP_POST.post(url, headers=headers, json=payload, timeout=timeout)
    except Exception:  # noqa: BLE001 — الشبكة نفسها وقعت: بنرجّع استجابة نداء واحد زي الأول
        return HTTP_POST.post(url, headers=headers, json=payload, timeout=timeout)


# V4.70 (بند ج): سقف المخرجات. القطع مش فشل مزوّد — بنعيد نفس الموديل مرة واحدة بسقف أعلى
# قبل ما ننتقل لمزوّد تاني (القطع كان بيحرق الميزانية ويسيب سكريبت ناقص).
LLM_TRUNCATION_RETRY_CAP = 16384
# سقف مخرجات فعلي لكل النداءات — بيترفع مرة واحدة لما رد يتقطع، عشان إعادة المحاولة تبقى بسقف أعلى
# بدل ما القطع يتحسب فشل مزوّد ويحرق الميزانية.
_MAX_OUTPUT_TOKENS_OVERRIDE: int = 0


_CURRENT_SLICE_SEC: float = 0.0
# V4.78 (بند ٣٩): موعد نهاية ميزانية الحزمة (monotonic) — بيتفحص قبل **كل** نداء مزوّد، مش مرة واحدة.
_PACKAGE_WALL_DEADLINE: float | None = None


def _budget_overrun_error(spent_s: dict, remaining_s: float, degraded: list,
                          wall_left: float | None, scope_left: float | None) -> "LLMBudgetExhausted":
    """V4.78 (بند ٤٣): رسالة تجاوز الميزانية **الواحدة** — بتقول الاستهلاك، مين اتخطّى، والمتبقي وقت الحبس."""
    spent_txt = "، ".join(f"{k} {v}ث" for k, v in (spent_s or {}).items()) or "مفيش نداء كامل"
    skipped_txt = "، ".join(n for n, _f, _c in (degraded or [])) or "مفيش"
    print(f"LLM_BUDGET_HOLD: wall_left="
          f"{round(wall_left, 1) if wall_left is not None else 'none'}s llm_scope_left="
          f"{round(scope_left, 1) if scope_left is not None else 'none'}s "
          f"remaining={round(remaining_s, 2)}s", flush=True)
    try:
        append_audit_log({
            "action": "llm_budget_overrun",
            "spent_s": dict(spent_s or {}),
            "remaining_s": round(remaining_s, 2),
            "skipped_degraded": [n for n, _f, _c in (degraded or [])],
            "total_budget_s": LLM_TOTAL_BUDGET_SEC,
            "package_wall_left_s": (None if wall_left is None else round(wall_left, 1)),
        })
    except Exception:  # noqa: BLE001
        pass
    return LLMBudgetExhausted(
        f"انتهت الميزانية الزمنية الإجمالية لنداءات الذكاء الاصطناعي ({int(LLM_TOTAL_BUDGET_SEC)}ث). "
        f"الاستهلاك: {spent_txt}. المزوّدين المتخطّين (واقعين/مقفولين): {skipped_txt}. "
        f"المتبقي وقت الحبس: {round(remaining_s, 2)}ث، وميزانية الحزمة المتبقية: "
        + (f"{round(wall_left, 1)}ث." if wall_left is not None else "غير معروفة.")
        + " — الحزمة تكمّل بنسخة أقصر بدل ما تفشل."
    )


_REQUEST_INVALID_DETAIL: dict = {}
# V4.78 (بند ٧٥): سقف التوكنات اللي اتقطع عليه كل مزوّد (finish_reason=length).
_TRUNCATED_OUT_TOKENS: dict = {}

# V4.78 (بند ٥٩): نص 400 اللي معناه «طلبنا غلط» مش «JSON الموديل غلط».
_REQUEST_INVALID_MARKERS = ("invalid_request", "schema", "unsupported", "messages", "prompt is too long",
                            "must be", "required", "unknown parameter")


def _note_request_invalid(provider: str, detail: str) -> bool:
    d = str(detail or "").lower()
    if "validate json" in d or "json" == d.strip():
        return False
    if "400" in d and any(m in d for m in _REQUEST_INVALID_MARKERS):
        _REQUEST_INVALID_DETAIL[provider] = str(detail)[:200]
        return True
    return False


# V4.85 (بند ٢١٧): سقف يومي **لكل مزوّد** مش سقف واحد مشترك.
# قبل كده كان عدّاد واحد (`count`) بيتقارن بـ`LLM_DAILY_CALL_CAP=100` لكل المزوّدين مع بعض —
# يعني بعد ١٠٠ نداء في اليوم **كل** المزوّدين بيتقفلوا، حتى لو جرّوب بس هو اللي استهلك حصته
# وNVIDIA عنده ١٠,٠٠٠. ده التفسير المباشر لـ`LLM_QUOTA_EXHAUSTED ×70`.
# الأرقام من صفحات المزوّدين الرسمية (console.groq.com/docs/rate-limits،
# build.nvidia.com/api/runtime/content/copy.yaml، developers.cloudflare.com/workers-ai/platform/pricing/).
LLM_PROVIDER_DAILY_CAP = {
    "groq": 100,
    "nvidia": 10000,
    "cloudflare": 10000,
    "gemini": 200,
    "openrouter": 50,
    "zai": 100,
    "pollinations": 30,   # رد المزوّد نفسه: 30 رد/يوم لكل شبكة، بتتصفّر 00:00 UTC
}
LLM_QUOTA_LOW_PCT = 20.0


def provider_daily_cap(label: str) -> int:
    return int(LLM_PROVIDER_DAILY_CAP.get(str(label), int(LLM_DAILY_CALL_CAP)))


def _quota_state() -> dict:
    import datetime as _dt
    today = _dt.date.today().isoformat()
    try:
        st = load_strategy() or {}
        q = dict(st.get("llm_daily_calls") or {})
        if str(q.get("date") or "") != today:
            q = {"date": today, "count": 0, "by_provider": {}}
        if not isinstance(q.get("by_provider"), dict):
            q["by_provider"] = {}
        return q
    except Exception:  # noqa: BLE001
        return {"date": today, "count": 0, "by_provider": {}}


def provider_quota_used(label: str) -> int:
    return int((_quota_state().get("by_provider") or {}).get(str(label)) or 0)


def provider_quota_remaining_pct(label: str) -> float:
    cap = max(1, provider_daily_cap(label))
    used = provider_quota_used(label)
    return max(0.0, 100.0 * (cap - used) / float(cap))


def _quota_tick(label: str) -> tuple[int, int]:
    """عدّاد نداءات اليوم **لكل مزوّد** + العدّاد الكلي (للتوافق مع القديم)."""
    import datetime as _dt
    today = _dt.date.today().isoformat()
    used = 0
    try:
        st = load_strategy() or {}
        q = dict(st.get("llm_daily_calls") or {})
        if str(q.get("date") or "") != today:
            q = {"date": today, "count": 0, "by_provider": {}}
        by_provider = dict(q.get("by_provider") or {})
        by_provider[str(label)] = int(by_provider.get(str(label)) or 0) + 1
        q["by_provider"] = by_provider
        q["count"] = int(q.get("count") or 0) + 1
        st["llm_daily_calls"] = q
        save_strategy(st)
        used = int(by_provider[str(label)])
    except Exception:  # noqa: BLE001
        used = 0
    cap = provider_daily_cap(label)
    print(f"LLM_QUOTA_BUDGET: used={used} cap={cap} provider={label} "
          f"pct={round(provider_quota_remaining_pct(label), 1)}", flush=True)
    return used, cap


def _budget_room_to_extend(scope_left: float | None, wall_left: float | None) -> bool:
    """V4.78 (بند ٤٢ + ١١٠): هل فيه ميزانية حقيقية تسمح بتمديد الموعد؟
    الـwall clock هو الميزانية الحقيقية: لو فيه وقت حزمة كفاية، التمديد مسموح حتى لو نطاق
    الـLLM نفسه خلص (ده اللي كان بيقفل السلسلة كلها على total=0s)."""
    if wall_left is None:
        return bool(scope_left is not None and scope_left > LLM_PROVIDER_SLICE_MIN_SEC)
    if wall_left < 240.0:
        return False
    # فيه وقت حزمة حقيقي — التمديد مسموح، وبنجيب أكتر من مجرد النصيب الأدنى
    return True


def set_package_wall_deadline(deadline_mono: float | None) -> None:
    global _PACKAGE_WALL_DEADLINE
    _PACKAGE_WALL_DEADLINE = float(deadline_mono) if deadline_mono else None


def package_wall_left() -> float | None:
    if _PACKAGE_WALL_DEADLINE is None:
        return None
    return _PACKAGE_WALL_DEADLINE - time.monotonic()


def _max_out_tokens() -> int:
    """V4.78 (بند ٢١): على نصيب ضيّق بنطلب مخرجات أصغر — الرد لازم يخلص في الوقت المتاح."""
    base = int(_MAX_OUTPUT_TOKENS_OVERRIDE or LLM_MAX_OUTPUT_TOKENS)
    try:
        tight = 0.0 < float(_CURRENT_SLICE_SEC) < float(_cfgmod.LLM_SMALL_OUTPUT_SLICE_THRESHOLD_SEC)
    except Exception:  # noqa: BLE001
        tight = False
    if tight:
        return min(base, int(_cfgmod.LLM_MAX_OUTPUT_TOKENS_SMALL))
    return base


GEMINI_MIN_OUTPUT_TOKENS = int(os.environ.get("GEMINI_MIN_OUTPUT_TOKENS", "8192") or "8192")


def _out_tokens_for(provider: str, prompt_chars: int) -> int:
    """V4.78 (بند ٣١): max_tokens محسوب على ميزانية التوكِنز/دقيقة للمزوّد، مش 8192 دايماً.

    Groq المجاني 6000 TPM: برومبت 9000 حرف ≈ 2800 توكن + 8192 مخرَج = فوق السقف → 413 دايماً.
    """
    base = int(_max_out_tokens())
    # V4.78 (بند ٧٧): gemini مش بيتقيّد بـTPM زي groq، وسقفه 4096 كان بيقطع السكريبت — 8192 حد أدنى.
    if provider == "gemini":
        base = max(base, int(GEMINI_MIN_OUTPUT_TOKENS))
        return base
    try:
        tpm = int((_cfgmod.LLM_PROVIDER_TPM_TOKENS or {}).get(provider, 0) or 0)
    except Exception:  # noqa: BLE001
        tpm = 0
    if tpm <= 0:
        return base
    prompt_tokens = int(max(0, int(prompt_chars)) / 3.2) + 200
    room = tpm - prompt_tokens
    floor = int(getattr(_cfgmod, "LLM_OUTPUT_TOKENS_MIN", 1024))
    if room <= floor:
        return floor
    return max(floor, min(base, room))


def _truncation_retry_tokens(current: int) -> int:
    try:
        cur = int(current or 0)
    except Exception:  # noqa: BLE001
        cur = 0
    return min(LLM_TRUNCATION_RETRY_CAP, max(cur * 2, cur + 2048))


def _finish_reason_truncated(payload: dict) -> bool:
    """V4.63: هل الرد اتقطع بسبب سقف المخرجات؟ (length / MAX_TOKENS) — بيتحسب فشل مزوّد
    عشان السلسلة تجرّب مزوّد تاني، بدل ما سكريبت ناقص يعدي كأنه نجاح."""
    try:
        ch = (payload.get("choices") or [{}])[0]
        fr = str(ch.get("finish_reason") or "").lower()
        if fr in ("length", "max_tokens"):
            return True
        cand = (payload.get("candidates") or [{}])[0]
        return str(cand.get("finishReason") or "").upper() in ("MAX_TOKENS", "LENGTH")
    except Exception:
        return False


# V4.78 (بند ٦٠): Structured Outputs الصارمة على groq — constrained decoding بيضمن JSON صالح
# دايماً (مفيش JSON ناقص ولا 400 «Failed to validate JSON»). كل الحقول required وadditionalProperties=false.
GROQ_STRICT_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "hekaya_payload",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["json"],
            "properties": {"json": {"type": "string"}},
        },
    },
}


def _groq_strict_enabled() -> tuple[bool, str]:
    """V4.78 (بند ٧٤): هل الـstrict مفعّل؟ وليه لأ لو مقفول. بيتطبع مع كل نداء بلا استثناء."""
    try:
        if str(os.environ.get("GROQ_STRICT_OFF", "")).strip() in ("1", "true", "yes"):
            return False, "GROQ_STRICT_OFF في البيئة"
        if not isinstance(GROQ_STRICT_RESPONSE_FORMAT.get("json_schema"), dict):
            return False, "السكيما مش معرّفة"
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {str(exc)[:80]}"


# V4.78 (بند ٨٠): groq بيرفض أي object من غير `additionalProperties:false` و`required` كامل —
# فالسكيما الواسعة بقت object مسطّح: title + scenes كنصوص، والكود بيحوّلها للهيكل الكامل.
# وده كمان بيقلّل حجم الطلب على الموديلات الصغيرة (بند ٤: نص عادي مش JSON كبير).
# V4.78 (بند ٩٢): سكيما الحد الأدنى — حقل واحد بس `scenes` (مصفوفة نصوص). العنوان والخطاف
# والهاشتاجات كلهم بيتولّدوا في الكود، فالموديل مالوش أي سبب يطلّع JSON مكسور.
GROQ_WIDE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["scenes"],
    "properties": {"scenes": {"type": "array", "items": {"type": "string"}}},
}


def salvage_scenes_from_raw(raw_text: str) -> list:
    """V4.78 (بند ٩٢): استخراج مشاهد من رد مكسور بالـregex قبل ما نعتبره فشل."""
    try:
        text = str(raw_text or "")
        if not text.strip():
            return []
        # (١) مصفوفة JSON سليمة جوه الرد
        # رد مقطوع: مفيش قوس إغلاق — بناخد اللي بعد "[ ونستخرج النصوص منه.
        m_open = re.search(r'"scenes"\s*:\s*\[(.*)$', text, re.S)
        if m_open and not re.search(r'"scenes"\s*:\s*\[.*?\]', text, re.S):
            _quoted = re.findall(r'"((?:[^"\\]|\\.){6,})"', m_open.group(1))
            _out = [q.replace('\\"', '"').strip() for q in _quoted if q.strip()]
            if _out:
                return _out
        m = re.search(r'"scenes"\s*:\s*\[(.*?)\]', text, re.S)
        if m:
            try:
                arr = json.loads("[" + m.group(1) + "]")
                out = [str(x).strip() for x in arr if str(x).strip()]
                if out:
                    return out
            except Exception:  # noqa: BLE001
                pass
            # (٢) نصوص بين علامتي تنصيص جوه المصفوفة
            parts = re.findall(r'"((?:[^"\\]|\\.){6,})"', m.group(1))
            out = [p.replace('\\"', '"').strip() for p in parts if p.strip()]
            if out:
                return out
        # (٣) أسطر مرقّمة "1. نص" أو "- نص"
        lines = []
        for ln in text.splitlines():
            mm = re.match(r"^\s*(?:[-*•]|\d+[.)-])\s*(.{6,})$", ln)
            if mm:
                lines.append(mm.group(1).strip().strip('",'))
        return lines[:12]
    except Exception:  # noqa: BLE001
        return []


def schema_objects_are_strict(schema) -> tuple[bool, str]:
    """V4.78 (بند ٨٠): كل object في السكيما لازم additionalProperties=false وrequired = كل الخصائص."""
    try:
        if isinstance(schema, list):
            for it in schema:
                ok, why = schema_objects_are_strict(it)
                if not ok:
                    return False, why
            return True, ""
        if not isinstance(schema, dict):
            return True, ""
        if schema.get("type") == "object" or "properties" in schema:
            if schema.get("additionalProperties") is not False:
                return False, "object من غير additionalProperties:false"
            props = set((schema.get("properties") or {}).keys())
            req = set(schema.get("required") or [])
            if props != req:
                return False, f"required ناقص: {sorted(props - req)}"
        for _prop in (schema.get("properties") or {}).values():
            ok, why = schema_objects_are_strict(_prop)
            if not ok:
                return False, why
        for key in ("items", "anyOf", "oneOf", "allOf", "$defs", "definitions"):
            if key in schema:
                ok, why = schema_objects_are_strict(schema[key])
                if not ok:
                    return False, why
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {str(exc)[:60]}"


def _split_longest_scene(scenes: list) -> tuple:
    """V4.78 (بند ٩٨): قسمة أطول مشهد لجزئين عند أقرب فاصل (جملة، وإلا كلمة في النص).

    بترجّع (المشاهد الجديدة، عدد القسمات). لو مفيش مشهد ينفع يتقسم بترجّع (نفس القائمة، 0).
    """
    try:
        items = [dict(sc) if isinstance(sc, dict) else {"narration": str(sc)} for sc in (scenes or [])]
        if not items:
            return list(scenes or []), 0
        # أطول مشهد ينفع يتقسم (مش الأطول بالضرورة — ممكن يكون قصير أوي).
        _order = sorted(range(len(items)),
                        key=lambda i: len(str(items[i].get("narration") or "").split()), reverse=True)
        _idx = -1
        for _i in _order:
            if len(str(items[_i].get("narration") or "").split()) >= 4:
                _idx = _i
                break
        if _idx < 0:
            return items, 0
        _src = str(items[_idx].get("narration") or "").strip()
        _words = _src.split()
        # أقرب فاصل جملة لنص الطريق، وإلا نص الكلمات
        _mid = len(_src) // 2
        _cuts = [m.start() + 1 for m in re.finditer(r"[.!؟،؛:]\s", _src)]
        if _cuts:
            _cut = min(_cuts, key=lambda c: abs(c - _mid))
            _left, _right = _src[:_cut].strip(), _src[_cut:].strip()
        else:
            _half = len(_words) // 2
            _left, _right = " ".join(_words[:_half]), " ".join(_words[_half:])
        if not _left or not _right:
            return items, 0
        _tts = str(items[_idx].get("narration_tts") or _src).strip()
        _tw = _tts.split()
        _tts_l, _tts_r = (" ".join(_tw[:max(1, len(_tw) // 2)]), " ".join(_tw[max(1, len(_tw) // 2):])) \
            if len(_tw) >= 4 else (_left, _right)
        _first = dict(items[_idx]); _first["narration"] = _left; _first["narration_tts"] = _tts_l
        _second = dict(items[_idx]); _second["narration"] = _right; _second["narration_tts"] = _tts_r
        out = items[:_idx] + [_first, _second] + items[_idx + 1:]
        return out, 1
    except Exception:  # noqa: BLE001
        return list(scenes or []), 0


def _normalize_wide_payload(raw):
    """V4.78 (بند ٨٠): رد السكيما الواسعة (نصوص فقط) بيتحوّل لهيكل المشاهد الكامل هنا في الكود."""
    try:
        if not isinstance(raw, dict):
            return raw
        scenes = raw.get("scenes")
        if not isinstance(scenes, list) or not scenes:
            return raw
        title = str(raw.get("title") or "").strip()
        _fam = str(raw.get("visual_family") or "documentary detail still").strip()
        _filled = 0
        if all(isinstance(sc, str) for sc in scenes):
            _lines = [sc.strip() for sc in scenes if str(sc).strip()]
            if not _lines:
                return raw
            # V4.78 (بند ١٥٧): الاستعلام من معنى الجملة — ممنوع قالب فيه رقم المشهد.
            _scenes_out = []
            _prev_q = ""
            _same_run = 0
            for _i, ln in enumerate(_lines):
                _q = scene_query_from_narration(ln, _fam, previous_query=_prev_q)
                # V5.12 (بند ٢٩٣): ممنوع نفس الكادر ٣ مشاهد ورا بعض — الريل كله بيبقى لقطة واحدة.
                if _q and _q == _prev_q:
                    _same_run += 1
                else:
                    _same_run = 0
                if _same_run >= 2:
                    _q2 = scene_query_from_narration(ln, _fam)
                    if _q2 and _q2 != _q:
                        print(f"STOCK_QUERY_VARIED: scene={_i + 1} was={_q!r} now={_q2!r}", flush=True)
                        _q = _q2
                        _same_run = 0
                _prev_q = _q or _prev_q
                _scenes_out.append({"narration": ln, "narration_tts": ln,
                                    "stock_query": _q, "mood": "deep", "sfx": "none"})
        elif all(isinstance(sc, dict) for sc in scenes):
            # V4.78 (بند ٨٣): الطلب بقى صغير (narration + narration_tts بس) — الباقي بيتكمّل هنا.
            _scenes_out = []
            _prev_q = ""
            for _i, sc in enumerate(scenes):
                _sc = dict(sc)
                _nar = str(_sc.get("narration") or "").strip()
                if not str(_sc.get("narration_tts") or "").strip():
                    _sc["narration_tts"] = _nar
                    _filled += 1
                # V5.28 (بند ٣٤٢): كويري الموديل بيتقبل لو صالح (٢–٤ كلمات ملموسة، بلا أرقام/
                # scene)، وإلا النظام بيبنيه من القاموس. ده بيخلي الفوتيج يتبع معنى الجملة.
                _model_q = str(_sc.get("stock_query") or "").strip()
                if _model_q and _is_valid_stock_query(_model_q):
                    if _model_q != str(_sc.get("stock_query") or ""):
                        _sc["stock_query"] = _model_q.lower()
                    print(f"STOCK_QUERY_FROM_MODEL: scene={_i + 1} query={_model_q!r}", flush=True)
                else:
                    if _model_q:
                        print(f"STOCK_QUERY_REJECTED: scene={_i + 1} query={_model_q[:40]!r}", flush=True)
                    _sc["stock_query"] = scene_query_from_narration(_nar, _fam, previous_query=_prev_q,
                                                                    avoid=_prev_q)
                _prev_q = str(_sc.get("stock_query") or "") or _prev_q
                _sc.setdefault("mood", "deep")
                _sc.setdefault("sfx", "none")
                _scenes_out.append(_sc)
            _lines = [str(_sc.get("narration") or "").strip() for _sc in _scenes_out]
        else:
            return raw
        out = dict(raw)
        out["scenes"] = _scenes_out
        out.setdefault("title", title)
        out.setdefault("cover_hook", title[:40])
        out.setdefault("hook_candidates", [title] if title else [])
        out.setdefault("core_concept", title)
        out.setdefault("source_reference", "")
        out.setdefault("visual_family", "documentary detail still")
        out.setdefault("cover_subtitle", "")
        out.setdefault("caption_idea", title)
        out.setdefault("caption_evidence", "")
        out.setdefault("caption_application", "")
        out.setdefault("closing_question", _lines[-1])
        out.setdefault("search_phrase", title)
        out.setdefault("hashtags", [])
        print(f"GROQ_WIDE_SCHEMA_UPGRADED: scenes={len(_lines)} filled={_filled} (الطلب الصغير → هيكل كامل في الكود)",
              flush=True)
        print(f"SCENE_FIELDS_DERIVED: count={len(out['scenes'])}", flush=True)
        return out
    except Exception:  # noqa: BLE001
        return raw


_GROQ_SCHEMA_MODE: dict = {"mode": "strict"}


def _groq_response_format(strict_on: bool) -> dict:
    """V4.78 (بند ٧٨): strict ⇒ سكيما صارمة، wide ⇒ سكيما أوسع (json كـobject)، وإلا json_object."""
    mode = str(_GROQ_SCHEMA_MODE.get("mode") or "strict")
    if not strict_on:
        return {"type": "json_object"}
    # V4.78 (بند ٩٥): strict عند groq مش بيفرض السكيما فعلاً مع gpt-oss (400 على كل محاولة)،
    # فبقى json_object عادي + تعليمة صريحة في البرومبت: أعد {"scenes": ["..."]} بس.
    if mode == "wide":
        print("LLM_MINIMAL_SCHEMA: fields=scenes count=1 mode=json_object", flush=True)
        return {"type": "json_object"}
    if mode == "json_object":
        print("LLM_MINIMAL_SCHEMA: fields=scenes count=1 mode=json_object", flush=True)
        return {"type": "json_object"}
    return GROQ_STRICT_RESPONSE_FORMAT


# V4.78 (بند ٩٥): التعليمة اللي بتخلي الموديل يرجّع مصفوفة نصوص بس.
GROQ_MINIMAL_ASK = ('\n\nأعد JSON صالحاً فقط بالشكل ده بالحرف: {"scenes": ["جملة المشهد الأولى", '
                    '"جملة المشهد الثانية"]} — ممنوع أي حقل تاني (مفيش title ولا hook ولا hashtags).')


def _call_groq(prompt: str, temperature: float = 0.78, deadline_mono: float | None = None) -> tuple[dict | None, str]:
    if not GROQ_API_KEY:
        print("GROQ_STRICT_SCHEMA_DISABLED: reason=GROQ_API_KEY غير مضبوط", flush=True)
        return None, "skipped"
    _strict_on, _strict_why = _groq_strict_enabled()
    _strict_fallback_used = False
    # V4.78 (بند ٩٥): البداية json_object — strict اتقفل مع gpt-oss.
    _GROQ_SCHEMA_MODE["mode"] = "json_object"
    if not _strict_on:
        print(f"GROQ_STRICT_SCHEMA_DISABLED: reason={_strict_why}", flush=True)
    last_kind = "provider_error"
    # V4.72 (بند ٥): الطلب بيتقطع لسقف Groq قبل الإرسال، ولو رجع 413 بيتقطع أكتر ويتعاد مرة واحدة بس.
    _cap = provider_input_char_cap("groq")
    _prompt_g = trim_prompt_for_provider(prompt, "groq", cap_chars=_cap)
    if len(_prompt_g) != len(str(prompt or "")):
        print(f"LLM_PROMPT_TRIMMED: groq {len(str(prompt or ''))}→{len(_prompt_g)} حرف (سقف {_cap})", flush=True)
    _shrunk_once = False
    # V4.78 (بند ٣١): max_tokens محسوب على TPM المزوّد مش 8192 دايماً
    _out_g = _out_tokens_for("groq", len(_prompt_g))
    for model in resolve_groq_models():
        # V4.78 (بند ٧٤): السطر بيتطبع مع **كل** نداء groq قبل الطلب نفسه — مش بعد نجاح التحليل.
        print(f"GROQ_STRICT_SCHEMA: model={model} strict={'true' if _strict_on else 'false'}", flush=True)
        # V4.78 (بند ٧٨): 3 محاولات = strict ⇒ سكيما أوسع ⇒ json_object (سلم الهبوط).
        for attempt in range(3):
            try:
                to_s = _remaining_timeout(deadline_mono, LLM_PER_CALL_TIMEOUT_SEC)
                # V4.78 (بند ٨١): موديلات التفكير (gpt-oss) بتاكل الميزانية في التفكير فترجّع
                # failed_generation فاضية. reasoning_effort=low + سقف completion أعلى بيفضّوا مخرج.
                _is_reasoning = "gpt-oss" in str(model).lower()
                if (_GROQ_SCHEMA_MODE.get("mode") in ("wide", "json_object")
                        and "scenes" in str(_prompt_g)):
                    # التعليمة بتتضاف **قبل** السقف: البرومبت لازم يفضل جوه cap المزوّد.
                    _prompt_g = trim_prompt_for_provider(_prompt_g + GROQ_MINIMAL_ASK, "groq", cap_chars=_cap)
                _gp = {"model": model, "messages": [{"role": "user", "content": _prompt_g}],
                       "temperature": temperature,
                       "response_format": _groq_response_format(_strict_on), "max_tokens": _out_g}
                if _is_reasoning:
                    _gp["reasoning_effort"] = "low"
                    _gp["max_completion_tokens"] = max(16384, int(_out_g))
                print(f"GROQ_REQUEST: model={model} reasoning_effort={_gp.get('reasoning_effort', 'none')} "
                      f"max_completion_tokens={_gp.get('max_completion_tokens', _out_g)} "
                      f"prompt_chars={len(_prompt_g)} mode={_GROQ_SCHEMA_MODE.get('mode')}", flush=True)
                r = _post_with_retry(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                    payload=_gp,
                    timeout=to_s,
                )
                if is_request_too_large(getattr(r, "status_code", 0), getattr(r, "text", "")):
                    _LAST_PROVIDER_DETAIL["groq"] = f"HTTP {r.status_code} request_too_large"
                    if not _shrunk_once:
                        _shrunk_once = True
                        # V4.78 (بند ٣١): 413 عند Groq = ميزانية TPM، فالبرومبت وmax_tokens بيتصغّروا **مع بعض**
                        _old_cap, _old_out = _cap, _out_g
                        _cap = max(1200, int(_cap * 0.5))
                        _out_g = max(int(getattr(_cfgmod, "LLM_OUTPUT_TOKENS_MIN", 1024)), int(_out_g * 0.5))
                        _prompt_g = trim_prompt_for_provider(prompt, "groq", cap_chars=_cap)
                        print(f"LLM_REQUEST_TOO_LARGE_RETRY: groq prompt {_old_cap}→{_cap} حرف، "
                              f"max_tokens {_old_out}→{_out_g}", flush=True)
                        try:
                            append_audit_log({"action": "llm_request_too_large_retry",
                                              "provider": "groq", "old_cap_chars": _old_cap,
                                              "new_cap_chars": _cap, "old_max_tokens": _old_out,
                                              "new_max_tokens": _out_g,
                                              "prompt_chars": len(_prompt_g)})
                        except Exception:
                            pass
                        continue
                    last_kind = "request_too_large"
                    break
                if r.status_code == 200:
                    _payload = r.json()
                    if _finish_reason_truncated(_payload):
                        # V4.78 (بند ٧٥): سطر واحد صريح + تسجيل السقف عشان المحاولة اللي بعدها ترفعه.
                        print(f"LLM_OUTPUT_TRUNCATED: provider=groq max_tokens={_out_g} finish=length "
                              f"model={model}", flush=True)
                        log_warning("brain", f"Groq output truncated ({model})",
                                    f"finish_reason={(_payload.get('choices') or [{}])[0].get('finish_reason')} max_tokens={_out_g}")
                        _TRUNCATED_OUT_TOKENS["groq"] = _out_g
                        last_kind = "truncated"
                        continue
                    try:
                        _finish = str((_payload["choices"][0] or {}).get("finish_reason") or "")
                        if _finish == "length":
                            # V4.78 (بند ٧٥): الرد اتقطع بسقف التوكنات — ده مش JSON مكسور،
                            # ده سقف مخرَج. بيتعاد بسقف أعلى/طلب أقصر بدل ما يتحسب فشل نهائي.
                            print(f"LLM_OUTPUT_TRUNCATED: provider=groq max_tokens={_out_g} finish=length "
                                  f"model={model}", flush=True)
                            _LAST_PROVIDER_DETAIL["groq"] = "finish_reason=length output_truncated"
                            last_kind = "truncated"
                            _TRUNCATED_OUT_TOKENS["groq"] = _out_g
                            break
                        _parsed_g = extract_json(_payload["choices"][0]["message"]["content"])
                        # V4.78 (بند ٦٠): الـstrict بيفرض غلاف {"json": "<payload>"} — بنفكّه ونرجّع الحمولة.
                        if isinstance(_parsed_g, dict) and set(_parsed_g) == {"json"} and isinstance(_parsed_g.get("json"), str):
                            _parsed_g = extract_json(_parsed_g["json"])
                        return _normalize_wide_payload(_parsed_g), "none"
                    except Exception as parse_exc:
                        # V4.78 (بند ٩٢): قبل ما نعتبره فشل — نحاول نستخرج المشاهد من الرد الخام.
                        _raw_txt = ""
                        try:
                            _raw_txt = str(((_payload.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                        except Exception:  # noqa: BLE001
                            _raw_txt = ""
                        _salv = salvage_scenes_from_raw(_raw_txt)
                        if _salv:
                            print(f"LLM_RAW_SALVAGE: scenes={len(_salv)} provider=groq model={model}", flush=True)
                            log_warning("brain", f"Groq JSON salvaged ({model})", f"scenes={len(_salv)}")
                            return {"scenes": _salv}, "none"
                        log_warning("brain", f"Groq JSON format error ({model})", parse_exc)
                        last_kind = "format_error"
                        continue
                # V4.74 (بند ٢): groq بيرجّع 400 «Failed to validate JSON» لما الموديل مايلتزمش بـJSON.
                # ده JSON مكسور (format_error) مش عطل مزوّد — بيتعالج بإعادة «JSON بس» في الطبقة العليا.
                if r.status_code == 400 and "validate json" in str(r.text or "").lower():
                    # V4.78 (بند ٧٨): جسم الرد كامل (من غير تنقية) عشان نعرف السكيما هي السبب ولا الـgeneration.
                    _log_error_body("groq", 400, str(r.text or ""))
                    # V4.78 (بند ٨١): failed_generation فاضية = الموديل مالوش أي مخرج (التفكير استهلك الميزانية)،
                    # ودي حالة مختلفة عن رفض السكيما — بنفرّقها بسطر صريح.
                    try:
                        _eb = json.loads(str(r.text or "") or "{}")
                        _eg = (_eb.get("error") or {}).get("failed_generation", _eb.get("failed_generation"))
                        if isinstance(_eg, str) and not _eg.strip():
                            print(f"LLM_EMPTY_GENERATION: provider=groq model={model} "
                                  f"reasoning_effort={_gp.get('reasoning_effort', 'none')} "
                                  f"max_completion_tokens={_gp.get('max_completion_tokens', _out_g)}", flush=True)
                    except Exception:  # noqa: BLE001
                        pass
                    # V4.78 (بند ٧٨): لو الرفض على السكيما الصارمة، بننزل سكيما أوسع وبعدها json_object
                    # قبل ما نعتبره JSON مكسور — نفس الحدث، مسار علاجي بدل فشل فوري.
                    if _strict_on and str(_GROQ_SCHEMA_MODE.get("mode") or "strict") == "strict":
                        _GROQ_SCHEMA_MODE["mode"] = "wide"
                        print("GROQ_SCHEMA_FALLBACK: mode=wide reason=HTTP 400 «Failed to validate JSON»",
                              flush=True)
                        continue
                    if _strict_on and str(_GROQ_SCHEMA_MODE.get("mode") or "") == "wide":
                        _GROQ_SCHEMA_MODE["mode"] = "json_object"
                        print("GROQ_SCHEMA_FALLBACK: mode=json_object reason=HTTP 400 على السكيما الواسعة",
                              flush=True)
                        continue
                    _LAST_PROVIDER_DETAIL["groq"] = "HTTP 400 JSON غير صالح"
                    last_kind = "format_error"
                    break

                if r.status_code == 400 and _strict_on and str(_GROQ_SCHEMA_MODE.get("mode") or "") == "wide":
                    # V4.78 (بند ٧٨): الرفض على السكيما الواسعة كمان ⇒ آخر خطوة: json_object.
                    _log_error_body("groq", 400, str(r.text or ""))
                    _GROQ_SCHEMA_MODE["mode"] = "json_object"
                    print("GROQ_SCHEMA_FALLBACK: mode=json_object reason=HTTP 400 على السكيما الواسعة", flush=True)
                    continue
                _LAST_PROVIDER_DETAIL["groq"] = f"HTTP {r.status_code} {str(r.text or '')[:120]}".strip()
                if r.status_code == 429:
                    last_kind = "provider_error"
                    break
                if r.status_code in (502, 503):
                    last_kind = "provider_error"
                    time.sleep(min(2 * (attempt + 1), 3))
                    continue
                last_kind = "provider_error"
                break
            except TimeoutError:
                raise
            except Exception as exc:
                log_warning("brain", f"Groq ({model})", exc)
                last_kind = "provider_error"
                break
    return None, last_kind


_GEMINI_MODEL_CHECK_CACHE: dict = {}
_GEMINI_AVAILABLE_PRINTED: dict = {"done": False}

# V4.78 (بند ٨٨): بدائل مرتّبة من الأفضل للأسرع — أول اسم موجود فعلاً في القائمة هو اللي بيتنادى.
# V4.78 (بند ٩٦): ترتيب أسماء gemini — alias دوّار الأول، وبعده أسماء محدّدة.
# التبديل مسموح على 404 بس، وبحد أقصى ٣ أسماء في الدورة.
GEMINI_TRY_MODELS = ("gemini-flash-latest", "gemini-2.5-flash-latest", "gemini-pro-latest")
GEMINI_MAX_MODEL_TRIES = 3
GEMINI_FALLBACK_MODELS = ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-latest",
                          "gemini-pro-latest", "gemini-2.5-flash-lite")


def gemini_available_models() -> list:
    """V4.78 (بند ٨٨): قائمة الموديلات الحقيقية مرة واحدة في العملية (مع سبب الفشل لو فشلت)."""
    if "available" not in _GEMINI_MODEL_CHECK_CACHE:
        try:
            _GEMINI_MODEL_CHECK_CACHE["available"] = list(_fetch_gemini_models() or [])
            # القائمة موثوقة بس لما الفحص نفسه نجح (200) — غير كده «مش معروف» وبنحاول بالاسم المطلوب.
            _GEMINI_MODEL_CHECK_CACHE["fetch_ok"] = (_GEMINI_FETCH_STATUS == "ok")
        except Exception as exc:  # noqa: BLE001
            _GEMINI_MODEL_CHECK_CACHE["available"] = []
            _GEMINI_MODEL_CHECK_CACHE["fetch_ok"] = False
            _GEMINI_MODEL_CHECK_CACHE["error"] = f"{type(exc).__name__}: {str(exc)[:80]}"
    return list(_GEMINI_MODEL_CHECK_CACHE.get("available") or [])


def resolve_gemini_model(model_name: str) -> tuple:
    """V4.78 (بند ٨٨): مطابقة **تامة** للاسم. مش موجود ⇒ بديل من القائمة (GEMINI_MODEL_FALLBACK)،
    ومفيش بدائل ⇒ GEMINI_MODEL_UNAVAILABLE فوراً بدل مهلة ٩٠ ثانية على موديل وهمي.

    بيرجّع (الاسم اللي هيتنادى، الحالة) — الحالة: exact | fallback | unknown | unavailable.
    """
    name = str(model_name or "").strip()
    avail = gemini_available_models()
    if avail and not _GEMINI_AVAILABLE_PRINTED["done"]:
        print(f"GEMINI_AVAILABLE_MODELS: count={len(avail)}", flush=True)
        _GEMINI_AVAILABLE_PRINTED["done"] = True
    if not avail:
        if _GEMINI_MODEL_CHECK_CACHE.get("fetch_ok"):
            print(f"GEMINI_MODEL_UNAVAILABLE: requested={name} available=0", flush=True)
            return None, "unavailable"
        print(f"GEMINI_MODEL_CHECK: model={name} found=unknown available=[] "
              f"error={_GEMINI_MODEL_CHECK_CACHE.get('error', 'قائمة فاضية')}", flush=True)
        return name, "unknown"
    if name in avail:
        print(f"GEMINI_MODEL_CHECK: model={name} found=true", flush=True)
        return name, "exact"
    print(f"GEMINI_MODEL_CHECK: model={name} found=false available={avail[:12]}", flush=True)
    for cand in GEMINI_FALLBACK_MODELS:
        if cand in avail:
            print(f"GEMINI_MODEL_FALLBACK: requested={name} using={cand} reason=not_in_list", flush=True)
            return cand, "fallback"
    print(f"GEMINI_MODEL_FALLBACK: requested={name} using={avail[0]} reason=not_in_list", flush=True)
    return avail[0], "fallback"


def gemini_model_check(model_name: str) -> None:
    """متوافق مع النداء القديم — بيطبع نفس سطور الفحص."""
    resolve_gemini_model(model_name)


_GENERIC_PROVIDER_MODELS_CACHE: dict = {}
# V4.78 (بند ١٠٠): الاختبارات ممنوعة تلمس الشبكة — المزوّدين الجداد (وpollinations بلا مفتاح)
# بيتخطوا في وضع الاختبار، والإنتاج بيفضل شغال.
GENERIC_PROVIDERS_NETWORK = True


def _generic_provider_models(entry: dict) -> list:
    """V4.78 (بند ٩٩): قائمة موديلات المزوّد من الـAPI لو متاح (zai: GET /models)، وإلا من السجل."""
    name = str(entry.get("name") or "")
    configured = [str(m) for m in (entry.get("models") or []) if str(m).strip()]
    if not configured:
        return []
    if name in _GENERIC_PROVIDER_MODELS_CACHE:
        return _GENERIC_PROVIDER_MODELS_CACHE[name]
    chosen = configured
    try:
        base = str(entry.get("base_url") or "").rstrip("/")
        key = str(os.environ.get(str(entry.get("api_key_env") or ""), "") or "").strip()
        if base and key:
            r = HTTP_GET.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=6)
            if getattr(r, "status_code", 0) == 200:
                data = r.json() or {}
                ids = [str(m.get("id")) for m in (data.get("data") or []) if m.get("id")]
                if ids:
                    if name == "zai":
                        # V4.78 (بند ٩٩): اختار موديل flash من القائمة الحقيقية بدل الافتراض.
                        _flash = [i for i in ids if "flash" in i.lower()]
                        _pick = _flash[0] if _flash else ids[0]
                        print(f"ZAI_MODELS: count={len(ids)} chosen={_pick}", flush=True)
                        chosen = [_pick] + [i for i in configured if i in ids and i != _pick]
                    elif name == "nvidia":
                        # V4.78 (بند ١١٦): القايمة العامة مش القايمة اللي حسابنا شايفها.
                        # بنختار أول موديل instruct **من كتالوج الحساب** نفسه، ولو فاضي/403
                        # بنطبع NVIDIA_CATALOG_EMPTY ونسيب nvidia تتخطى بهدوء.
                        _instr = [i for i in ids if re.search(r"(instruct|-it$|chat)", i, re.I)]
                        if _instr:
                            chosen = _instr[:3]
                            print(f"NVIDIA_CATALOG: count={len(ids)} chosen={_instr[0]}", flush=True)
                        else:
                            print(f"NVIDIA_CATALOG_EMPTY: status=200 count={len(ids)} "
                                  "reason=no_instruct_model", flush=True)
                            chosen = []
                    else:
                        chosen = [i for i in configured if i in ids] or configured
            else:
                # V4.78 (بند ١١٦): 403/401/5xx على الكتالوج = مفيش موديلات مؤكدة لحسابنا.
                _st = getattr(r, "status_code", 0)
                if name == "nvidia":
                    print(f"NVIDIA_CATALOG_EMPTY: status={_st} reason=catalog_unavailable", flush=True)
                    chosen = []
    except Exception as exc:  # noqa: BLE001
        if name == "zai":
            print(f"ZAI_MODELS: count=0 chosen={configured[0]} error={type(exc).__name__}", flush=True)
        if name == "nvidia":
            print(f"NVIDIA_CATALOG_EMPTY: status=exception error={type(exc).__name__}", flush=True)
            chosen = []
    _GENERIC_PROVIDER_MODELS_CACHE[name] = chosen
    return chosen


def _call_openai_compatible(entry: dict, prompt: str, temperature: float = 0.78,
                            deadline_mono: float | None = None) -> tuple[dict | None, str]:
    """V4.78 (بند ٩٩): نداء واحد لأي مزوّد متوافق مع OpenAI (cloudflare/nvidia/zai/pollinations).

    json_object دايمًا + تعليمة المشاهد في البرومبت + salvage كطبقة عامة بعد الرد.
    """
    name = str(entry.get("name") or "unknown")
    if not GENERIC_PROVIDERS_NETWORK or _cfgmod.offline_mode():
        print(f"PROVIDER_SKIPPED: name={name} reason=test_offline", flush=True)
        return None, "skipped"
    if not entry or not entry.get("enabled", False):
        print(f"PROVIDER_SKIPPED: name={name} reason=disabled", flush=True)
        return None, "skipped"
    if not provider_credentials_present(entry):
        print(f"PROVIDER_SKIPPED: name={name} reason=no_credentials", flush=True)
        return None, "skipped"
    base = str(entry.get("base_url") or "").rstrip("/")
    try:
        base = base.format(account_id=str(os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")))
    except Exception:  # noqa: BLE001
        pass
    key = str(os.environ.get(str(entry.get("api_key_env") or ""), "") or "").strip()
    models = _generic_provider_models(entry)
    if not models:
        print(f"PROVIDER_SKIPPED: name={name} reason=no_models", flush=True)
        return None, "skipped"
    _cap = provider_input_char_cap(name) if name in getattr(_cfgmod, "LLM_INPUT_TOKEN_LIMITS", {}) else None
    _prompt_g = trim_prompt_for_provider(prompt, name, cap_chars=_cap) if _cap else str(prompt or "")
    if "scenes" in _prompt_g:
        _prompt_g = _prompt_g + GROQ_MINIMAL_ASK
    last_kind = "provider_error"
    for model in models[:2]:
        try:
            to_s = _remaining_timeout(deadline_mono, LLM_PER_CALL_TIMEOUT_SEC)
            _out = _out_tokens_for(name, len(_prompt_g)) if name in getattr(_cfgmod, "LLM_INPUT_TOKEN_LIMITS", {}) else int(getattr(_cfgmod, "LLM_MAX_OUTPUT_TOKENS", 8192))
            print(f"PROVIDER_REQUEST: name={name} model={model} endpoint={base}/chat/completions "
                  f"prompt_chars={len(_prompt_g)} max_tokens={_out}", flush=True)
            r = _post_with_retry(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                payload={"model": model, "messages": [{"role": "user", "content": _prompt_g}],
                         "temperature": temperature, "max_tokens": _out,
                         "response_format": {"type": "json_object"}},
                timeout=to_s, attempts=1,
            )
            if getattr(r, "status_code", 0) == 200:
                payload = r.json()
                try:
                    content = str((((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""))
                except Exception:  # noqa: BLE001
                    content = ""
                try:
                    return extract_json(content), "none"
                except Exception:  # noqa: BLE001
                    _salv = salvage_scenes_from_raw(content)
                    if len(_salv) >= 1:
                        print(f"LLM_RAW_SALVAGE: provider={name} scenes={len(_salv)}", flush=True)
                        return {"scenes": _salv}, "none"
                    last_kind = "format_error"
                    continue
            _body = str(getattr(r, "text", "") or "")
            _log_error_body(name, getattr(r, "status_code", "?"), _body)
            if getattr(r, "status_code", 0) == 404:
                print(f"PROVIDER_HTTP_404: provider={name} model={model} elapsed=0.0s", flush=True)
                continue   # اسم تاني (بحد ٢)
            if getattr(r, "status_code", 0) == 429:
                _LAST_PROVIDER_DETAIL[name] = "HTTP 429 حصة"
                return None, "provider_error"
            # V4.78 (بند ١٠٠): خطأ فلوس/حصة (402 أو billing/quota في الجسم) = مزوّد مش متاح
            # مجاناً ⇒ PROVIDER_SKIPPED بدل فشل عام.
            _low = _body.lower()
            if getattr(r, "status_code", 0) == 402 or "billing" in _low or "insufficient" in _low \
                    or "quota" in _low or "payment" in _low:
                print(f"PROVIDER_SKIPPED: name={name} reason=billing_or_quota", flush=True)
                return None, "skipped"
            if name == "zai" and getattr(r, "status_code", 0) in (400, 401, 403):
                print("ZAI_KEY_TYPE_WRONG: hint=standard_api_key_required", flush=True)
            _LAST_PROVIDER_DETAIL[name] = f"HTTP {getattr(r, 'status_code', '?')} {_body[:120]}".strip()
            last_kind = "provider_error"
            return None, last_kind
        except TimeoutError:
            raise
        except Exception as exc:  # noqa: BLE001
            log_warning("brain", f"{name} ({model})", exc)
            _LAST_PROVIDER_DETAIL[name] = f"{type(exc).__name__}: {str(exc)[:120]}"
            last_kind = "provider_error"
    return None, last_kind


def _call_gemini(prompt: str, temperature: float = 0.78, deadline_mono: float | None = None) -> tuple[dict | None, str]:
    if not GEMINI_API_KEY:
        return None, "skipped"
    models = []
    if PREFERRED_GEMINI_MODEL and PREFERRED_GEMINI_MODEL != "auto":
        models.append(PREFERRED_GEMINI_MODEL)
    for m in resolve_gemini_models():
        if m not in models:
            models.append(m)

    last_kind = "provider_error"
    # V4.78 (بند ٩٦): المطلوب الأول، وبعده أسماء البديل — تبديل الاسم مسموح على 404 بس
    # وبحد أقصى ٣ أسماء في الدورة.
    _candidates: list = []
    for _m in list(models) + list(GEMINI_TRY_MODELS):
        if _m and _m not in _candidates:
            _candidates.append(_m)
    _tried_models: set = set()
    _stop_all = False
    for model_name in _candidates:
        if _stop_all or len(_tried_models) >= GEMINI_MAX_MODEL_TRIES:
            break
        # V4.78 (بند ٨٨): مطابقة تامة + بديل تلقائي + فشل فوري لو مفيش أي بديل (بدل مهلة ٩٠ث).
        _resolved, _mstatus = resolve_gemini_model(model_name)
        if _mstatus == "unavailable":
            last_kind = "provider_error"
            break
        if _resolved and _resolved != model_name:
            model_name = _resolved
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        use_json_mode = not model_name.startswith("gemma")
        print(f"GEMINI_REQUEST: model={model_name} endpoint={url} "
              f"max_tokens={_out_tokens_for('gemini', len(prompt))} prompt_chars={len(prompt)}", flush=True)
        for attempt in range(2):
            cfg = {"temperature": temperature}
            if use_json_mode:
                cfg["responseMimeType"] = "application/json"
            # V4.78 (بند ٧٧): موديلات thinking بتاكل التوكنات في التفكير فترد مقطوعة (MAX_TOKENS)
            # وببطء. بنقفل الـthinking صريح، والسقف بيرتفع من `_out_tokens_for` (8192 كحد أدنى هنا).
            try:
                if "2.5" in str(model_name) or "thinking" in str(model_name).lower():
                    cfg["thinkingConfig"] = {"thinkingBudget": 0}
            except Exception:  # noqa: BLE001
                pass
            try:
                to_s = _remaining_timeout(deadline_mono, LLM_PER_CALL_TIMEOUT_SEC)
                _t0_g = time.monotonic()
                r = _post_with_retry(
                    url,
                    headers={"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"},
                    payload={"contents": [{"parts": [{"text": prompt}]}],
                         "generationConfig": {**cfg, "maxOutputTokens": _out_tokens_for("gemini", len(prompt))}},
                    timeout=to_s,
                    attempts=1,  # الحلقة الداخلية للمزوّد هي المسؤولة عن إعادة المحاولة/تبديل الموديل
                )
                if r.status_code == 200:
                    _gpayload = r.json()
                    # V4.78 (بند ٧٨): أرقام حقيقية لكل نداء — عشان نقيس الموديل قبل أي تبديل.
                    _um = ((_gpayload.get("usageMetadata") or {}) if isinstance(_gpayload, dict) else {})
                    print(f"LLM_TIMING: provider=gemini model={model_name} "
                          f"prompt_tokens={_um.get('promptTokenCount', '?')} "
                          f"output_tokens={_um.get('candidatesTokenCount', '?')} "
                          f"elapsed={round(time.monotonic() - _t0_g, 2)}s "
                          f"max_tokens={_out_tokens_for('gemini', len(prompt))}", flush=True)
                    if _finish_reason_truncated(_gpayload):
                        print(f"LLM_OUTPUT_TRUNCATED: provider=gemini "
                              f"max_tokens={_out_tokens_for('gemini', len(prompt))} finish=length "
                              f"model={model_name}", flush=True)
                        _TRUNCATED_OUT_TOKENS["gemini"] = _out_tokens_for("gemini", len(prompt))
                        # V4.78 (بند ٧٧): المحاولة التانية فعلاً بسقف أعلى (×2 لحد 16384).
                        global _MAX_OUTPUT_TOKENS_OVERRIDE
                        _new_g = int(min(16384, int(_out_tokens_for("gemini", len(prompt))) * 2))
                        if _new_g > int(_out_tokens_for("gemini", len(prompt))):
                            _MAX_OUTPUT_TOKENS_OVERRIDE = _new_g
                            print(f"LLM_OUTPUT_CAP_RAISED: provider=gemini "
                                  f"{_out_tokens_for('gemini', len(prompt))}→{_new_g}", flush=True)
                        log_warning("brain", f"Gemini output truncated ({model_name})",
                                    f"finishReason={(_gpayload.get('candidates') or [{}])[0].get('finishReason')} maxOutputTokens={_out_tokens_for('gemini', len(prompt))}")
                        last_kind = "truncated"
                        continue
                    cands = _gpayload.get("candidates", [])
                    if cands:
                        try:
                            return extract_json(cands[0]["content"]["parts"][0]["text"]), "none"
                        except Exception as parse_exc:
                            log_warning("brain", f"Gemini JSON format error ({model_name})", parse_exc)
                            last_kind = "format_error"
                            continue
                # V4.74 (بند ٢): groq بيرجّع 400 «Failed to validate JSON» لما الموديل مايلتزمش بـJSON.
                # ده **JSON مكسور** (format_error) مش عطل مزوّد — بيتعالج بإعادة «JSON بس» في الطبقة العليا.
                if r.status_code == 400 and "validate json" in str(r.text or "").lower():
                    _LAST_PROVIDER_DETAIL["gemini"] = "HTTP 400 JSON غير صالح"
                    last_kind = "format_error"
                    break
                if r.status_code == 400 and "JSON mode" in r.text and use_json_mode:
                    use_json_mode = False
                    continue
                _LAST_PROVIDER_DETAIL["gemini"] = f"HTTP {r.status_code} {str(r.text or '')[:120]}".strip()
                # V4.93 (بند ٢٤٠): `provider_error` من غير body تخمين مش تشخيص. بنطبع الحالة
                # والجسم الخام لأي رد مش 200، وبنخزّنه في LLM_LAST_BODY للبروب.
                try:
                    _gbody = str(r.text or "")[:300]
                    LLM_LAST_BODY["gemini"] = f"status={r.status_code} body={_gbody}"
                    print(f"GEMINI_HTTP_FAIL: model={model_name} status={r.status_code} "
                          f"elapsed={round(time.monotonic() - _t0_g, 2)}s body={_gbody}", flush=True)
                except Exception:  # noqa: BLE001
                    pass
                if r.status_code == 404:
                    # V4.78 (بند ٩٦): 404 = الاسم مش بينادى على generateContent. صفر انتظار،
                    # وبنعدّي لاسم تاني (بحد ٣ أسماء) بدل ما نسيب الدورة من غير توليد.
                    print(f"PROVIDER_HTTP_404: provider=gemini model={model_name} "
                          f"elapsed={round(time.monotonic() - _t0_g, 2)}s", flush=True)
                    print(f"GEMINI_MODEL_TRIED: model={model_name} status=404 "
                          f"elapsed={round(time.monotonic() - _t0_g, 2)}s", flush=True)
                    _tried_models.add(model_name)
                    break   # الاسم ده مش بينادى — نجرّب الاسم اللي بعده (بحد ٣)
                if r.status_code in (400, 403, 429):
                    last_kind = "provider_error"
                    _stop_all = True
                    return None, last_kind
                if r.status_code in (500, 502, 503):
                    last_kind = "provider_error"
                    time.sleep(min(2 * (attempt + 1), 3))
            except TimeoutError:
                # V4.78 (بند ٨٢): المهلة كمان بتطبع LLM_TIMING بالرقم — مش بس الرد الناجح.
                print(f"LLM_TIMING: provider=gemini model={model_name} prompt_tokens=? output_tokens=? "
                      f"elapsed={round(time.monotonic() - _t0_g, 2)}s "
                      f"max_tokens={_out_tokens_for('gemini', len(prompt))} status=timeout", flush=True)
                raise
            except Exception as exc:
                if "timeout" in type(exc).__name__.lower() or "timed out" in str(exc).lower():
                    print(f"LLM_TIMING: provider=gemini model={model_name} prompt_tokens=? output_tokens=? "
                          f"elapsed={round(time.monotonic() - _t0_g, 2)}s "
                          f"max_tokens={_out_tokens_for('gemini', len(prompt))} status=timeout "
                          f"error={type(exc).__name__}", flush=True)
                log_warning("brain", f"Gemini ({model_name})", exc)
                last_kind = "provider_error"
                break
        # أي فشل غير 404 = مفيش تبديل موديل (بند ٩٦).
        if not _stop_all:
            _stop_all = True
    return None, last_kind


def _call_openrouter(prompt: str, temperature: float = 0.78, deadline_mono: float | None = None) -> tuple[dict | None, str]:
    if not OPENROUTER_API_KEY:
        return None, "skipped"
    last_kind = "provider_error"
    # V4.68 (بند ١): القايمة من core.config ومتحقق منها حياً من https://openrouter.ai/api/v1/models
    # (الموديلين القديمين كانوا 0 نجاح / 5 فشل، فاتشالوا). أي موديل اتقفل من الفحص الدورى بيتشال من السلسلة.
    for model in resolve_openrouter_models():
        try:
            to_s = _remaining_timeout(deadline_mono, LLM_PER_CALL_TIMEOUT_SEC)
            r = _post_with_retry(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json", "HTTP-Referer": "https://hekayax.studio"},
                payload={"model": model, "messages": [{"role": "user", "content": prompt}],
                         "temperature": temperature, "max_tokens": _out_tokens_for("openrouter", len(prompt))},
                timeout=to_s,
            )
            if r.status_code == 200:
                _opayload = r.json()
                if _finish_reason_truncated(_opayload):
                    log_warning("brain", f"OpenRouter output truncated ({model})",
                                f"finish_reason={(_opayload.get('choices') or [{}])[0].get('finish_reason')} max_tokens={_out_tokens_for('openrouter', len(prompt))}")
                    last_kind = "truncated"
                    continue
                try:
                    return extract_json(_opayload["choices"][0]["message"]["content"]), "none"
                except Exception as parse_exc:
                    log_warning("brain", f"OpenRouter JSON format error ({model})", parse_exc)
                    last_kind = "format_error"
                    continue
            _LAST_PROVIDER_DETAIL["openrouter"] = f"HTTP {r.status_code} {str(r.text or '')[:120]}".strip()
            last_kind = "provider_error"
        except TimeoutError:
            raise
        except Exception as exc:
            log_warning("brain", f"OpenRouter ({model})", exc)
            _LAST_PROVIDER_DETAIL["openrouter"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            last_kind = "provider_error"
    return None, last_kind


def _call_cloudflare(prompt: str, temperature: float = 0.78, deadline_mono: float | None = None) -> tuple[dict | None, str]:
    """V4.63: Cloudflare Workers AI (متوافق OpenAI) — آخر السلسلة. مفتاحين: account id + API token."""
    # V4.78 (بند ٨٤): المزوّد جاهز في السجل بس مش مفعّل — التخطي بسطر واضح، مفيش فشل.
    _cf_entry = provider_registry_entry("cloudflare")
    if not (CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN):
        print("PROVIDER_SKIPPED: cloudflare reason=no_credentials", flush=True)
        return None, "skipped"
    if _cf_entry is not None:
        # السجل بيوصّف المزوّد؛ التفعيل الفعلي بمفاتيحه. السطر بيثبت إن الإعداد مقروء من السجل.
        print(f"PROVIDER_CONFIG_VERIFIED: name=cloudflare base_url={str(_cf_entry.get('base_url'))[:70]} "
              f"model={(_cf_entry.get('models') or ['?'])[0]} source=registry", flush=True)
    url = f"https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1/chat/completions"
    last_kind = "provider_error"
    last_detail = ""
    for model in _drop_disabled_models("cloudflare", list(CF_TEXT_MODELS))[:2]:
        try:
            to_s = _remaining_timeout(deadline_mono, CF_CALL_TIMEOUT_SEC)
            r = _post_with_retry(
                url,
                headers={"Authorization": f"Bearer {CLOUDFLARE_API_TOKEN}", "Content-Type": "application/json"},
                payload={"model": model, "messages": [{"role": "user", "content": prompt}],
                         "temperature": temperature, "max_tokens": _out_tokens_for("cloudflare", len(prompt))},
                timeout=to_s,
            )
            if r.status_code == 200:
                _payload = r.json()
                if _finish_reason_truncated(_payload):
                    log_warning("brain", f"Cloudflare output truncated ({model})",
                                f"finish_reason={(_payload.get('choices') or [{}])[0].get('finish_reason')} max_tokens={_out_tokens_for('cloudflare', len(prompt))}")
                    last_kind = "truncated"
                    continue
                try:
                    return extract_json(_payload["choices"][0]["message"]["content"]), "none"
                except Exception as parse_exc:
                    log_warning("brain", f"Cloudflare JSON format error ({model})", parse_exc)
                    last_kind = "format_error"
                    continue
            last_kind = "provider_error"
            last_detail = f"HTTP {r.status_code} {str(r.text or '')[:120]}".strip()
        except TimeoutError:
            raise
        except Exception as exc:
            log_warning("brain", f"Cloudflare ({model})", exc)
            last_kind = "provider_error"
            last_detail = f"{type(exc).__name__}: {str(exc)[:120]}"
    _LAST_PROVIDER_DETAIL["cloudflare"] = last_detail
    return None, last_kind


MAX_CONSECUTIVE_LLM_FAILURES = 4
# V4.58 (بند 2): مين المزوّد اللي أنتج فعلاً (بيتسجل في السجل وبيطبع في لوج الـActions)
LLM_LAST_PROVIDER: dict = {"provider": "", "elapsed_s": 0.0, "at": 0}
# V4.62: ترتيب السلسلة بحسب الواقع — Gemini الأول بسقف 45ث، Groq بعده فوراً (بيرد في ثواني)،
# OpenRouter آخر الحاجة. مفيش «نصيب متساوي» بيستهلك الميزانية كلها ثم يفشل.
PROVIDER_CHAIN = (
    ("gemini", None, 45.0),
    ("groq", None, 15.0),
    ("openrouter", None, 20.0),
    ("cloudflare", None, CF_CALL_TIMEOUT_SEC),
)
LLM_PROVIDER_LABELS = tuple(p[0] for p in PROVIDER_CHAIN)


# ==================== V4.65: ترتيب السلسلة بحسب صحة المزوّدين ====================
# أي مزوّد فشل (أو فحص صحته فشل) بيتأخر لآخر السلسلة لمدة PROVIDER_PENALTY_HOURS، والمزوّد
# الشغال بيتقدم. قبل كده الترتيب كان ثابت، فكل نداء كان بيضيع لحد 45 ثانية على جيميني الواقع
# قبل ما يروح لجروك، والحزمة بتضرب ميزانية الـ180 ثانية وتفشل.
PROVIDER_PENALTY_HOURS = 4.0
# V4.68 (بند ٢): الفشل الدائم (401 / مفتاح مرفوض / صلاحية ناقصة) مش زي الفشل العابر.
# المزوّد ده بيتقفل 24 ساعة لحد ما صاحب الحساب يصلح المفتاح، ومش بياخد ولا ثانية من ميزانية الحزمة.
PERMANENT_FAILURE_HOURS = 24.0
_PERMANENT_FAILURE_MARKERS = (
    "401", "unauthorized", "invalid api key", "invalid_api_key", "api_key_invalid",
    "permission_denied", "invalid authentication",
)


def _is_permanent_failure_detail(detail: str) -> bool:
    low = str(detail or "").lower()
    return any(m in low for m in _PERMANENT_FAILURE_MARKERS)


def _provider_health_path() -> Path:
    # المسار بيتقرأ وقت النداء من _cfgmod (مش وقت الاستيراد) عشان العزل في الاختبارات يشتغل.
    return Path(_cfgmod.MEMORY_DIR) / "provider_health.json"


def _read_provider_health() -> dict:
    try:
        data = json.loads(_provider_health_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _llm_soft_fail_mode() -> bool:
    """V4.78 (بند ٩٧): فشل الطلب بيتحوّل لإعادة طابور بدل استثناء يقتل الرن.

    بيغطي الأونلاين الجاف والاختبار المحلي (وأي وضع إنتاج: الحزمة ترجع للطابور).
    """
    try:
        if str(os.environ.get("HEKAYAX_SOFT_LLM_FAIL", "")).strip().lower() in ("1", "true", "yes"):
            return True
        if _cfgmod.offline_mode():
            return True
        return True
    except Exception:  # noqa: BLE001
        return True


def _health_day() -> str:
    """V4.78 (بند ٨٧): يوم العلامة — العلامة من إمبارح ممنوع تأثر على النهاردة.
    V5.29 (بند ٥١٨): اليوم بقى **القاهري** مش يوم الـrunner (UTC) — علامة 429 كانت
    بتتصفّر ٢/٣ الفجر بتوقيت القاهرة فحصة «اليوم» تتحسب غلط على حدود اليوم.
    """
    try:
        return _cfgmod.now_cairo().date().isoformat()
    except Exception:  # noqa: BLE001
        return time.strftime("%Y-%m-%d")


def hours_until_midnight() -> float:
    """V4.78 (بند ٨٧): كام ساعة فاضلة لآخر اليوم (لعلامة حصة 429 اللي بتتصفّر ٠٠:٠٠)."""
    try:
        # V5.29 (بند ٥١٨): الوقت المتبقي لآخر اليوم **القاهري** — مش ساعة الـrunner.
        _cairo = _cfgmod.now_cairo()
        _end = _cairo.replace(hour=23, minute=59, second=59, microsecond=0)
        return max(0.05, (_end - _cairo).total_seconds() / 3600.0)
    except Exception:  # noqa: BLE001
        return 1.0


def mark_provider_degraded(provider: str, hours: float = PROVIDER_PENALTY_HOURS, reason: str = "",
                           kind: str = "degraded") -> dict:
    """تأخير مزوّد لآخر السلسلة لمدة ساعات — بيتنادى عند أي فشل نداء أو فشل فحص صحة.

    V4.68: `kind="permanent"` معناه فشل دائم (401) — المزوّد بيتقفل 24 ساعة ومش بياخد من الميزانية.
    """
    name = str(provider or "").strip()
    if not name:
        return {}
    data = _read_provider_health()
    now = time.time()
    entry = {"until": now + max(0.0, float(hours)) * 3600.0, "reason": str(reason)[:200],
             "at": int(now), "kind": str(kind or "degraded"), "date": _health_day()}
    if str(kind or "") == "permanent":
        # V4.72 (بند ٢): بنربط القفل الدائم ببصمة المفتاح اللي فشل.
        entry["key_fp"] = provider_key_fingerprint(name)
    data[name] = entry
    data = {k: v for k, v in data.items()
            if isinstance(v, dict) and float(v.get("until") or 0) > now}
    try:
        _provider_health_path().parent.mkdir(parents=True, exist_ok=True)
        _provider_health_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return entry


def provider_penalty_active(provider: str) -> bool:
    """V4.78 (بند ٨٧): العلامة مربوطة بيومها — علامة إمبارح مش بتأثر على النهاردة."""
    entry = _read_provider_health().get(str(provider or ""))
    try:
        if not entry or float(entry.get("until") or 0) <= time.time():
            return False
        _d = str(entry.get("date") or "")
        if _d and _d != _health_day():
            return False
        return True
    except Exception:
        return False


def mark_provider_quota_exhausted(provider: str, reason: str = "") -> dict:
    """V4.78 (بند ٨٧): 429 حصة ⇒ المزوّد مستنفد لليوم ده بس (بيتصفّر ٠٠:٠٠)."""
    return mark_provider_degraded(provider, hours=hours_until_midnight(),
                                  reason=reason or "429 حصة", kind="quota")


def provider_quota_exhausted_today(provider: str) -> bool:
    entry = _read_provider_health().get(str(provider or ""))
    try:
        return (bool(entry) and str(entry.get("kind") or "") == "quota"
                and str(entry.get("date") or "") == _health_day())
    except Exception:
        return False


def providers_force_enabled() -> bool:
    """V4.78 (بند ٨٧): --force-providers / HEKAYAX_FORCE_PROVIDERS يتجاهل أي علامة."""
    try:
        if bool(globals().get("FORCE_PROVIDERS", False)):
            return True
        return str(os.environ.get("HEKAYAX_FORCE_PROVIDERS", "")).strip().lower() in ("1", "true", "yes")
    except Exception:
        return False


# V4.78 (بند ٨٧): --force-providers في مود local_test بيشغّلها.
FORCE_PROVIDERS = False

_PROVIDER_KEY_ENVS = {
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
}


def provider_key_fingerprint(provider: str) -> str:
    """V4.72 (بند ٢): بصمة قصيرة لمفتاح المزوّد الحالي — عشان نعرف لو المفتاح اتغيّر بعد قفل 401."""
    env_name = _PROVIDER_KEY_ENVS.get(str(provider or ""), "")
    if not env_name:
        return ""
    key = str(getattr(_cfgmod, env_name, "") or "").strip()
    if not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def provider_permanently_failed(provider: str) -> bool:
    """V4.68/V4.72: هل المزوّد مقفول نهائياً (401/مفتاح مرفوض)؟ بيتفتح تلقائياً لو المفتاح اتغيّر.

    V4.72 (بند ٢): القفل الدائم مربوط ببصمة المفتاح اللي فشل. مفتاح جديد = محاولة جديدة فوراً
    (بدون انتظار الـ24 ساعة)، ونفس المفتاح = ممنوع أي محاولة تانية خالص.
    """
    name = str(provider or "")
    entry = _read_provider_health().get(name)
    if not entry or str(entry.get("kind") or "") != "permanent":
        return False
    try:
        if float(entry.get("until") or 0) <= time.time():
            return False
    except Exception:
        return False
    stored_fp = str(entry.get("key_fp") or "")
    current_fp = provider_key_fingerprint(name)
    if stored_fp and current_fp and stored_fp != current_fp:
        # المفتاح اتغيّر — القفل القديم مالوش معنى، بنرفعه ونحاول من جديد.
        try:
            data = _read_provider_health()
            data.pop(name, None)
            _provider_health_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            append_audit_log({"action": "provider_unlocked_after_key_change", "provider": name})
        except Exception:
            pass
        return False
    return True


def order_chain_by_health(chain: list[str]) -> list[str]:
    """الشغال الأول، والواقع آخر السلسلة (الترتيب النسبي جوّه كل مجموعة زي ما هو)."""
    healthy = [p for p in chain if not provider_penalty_active(p)]
    degraded = [p for p in chain if provider_penalty_active(p)]
    return healthy + degraded


def provider_has_usable_models(provider: str) -> bool:
    """V4.68 (بند ١): لو كل موديلات المزوّد اتقفلت من الفحص الدورى، المزوّد بيتشال من السلسلة خالص.

    OpenRouter بس اللي بيتطبّق عليه دلوقتي (قايمة الموديلات المجانية بتتغيّر باستمرار).
    لو الفحص نفسه مش متاح، بنفترض إن فيه موديل شغال (fail-open) عشان مفيش تعطيل بلا دليل.
    """
    name = str(provider or "").strip()
    if name != "openrouter":
        return True
    try:
        from core.model_health import disabled_models

        dead = set(disabled_models("openrouter") or [])
    except Exception:
        return True
    if not dead:
        return True
    return any(m not in dead for m in OPENROUTER_TEXT_MODELS)


def _provider_chain(task: str = "") -> tuple:
    """السلسلة مربوطة بالدوال وقت النداء (مش وقت التعريف) عشان الاختبارات تقدر تستبدلها.

    V4.65: الترتيب بقى من `provider_chain_for_task` (الـrouting الحقيقي بدل الكود الميت) وبعده
    بيتحرك بحسب صحة المزوّدين.
    """
    # V4.76 (بند ٣): سقوف كل مزوّد من الإعداد — gemini كان 45ث والسقف ده لوحده كان بياكل تلت
    # ميزانية الحزمة (نداء 44.9ث في تشغيل 26 ديسمبر). دلوقتي 12ث افتراضياً وقابل للتغيير من env.
    # V4.78 (بند ٩٩): المزوّدين المتوافقين مع OpenAI (cloudflare/nvidia/zai/pollinations) كلهم
    # بيدخلوا من دالة واحدة `_call_openai_compatible`، والترتيب من `LLM_PROVIDER_ORDER`.
    def _generic(name: str):
        def _fn(prompt, temperature=0.78, deadline_mono=None):
            return _call_openai_compatible(provider_registry_entry(name) or {}, prompt,
                                           temperature=temperature, deadline_mono=deadline_mono)
        return _fn

    _generic_timeout = float(getattr(_cfgmod, "LLM_PROVIDER_SLICE_LATER_SEC", 90.0))
    base = (
        ("groq", _call_groq, float(_cfgmod.LLM_GROQ_CALL_TIMEOUT_SEC)),
        ("zai", _generic("zai"), _generic_timeout),
        ("cloudflare", _generic("cloudflare"), _generic_timeout),
        ("nvidia", _generic("nvidia"), _generic_timeout),
        ("gemini", _call_gemini, float(_cfgmod.LLM_GEMINI_CALL_TIMEOUT_SEC)),
        ("openrouter", _call_openrouter, float(_cfgmod.LLM_OPENROUTER_CALL_TIMEOUT_SEC)),
        ("pollinations", _generic("pollinations"), _generic_timeout),
    )
    by_name = {p[0]: p for p in base}
    routed = provider_chain_for_task(task) if task else list(_cfgmod.FIXED_PROVIDER_CHAIN)
    order = order_chain_by_health(routed)
    chain = tuple(by_name[n] for n in order if n in by_name)
    missing = tuple(p for p in base if p[0] not in {c[0] for c in chain})
    full = chain + missing
    # V4.78 (بند ٩٩): الترتيب المعتمد من الإعداد هو الحاكم — routing الصحة بيأثر بس على منع
    # المزوّدين الواقعين (بيتحركوا لآخر السلسلة بعدين).
    _rank = {n: i for i, n in enumerate(getattr(_cfgmod, "LLM_PROVIDER_ORDER", []))}
    # الـrouting الخاص بالمهمة بياخد الأولوية، والباقي بالترتيب المعتمد (بند ٩٩).
    full = tuple(sorted(full, key=lambda p: _rank.get(p[0], 99)))
    # V4.68 (بند ١): مزوّد بلا أي موديل شغال بيتشال من السلسلة (طول ما فيه مزوّد تاني).
    alive = tuple(p for p in full if provider_has_usable_models(p[0]))
    # V4.85 (بند ٢١٨): ترتيب ديناميكي على أساس **الحصة المتبقية**: المزوّد اللي استهلك أكتر من
    # ٨٠٪ من حصته اليومية بيتأخر بعد اللي لسه عنده مساحة (مع الحفاظ على الترتيب المعتمد بينهم).
    try:
        _base = alive or full
        _low, _high = [], []
        for _p in _base:
            _pct = provider_quota_remaining_pct(_p[0])
            print(f"LLM_PROVIDER_QUOTA: name={_p[0]} used={provider_quota_used(_p[0])} "
                  f"cap={provider_daily_cap(_p[0])} pct={round(_pct, 1)}", flush=True)
            (_low if _pct < LLM_QUOTA_LOW_PCT else _high).append(_p)
        if _low and _high:
            print(f"LLM_PROVIDER_ORDER_QUOTA: بداية={_high[0][0]} (حصة متاحة) — "
                  f"مؤجّل={','.join(p[0] for p in _low)}", flush=True)
            alive = tuple(_high + _low)
    except Exception as _ord_exc:  # noqa: BLE001 - الترتيب مش حرج
        log_warning("brain", "provider_quota_order_failed", _ord_exc)
    # V4.83 (بند ١٩٥): سطر جهوزية لكل مزوّد — الترتيب مابيفيدش لو المفتاح ناقص في الـsecrets،
    # وساعتها "أكبر حوض" مش موجود أصلاً. بنطبع وجود المفتاح بس، ممنوع نطبع المفتاح نفسه.
    try:
        for _p in (alive or full):
            _entry = provider_registry_entry(_p[0]) or {}
            # V4.85 (بند ٢١٩): جيميني مش في سجل المتوافقين مع OpenAI، فكان بيطلع
            # `no-key-needed` وهو محتاج مفتاح — تصنيف مضلّل في اللوج.
            _key_env = str(_entry.get("api_key_env") or ("GEMINI_API_KEY" if _p[0] == "gemini" else ""))
            if not _key_env:
                _ready = "no-key-needed"
            else:
                _have = bool(str(os.environ.get(_key_env, "")).strip())
                if _have and _entry.get("extra_env"):
                    _have = all(bool(str(os.environ.get(_e, "")).strip()) for _e in _entry["extra_env"])
                _ready = "yes" if _have else "no"
            print(f"LLM_PROVIDER_READY: name={_p[0]} key={_ready}", flush=True)
    except Exception as _ready_exc:  # noqa: BLE001 - سطر لوج مش حرج
        log_warning("brain", "provider_ready_line_failed", _ready_exc)
    return alive or full
# V4.62: سبب فشل كل مزوّد في آخر نداء — بيتطبع في لوج الـActions وبيتبعت في رسالة الفشل للمالك.
LLM_LAST_FAILURES: list[dict] = []
# V4.78 (بند ١٢٥): جسم آخر رد فاشل لكل مزوّد — عشان provider_check يقول السبب الحقيقي
# (موديل مش موجود / مفتاح غلط / حصة / rate limit) بدل kind=provider_error المبهم.
LLM_LAST_BODY: dict = {}


def _log_error_body(provider: str, status, body: str) -> None:
    # V5.28 (بند ٣٤٥): جسم رد المزوّد بيطبع خام وكان ممكن يشيل مفتاح أو توكن. التنقية قبل أي طبع.
    try:
        _txt = _cfgmod.redact_secrets(str(body or ""))[:800]
    except Exception:  # noqa: BLE001
        _txt = "[REDACTED]"
    try:
        LLM_LAST_BODY[str(provider)] = f"status={status} body={_txt}"
    except Exception:  # noqa: BLE001
        pass
    print(f"LLM_ERROR_BODY: provider={provider} status={status} body={_txt}", flush=True)
_PROVIDER_FAILURE_HINTS = {
    "skipped": "المفتاح مش مضبوط في بيئة التشغيل",
    "provider_error": "المزوّد رجّع خطأ أو مهلة",
    "format_error": "رد المزوّد JSON ناقص/غير صالح",
    "truncated": "الرد اتقطع على سقف المخرجات (max_tokens) — السكريبت ناقص",
    "timeout": "المزوّد عدّى سقف وقته المخصص (slice) — النداء اتقطع والسلسلة كمّلت",
    "request_too_large": "الطلب أكبر من حد المزوّد (413) — اتصغّر الطلب",
}


def _note_provider_failure(provider: str, kind: str, elapsed_s: float, slice_s: float, detail: str = "") -> dict:
    _hint = _PROVIDER_FAILURE_HINTS.get(kind, "فشل غير معروف")
    if kind == "timeout":
        # V4.78 (بند ٢١): السطر لازم يقول **مين اتقطع وفين** — مش «timeout» بس.
        _hint = f"المزوّد اتقطع على سقف وقته ({round(float(elapsed_s), 2)}ث من {round(float(slice_s), 2)}ث)"
    rec = {
        "provider": provider,
        "kind": kind,
        "hint_ar": _hint,
        "elapsed_s": round(float(elapsed_s), 2),
        "slice_s": round(float(slice_s), 2),
        "detail": str(detail or "")[:200],
    }
    LLM_LAST_FAILURES.append(rec)
    # V4.65: أي فشل مزوّد بيأخّره لآخر السلسلة كام ساعة — عشان النداء الجاي ميضيّعش نصيبه تاني.
    try:
        if kind == "request_too_large" or is_request_too_large(0, detail):
            # V4.72 (بند ٥): «الطلب كبير» عطل من عندنا — ممنوع يتقفل المزوّد ولا يتأجل، بيتصلّح بالقطع.
            print(f"LLM_REQUEST_TOO_LARGE: {provider} — {str(detail or '')[:120]} (مش عطل مزوّد، مش هيتم تأجيله)", flush=True)
        elif _is_permanent_failure_detail(detail):
            # V4.68 (بند ٢): فشل دائم — قفل 24 ساعة برسالة واضحة للمالك، مش تأخير 4 ساعات.
            mark_provider_degraded(provider, hours=PERMANENT_FAILURE_HOURS,
                                   reason=f"permanent: {kind}: {str(detail or '')[:120]}", kind="permanent")
            print(f"LLM_PROVIDER_DISABLED_PERMANENT: {provider} — {str(detail or '')[:120]}", flush=True)
        elif kind in ("provider_error", "skipped", "timeout"):
            mark_provider_degraded(provider, reason=f"{kind}: {str(detail or '')[:120]}")
    except Exception:
        pass
    return rec


def describe_llm_provider_failures(failures: list[dict] | None = None) -> str:
    """V4.62: جدول عربي قصير (مزوّد — سبب — تفصيل) لرسالة فشل انقطاع المزوّدين."""
    rows = failures if failures is not None else LLM_LAST_FAILURES
    if not rows:
        return "• مفيش تفاصيل مزوّدين متسجلة."
    lines = []
    for rec in rows:
        detail = f" — {rec['detail']}" if rec.get("detail") else ""
        lines.append(f"• {rec['provider']}: {rec.get('hint_ar') or rec.get('kind')}"
                     f" ({rec.get('kind')}، {rec.get('elapsed_s')}ث){detail}")
    return "\n".join(lines)


# V4.62: آخر تفصيل خطأ لكل مزوّد (HTTP status / نص الخطأ) — بيتحط في رسالة الفشل والتشخيص.
_LAST_PROVIDER_DETAIL: dict[str, str] = {}

# ==================== V4.72 (بند ٣): ميزانية واحدة مشتركة لكل حزمة ====================
# قبل كده كل نداء (`generate_json_from_llm`) كان بيفتح ميزانية LLM_TOTAL_BUDGET_SEC لوحده،
# فمسار الريل (سكريبت + إعادة توليد + إصلاح تشكيل + مراجعة تحريرية + تحقق مصدر) كان كل خطوة فيه
# بتاخد ٢٤٠ث كاملة وتحرقها، والحزمة تموت بـ«انتهت الميزانية» قبل الفيديو. دلوقتي كل النداءات
# المتداخلة بتاخد من نفس الوقت المتبقي.
_LLM_SCOPE_DEADLINE = None
_LLM_SCOPE_BUDGET_S = 0.0


# ==================== V4.74 (بند ١+٢+٣): عدّاد نداءات الحزمة + مقاومة JSON المكسور ====================
# العيب المرصود (رسايل البوت 6:53 م): #2042d5de مات بـ«انتهت الميزانية الزمنية الإجمالية»،
# و#fa09d2bc وقع بـProviderOutageError لأن groq رجّع 400 «Failed to validate JSON». مسار الريل
# كان بيستهلك نداءات كتير (كتابة + إعادة توليد + تشكيل + مراجعة + معنى + تصحيح كلمة)، فالميزانية
# كانت بتخلص في النص والحزمة تموت.
# الحل: سقف نداءات صريح لكل حزمة + كل فحص يقدر الكود يعمله بيخرج من الـLLM + JSON المكسور
# بيتصلّح مرة واحدة بتعليمة «JSON بس» وبعدها المزوّد بيتحسب فاشل (والحزمة تكمّل بمزوّد تاني).
_LLM_CALLS_USED = 0
# V4.78 (بند ٢٩): سجل مين استهلك نداءات الحزمة — بيتطبع مع السقف وبيتصفّر مع كل حزمة.
_LLM_CALL_LOG: list[str] = []
_LLM_PKG_ID: dict = {"id": ""}
# V5.26 (بند ٣٣٨): سقف ٥ نداءات لكل مزوّد في الحزمة الواحدة.
_LLM_PROVIDER_CALLS: dict = {}
LLM_PROVIDER_CALL_CAP = 5
# V5.26 (بند ٣٣٦): مزوّدين استُخدموا في الحزمة الحالية — لسطر LLM_CALLS.
_LLM_PROVIDERS_USED: list[str] = []
# V4.78 (بند ١١٥): قاطع دورة لكل مزوّد جوه الحزمة الواحدة.
PROVIDER_CIRCUIT_OPEN_FAILS = 2
_PROVIDER_FAILS_IN_PACKAGE: dict = {}
# V4.78 (بند ١٠٧): نداءات مساعدة مش توليد — سقفها منفصل عن سقف الحزمة.
LLM_HELPER_CALL_KEYS = frozenset({"words", "corrections", "issues", "text", "reason"})
_LLM_HELPER_CALLS_USED = 0
# V4.78 (بند ١١١): ٤ → ١٢. الحزمة الواحدة بتحتاج ٧ نداءات مساعدة على الأقل (٧ مشاهد × تصحيح)
# فالسقف القديم كان بيقفل التشكيل والإصلاح في نص الحزمة.
LLM_HELPER_CALL_CAP = 3   # V4.83 (بند ١٩٨): 12 → 3 (الهدف ١٥ نداء للحزمة)
# V4.78 (بند ١٢٢): التشكيل شرط نطق — مش رفاهية. ليه سقفه المنفصل (٢٤) ومابيتزاحمش مع
# باقي النداءات المساعدة، فمستحيل يتقفل قبل النطق بسبب نداء helper تاني.
LLM_DIACRITICS_CALL_KEYS = frozenset({"text"})
LLM_DIACRITICS_CALL_CAP = 4   # V4.83 (بند ١٩٧): 24 → 4 (نداء مجمّع + احتياطي فردي محدود)
_LLM_DIACRITICS_CALLS_USED = 0


class LLMCallCapExceeded(PackageLevelError, TimeoutError):
    """سقف نداءات الحزمة خلص — النداء الاختياري بيتخطى (والحزمة تكمّل، مش تموت).

    V4.74 (بند ٣): لو السقف منع خطوة **أساسية**، الحزمة تتحفظ retry (PackageLevelError) مش تفشل كعطل كود.
    """


@contextlib.contextmanager
def llm_call_scope(limit: int | None = None):
    """يفتح عدّاد نداءات للحزمة (قابل للتعشيش بأوسع سقف) — بيتصفّر في كل حزمة."""
    global _LLM_CALLS_USED, _LLM_CALL_LIMIT, _LLM_HELPER_CALLS_USED
    prev = (_LLM_CALLS_USED, _LLM_CALL_LIMIT)
    _LLM_CALLS_USED = 0
    _LLM_HELPER_CALLS_USED = 0
    _LLM_CALL_LIMIT = int(limit if limit is not None else LLM_CALLS_PER_PACKAGE_MAX)
    try:
        yield llm_call_limit()
    finally:
        _LLM_CALLS_USED, _LLM_CALL_LIMIT = prev


def llm_calls_summary() -> dict:
    """V4.81 (بند ١٩٠): ملخّص استهلاك النداءات — بيتطبع آخر كل حزمة عشان نعرف فين بتروح."""
    return {"generation": int(_LLM_CALLS_USED), "helper": int(_LLM_HELPER_CALLS_USED),
            "diacritics": int(_LLM_DIACRITICS_CALLS_USED), "limit": llm_call_limit(),
            # V4.83 (بند ١٩٨): هدف عبدالله الصريح — الحزمة الواحدة ≤ ١٥ نداء LLM.
            "target": 15,
            "total": int(_LLM_CALLS_USED) + int(_LLM_HELPER_CALLS_USED) + int(_LLM_DIACRITICS_CALLS_USED),
            "consumed_by": list(_LLM_CALL_LOG or [])[-20:]}


def llm_calls_used() -> int:
    return int(_LLM_CALLS_USED)


_LLM_CALL_LIMIT = None


def llm_call_limit():
    """السقف الفعلي: سقف النطاق المفتوح، أو None لو مفيش حزمة مفتوحة (مفيش سقف برّه الحزمة)."""
    return None if _LLM_CALL_LIMIT is None else int(_LLM_CALL_LIMIT)


def llm_calls_remaining() -> int:
    limit = llm_call_limit()
    if limit is None:
        return int(LLM_CALLS_PER_PACKAGE_MAX)
    return max(0, limit - int(_LLM_CALLS_USED))


_LLM_RESERVED_CALLS = 0


@contextlib.contextmanager
def llm_reserve(count: int):
    """V4.74 (بند ١): يحجز نداءات لخطوات أساسية (مراجعة/إصلاح) فالنداءات الاختيارية ماتاكلهاش."""
    global _LLM_RESERVED_CALLS
    prev = _LLM_RESERVED_CALLS
    _LLM_RESERVED_CALLS = max(0, int(count))
    try:
        yield _LLM_RESERVED_CALLS
    finally:
        _LLM_RESERVED_CALLS = prev


def llm_reserved_calls() -> int:
    return int(_LLM_RESERVED_CALLS)


def llm_call_cap_allows() -> bool:
    """هل فيه نداء متاح في سقف الحزمة؟ (نداء اختياري بيسأل قبل ما يبدأ)."""
    return llm_calls_remaining() > 0


def llm_optional_call_allowed() -> bool:
    """هل ينفع نداء **اختياري** دلوقتي؟ (بعد ما نسيب المحجوز للمراجعة/الإصلاح)."""
    return llm_calls_remaining() > int(_LLM_RESERVED_CALLS)


def begin_package_llm_scope(reserve: int | None = None) -> None:
    """V4.74 (بند ١): بداية حزمة = عدّاد نداءات صفر + حجز نداءين (مراجعة + إصلاح) للمراحل الأساسية."""
    global _LLM_CALLS_USED, _LLM_RESERVED_CALLS, _LLM_CALL_LIMIT
    _LLM_CALLS_USED = 0
    _LLM_CALL_LOG.clear()
    _LLM_PROVIDERS_USED.clear()
    _LLM_PROVIDER_CALLS.clear()
    _LLM_RESERVED_CALLS = max(0, int(reserve if reserve is not None else _cfgmod.LLM_ESSENTIAL_CALL_RESERVE))
    # V5.26 (بند ٣٣٥): ممنوع حزمة تاكل أكتر من نصيبها اليومي.
    _share = None
    try:
        _share = int(llm_daily_budget_plan().get("share") or 0)
    except Exception:  # noqa: BLE001
        _share = None
    _LLM_CALL_LIMIT = int(min(int(LLM_CALLS_PER_PACKAGE_MAX), _share) if _share else int(LLM_CALLS_PER_PACKAGE_MAX))
    print("LLM_LOCAL_STEPS: n=5 names=diacritics_engine,stock_keywords,hook_ranking,length_gate,quality_gate",
          flush=True)


def end_package_llm_scope() -> None:
    """قفل نطاق الحزمة: مفيش سقف برّه الحزمة، والعدّاد بيرجع صفر (ممنوع يتسرّب لحزمة تانية)."""
    global _LLM_CALLS_USED, _LLM_RESERVED_CALLS, _LLM_CALL_LIMIT
    _LLM_CALLS_USED = 0
    _LLM_RESERVED_CALLS = 0
    _LLM_CALL_LIMIT = None


class LLMBudgetExhausted(PackageLevelError, TimeoutError):
    """ميزانية نداءات الـAI خلصت وسط التوليد — الحزمة تكمّل بنسخة أقصر، أو تتحفظ retry بدل ما تموت."""


@contextlib.contextmanager
def llm_budget_scope(seconds=None):
    """يفتح ميزانية مشتركة (ثواني) لكل نداءات الـAI جوه البلوك — قابلة للتعشيش بأضيق سقف."""
    global _LLM_SCOPE_DEADLINE, _LLM_SCOPE_BUDGET_S
    prev = (_LLM_SCOPE_DEADLINE, _LLM_SCOPE_BUDGET_S)
    budget = float(seconds if seconds is not None else LLM_TOTAL_BUDGET_SEC)
    new_deadline = time.monotonic() + max(1.0, budget)
    _LLM_SCOPE_DEADLINE = new_deadline if _LLM_SCOPE_DEADLINE is None else min(_LLM_SCOPE_DEADLINE, new_deadline)
    _LLM_SCOPE_BUDGET_S = budget
    try:
        yield budget
    finally:
        _LLM_SCOPE_DEADLINE, _LLM_SCOPE_BUDGET_S = prev


def llm_budget_remaining():
    """الثواني المتبقية في الميزانية المشتركة، أو None لو مفيش ميزانية مفتوحة."""
    if _LLM_SCOPE_DEADLINE is None:
        return None
    return _LLM_SCOPE_DEADLINE - time.monotonic()


def llm_budget_allows(seconds: float) -> bool:
    """هل فيه وقت كافٍ لخطوة اختيارية (إعادة توليد/إصلاح)؟ بلا ميزانية مفتوحة = مسموح."""
    remaining = llm_budget_remaining()
    return remaining is None or remaining >= float(seconds)


def llm_optional_time_allowed(seconds: float = 0.0) -> bool:
    """V4.88 (بند ٢٢٨): نداء **اختياري** لازم يسيب وقت محجوز للتوليد.

    من غير ده، المساعدون (تشكيل/مراجعة معنى/مراجعة نحو) بياكلوا الميزانية كلها، ومسار كتابة
    السكريبت بيبدأ بـ`LLM_BUDGET: total=20s` — يعني مالوش فرصة أصلاً والحزمة بتنزل للمكتبة.
    """
    remaining = llm_budget_remaining()
    if remaining is None:
        return True
    reserve = float(getattr(_cfgmod, "LLM_GENERATION_TIME_RESERVE_SEC", 120.0))
    if remaining < float(seconds) + reserve:
        print(f"LLM_TIME_RESERVED_FOR_GENERATION: left={round(remaining, 1)}s "
              f"need={float(seconds):g}s reserve={reserve:g}s — النداء الاختياري اتخطى", flush=True)
        return False
    return True


# V4.74 (بند ٢): تعليمة الإعادة عند JSON مكسور — بتتحسب **نفس** النداء مش نداء جديد.
JSON_ONLY_SUFFIX = (
    "\n\nمهم: أعد الرد **JSON صالح فقط** — بلا أي شرح ولا نص قبل أو بعد، وبلا علامات ```، "
    "وكل الأقواس والفواصل سليمة وكل النصوص بين علامات تنصيص مزدوجة."
)


def _call_with_slice_watchdog(fn, budget_s: float, label: str):
    """V4.78 (بند ١٥): سقف **جدار ساعة** حقيقي حوالين نداء مزوّد واحد.

    العيب المرصود (تشغيل حي 29 ديسمبر): سقف المزوّد كان 20ث والنداء قعد 153ث. السبب إن
    `timeout=` في requests مهلة **قراءة لكل دفعة بايت** مش سقف زمني كلي، فمزوّد بيرسل ببطء
    (أو إعادات محاولة متتالية) بيعدّي السقف بكتير ويحرق ميزانية الحزمة. هنا النداء بيتنفذ في
    ثريد daemon واللي بينادي بيستنى `budget_s` بالظبط: عدّى الوقت ⇒ `(None, "timeout", False)`
    والسلسلة تكمّل للمزوّد اللي بعده. الثريد المعلّق daemon وبيخلص لوحده عند مهلة القراءة.
    """
    box: dict = {}

    def _run():
        try:
            box["out"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["exc"] = exc

    th = threading.Thread(target=_run, daemon=True, name=f"llm-slice-{label}")
    th.start()
    th.join(max(0.5, float(budget_s)))
    if th.is_alive():
        try:
            # V4.78 (بند ٧٩): سطر واحد موحّد لنفس الحدث (كان llm_slice_aborted بس في اللوج).
            print(f"LLM_SLICE_TIMEOUT: provider={label} slice={round(float(budget_s), 1)}s "
                  f"elapsed={round(float(budget_s), 1)}s", flush=True)
            log_warning("brain", f"llm_slice_aborted({label})",
                        f"النداء عدّى سقفه {round(float(budget_s), 2)}ث — اتقطع والسلسلة كمّلت")
            append_audit_log({"action": "llm_provider_slice_aborted", "provider": label,
                              "slice_s": round(float(budget_s), 2)})
        except Exception:  # noqa: BLE001
            pass
        return None, "timeout", False
    if "exc" in box:
        exc = box["exc"]
        if isinstance(exc, LLMBudgetExhausted):
            raise exc
        log_warning("brain", f"llm_slice_error({label})", exc)
        return None, "provider_error", False
    out = box.get("out")
    return out if isinstance(out, tuple) else (None, "provider_error", False)


def clear_provider_deferral(provider: str) -> bool:
    """V4.78 (بند ١٦): مزوّد عدّى فحص preflight ⇒ تأجيله/عقوبته تتشال فوراً.

    العيب المرصود: التلاتة (gemini/groq/openrouter) عدّوا preflight بنجاح، ومع ذلك التشغيل
    استخدم openrouter لوحده لأن حالة تأجيل قديمة من تشغيل سابق كانت لسه في provider_health.json.
    النجاح الحي أحدث من أي فشل قديم، فبيلغي التأجيل.
    """
    name = str(provider or "").strip()
    if not name:
        return False
    data = _read_provider_health()
    if name not in data:
        return False
    data.pop(name, None)
    try:
        _provider_health_path().parent.mkdir(parents=True, exist_ok=True)
        _provider_health_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        return False
    try:
        append_audit_log({"action": "provider_deferral_cleared", "provider": name,
                          "reason": "preflight_probe_ok"})
    except Exception:  # noqa: BLE001
        pass
    print(f"LLM_PROVIDER_DEFERRAL_CLEARED: {name} (عدّى preflight)", flush=True)
    return True


def _provider_call_with_json_retry(fn, prompt: str, *, temperature: float, deadline_mono: float):
    """نداء مزوّد واحد + إعادة واحدة بتعليمة «JSON بس» لو رجّع JSON مكسور. بيرجع (res, kind, retried)."""
    res, kind = fn(prompt, temperature=temperature, deadline_mono=deadline_mono)
    if isinstance(res, dict) or kind != "format_error" or not LLM_JSON_RETRY_ENABLED:
        return res, kind, False
    print("LLM_JSON_RETRY: الرد مش JSON صالح — إعادة واحدة بتعليمة «JSON بس»", flush=True)
    res2, kind2 = fn(prompt + JSON_ONLY_SUFFIX, temperature=temperature, deadline_mono=deadline_mono)
    return res2, kind2, True


def _note_bad_json(provider: str) -> int:
    """V4.74 (بند ٢): عدّاد JSON المكسور المتتالي لكل مزوّد — مرتين = تأجيل مؤقت (مش دائم)."""
    st = load_strategy()
    streaks = st.get("bad_json_streak")
    if not isinstance(streaks, dict):
        streaks = {}
    n = int(streaks.get(provider) or 0) + 1
    streaks[provider] = n
    st["bad_json_streak"] = streaks
    save_strategy(st)
    if n >= int(LLM_BAD_JSON_DEFER_THRESHOLD):
        try:
            mark_provider_degraded(
                provider, hours=float(LLM_BAD_JSON_DEFER_SEC) / 3600.0,
                reason=f"JSON مكسور {n} مرات متتالية — تأجيل مؤقت", kind="degraded",
            )
        except Exception:  # noqa: BLE001
            pass
        streaks[provider] = 0
        st["bad_json_streak"] = streaks
        save_strategy(st)
        try:
            append_audit_log({"action": "llm_provider_bad_json_deferred", "provider": provider,
                              "streak": n, "defer_sec": int(LLM_BAD_JSON_DEFER_SEC)})
        except Exception:  # noqa: BLE001
            pass
        print(f"LLM_BAD_JSON_DEFER: {provider} اتأجل مؤقتاً {int(LLM_BAD_JSON_DEFER_SEC)}ث", flush=True)
    return n


def _clear_bad_json(provider: str) -> None:
    st = load_strategy()
    streaks = st.get("bad_json_streak")
    if isinstance(streaks, dict) and streaks.get(provider):
        streaks[provider] = 0
        st["bad_json_streak"] = streaks
        save_strategy(st)


def generate_json_from_llm(
    prompt: str,
    required_key: str,
    temperature: float = 0.78,
    deadline_mono: float | None = None,
    task: str = "",
) -> dict:
    # V4.53 (بند 2): في وضع الأوفلاين/الاختبار المحلي ممنوع أي نداء LLM أو شبكة خالص.
    # الحارس هنا (مش في الاختبار) عشان يغطي كل مسارات الـLLM في المشروع من نقطة واحدة.
    if _cfgmod.offline_mode():
        raise RuntimeError(
            "نداءات الـAI متوقفة في وضع الأوفلاين/الاختبار المحلي — مفيش أي نداء شبكة في الوضع ده."
        )
    # V4.72: أي نداء بياخد أضيق سقف بين اللي طلبه المستدعي والميزانية المشتركة المفتوحة للحزمة.
    scope_deadline = _LLM_SCOPE_DEADLINE
    # V4.78 (بند ٤١): موعد قديم/شبه منتهي من خطوة سابقة ممنوع يحبس الحزمة والميزانية لسه فيها وقت.
    _now0 = time.monotonic()
    if deadline_mono is not None and (float(deadline_mono) - _now0) < LLM_PROVIDER_SLICE_MIN_SEC:
        _scope_left0 = (scope_deadline - _now0) if scope_deadline is not None else None
        # الموعد الجاي من المتصل بيتجاهَل **بس** لما فيه نطاق ميزانية حقيقي لسه فيه وقت.
        # من غير نطاق، موعد المتصل هو الميزانية الوحيدة — وبيتحترم زي ما هو.
        if _scope_left0 is not None and _scope_left0 > LLM_PROVIDER_SLICE_MIN_SEC:
            print(f"LLM_STALE_DEADLINE_IGNORED: caller_left={round(float(deadline_mono) - _now0, 1)}s "
                  f"scope_left={round(_scope_left0, 1)}s", flush=True)
            deadline_mono = None
    if deadline_mono is not None and scope_deadline is not None:
        eff_deadline = min(deadline_mono, scope_deadline)
    elif deadline_mono is not None:
        eff_deadline = deadline_mono
    elif scope_deadline is not None:
        eff_deadline = scope_deadline
    else:
        eff_deadline = time.monotonic() + LLM_TOTAL_BUDGET_SEC
    # V4.74 (بند ١): سقف نداءات الحزمة — النداء الزيادة بيترفض **قبل** ما يبدأ (بلا استهلاك وقت).
    global _LLM_CALLS_USED, _LLM_HELPER_CALLS_USED, _LLM_DIACRITICS_CALLS_USED
    # V4.78 (بند ١٠٧): النداءات المساعدة (تدقيق كلمات/إصلاح/تشكيل) مش توليد — ممنوع تاكل من
    # سقف التوليد. عندنا ٦ نداءات للحزمة، و`words` كان بياكل ٢ منهم فمفيش مجال لدورتين تصحيح.
    # بقى للمساعدة سقفها الخاص، ولو خلص بتتخطى بهدوء والتوليد بيكمّل.
    if str(required_key or "") in LLM_DIACRITICS_CALL_KEYS:
        if _LLM_DIACRITICS_CALLS_USED >= int(LLM_DIACRITICS_CALL_CAP):
            print(f"LLM_DIACRITICS_CAP_REACHED: {_LLM_DIACRITICS_CALLS_USED}/{LLM_DIACRITICS_CALL_CAP} "
                  f"key={required_key}", flush=True)
            raise LLMCallCapExceeded(
                f"سقف نداءات التشكيل خلص ({_LLM_DIACRITICS_CALLS_USED}/{LLM_DIACRITICS_CALL_CAP}) — "
                "الحزمة تكمّل بتشكيل أقل مع تحذير."
            )
        _LLM_DIACRITICS_CALLS_USED += 1
    elif str(required_key or "") in LLM_HELPER_CALL_KEYS:
        if _LLM_HELPER_CALLS_USED >= int(LLM_HELPER_CALL_CAP):
            print(f"LLM_HELPER_CALL_CAP_REACHED: {_LLM_HELPER_CALLS_USED}/{LLM_HELPER_CALL_CAP} "
                  f"key={required_key} consumed_by={_LLM_CALL_LOG}", flush=True)
            raise LLMCallCapExceeded(
                f"سقف النداءات المساعدة خلص ({_LLM_HELPER_CALLS_USED}/{LLM_HELPER_CALL_CAP}) — "
                "الخطوة دي اختيارية، الحزمة تكمّل من غيرها."
            )
        _LLM_HELPER_CALLS_USED += 1
    _cap = llm_call_limit()
    _is_helper_key = (str(required_key or "") in LLM_HELPER_CALL_KEYS
                      or str(required_key or "") in LLM_DIACRITICS_CALL_KEYS)
    if not _is_helper_key and _cap is not None and _LLM_CALLS_USED >= _cap:
        # V4.78 (بند ٢٩): السقف بيتطبع مع اللي استهلكه — مش رقم مجهول.
        print(f"LLM_CALL_CAP_REACHED: {_LLM_CALLS_USED}/{_cap} consumed_by={_LLM_CALL_LOG}", flush=True)
        print(f"LLM_CALL_CAP_HIT: pkg={_LLM_PKG_ID.get('id') or ''} calls={_cap} "
              f"reason={required_key or 'call'}", flush=True)
        raise LLMCallCapExceeded(
            f"سقف نداءات الذكاء الاصطناعي للحزمة خلص ({_LLM_CALLS_USED}/{_cap}) — "
            "الخطوة دي اختيارية، الحزمة تكمّل من غيرها."
        )
    if not _is_helper_key:
        _LLM_CALLS_USED += 1
    try:
        _LLM_CALL_LOG.append(str(required_key or "?"))
        _purp = 'write' if str(required_key or '') in ('scenes', 'slides', 'post_body') else 'repair'
        print(f"LLM_CALL: purpose={_purp} key={required_key}", flush=True)
    except Exception:  # noqa: BLE001
        pass
    _wall_now = package_wall_left()
    if (eff_deadline - time.monotonic()) < LLM_PROVIDER_SLICE_MIN_SEC:
        _scope_left = (scope_deadline - time.monotonic()) if scope_deadline is not None else None
        # V4.78 (بند ٤٢): الحبس بس لما الميزانية الحقيقية خلصت. لو لسه فيه وقت، بنمدد الموعد
        # (الموعد الضيّق جه من خطوة سابقة) بدل ما نقتل الحزمة و200ث لسه فاضلة.
        if _budget_room_to_extend(_scope_left, _wall_now):
            _extend = max(LLM_PROVIDER_SLICE_MIN_SEC, min(60.0, _scope_left if _scope_left is not None else 60.0))
            eff_deadline = time.monotonic() + _extend
            print(f"LLM_DEADLINE_EXTENDED: +{round(_extend, 1)}s (wall_left="
                  f"{round(_wall_now, 1) if _wall_now is not None else 'none'}s)", flush=True)
        else:
            # V4.78 (بند ٤٥): مفيش سعة للتمديد — بنسيب حارس السلسلة (تحت) يرفع الرسالة الموحّدة،
            # لأنه هو اللي عنده قائمة الاستهلاك والمزوّدين المتخطّين عشان يقولهم في الرسالة.
            print(f"LLM_BUDGET_TIGHT: remaining={round(max(0.0, eff_deadline - time.monotonic()), 2)}s "
                  f"wall_left={round(_wall_now, 1) if _wall_now is not None else 'none'}s — "
                  "بنكمّل لحارس السلسلة", flush=True)
    LLM_LAST_FAILURES.clear()
    _LAST_PROVIDER_DETAIL.clear()
    st = load_strategy()
    prev_fails = int(st.get("consecutive_llm_failures") or 0)
    already_called: set = set()
    had_format_error = False
    had_provider_error = False
    # V4.78 (بند ٥٩): 400 على طلبنا نفسه بيتميّز عن فشل المزوّد.
    had_request_invalid = False
    had_any_success = False
    _REQUEST_INVALID_DETAIL.clear()
    # V4.70 (بند ج): كل نداء بيبدأ بسقف المخرجات الافتراضي؛ لو رد اتقطع بيترفع مرة واحدة ويعيد
    # نفس المزوّد بسقف أعلى بدل ما القطع يتحسب فشل ويحرق الميزانية.
    global _MAX_OUTPUT_TOKENS_OVERRIDE
    _MAX_OUTPUT_TOKENS_OVERRIDE = 0

    if prev_fails >= MAX_CONSECUTIVE_LLM_FAILURES:
        recovered = False
        for probe_fn in (_call_gemini, _call_groq):
            already_called.add(probe_fn)
            res, kind = probe_fn(prompt, temperature=temperature, deadline_mono=eff_deadline)
            if isinstance(res, dict) and res.get(required_key):
                st["consecutive_llm_failures"] = 0
                save_strategy(st)
                return res
            if (isinstance(res, dict) and not res.get(required_key)) or kind == "format_error":
                st["consecutive_llm_failures"] = 0
                save_strategy(st)
                prev_fails = 0
                had_format_error = True
                recovered = True
                break
            if kind == "provider_error":
                had_provider_error = True
        if not recovered:
            raise RuntimeError(
                f"تم إيقاف استهلاك كريدت الـ AI مؤقتاً بعد {prev_fails} أعطال مزوّد/مفاتيح متتالية لحماية حصتك اليومية. "
                f"راجع صلاحية مفاتيح Groq/Gemini ثم أعد التشغيل."
            )

    # V4.78 (بند ١١٥): عدّاد فشل المزوّد بيتصفّر مع كل نداء **لو مفيش حزمة مفتوحة**.
    # العدّاد مربوط بالحزمة الواحدة؛ من غير حزمة (نداء مستقل/اختبار) الحالة القديمة ماتتسرّبش.
    if llm_call_limit() is None:
        _PROVIDER_FAILS_IN_PACKAGE.clear()
    chain = _provider_chain(task)
    # V4.68 (بند ٢): المزوّد الواقع (فشل متكرر) أو المقفول نهائياً (401) ممنوع ياكل من الميزانية.
    # بيتأجل لآخر السلسلة بنصيب أدنى (5 ثواني) كملاذ أخير بس، ولو فيه مزوّد سليم واحد بيتخطّى خالص.
    # V4.72 (بند ٢): المزوّد الواقع أو المقفول نهائياً بيتشال من السلسلة من أول التشغيل.
    # قبل كده كان بيتحط في آخر السلسلة بنصيب ٥ ثواني، فالتشغيلة كانت بتلف على مزوّدين ميتين
    # وتحرق ثواني ميزانية الحزمة قبل ما توصل للي شغال (أو تموت).
    _force = providers_force_enabled()
    if _force:
        print("LLM_FORCE_PROVIDERS: on — كل العلامات بتتجاهل في الدورة دي", flush=True)
    locked_chain = tuple() if _force else tuple(c for c in chain if provider_permanently_failed(c[0]))
    usable_chain = tuple(c for c in chain if c not in locked_chain)
    if not usable_chain:
        raise RuntimeError(
            "كل مزوّدي الذكاء الاصطناعي مقفولين نهائياً (401/مفتاح مرفوض) — لازم صلاحية المفاتيح تتصحح: "
            + "، ".join(n for n, _f, _c in locked_chain)
        )
    # V4.78 (بند ٨٧): ممنوع قصّ السلسلة. كل مزوّد بيتجرب مرة على الأقل في كل دورة،
    # ما عدا اللي رجّع 429 حصة النهاردة نفسه (علامة مربوطة بالتاريخ).
    quota_today = set() if _force else {c[0] for c in usable_chain if provider_quota_exhausted_today(c[0])}
    candidates = tuple(c for c in usable_chain if c[0] not in quota_today)
    _at_cap = {p for p, n in _LLM_PROVIDER_CALLS.items() if int(n) >= LLM_PROVIDER_CALL_CAP}
    if _at_cap:
        candidates = tuple(c for c in candidates if c[0] not in _at_cap) or candidates
    if not candidates:
        candidates = usable_chain
        print("LLM_QUOTA_ALL_TODAY: كل المزوّدين مستنفدين النهاردة — بنحاول برضه", flush=True)
    if _force:
        degraded_chain = tuple()
    else:
        degraded_chain = tuple(c for c in candidates if provider_penalty_active(c[0]))
    healthy_chain = tuple(c for c in candidates if c not in degraded_chain)
    # المزوّد المتأخر بيتأخر لآخر السلسلة بس — مش بيتشال.
    chain = healthy_chain + degraded_chain
    if degraded_chain:
        print("LLM_ALL_PROVIDERS_DEGRADED: " + " ".join(n for n, _f, _c in degraded_chain)
              + " -> trying all: " + " ".join(n for n, _f, _c in chain), flush=True)
    print("LLM_CHAIN_FULL: order=" + " ".join(n for n, _f, _c in chain)
          + (f" skipped_quota_today={','.join(sorted(quota_today))}" if quota_today else "")
          + (f" locked={','.join(n for n, _f, _c in locked_chain)}" if locked_chain else ""), flush=True)
    # V4.78 (بند ٧٦): السطر لازم يقول النصيب **اللي بيتنفذ فعلاً** — قبل كده كان بيطبع سقف المزوّد
    # (90/90/90) بينما التنفيذ 90/60/60، فالأرقام كانت بتضلّل.
    try:
        _first_s = float(_cfgmod.LLM_PROVIDER_SLICE_FIRST_SEC)
        _later_s = float(_cfgmod.LLM_PROVIDER_SLICE_LATER_SEC)
    except Exception:  # noqa: BLE001
        _first_s, _later_s = 90.0, 60.0
    _slice_labels = []
    for _i, (_n, _fn, _c) in enumerate(chain):
        _cap_used = float(_c)
        _slice_used = max(LLM_PROVIDER_SLICE_MIN_SEC,
                          min(_first_s if _i == 0 else _later_s, _cap_used))
        _slice_labels.append(f"{_n}({int(_slice_used)}s)")
    # V4.78 (بند ١١٠): الميزانية الحقيقية = وقت الـwall clock المتبقي كمان، مش نطاق الـLLM لوحده.
    # قبل كده كان نطاق الـLLM لو خلص بيطبع total=0s وبيتخطى **كل** المزوّدين مع إن فيه ٥٤٠ث
    # في الحزمة — فالحزمة كانت بتنزل للمكتبة وهي لسه عندها وقت.
    _scope_left0 = eff_deadline - time.monotonic()
    _wall_left0 = package_wall_left()
    if _scope_left0 <= LLM_PROVIDER_SLICE_MIN_SEC and _wall_left0 is not None \
            and _wall_left0 > (LLM_PROVIDER_SLICE_MIN_SEC + 60.0):
        _ext0 = max(LLM_PROVIDER_SLICE_MIN_SEC, min(float(LLM_GENERATION_BUDGET_SEC), _wall_left0 - 120.0))
        eff_deadline = time.monotonic() + _ext0
        print(f"LLM_BUDGET_FROM_WALL: scope_left={round(_scope_left0, 1)}s wall_left="
              f"{round(_wall_left0, 1)}s → total={round(_ext0, 1)}s", flush=True)
    print("LLM_BUDGET: total={:.0f}s order={}".format(
        max(0.0, eff_deadline - time.monotonic()), " ".join(_slice_labels)), flush=True)
    # V4.78 (بند ١١٤): لما الميزانية تخلص، محاولة إنقاذ واحدة بالمزوّد الأول بمهلة ٣٠ث
    # قبل ما ننزل للمكتبة — «متنزلش للمكتبة على طول».
    _emergency_retry_left = 1
    # V4.78 (بند ١١٠): spent بيفضل فيه كل مزوّد اتجرّب — ولو بصفر — عشان اللوج مايقولش {}
    # والحزمة بتتخطى من غير ما يبان مين اتنده.
    spent_s: dict = {n: 0.0 for n, _f, _c in chain}
    for idx, (label, provider, cap_s) in enumerate(chain):
        if provider in already_called:
            continue
        # V4.78 (بند ١١٥): مزوّد فشل مرتين متتاليتين في نفس الحزمة بيتقفل عليها —
        # كان بيفضل ياكل دورات وهو فاشل (PACKAGE_WALL_BUDGET_EXHAUSTED_IN_LLM left=232s).
        if _PROVIDER_FAILS_IN_PACKAGE.get(label, 0) >= PROVIDER_CIRCUIT_OPEN_FAILS:
            print(f"PROVIDER_CIRCUIT_OPEN: name={label} fails={_PROVIDER_FAILS_IN_PACKAGE[label]} — بيتخطى",
                  flush=True)
            continue
        now_mono = time.monotonic()
        # V4.78 (بند ٤٤): الموعد بيتحسب من جديد عند كل خطوة في السلسلة من الميزانية المتبقية فعلاً
        # (نطاق النداءات + ميزانية الحزمة) — ممنوع موعد قديم من خطوة سابقة يحبس الحزمة.
        _wall_step = package_wall_left()
        _step_caps = [eff_deadline]
        if _LLM_SCOPE_DEADLINE is not None:
            _step_caps.append(_LLM_SCOPE_DEADLINE)
        if _wall_step is not None:
            _step_caps.append(now_mono + max(0.0, _wall_step))
        eff_deadline = max(eff_deadline, min(_step_caps))
        remaining = eff_deadline - now_mono
        if remaining <= LLM_PROVIDER_SLICE_MIN_SEC:
            _scope_left_step = (_LLM_SCOPE_DEADLINE - now_mono) if _LLM_SCOPE_DEADLINE is not None else None
            if _budget_room_to_extend(_scope_left_step, _wall_step):
                # V4.78 (بند ١١٠): التمديد من الـwall clock بيبقى نصيب كامل (٩٠ث للأول/٦٠ للباقي)
                # مش ٦٠ث ثابتة — وإلا كل مزوّد بياخد ٥ث ويحرق الوقت على قطع فاضي.
                _ext_cap = 60.0 if _scope_left_step is not None else float(LLM_PROVIDER_SLICE_FIRST_SEC)
                if _wall_step is not None:
                    _ext_cap = max(_ext_cap, min(float(LLM_PROVIDER_SLICE_FIRST_SEC), _wall_step - 120.0))
                _ext = max(LLM_PROVIDER_SLICE_MIN_SEC,
                           min(_ext_cap, _scope_left_step if (_scope_left_step is not None and _scope_left_step > LLM_PROVIDER_SLICE_MIN_SEC) else _ext_cap))
                eff_deadline = now_mono + _ext
                remaining = eff_deadline - now_mono
                print(f"LLM_DEADLINE_EXTENDED: +{round(_ext, 1)}s at step {label} (wall_left="
                      f"{round(_wall_step, 1) if _wall_step is not None else 'none'}s)", flush=True)
        if remaining <= LLM_PROVIDER_SLICE_MIN_SEC and _emergency_retry_left > 0 \
                and _wall_step is not None and _wall_step > 90.0:
            # المحاولة بتشتغل بس لما فيه وقت حزمة حقيقي نعتمد عليه. من غير ميزانية حزمة
            # (wall=None) مفيش وقت معروف، فالسلوك القديم (فشل سريع) هو الصح.
            # محاولة إنقاذ واحدة بالمزوّد الأول (اللي عنده أعلى فرصة) بمهلة قصيرة
            _emergency_retry_left -= 1
            _first_label = chain[0][0]
            print(f"LLM_BUDGET_EMERGENCY_RETRY: provider={_first_label} slice=30s "
                  f"remaining={round(remaining, 2)}s wall_left="
                  f"{round(_wall_step, 1) if _wall_step is not None else 'none'}s", flush=True)
            eff_deadline = now_mono + 30.0
            remaining = 30.0
        if remaining <= LLM_PROVIDER_SLICE_MIN_SEC:
            print(f"LLM_BUDGET_OVERRUN: spent={spent_s} remaining={round(remaining, 2)}s "
                  f"skipped_degraded={[n for n, _f, _c in degraded_chain]}", flush=True)
            raise _budget_overrun_error(spent_s, remaining, degraded_chain,
                                        _wall_step, _LLM_SCOPE_DEADLINE - now_mono
                                        if _LLM_SCOPE_DEADLINE is not None else None)
        # V4.78 (بند ٣٩): ميزانية الحزمة بتتفحص قبل كل نداء مزوّد — مش سطر لوج مرة واحدة.
        _wall_left = package_wall_left()
        if _wall_left is not None and _wall_left < 240.0:
            print(f"PACKAGE_WALL_BUDGET_EXHAUSTED_IN_LLM: left={round(_wall_left, 1)}s provider={label}", flush=True)
            try:
                append_audit_log({"action": "package_wall_budget_exceeded", "stage": "llm_call",
                                  "provider": label, "left_s": round(_wall_left, 1)})
            except Exception:  # noqa: BLE001
                pass
            raise LLMBudgetExhausted(
                f"ميزانية الحزمة الزمنية خلصت قبل نداء المزوّد {label} (المتبقي {round(_wall_left, 1)}ث) — "
                "الحزمة اتحفظت للإعادة بدل ما الجوب يتقتل."
            )

        # V4.70 (بند د): نصيب المزوّد محسوب على الوقت الفعلي المتبقي مع حجز نصيب أدنى لكل مزوّد
        # لسه ما اتنادىش — فمزوّد بطيء ميقدرش ياكل الميزانية كلها ويحرق الباقي.
        _remaining_providers = len([c for c in chain[idx:] if c[1] not in already_called])
        _reserve = LLM_PROVIDER_SLICE_MIN_SEC * max(0, _remaining_providers - 1)
        # V4.78 (بند ٢١): الأول 90ث وكل اللي بعده 60ث — النداء الحقيقي 60–150ث، فالسقوف القديمة
        # (12–20ث) كانت بتقطع كل مزوّد قبل ما يخلّص وتحرق الميزانية على قطع فاضي.
        try:
            _slice_cap = float(_cfgmod.LLM_PROVIDER_SLICE_FIRST_SEC if idx == 0
                               else _cfgmod.LLM_PROVIDER_SLICE_LATER_SEC)
        except Exception:  # noqa: BLE001
            _slice_cap = float(cap_s)
        # سقف المزوّد نفسه حد أعلى للنصيب (cloudflare مثلاً 20ث) — النصيب مش أكبر من سقف اللي بيتنادى
        slice_budget = max(LLM_PROVIDER_SLICE_MIN_SEC,
                           min(_slice_cap, float(cap_s), remaining - _reserve - 0.5))
        slice_deadline = min(eff_deadline, now_mono + slice_budget)
        global _CURRENT_SLICE_SEC
        _CURRENT_SLICE_SEC = float(slice_budget)
        t_prov = time.monotonic()
        # V4.74 (بند ٢): JSON مكسور = إعادة واحدة بتعليمة «JSON بس» على نفس المزوّد، وبعدها مزوّد فاشل.
        # V4.78 (بند ١٥): سقف جدار ساعة حوالين النداء نفسه (requests timeout مش سقف كلي).
        _tokens_used = _max_out_tokens()
        # V4.78 (بند ٥٥): إعادة على نفس المزوّد بـbackoff (2ث, 8ث) قبل تخطّيه — 429/503 حدود
        # خطة مجانية ومش سبب كافٍ لتخطّي مزوّد شغال. الإعادة مش بتاكل نصيب حد تاني.
        _backoff_waits = list(LLM_PROVIDER_RETRY_BACKOFF_SEC)
        res = kind = None
        _json_retried = False
        try:
            for _try_idx in range(len(_backoff_waits) + 1):
                _used_q, _cap_q = _quota_tick(label)
                if _try_idx:
                    _wait_s = float(_backoff_waits[_try_idx - 1])
                    _wall_pre = package_wall_left()
                    _scope_pre = ((_LLM_SCOPE_DEADLINE - time.monotonic())
                                  if _LLM_SCOPE_DEADLINE is not None else None)
                    if ((_wall_pre is not None and _wall_pre < 240.0 + _wait_s)
                            or (_scope_pre is not None and _scope_pre < _wait_s + LLM_PROVIDER_SLICE_MIN_SEC)):
                        print(f"LLM_PROVIDER_BACKOFF_SKIPPED: {label} (مفيش وقت لمحاولة {_try_idx + 1})", flush=True)
                        break
                    print(f"LLM_PROVIDER_BACKOFF: {label} محاولة {_try_idx + 1} بعد {_wait_s:g}ث", flush=True)
                    time.sleep(_wait_s)
                    slice_deadline = min(eff_deadline, time.monotonic() + slice_budget)
                _slice_left = max(0.5, slice_deadline - time.monotonic())
                res, kind, _json_retried = _call_with_slice_watchdog(
                    lambda: _provider_call_with_json_retry(
                        provider, prompt, temperature=temperature, deadline_mono=slice_deadline),
                    _slice_left, label)
                if kind in (None, "none", "ok"):
                    break
                print(f"LLM_PROVIDER_TRY_FAILED: {label} try={_try_idx + 1} kind={kind}", flush=True)
                if kind in ("timeout", "provider_error") and "timeout" in str(
                        (_LAST_PROVIDER_DETAIL or {}).get(label) or "").lower():
                    print(f"LLM_SLICE_TIMEOUT: provider={label} slice={round(slice_budget, 1)}s "
                          f"elapsed={round(time.monotonic() - t_prov, 1)}s", flush=True)
                # V4.78 (بند ٥٥): الإعادة بـbackoff للحالات المؤقتة بس (429/503/مهلة الشبكة).
                # خطأ دائم (401/400/JSON) مالوش فايدة من إعادته — بنعدّي للمزوّد اللي بعده فوراً.
                _detail = str((_LAST_PROVIDER_DETAIL or {}).get(label) or "").lower()
                # V4.83 (بند ٢٠١): خطأ **حصة يومية** مش مؤقت — الإعادة عليه فورًا على نفس المزوّد
                # = حرق محاولة من غير أي فرصة نجاح. بنقفله ونسجّله مستنفد لليوم ونعدّي للتالي.
                _quota_hard = any(_q in _detail for _q in (
                    "quota", "insufficient_quota", "exceeded your current", "daily limit",
                    "per day", "tokens per day", "requests per day", "1113"))
                if _quota_hard:
                    print(f"LLM_QUOTA_HARD_SKIP: {label} — خطأ حصة يومية، مفيش إعادة", flush=True)
                    try:
                        mark_provider_quota_exhausted(label, str(_detail)[:120])
                    except Exception:  # noqa: BLE001
                        pass
                    break
                _transient = any(_t in _detail for _t in ("429", "503", "502", "504", "rate limit",
                                                          "timeout", "timed out", "temporarily",
                                                          "unavailable", "connection"))
                # V4.78 (بند ٦١): retry-after أكبر من ٣٠ث أو الحصة اليومية خلصت = مفيش إعادة.
                import re as _re_q
                _ra = _re_q.search(r"retry[- ]?after[^0-9]{0,4}(\d+)", _detail)
                if _ra and float(_ra.group(1)) > float(LLM_RETRY_AFTER_MAX_SEC):
                    print(f"LLM_QUOTA_RETRY_AFTER_SKIPPED: {label} retry-after={_ra.group(1)}s "
                          f"(> {LLM_RETRY_AFTER_MAX_SEC:g}s)", flush=True)
                    break
                if _used_q >= _cap_q:
                    print(f"LLM_QUOTA_EXHAUSTED: used={_used_q} cap={_cap_q} — مفيش إعادة على {label}", flush=True)
                    break
                if not (kind == "provider_error" and _transient):
                    print(f"LLM_PROVIDER_NO_RETRY: {label} (kind={kind} غير قابل للإعادة: "
                          f"{_detail[:80] or 'unknown'})", flush=True)
                    break
        except LLMBudgetExhausted:
            # V4.78 (بند ٤٢): مزوّد مالوش وقت **مش** نهاية الحزمة — بنعدّي للي بعده وبنمدد لو فيه وقت.
            _wall_after = package_wall_left()
            _scope_after = (_LLM_SCOPE_DEADLINE - time.monotonic()) if _LLM_SCOPE_DEADLINE is not None else None
            print(f"LLM_PROVIDER_NO_TIME: {label} (wall_left="
                  f"{round(_wall_after, 1) if _wall_after is not None else 'none'}s) — بنعدّي للتالي", flush=True)
            spent_s[label] = round(time.monotonic() - t_prov, 2)
            if not _budget_room_to_extend(_scope_after, _wall_after):
                raise
            eff_deadline = time.monotonic() + max(
                LLM_PROVIDER_SLICE_MIN_SEC,
                min(60.0, _scope_after if _scope_after is not None else 60.0))
            had_provider_error = True
            continue
        finally:
            # نصيب ضيّق بيخص النداء ده بس — مانسيبش السقف الصغير شغّال على النداءات اللي بعده
            _CURRENT_SLICE_SEC = 0.0
        # V4.78 (بند ٧٥): لو المزوّد قطع الرد بسقف التوكنات، بنرفع السقف مرة واحدة في المحاولة اللي بعده.
        if kind == "truncated" and int(_TRUNCATED_OUT_TOKENS.get(label) or 0) > 0:
            _new_cap = int(min(int(getattr(_cfgmod, "LLM_MAX_OUTPUT_TOKENS", 8192)),
                               int(_TRUNCATED_OUT_TOKENS[label]) * 2))
            if _new_cap > int(_TRUNCATED_OUT_TOKENS[label]):
                print(f"LLM_OUTPUT_CAP_RAISED: provider={label} "
                      f"{int(_TRUNCATED_OUT_TOKENS[label])}→{_new_cap}", flush=True)
                _MAX_OUTPUT_TOKENS_OVERRIDE = _new_cap
                _TRUNCATED_OUT_TOKENS.pop(label, None)
        spent_s[label] = round(time.monotonic() - t_prov, 2)
        if not (isinstance(res, dict) and res.get(required_key)):
            _PROVIDER_FAILS_IN_PACKAGE[label] = _PROVIDER_FAILS_IN_PACKAGE.get(label, 0) + 1
        print(f"LLM_PROVIDER_ATTEMPT: {label} {spent_s[label]}s من نصيب {round(slice_budget, 2)}s "
              f"kind={kind} max_tokens={_tokens_used}", flush=True)
        # V4.78 (بند ٨٧): 429 حصة ⇒ المزوّد مستنفد لليوم، بيتخطى للي بعده بدل ما نعيد عليه.
        try:
            if "429" in str(_detail or "") or "quota" in str(_detail or "").lower():
                mark_provider_quota_exhausted(label, str(_detail)[:120])
                print(f"PROVIDER_QUOTA_EXHAUSTED: name={label} date={_health_day()} "
                      f"detail={str(_detail)[:80]}", flush=True)
        except Exception:  # noqa: BLE001
            pass
        if kind == "truncated":
            # V4.78 (بند ١٧): القطع = **فشل مزوّد**. مفيش إعادة على نفس المزوّد بسقف أكبر (كانت
            # بتاكل نصيب تاني وتحرق الميزانية) — بنعدّي للمزوّد اللي بعده فوراً. إعادة بسقف أعلى
            # مسموحة فقط لو موديل المزوّد بيعلن سقف مخرجات أكبر فعلاً، ومفيش عندنا المعلومة دي.
            print(f"LLM_TRUNCATION_PROVIDER_FAILED: {label} (سقف {_max_out_tokens()} توكن) — بنعدّي للتالي",
                  flush=True)
            try:
                append_audit_log({"action": "llm_truncation_provider_failed", "provider": label,
                                  "max_tokens": _max_out_tokens()})
            except Exception:  # noqa: BLE001
                pass
        # V5.27 (بند ٣٤٢): رد المزوّد لازم يكون JSON قابل للتحليل. أي نص حر (مزوّد بيرد
        # بدردشة بدل JSON) = فشل محاولة وتدوير للمزوّد اللي بعده، مش رد صالح للمستدعي.
        if not isinstance(res, dict) and kind is None:
            print(f"PROVIDER_NON_JSON_RESPONSE: provider={label} kind=raw_text "
                  f"pkg={_LLM_PKG_ID.get('id') or ''} — بنلف على اللي بعده", flush=True)
            try:
                append_audit_log({"action": "llm_provider_non_json", "provider": label,
                                  "kind": "raw_text"})
            except Exception:  # noqa: BLE001
                pass
            kind = "format_error"
            try:
                _note_bad_json(label)
            except Exception:  # noqa: BLE001
                pass
        if isinstance(res, dict) and res.get(required_key):
            had_any_success = True
            if prev_fails > 0:
                st["consecutive_llm_failures"] = 0
                save_strategy(st)
            used_s = round(time.monotonic() - t_prov, 2)
            p_name = label
            LLM_LAST_PROVIDER.update({"provider": p_name, "elapsed_s": used_s, "at": int(time.time())})
            try:
                append_audit_log({
                    "action": "llm_provider_used",
                    "provider": p_name,
                    "elapsed_s": used_s,
                    "slice_s": round(slice_budget, 2),
                    "remaining_s": round(eff_deadline - time.monotonic(), 2),
                })
            except Exception:
                pass
            print(f"LLM_PROVIDER_USED: {p_name} ({used_s}s من نصيب {round(slice_budget, 2)}s)")
            if p_name not in _LLM_PROVIDERS_USED:
                _LLM_PROVIDERS_USED.append(p_name)
            _LLM_PROVIDER_CALLS[p_name] = int(_LLM_PROVIDER_CALLS.get(p_name, 0)) + 1
            print(f"LLM_PROVIDER_CAP: provider={p_name} used={_LLM_PROVIDER_CALLS[p_name]} "
                  f"cap={LLM_PROVIDER_CALL_CAP} pkg={_LLM_PKG_ID.get('id') or ''}", flush=True)
            _clear_bad_json(p_name)
            return res
        p_label = label
        log_warning("brain", f"llm_provider_exhausted({p_label})",
                    f"slice={round(slice_budget, 2)}s kind={kind} elapsed={round(time.monotonic() - t_prov, 2)}s")
        # V4.62: بنسجّل سبب فشل كل مزوّد عشان رسالة الفشل للمالك تقول مين وقع وليه.
        _note_provider_failure(p_label, kind, time.monotonic() - t_prov, slice_budget,
                               _LAST_PROVIDER_DETAIL.get(p_label, ""))
        if isinstance(res, dict) and not res.get(required_key):
            had_format_error = True
        elif kind == "format_error":
            had_format_error = True
            # V4.74 (بند ٢): JSON مكسور حتى بعد إعادة «JSON بس» = مزوّد فاشل (نكمّل للي بعده)،
            # ومزوّد بيرجّع JSON مكسور مرتين متتاليتين بيتأجل مؤقتاً بدل ما يفضل يحرق الميزانية.
            _note_bad_json(p_label)
        elif kind in ("provider_error", "timeout", "truncated"):
            had_provider_error = True
            if _note_request_invalid(label, str((_LAST_PROVIDER_DETAIL or {}).get(label) or "")):
                had_request_invalid = True

    # V4.78 (بند ٥٩): أي حالة «مفيش مزوّد نجح» — مهما كان نوع فشل كل واحد (format_error، JSON ناقص،
    # timeout، 429، 503) — بتتحوّل ProviderOutageError عشان الحزمة ترجع للطابور بدل ما تفشل وتضيع.
    # الاستثناء الوحيد: خطأ في طلبنا نفسه (400 سكيما/برومبت) = LLMRequestInvalid بعد محاولة واحدة.
    if had_format_error or had_provider_error or had_request_invalid:
        if prev_fails > 0:
            st["consecutive_llm_failures"] = 0
            save_strategy(st)
        if had_request_invalid and not had_any_success:
            _bad = "؛ ".join(f"{k}: {v}" for k, v in list(_REQUEST_INVALID_DETAIL.items())[:3]) or "400"
            print(f"LLM_REQUEST_INVALID: {_bad[:300]}", flush=True)
            # V4.78 (بند ٩٧): في وضع الأونلاين الجاف/الاختبار المحلي (وضع إنتاج كمان) الطلب
            # المرفوض مابيقتلش الرن — بيتحوّل لإعادة طابور برسالة واضحة.
            if _llm_soft_fail_mode():
                print("LLM_ALL_DOWN_REQUEUED: طلب مرفوض عند كل المزوّدين — الحزمة هترجع للطابور", flush=True)
                try:
                    append_audit_log({"action": "llm_all_down_requeued", "reason": "request_invalid",
                                      "detail": _bad[:200]})
                except Exception:  # noqa: BLE001
                    pass
                raise ProviderOutageError(
                    "الطلب نفسه غير صالح عند كل المزوّدين (400) — الحزمة اتحفظت للإعادة بدل ما الرن يقع.\n"
                    + _bad[:300]
                )
            try:
                append_audit_log({"action": "llm_request_invalid", "detail": _bad[:300]})
            except Exception:  # noqa: BLE001
                pass
            raise LLMRequestInvalid(
                f"الطلب نفسه غير صالح عند المزوّد (400 على السكيما/البرومبت): {_bad[:300]} — "
                "مش هيتعاد تلقائياً، محتاج تصحيح البرومبت/السكيما."
            )
        _why = "JSON ناقص/غير صالح" if had_format_error and not had_provider_error else "فشل مزوّد"
        print(f"LLM_NO_PROVIDER_SUCCEEDED: {_why} — الحزمة هترجع للطابور", flush=True)
        report_mix = describe_llm_provider_failures()
        print("LLM_PROVIDERS_EXHAUSTED:\n" + report_mix, flush=True)
        # V4.89 (بند ٢٣١): لو السبب إن **الميزانية** خلصت (مش المزوّدين رفضوا)، لازم نقولها
        # بالاسم: `providers_exhausted` كانت مضلّلة — جرّوب كان مستهلك ٢ من ١٠٠ والحزمة نزلت
        # للمكتبة بالسبب ده. الرسالة الصح بتفرّق بين "مفيش وقت" و"كلهم رفضوا".
        _rem_now = llm_budget_remaining()
        if _rem_now is not None and float(_rem_now) < float(LLM_PROVIDER_SLICE_MIN_SEC) + 5.0:
            print(f"LLM_EXHAUSTED_BECAUSE_OF_BUDGET: left={round(float(_rem_now), 1)}s "
                  f"(مش رفض مزوّد)", flush=True)
            raise LLMBudgetExhausted(
                f"ميزانية نداءات الذكاء الاصطناعي خلصت قبل ما أي مزوّد يرد (المتبقي "
                f"{round(float(_rem_now), 1)}ث) — السبب ميزانية، مش رفض مزوّد.\n" + report_mix)
        raise ProviderOutageError(
            "تعذر توليد المحتوى: كل مزوّدي الذكاء الاصطناعي فشلوا (" + _why + ") — "
            "مفيش أي مسودة محلية بديلة، والحزمة هترجع للطابور بمحاولة متأخرة، مفيش محتوى ضايع.\n" + report_mix
        )

    if had_provider_error:
        st["consecutive_llm_failures"] = min(MAX_CONSECUTIVE_LLM_FAILURES, prev_fails + 1)
        save_strategy(st)
    # V4.62: مفيش أي مسودة محلية بديلة — الحزمة بتفشل برسالة عربية فيها مين وقع وليه.
    report = describe_llm_provider_failures()
    print("LLM_PROVIDERS_EXHAUSTED:\n" + report, flush=True)
    _rem_now2 = llm_budget_remaining()
    if _rem_now2 is not None and float(_rem_now2) < float(LLM_PROVIDER_SLICE_MIN_SEC) + 5.0:
        print(f"LLM_EXHAUSTED_BECAUSE_OF_BUDGET: left={round(float(_rem_now2), 1)}s (مش رفض مزوّد)",
              flush=True)
        raise LLMBudgetExhausted(
            f"ميزانية نداءات الذكاء الاصطناعي خلصت قبل ما أي مزوّد يرد (المتبقي "
            f"{round(float(_rem_now2), 1)}ث) — السبب ميزانية، مش رفض مزوّد.\n" + report)
    raise ProviderOutageError(
        "تعذر توليد المحتوى: كل مزوّدي الذكاء الاصطناعي فشلوا، ومفيش أي مسودة محلية بديلة.\n"
        + report
        + "\nراجع المفاتيح والحصص (GROQ_API_KEY / GEMINI_API_KEY / OPENROUTER_API_KEY) "
          "ثم أعد التشغيل. الحزمة اتلغت ولم يُنتج أي نص ولم يُنشر شيء."
    )


# ==================== مولّد وتقييم الخطافات (صراع + غموض + شخص محدد) ====================
HOOK_CONFLICT_CUES = (
    "ظلم", "سرق", "أخذ", "اخذ", "خان", "خيانة", "رفض", "طرد", "أهان", "اهان", "إهانة",
    "أزمة", "صدمة", "كذب", "كاذب", "ميراث", "شقة", "شقتي", "فلوس", "مال", "حقي", "حق",
    "خصم", "حرب", "خدع", "خداع", "هدد", "اتهم", "فضح", "غضب", "قطع", "انتقام", "مواجهة",
    "فخ", "خسر", "خسارة", "فشل", "ضغط", "تبرير", "غدر", "سخر", "احتقر", "استغل", "مشكلة",
)
HOOK_MYSTERY_CUES = (
    "سر", "لماذا", "ليه", "كيف", "إزاي", "لم يتوقع", "محدش", "لا أحد", "الحقيقة", "اكتشف",
    "فجأة", "خفي", "خلف", "مظروف", "رسالة", "كلمة واحدة", "جملة واحدة", "ماذا", "لغز",
    "ما لم", "قبل أن", "بعد أن", "ثلاث", "3", "واحد", "واحدة", "دقيقة", "لحظة", "؟",
)
HOOK_PERSON_CUES = (
    "أخي", "اخي", "أخويا", "اخويا", "أبي", "ابي", "أمي", "امي", "مديري", "المدير",
    "جاري", "صديقي", "صاحبي", "زوجي", "زوجتي", "حماتي", "حماة", "ابني", "ابنتي",
    "رجل", "امرأة", "موظف", "تاجر", "قاضي", "قاضٍ", "طبيب", "زميل", "شاب", "عجوز",
    "الغريب", "الصامت", "الشخص", "الموظف", "صاحب", "أب", "أم",
)


_HOOK_REACH_CACHE: dict = {"at": 0.0, "map": {}}
HOOK_REACH_CACHE_TTL_SEC = 30.0


def _hook_reach_cached() -> dict:
    """خريطة وصول الخطافات مع كاش 30 ثانية — التقييم بيتنادى آلاف المرات في التشغيل الواحد."""
    now_m = time.monotonic()
    if now_m - float(_HOOK_REACH_CACHE.get("at") or 0.0) < HOOK_REACH_CACHE_TTL_SEC:
        return dict(_HOOK_REACH_CACHE.get("map") or {})
    try:
        perf = hook_reach_map()
    except Exception:  # noqa: BLE001
        perf = {}
    _HOOK_REACH_CACHE["at"] = now_m
    _HOOK_REACH_CACHE["map"] = dict(perf or {})
    return dict(perf or {})


def score_hook_candidate(hook: str) -> dict:
    """يقيّم الخطاف من 100 بناءً على قاعدة (صراع 35 + غموض 35 + شخص محدد 30 + إيجاز)."""
    clean = (hook or "").strip()
    words = clean.split()
    conflict_hits = sum(1 for k in HOOK_CONFLICT_CUES if k in clean)
    mystery_hits = sum(1 for k in HOOK_MYSTERY_CUES if k in clean)
    person_hits = sum(1 for k in HOOK_PERSON_CUES if k in clean)

    conflict_score = min(35, conflict_hits * 20) if conflict_hits else 0
    mystery_score = min(35, mystery_hits * 18) if mystery_hits else 0
    person_score = min(30, person_hits * 18) if person_hits else 0

    # مكافأة الإيجاز الخاطف (3 إلى 12 كلمة) وخصم الطول الممل
    if 3 <= len(words) <= 12:
        brevity_adj = 5
    elif len(words) <= 16:
        brevity_adj = 0
    else:
        brevity_adj = -10

    # V4.62 (بند 17): تحيّز للخطافات اللي نمطها جاب وصول أعلى (من التحليلات الحقيقية) — مش اختيار عشوائي.
    # الكاش هنا مهم: قراءة ملف البنك لكل خطاف كانت بتضاعف زمن تقييم الخطافات آلاف المرات.
    learned_boost = 0
    try:
        perf = _hook_reach_cached()
        if perf:
            best = max(float(v.get("avg_reach") or 0.0) for v in perf.values() if isinstance(v, dict)) or 0.0
            mine = perf.get(clean) or {}
            if best > 0 and float(mine.get("avg_reach") or 0.0) > 0:
                learned_boost = int(round(15 * min(1.0, float(mine["avg_reach"]) / best)))
    except Exception:  # noqa: BLE001
        learned_boost = 0

    total = max(0, min(100, conflict_score + mystery_score + person_score + brevity_adj + learned_boost))
    return {
        "hook": clean,
        "score": total,
        "breakdown": {
            "learned_boost": learned_boost,
            "conflict": conflict_score,
            "mystery": mystery_score,
            "specific_person": person_score,
            "words": len(words),
        },
    }


def select_best_hook(candidates: list[str] | None, fallback_hook: str, episode_title: str = "") -> tuple[str, list[dict]]:
    """ينظف ويقيّم حتى 10 خطافات، يختار الأعلى درجة، ويخزّن أفضلها في hook_bank.json."""
    pool = []
    seen = set()
    for raw in list(candidates or []) + [fallback_hook]:
        cleaned, _ = clean_monetization_safe_arabic(str(raw or ""))
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            pool.append(cleaned)
        if len(pool) >= 12:
            break

    if not pool:
        return fallback_hook, []

    scored = [score_hook_candidate(h) for h in pool]
    # V5.11 (بند ٢٨٩): الافتتاحية ممنوع تبقى قالب متكرر بين الريلز. أي خطاف بيشبه آخر ٥ خطافات
    # فايزة (نفس الكلمات/نفس التركيب) بيتخصم منه ٢٥ درجة، فبيختار غيره لو فيه بديل.
    _recent_hooks: list[str] = []
    try:
        from core.memory import load_hook_bank as _load_bank
        for _h in (_load_bank().get("recent_winning_hooks") or [])[:5]:
            _t = str((_h or {}).get("hook") or "") if isinstance(_h, dict) else str(_h or "")
            if _t.strip():
                _recent_hooks.append(_t.strip())
    except Exception as _bank_exc:  # noqa: BLE001 - البنك مش حرج
        log_warning("brain", "hook_bank_load_failed", _bank_exc)
    if _recent_hooks:
        for _item in scored:
            if _closing_repeats_opening(str(_item.get("hook") or ""), _recent_hooks):
                _item["repeat_penalty"] = 25
                _item["score"] = max(0, int(_item.get("score") or 0) - 25)
                print(f"HOOK_REPEAT_PENALIZED: hook={str(_item.get('hook') or '')[:60]!r} "
                      f"recent={len(_recent_hooks)}", flush=True)
    scored.sort(key=lambda x: (x["score"], -abs(x["breakdown"]["words"] - 6)), reverse=True)
    save_scored_hooks_to_bank(scored, episode_title=episode_title)
    return scored[0]["hook"], scored


# V4.78 (بند ١٣٢): الخطاف مش العنوان. لو الخطاف == العنوان بعد إزالة التشكيل/الترقيم، أو هو
# بادئة/جزء من العنوان، ممنوع يتكتب في الوصف — البوابة بتشوف العنوان مرتين والحزمة بتقع.
_HOOK_NORM_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")


def _norm_hook(v: str) -> str:
    txt = _HOOK_NORM_RE.sub("", str(v or ""))
    txt = re.sub(r"[^\w\u0600-\u06FF\s]", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def hook_duplicates_title(hook: str, title: str) -> bool:
    """هل الخطاف هو العنوان نفسه (أو جزء منه/بادئة له) بعد التطبيع؟"""
    h, t = _norm_hook(hook), _norm_hook(title)
    if not h or not t:
        return False
    if h == t:
        return True
    if len(h) >= 12 and (h in t or t in h):
        return True
    return False


def _compact_cover_hook(winning_hook: str, fallback_cover: str) -> str:
    """يضمن بقاء نص الغلاف خاطفاً ومقروءاً (2–5 كلمات) دون إضاعة قوة الخطاف الفائز."""
    words = (winning_hook or "").split()
    if 2 <= len(words) <= 5:
        return winning_hook
    fb_words = (fallback_cover or "").split()
    if 2 <= len(fb_words) <= 5:
        return fallback_cover
    return " ".join(words[:5]) if words else (fallback_cover or "فكرة تغيّر نظرتك")


def _apply_psychology_disclaimer(caption: str, pillar: str) -> str:
    if pillar in ("psychology", "society") and PSYCHOLOGY_DISCLAIMER not in caption:
        return f"{caption}\n\nℹ️ {PSYCHOLOGY_DISCLAIMER}"
    return caption


class GeneratorFaultError(RuntimeError):
    """يُرفع عند 5 إخفاقات متتالية في توليد فكرة جديدة وموثّقة — يُبلّغ المالك لإصلاح المولّد دون إيقاف النشر أو نشر مكرر."""


INVALID_SOURCE_MARKERS = (
    "غير معروف", "مجهول", "مخترع", "من خيالي", "بدون مصدر", "لا يوجد",
    "قصة معروفة", "كتاب قديم", "حكمة عامة", "مقولة منتشرة", "من الإنترنت",
    "none", "unknown", "n/a", "anonymous",
)
VALID_SOURCE_ANCHORS = (
    "كتاب", "دراسة", "جامعة", "مجلة", "تاريخ", "ديوان", "موسوعة", "تقرير", "منظمة",
    "معجم", "سيرة", "أطلس", "قاعدة", "بيانات", "رواية", "الأديب", "ابن ", "للإمام",
    "د.", "دكتور", "بروفيسور", "معهد", "مؤرخ", "أرشيف", "القرن", "مأثور", "مأثورة",
    "تراث", "مثَل", "مثل ", "تعليق المتابع", "بيان التأسيس", "harvard", "stanford", "oxford", "nature", "unesco",
)


# V4.78 (بند ١١٧): كلمات رفضها المالك بالحرف — ممنوع تظهر كمصدر.
BANNED_SOURCE_PHRASES = ("صياغة أصلية", "بدون مصدر", "بلا مصدر", "بدون اقتباس", "بلا اقتباس",
                         "من خيالي", "غير موثّق")
# مؤشرات إن الفكرة فيها ادعاء محدد يستحق مصدر: أرقام/سنوات/نسب/دراسات.
_SOURCE_NEEDED_MARKERS = ("دراسة", "أثبت", "أثبتت", "أظهرت", "يشير بحث", "بحسب", "وفق",
                          "إحصاء", "احصاء", "نسبة", "بالمئة", "%", "٪", "بحث", "تقرير")


def source_is_required(context_text: str) -> bool:
    """V4.78 (بند ١١٧): المصدر مطلوب **بس** لو الفكرة فيها رقم أو تاريخ أو ادعاء علمي محدد.
    حكمة/قصة/ملاحظة اجتماعية ⇒ مصدرها فاضي والفكرة تعدّي (قاعدة المالك: «لو في مصدر يتكتب، مفيش خلاص»)."""
    txt = str(context_text or "")
    if not txt.strip():
        return False
    if re.search(r"\d", txt):
        return True
    low = txt.lower()
    return any(m in low for m in _SOURCE_NEEDED_MARKERS)


def validate_grounded_source(source_ref: str, context_text: str = "") -> tuple[bool, str]:
    s = (source_ref or "").strip()
    if not s:
        # مصدر فاضي مسموح إلا لو الفكرة فيها ادعاء محدد
        if source_is_required(context_text):
            return False, ("الفكرة فيها رقم/تاريخ/ادعاء محدد — لازم مصدر يسمّيه "
                           "(اسم الكتاب/الدراسة/الواقعة).")
        return True, ""
    low0 = s.lower()
    if any(bad in s for bad in BANNED_SOURCE_PHRASES) or any(bad in low0 for bad in ("original writing",)):
        return False, f"عبارة المصدر دي مرفوضة ({s}) — اكتب اسم المصدر الحقيقي أو سيبها فاضية."
    words = [w for w in re.split(r"[\s\-—:،]+", s) if len(w) >= 2]
    if len(s) < 10 or len(words) < 2:
        return False, "المصدر ناقص أو عام جداً — يجب ذكر اسم الكتاب أو الدراسة أو الواقعة ومصدرها المحدد."
    low = s.lower()
    if any(bad in low for bad in INVALID_SOURCE_MARKERS):
        return False, f"المصدر غير مقبول أو غير موثّق ({s})."
    has_anchor = any(a in low for a in VALID_SOURCE_ANCHORS)
    has_year = bool(re.search(r"(?:1[0-9]{3}|20[0-2][0-9])", s))
    has_attribution_delim = any(d in s for d in ("-", "—", ":", "،")) and len(words) >= 3
    if not (has_anchor or has_year or has_attribution_delim):
        return False, f"المصدر يفتقر لمؤشر مرجعي واضح (كتاب/دراسة/جامعة/مؤلف/سنة): {s}"
    return True, s




_VERIF_STOPWORDS = {
    "كتاب", "دراسة", "مجلة", "مقال", "موسوعة", "تقرير", "بحث", "تاريخ", "سيرة", "أطلس",
    "في", "من", "على", "عن", "إلى", "الى", "مع", "حول", "بين", "بعد", "قبل", "هذا", "هذه",
    "التي", "الذي", "كان", "كانت", "تكون", "يكون", "أن", "ان", "إن", "لأن", "لان", "هو", "هي",
    "فريق", "نادي", "منتخب", "نتيجة", "نتيجه", "تفاصيل", "عند", "عندما", "حين", "اثناء", "أثناء",
    "يقرر", "يذكر", "يقول", "يرى", "اكد", "أكد", "تشير", "يشير", "فقط", "دايما", "دائما",
    "the", "and", "for", "from", "with", "that", "this", "are", "was", "were", "study", "book", "journal", "report",
}

_NEGATION_MARKERS = {
    "لا", "لم", "لن", "ليس", "ليست", "ليسو", "ليسوا", "غير", "بدون", "عدم", "عكس", "نقيض",
    "خطأ", "خطا", "خاطئ", "خاطئة", "خرافة", "مستحيل", "ينفي", "تنفي", "لايسبب", "لايزيد",
    "not", "never", "no", "false", "myth", "cannot", "cant", "doesnt", "doesn't", "isnt", "isn't", "without", "contrary",
}

_ANTONYM_PAIRS = [
    ({"اطول", "طويل", "طويلة", "الاطول", "longer", "longest"}, {"اقصر", "قصير", "قصيرة", "الاقصر", "shorter", "shortest"}),
    ({"اكبر", "كبير", "كبيرة", "الاكبر", "larger", "largest", "bigger"}, {"اصغر", "صغير", "صغيرة", "الاصغر", "smaller", "smallest"}),
    ({"اعلى", "عالي", "عالية", "الاعلى", "higher", "highest"}, {"اقل", "منخفض", "منخفضة", "الاقل", "lower", "lowest"}),
    ({"يزيد", "تزيد", "زيادة", "يرفع", "ترفع", "يقوي", "تقوي", "يعزز", "تعزز", "increase", "increases", "more"}, {"يقلل", "تقلل", "نقص", "يخفض", "تخفض", "يضعف", "تضعف", "ينقص", "decrease", "decreases", "less", "reduces"}),
    ({"مفيد", "مفيدة", "ينفع", "تنفع", "ايجابي", "ايجابية", "beneficial", "positive"}, {"ضار", "ضارة", "يضر", "تضر", "سلبي", "سلبية", "harmful", "negative"}),
    ({"اقدم", "قديم", "قديمة", "older", "oldest"}, {"احدث", "حديث", "حديثة", "newer", "newest"}),
    ({"شرق", "شرقي", "east", "eastern"}, {"غرب", "غربي", "west", "western"}),
    ({"شمال", "شمالي", "north", "northern"}, {"جنوب", "جنوبي", "south", "southern"}),
    ({"اول", "الاول", "الاولى", "first"}, {"اخر", "الاخير", "الاخيرة", "last"}),
    ({"حقيقي", "حقيقية", "صحيح", "صحيحة", "true", "real"}, {"وهمي", "وهمية", "كاذب", "كاذبة", "false", "fake"}),
    ({"ينجح", "تنجح", "نجاح", "succeed", "success"}, {"يفشل", "تفشل", "فشل", "fail", "failure"}),
]

_SEMANTIC_SYNONYM_GROUPS = [
    ("c_silence", {"صمت", "سكوت", "سكون", "هدوء", "تاني", "تمهل", "تروي", "silence", "calm", "quiet"}),
    ("c_increase", {"يزيد", "تزيد", "زياده", "يرفع", "ترفع", "يعزز", "تعزز", "يقوي", "تقوي", "ينمي", "يضاعف", "boost", "increase", "enhances"}),
    ("c_decrease", {"يقلل", "تقلل", "يخفض", "تخفض", "يضعف", "تضعف", "ينقص", "نقص", "reduce", "decrease", "weakens"}),
    ("c_respect", {"هيبه", "وقار", "احترام", "مكانه", "تقدير", "منزله", "قدر", "مهابه", "dignity", "respect", "prestige"}),
    ("c_person", {"انسان", "شخص", "فرد", "مرء", "رجل", "ناس", "بشر", "person", "human", "people"}),
    ("c_protect", {"يحفظ", "تحفظ", "يصون", "تصون", "يحمي", "تحمي", "يبقي", "preserve", "protect", "keeps"}),
    ("c_anger", {"غضب", "انفعال", "ثوره", "عصبيه", "استفزاز", "توتر", "ضيق", "anger", "rage"}),
    ("c_decision", {"قرار", "قرارات", "اختيار", "حكم", "تصرف", "رد", "decision", "choice"}),
    ("c_council", {"مجلس", "مجالس", "حوار", "نقاش", "اجتماع", "محفل", "لقاء", "gathering", "council"}),
    ("c_focus", {"تركيز", "انتباه", "وعي", "ادراك", "ذهن", "عقل", "تفكير", "focus", "attention", "mind"}),
    ("c_sleep", {"نوم", "نعاس", "راحه", "استراحه", "sleep", "rest"}),
    ("c_memory", {"ذاكره", "تذكر", "حفظ", "استيعاب", "memory", "recall"}),
    ("c_win", {"فاز", "انتصر", "تغلب", "تفوق", "هزم", "غلب", "تقدم", "won", "beat", "defeated"}),
    ("c_duration", {"استمر", "استمرت", "دام", "دامت", "استغرق", "استغرقت", "امتد", "امتدت", "مده", "lasted", "duration"}),
    ("c_participate", {"مشاركه", "شارك", "حضور", "حضر", "اشتراك", "اشترك", "ضم", "ضمت", "participated", "attended"}),
    ("c_wisdom", {"حكمه", "بصيره", "عقلانيه", "رشد", "فهم", "ادب", "سلوك", "wisdom", "insight"}),
    ("c_prevent", {"يمنع", "تمنع", "منع", "يقي", "تقي", "وقايه", "يجنب", "تجنب", "تجنبا", "يتجنب", "تتجنب", "يختصر", "تختصر", "لئلا", "prevent", "prevents", "avoid", "avoids"}),
    ("c_regret", {"ندم", "يندم", "تندم", "حسره", "اسف", "الندم", "ندامه", "regret"}),
]
_TOKEN_TO_CONCEPT: dict[str, str] = {}
for _cid, _words in _SEMANTIC_SYNONYM_GROUPS:
    for _w in _words:
        _TOKEN_TO_CONCEPT[_w] = _cid

# مقدمات التذكير التقريرية (تُجرَّد لإخضاع الادعاء الواقعي بعدها للتحقق الكامل — ممنوع تمرير ادعاء كمجرد نصيحة!)
_PROPOSITIONAL_REMINDER_RE = re.compile(
    r"^(?:و|ف)?(?:تذكر|تذكري|اعلم|اعلمي|لا\s+تنس|لا\s+تنسي|انتبه\s+الي|انتبهي\s+الي|تامل|تيقن|تاكد|لاحظ|اعرف)\s+(?:دائما\s+)?(?:ان|بان)\s+(.+)$"
)

# روابط سببية/تفسيرية داخل جملة نصيحة تفصل جزء النصيحة عن جزء الادعاء الواقعي المضمَّن!
_EMBEDDED_CAUSAL_SPLIT_RE = re.compile(
    r"\s+(?:لان|لانه|لانها|لانهم|اذ\s+ان|حيث\s+ان|فهو|فهي|فهم|فذلك|مما\s+يسبب|مما\s+يؤدي|مما\s+يرفع|مما\s+يقلل|مما\s+يزيد|مما\s+يضعف|مما\s+يمنع|الذي\s+يسبب|التي\s+تسبب|الذي\s+يرفع|التي\s+ترفع|الذي\s+يمنع|التي\s+تمنع)\s+"
)

# أفعال أمر/توجيه سلوكي خالص في بداية الجملة فقط (ليست مقدمات تقريرية!)
_PURE_IMPERATIVE_STARTS = (
    "خذ نفسا", "خذ نفس", "توقف", "توقفي", "جرب", "جربي", "احرص", "احرصي",
    "ابدا", "ابدئي", "تجنب", "تجنبي", "اسمع", "استمع", "استمعي", "تامل", "تاملي",
    "حاول", "حاولي", "اجعل", "اجعلي", "طبق", "طبقي", "خصص", "راقب", "احفظ",
    "فكر قبل", "قبل ان ترد", "لا تتسرع", "لا ترفع صوتك", "لا تجادل", "ابتعد عن",
    "شاركنا", "اخبرنا", "اسال نفسك", "تنفس", "تمهل", "اصمت",
)

# أفعال ومؤشرات تقريرية تدل على ادعاء واقعي عن العالم (وليس مجرد توصية سلوكية!)
_DECLARATIVE_FACT_VERBS = {
    "يزيد", "تزيد", "يقلل", "تقلل", "يرفع", "ترفع", "يخفض", "تخفض", "يسبب", "تسبب",
    "يمنع", "تمنع", "يؤدي", "تؤدي", "يحتوي", "تحتوي", "يتكون", "تتكون", "يعد", "تعد",
    "يعتبر", "تعتبر", "يقع", "تقع", "تاسس", "تاسست", "اكتشف", "اكتشفت", "اثبت", "اثبتت",
    "اظهر", "اظهرت", "كشف", "كشفت", "يعالج", "تعالج", "يدمر", "تدمر", "يحسن", "تحسن",
    "يضعف", "تضعف", "يقوي", "تقوي", "يعزز", "تعزز", "يحمي", "تحمي", "يضر", "تضر",
    "يؤثر", "تؤثر", "ينتج", "تنتج", "يستغرق", "تستغرق", "يبلغ", "تبلغ", "يصل", "تصل",
    "ولد", "ولدت", "توفي", "توفيت", "مات", "ماتت", "الف", "الفت", "فاز", "فازت", "خسر",
    "استمر", "استمرت", "يحفز", "تحفز", "يطيل", "تطيل", "يقصر", "تقصر", "يشفي", "تشفي",
    "يدوم", "تدوم", "يتضاعف", "تتضاعف", "ينخفض", "تنخفض", "يرتفع", "ترتفع",
}

_FACTUAL_ASSERTION_CUES = (
    "اثبتت", "اظهرت", "كشفت", "اكتشف", "دراسه", "ابحاث", "بحث علمي", "تقرير",
    "احصائيه", "نسبه", "في عام", "في سنه", "في القرن", "تاريخيا", "علميا",
    "وفقا", "بحسب", "حسب ", "يبلغ عدد", "تبلغ نسبه", "تشير الدراسات", "اثبت العلم",
)

_UNIT_CANON = {
    "يوم": "day", "ايام": "day", "يوما": "day", "يومين": "day", "day": "day", "days": "day",
    "شخص": "person", "اشخاص": "person", "شخصا": "person", "شخصين": "person", "فرد": "person", "افراد": "person", "انسان": "person", "ناس": "person", "person": "person", "people": "person", "persons": "person",
    "ساعة": "hour", "ساعه": "hour", "ساعات": "hour", "ساعتين": "hour", "hour": "hour", "hours": "hour",
    "دقيقة": "minute", "دقيقه": "minute", "دقائق": "minute", "دقيقتين": "minute", "minute": "minute", "minutes": "minute",
    "ثانية": "second", "ثانيه": "second", "ثوان": "second", "ثواني": "second", "second": "second", "seconds": "second",
    "اسبوع": "week", "اسابيع": "week", "اسبوعين": "week", "week": "week", "weeks": "week",
    "شهر": "month", "اشهر": "month", "شهور": "month", "شهرين": "month", "month": "month", "months": "month",
    "سنة": "year", "سنه": "year", "سنوات": "year", "سنين": "year", "عام": "year", "اعوام": "year", "عاما": "year", "year": "year", "years": "year",
    "قرن": "century", "قرون": "century", "century": "century", "centuries": "century",
    "متر": "meter", "امتار": "meter", "مترا": "meter", "meter": "meter", "meters": "meter",
    "كيلومتر": "km", "كيلومترات": "km", "كم": "km", "km": "km",
    "دولة": "country", "دوله": "country", "دول": "country", "بلد": "country", "بلدان": "country", "country": "country", "countries": "country",
    "مدينة": "city", "مدينه": "city", "مدن": "city", "city": "city", "cities": "city",
    "كتاب": "book", "كتب": "book", "كتابا": "book", "book": "book", "books": "book",
    "مرة": "time", "مره": "time", "مرات": "time", "time": "time", "times": "time",
    "نقطة": "point", "نقطه": "point", "نقاط": "point", "هدف": "goal", "اهداف": "goal",
    "بالمئة": "pct", "بالمئه": "pct", "في المئة": "pct", "%": "pct", "percent": "pct",
}

_AR_WORD_CH = r"\u0621-\u064A\u0671-\u06D3a-z0-9"

_DIRECTIONAL_REL_PATTERNS = [
    ("win", rf"([{_AR_WORD_CH}]+(?:\s+[{_AR_WORD_CH}]+)?)\s+(?:فاز|تغلب|انتصر|تفوق|تقدم)\s+علي\s+([{_AR_WORD_CH}]+(?:\s+[{_AR_WORD_CH}]+)?)"),
    ("win", rf"([{_AR_WORD_CH}]+(?:\s+[{_AR_WORD_CH}]+)?)\s+(?:هزم|غلب|اسقط|سحق|beat|defeated)\s+([{_AR_WORD_CH}]+(?:\s+[{_AR_WORD_CH}]+)?)"),
    ("greater", rf"([{_AR_WORD_CH}]+)\s+(?:اكبر|اطول|اعلي|اقوي|اغني|اقدم|اسرع|اكثر|larger|longer|higher|older|faster)\s+(?:من|than)\s+([{_AR_WORD_CH}]+)"),
    ("lesser", rf"([{_AR_WORD_CH}]+)\s+(?:اصغر|اقصر|اقل|اضعف|افقر|احدث|ابطا|smaller|shorter|lower|newer|slower)\s+(?:من|than)\s+([{_AR_WORD_CH}]+)"),
    ("before", rf"([{_AR_WORD_CH}]+)\s+(?:سبق|سبقت|preceded)\s+([{_AR_WORD_CH}]+)"),
    ("before", rf"(?:تاسس|تاسست|بني|بنيت|وقع|وقعت|حدث|حدثت|ظهر|ظهرت|اكتشف|اكتشفت)\s+([{_AR_WORD_CH}]+)\s+قبل\s+([{_AR_WORD_CH}]+)"),
]

_ARABIC_INDIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _norm_ar_plain(text: str) -> str:
    clean = (text or "").translate(_ARABIC_INDIC_DIGITS)
    clean = re.sub(r"[\u064B-\u065F\u0670]", "", clean.lower())
    clean = re.sub(r"[أإآ]", "ا", clean).replace("ة", "ه").replace("ى", "ي")
    clean = re.sub(r"<[^>]+>", " ", clean)
    clean = re.sub(r"[،؛؟«»ـ,;:!?()\[\]{}\"]+", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean


def _stem_ar_token(w: str) -> str:
    s = w
    for pref in ("وال", "فال", "بال", "كال", "لل", "ال"):
        if s.startswith(pref) and len(s) >= len(pref) + 3:
            s = s[len(pref):]
            break
    if s in _TOKEN_TO_CONCEPT:
        return s
    if len(s) >= 4 and s[0] in ("و", "ف", "ب", "ل", "ك") and s[1:] in _TOKEN_TO_CONCEPT:
        return s[1:]
    for suff in ("ها", "هم", "نا", "ين", "ون", "ات", "ك", "ه"):
        if s.endswith(suff) and len(s) >= len(suff) + 3:
            cand = s[:-len(suff)]
            if cand in _TOKEN_TO_CONCEPT or len(cand) >= 3:
                return cand
    return s


def _verif_tokens(text: str) -> set[str]:
    clean = re.sub(rf"[^{_AR_WORD_CH}\s]", " ", _norm_ar_plain(text))
    tokens = set()
    for w in clean.split():
        if w in _VERIF_STOPWORDS or w in _NEGATION_MARKERS:
            continue
        st = _stem_ar_token(w)
        if len(st) >= 3 and st not in _VERIF_STOPWORDS and st not in _NEGATION_MARKERS:
            tokens.add(st)
    return tokens


def _verif_concepts(text: str) -> set[str]:
    concepts = {_TOKEN_TO_CONCEPT.get(tok, tok) for tok in _verif_tokens(text)}
    if _has_avoidance_purpose(text):
        concepts.add("c_prevent")
    return concepts


def _extract_raw_words(text: str) -> list[str]:
    clean = re.sub(rf"[^{_AR_WORD_CH}\s']", " ", _norm_ar_plain(text))
    return [w for w in clean.split() if w]


_NON_NEGATING_IDIOMS_RE = re.compile(
    r"(?:بلا\s+شك|دون\s+شك|لا\s+شك|لا\s+ريب|لا\s+جدال|لا\s+مراء|لا\s+يختلف\s+اثنان|لا\s+يختلف\s+احد|no\s+doubt|without\s+doubt)"
)
# صيغ غائية للوقاية/التجنب («حتى لا يندم»، «كي لا يقع»، «لكي لا يضيع»، «لئلا يندم») = منع/وقاية وليست نفياً للادعاء!
_AVOIDANCE_PURPOSE_RE = re.compile(
    r"(?:حتي\s+لا|كي\s+لا|لكي\s+لا|خوفا\s+من\s+ان\s+لا|خشيه\s+ان\s+لا|لئلا|كيلا|so\s+that\s+\w+\s+does\s+not|lest)(?:\s|$)"
)
_CLAUSE_SPLIT_RE = re.compile(
    r"[،؛,;]+|\s+(?:ولكن|لكن|لكنه|لكنها|لكنهم|غير\s+ان|بينما|اما|الا\s+ان|however|whereas|although|but)\s+"
)


def _split_clauses(text: str) -> list[str]:
    clean = re.sub(r"<[^>]+>", " ", (text or ""))
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return []
    parts = [p.strip() for p in _CLAUSE_SPLIT_RE.split(clean) if len(p.strip()) >= 8]
    return parts or [clean]


def _has_avoidance_purpose(text: str) -> bool:
    return bool(_AVOIDANCE_PURPOSE_RE.search(_norm_ar_plain(text)))


def _has_negation(text: str) -> bool:
    cleaned = _NON_NEGATING_IDIOMS_RE.sub(" ", _norm_ar_plain(text))
    # صيغة «حتى لا يندم / كي لا / لئلا» هي صيغة وقاية/منع وليست نفياً للادعاء!
    cleaned = _AVOIDANCE_PURPOSE_RE.sub(" ", cleaned)
    return any(w in _NEGATION_MARKERS for w in _extract_raw_words(cleaned))


def _has_antonym_contradiction(claim_text: str, evidence_text: str) -> bool:
    c_words = set(_extract_raw_words(claim_text))
    e_words = set(_extract_raw_words(evidence_text))
    c_norm = c_words | {_stem_ar_token(w) for w in c_words}
    e_norm = e_words | {_stem_ar_token(w) for w in e_words}
    for side_a, side_b in _ANTONYM_PAIRS:
        if (c_norm & side_a) and (e_norm & side_b) and not (e_norm & side_a):
            return True
        if (c_norm & side_b) and (e_norm & side_a) and not (e_norm & side_b):
            return True
    return False


def _canon_unit(word: str) -> str:
    w = _norm_ar_plain(word).strip()
    if w in _UNIT_CANON:
        return _UNIT_CANON[w]
    if w.startswith("ال") and w[2:] in _UNIT_CANON:
        return _UNIT_CANON[w[2:]]
    return w[2:] if (w.startswith("ال") and len(w) >= 5) else w


def _extract_number_unit_pairs(text: str) -> set[tuple[str, str]]:
    norm = _norm_ar_plain(text)
    pairs: set[tuple[str, str]] = set()
    for m in re.finditer(rf"\b(\d+(?:\.\d+)?)\s*(%|[{_AR_WORD_CH}]{{2,}})", norm):
        num, raw_u = m.group(1), m.group(2)
        u = _canon_unit(raw_u)
        if u and u not in _VERIF_STOPWORDS:
            pairs.add((num, u))
    for m in re.finditer(rf"([{_AR_WORD_CH}]{{3,}})\s+(\d+(?:\.\d+)?)\b", norm):
        raw_u, num = m.group(1), m.group(2)
        u = _canon_unit(raw_u)
        if u in _UNIT_CANON.values():
            pairs.add((num, u))
    return pairs


def _extract_numbers(text: str) -> set[str]:
    return set(re.findall(r"\b\d+(?:\.\d+)?%?\b", _norm_ar_plain(text)))


def _entity_core_tokens(phrase: str) -> set[str]:
    raw = _extract_raw_words(phrase)
    out = set()
    for w in raw:
        w_bare = w[2:] if (w.startswith("ال") and len(w) >= 4) else w
        if w in _VERIF_STOPWORDS or w_bare in _VERIF_STOPWORDS or w in _NEGATION_MARKERS:
            continue
        out.add(w_bare)
        out.add(w)
    return out


def _extract_directional_relations(text: str) -> list[tuple[str, set[str], set[str]]]:
    norm = _norm_ar_plain(text)
    rels: list[tuple[str, set[str], set[str]]] = []
    for rel_kind, pat in _DIRECTIONAL_REL_PATTERNS:
        for m in re.finditer(pat, norm):
            subj = _entity_core_tokens(m.group(1))
            obj = _entity_core_tokens(m.group(2))
            if subj and obj and subj != obj:
                rels.append((rel_kind, subj, obj))
    return rels


def _has_directional_contradiction(claim_text: str, evidence_text: str) -> bool:
    c_rels = _extract_directional_relations(claim_text)
    if not c_rels:
        return False
    e_rels = _extract_directional_relations(evidence_text)
    if not e_rels:
        return False
    for c_kind, c_subj, c_obj in c_rels:
        for e_kind, e_subj, e_obj in e_rels:
            if c_kind == e_kind and (c_subj & e_obj) and (c_obj & e_subj):
                return True
            if ((c_kind == "greater" and e_kind == "lesser") or (c_kind == "lesser" and e_kind == "greater")):
                if (c_subj & e_subj) and (c_obj & e_obj):
                    return True
    return False


def _split_sentences(text: str) -> list[str]:
    clean = re.sub(r"<[^>]+>", " ", (text or ""))
    clean = re.sub(r"\s+", " ", clean).strip()
    if not clean:
        return []
    parts = [p.strip() for p in re.split(r"[.!؟?\n؛]+", clean) if len(p.strip()) >= 12]
    return parts or [clean]


def _has_declarative_factual_markers(norm_text: str, raw_text: str) -> bool:
    """يكشف وجود أي ادعاء واقعي (أرقام، وحدات، علاقات مقارنة، مؤشرات دراسات، أو أفعال تقريرية عن العالم)."""
    if _extract_numbers(raw_text) or _extract_number_unit_pairs(raw_text) or _extract_directional_relations(raw_text):
        return True
    if any(fc in norm_text for fc in _FACTUAL_ASSERTION_CUES):
        return True
    words = _extract_raw_words(raw_text)
    for w in words:
        bare = w[1:] if (len(w) >= 4 and w[0] in ("و", "ف", "ل")) else w
        if w in _DECLARATIVE_FACT_VERBS or bare in _DECLARATIVE_FACT_VERBS:
            return True
    return False


def analyze_sentence_advice_and_claims(sentence: str, *, is_practical_section: bool = False) -> tuple[str, list[str], list[str]]:
    """
    محلّل محافظ على مستوى الجمل والعبارات (V4.10) — لا يعتمد على كلمة مفتاح واحدة:
      - يجرّد مقدمات التذكير التقريرية («تذكّر أن ...»، «اعلم أن ...»، «لا تنس أن ...») ويعامل ما بعدها كادعاء واقعي تماماً كأنه بلا مقدمة!
      - يفصل الجمل المختلطة (نصيحة + تعليل سببي مثل «تجنب القهوة لأنها ترفع ضغط العين») إلى جزء نصيحة + ادعاء واقعي مضمَّن يتطلب دليلاً!
      - النصيحة الخالصة (`advice_no_claim`) تمر فقط إذا بدأت بصيغة أمر/توجيه سلوكي واضح وخلَت تماماً من الأرقام والروابط السببية والأفعال التقريرية.
      - عند أي التباس -> محافظ (`factual_claim` / `advice_with_factual_claim`)!
    يعيد: (classification, extracted_factual_claims, extracted_pure_advice)
    """
    s = (sentence or "").strip()
    if len(s) < 15 or s.endswith(("؟", "?")):
        return "question_or_cta", [], []
    norm = _norm_ar_plain(s)
    if any(cta in norm for cta in ("شاركنا رايك", "احفظ الفكره", "ما رايك", "اخبرنا بتجربتك", "#hekayax")):
        return "question_or_cta", [], []

    # 1) مقدمة تذكير تقريرية («تذكّر أن X»، «اعلم أن X»، «لا تنس أن X») -> X ادعاء واقعي دائماً!
    m_rem = _PROPOSITIONAL_REMINDER_RE.match(norm)
    if m_rem:
        inner_prop = m_rem.group(1).strip()
        if len(inner_prop) >= 8:
            return "advice_with_factual_claim", [s], []

    # 2) جملة مختلطة (نصيحة + رابط سببي/تفسيري مثل «لأن / لأنها / فهو / مما يسبب...»)
    causal_parts = [p.strip() for p in _EMBEDDED_CAUSAL_SPLIT_RE.split(norm) if len(p.strip()) >= 6]
    if len(causal_parts) >= 2:
        lead_part = causal_parts[0]
        embedded_props = causal_parts[1:]
        lead_is_imp = any(lead_part.startswith(cue) for cue in _PURE_IMPERATIVE_STARTS)
        # إذا كان الجزء التفسيري يحمل أي حقيقة/رقم/فعل تقريري (أو أي التباس) -> يُفرض التحقق من الجملة!
        if any(_has_declarative_factual_markers(ep, ep) or len(_verif_tokens(ep)) >= 2 for ep in embedded_props):
            adv_out = [lead_part] if lead_is_imp else []
            return "advice_with_factual_claim", [s], adv_out

    # 3) فحص صيغة الأمر/التوجيه الخالص الخالي من أي ادعاء واقعي أو رقم أو فعل تقريري
    starts_pure_imp = any(norm.startswith(cue) for cue in _PURE_IMPERATIVE_STARTS)
    has_fact = _has_declarative_factual_markers(norm, s)
    if (starts_pure_imp or is_practical_section) and not has_fact:
        # تحقق إضافي محافظ: إذا كان في قسم التطبيق العملي لكنه لا يبدأ بصيغة توجيه واضحة -> محافظ، يعامل كادعاء!
        if starts_pure_imp:
            return "advice_no_claim", [], [s]
        # جملة في قسم التطبيق العملي بلا فعل أمر صريح ولا مؤشر توجيهي (قد تكون معلومة متخفية) -> محافظ!
        if any(f" {cue}" in f" {norm}" for cue in _PURE_IMPERATIVE_STARTS):
            return "advice_no_claim", [], [s]
        return "factual_claim", [s], []

    if starts_pure_imp and has_fact:
        return "advice_with_factual_claim", [s], []

    if has_fact or len(_verif_tokens(s)) >= 3:
        return "factual_claim", [s], []
    return "question_or_cta", [], []


def classify_sentence_claim_type(sentence: str, *, is_practical_section: bool = False) -> str:
    kind, _, _ = analyze_sentence_advice_and_claims(sentence, is_practical_section=is_practical_section)
    return kind


def _evaluate_excerpt_supports_claim(claim_text: str, source_ref: str, cand_text: str) -> tuple[bool, str, str, float, str]:
    """
    فصل صارم بين:
      - `supported`: اقتباس حرفي أو إعادة صياغة أمينة يسندها المقطع المرجعي بالكامل دون أي تناقض.
      - `contradicted`: المرجع يناقض الادعاء صراحةً (عكس اتجاه، أضداد، نفي معاكس، أو رقم/كمية مختلفة عن رقم مذكور في المرجع).
      - `insufficient`: المرجع موجود ولا يناقض الادعاء صراحةً، لكنه لا يحتوي دليلاً كافياً يُسنده (مثلاً رقم غير مذكور أصلاً في المرجع).
    """
    src_concepts = _verif_concepts(source_ref)
    claim_concepts = _verif_concepts(claim_text) - src_concepts
    if len(claim_concepts) < 2:
        return False, "insufficient", "", 0.0, "الادعاء عام جداً ولا يحتوي مفاهيم كافية قابلة للتحقق خارج اسم المرجع."

    # مطابقة الاقتباس الحرفي المباشر (بعد تطبيع التشكيل والترقيم فقط)
    norm_claim_clean = _norm_ar_plain(claim_text)
    norm_cand_clean = _norm_ar_plain(cand_text)
    claim_neg = _has_negation(claim_text)
    claim_nums = _extract_numbers(claim_text) - _extract_numbers(source_ref)
    claim_num_units = _extract_number_unit_pairs(claim_text) - _extract_number_unit_pairs(source_ref)
    claim_dir_rels = _extract_directional_relations(claim_text)

    sentences = _split_sentences(cand_text)
    windows = list(sentences)
    for i in range(len(sentences) - 1):
        windows.append(f"{sentences[i]}. {sentences[i + 1]}")

    # فحص الاقتباس الحرفي الصريح أولاً
    if len(norm_claim_clean) >= 18 and norm_claim_clean in norm_cand_clean:
        for seg in windows:
            if norm_claim_clean in _norm_ar_plain(seg):
                return True, "supported", seg[:280], 1.0, "اقتباس حرفي مطابق للمقطع المرجعي."

    best_supported_excerpt = ""
    best_supported_score = 0.0
    saw_contradiction = False
    best_contradict_excerpt = ""
    contradict_reason = ""

    for seg in windows:
        seg_concepts = _verif_concepts(seg)
        if not seg_concepts:
            continue
        overlap_concepts = claim_concepts & seg_concepts
        coverage = len(overlap_concepts) / float(len(claim_concepts))
        if coverage < 0.50 or len(overlap_concepts) < 2:
            continue

        # تحديد العبارة الفرعية الأقرب لنفس الادعاء داخل النافذة (V4.13):
        # ممنوع إعلان «متعارض» من كلمة أو رقم أو ضد في عبارة أو جملة ثانية تتكلم عن موضوع آخر!
        seg_clauses = _split_clauses(seg)
        best_cl_txt = ""
        best_cl_cov = 0.0
        for cl_part in seg_clauses:
            cl_conc = _verif_concepts(cl_part)
            cl_ov = claim_concepts & cl_conc
            cl_cov = len(cl_ov) / float(len(claim_concepts))
            if len(cl_ov) >= 2 and cl_cov > best_cl_cov:
                best_cl_cov = cl_cov
                best_cl_txt = cl_part
        has_same_claim_clause = bool(best_cl_txt and best_cl_cov >= 0.50)

        # 1) عكس اتجاه العلاقة (يتطلب مطابقة نفس الطرفين في نفس العلاقة -> تناقض صريح!)
        if _has_directional_contradiction(claim_text, seg):
            saw_contradiction = True
            if not best_contradict_excerpt:
                best_contradict_excerpt = (best_cl_txt or seg)[:280]
                contradict_reason = "عكس اتجاه العلاقة بين الأطراف مقارنة بالمقطع المرجعي."
            continue

        if claim_dir_rels:
            seg_rels = _extract_directional_relations(seg)
            dir_matched = any(
                (ck == ek and (cs & es) and (co & eo))
                for ck, cs, co in claim_dir_rels
                for ek, es, eo in seg_rels
            )
            if not dir_matched:
                continue

        # 2) فحص أزواج (الرقم + الوحدة) والأرقام على العبارة المطابقة لنفس الادعاء فقط:
        if claim_num_units:
            target_seg_for_num = best_cl_txt if has_same_claim_clause else seg
            seg_num_units = _extract_number_unit_pairs(seg)
            if not claim_num_units.issubset(seg_num_units):
                if has_same_claim_clause:
                    cl_num_units = _extract_number_unit_pairs(target_seg_for_num)
                    cl_units_only = {u for _, u in cl_num_units}
                    if any(u in cl_units_only for _, u in claim_num_units):
                        saw_contradiction = True
                        if not best_contradict_excerpt:
                            best_contradict_excerpt = target_seg_for_num[:280]
                            contradict_reason = "تعارض في الكمية أو تبديل الأرقام بين الوحدات مقارنة بالمقطع المرجعي."
                continue

        if claim_nums:
            seg_nums = _extract_numbers(seg) - _extract_numbers(source_ref)
            if not claim_nums.issubset(seg_nums):
                if has_same_claim_clause:
                    cl_nums = _extract_numbers(best_cl_txt) - _extract_numbers(source_ref)
                    claim_pcts = {n for n in claim_nums if n.endswith("%")}
                    cl_pcts = {n for n in cl_nums if n.endswith("%")}
                    if claim_pcts and cl_pcts and not claim_pcts.issubset(cl_pcts):
                        saw_contradiction = True
                        if not best_contradict_excerpt:
                            best_contradict_excerpt = best_cl_txt[:280]
                            contradict_reason = f"تعارض صريح في النسبة المئوية: الادعاء يذكر {sorted(claim_pcts)} بينما المرجع يذكر {sorted(cl_pcts)}."
                continue

        # 3) فحص النفي والأضداد داخل العبارة المطابقة لنفس الادعاء فقط (V4.13):
        # إذا لم توجد عبارة واحدة تغطي نفس الادعاء -> لا يُعلَن «متعارض» أبداً؛ يُحوّل للمراجعة كغير مسند!
        if has_same_claim_clause:
            cl_neg = _has_negation(best_cl_txt)
            # إذا كان أحد الطرفين بصيغة منع/وقاية (`c_prevent`) والآخر يحوي أداة نفي غائي/تجنّبي (`بدون/دون/عدم/حتى لا`)
            # فلا يُوسَم كتناقض لمجرد صياغة النفي (يُقيَّم بالإسناد أو يُحوّل للمراجعة كغير مسند)!
            either_prevent_avoid = ("c_prevent" in claim_concepts or "c_prevent" in _verif_concepts(best_cl_txt)) and (
                _has_avoidance_purpose(claim_text) or _has_avoidance_purpose(best_cl_txt)
                or any(w in _extract_raw_words(claim_text) + _extract_raw_words(best_cl_txt) for w in ("بدون", "عدم", "دون"))
            )
            neg_conflict = (claim_neg != cl_neg) and (not either_prevent_avoid)
            antonym_hit = (best_cl_cov >= 0.55) and _has_antonym_contradiction(claim_text, best_cl_txt)
            if neg_conflict or antonym_hit:
                saw_contradiction = True
                if not best_contradict_excerpt:
                    best_contradict_excerpt = best_cl_txt[:280]
                    contradict_reason = "تعارض دلالي أو نفي صريح داخل نفس العبارة المرجعية للادعاء."
                continue
        else:
            # المفاهيم مبعثرة عبر جملتين بلا عبارة واحدة تغطي الادعاء -> لا نقبله ولا نتهمه بالتناقض (insufficient)
            if (claim_neg != _has_negation(seg)) or _has_antonym_contradiction(claim_text, seg):
                continue

        if coverage > best_supported_score:
            best_supported_score = coverage
            best_supported_excerpt = seg[:280]

    if best_supported_excerpt:
        return True, "supported", best_supported_excerpt, round(best_supported_score, 3), "دليل متسق يسند معنى الادعاء."
    if saw_contradiction:
        return False, "contradicted", best_contradict_excerpt, 0.0, contradict_reason or "تعارض صريح مع المقطع المرجعي."
    return False, "insufficient", "", 0.0, "المرجع لا يحتوي دليلاً كافياً يُسند هذا الادعاء."


def _query_wikipedia_source(query: str, lang: str = "ar") -> list[dict]:
    # V4.44 (بند 3): سياسة ويكيميديا الجديدة بتحسب الـUA غير المعرّف أبطأ بكتير — لازم تعريف واضح
    # فيه اسم الأداة + رابط/إيميل للتواصل. الـUA مبنى من APP_VERSION عشان يفضل محدّث مع كل نسخة.
    r = HTTP_GET.get(
        f"https://{lang}.wikipedia.org/w/api.php",
        params={"action": "query", "list": "search", "srsearch": query[:140], "srlimit": 3, "format": "json"},
        headers={"User-Agent": WIKIMEDIA_USER_AGENT},
        timeout=8,
    )
    if not r.ok:
        return []
    hits = ((r.json() or {}).get("query") or {}).get("search") or []
    out = []
    for h in hits:
        title = str(h.get("title") or "").strip()
        snippet = str(h.get("snippet") or "").strip()
        if not title:
            continue
        extract_txt = ""
        try:
            r_ex = HTTP_GET.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={"action": "query", "prop": "extracts", "exintro": "1", "explaintext": "1", "titles": title, "format": "json"},
                headers={"User-Agent": WIKIMEDIA_USER_AGENT},
                timeout=6,
            )
            if r_ex.ok:
                pages = ((r_ex.json() or {}).get("query") or {}).get("pages") or {}
                for pg in pages.values():
                    if isinstance(pg, dict) and pg.get("extract"):
                        extract_txt = str(pg["extract"])[:1500]
                        break
        except Exception:
            pass
        out.append({
            "provider": f"wikipedia_{lang}",
            "title": title,
            "text": f"{title}. {extract_txt or snippet}",
            "url": f"https://{lang}.wikipedia.org/wiki/{title.replace(' ', '_')}",
        })
    return out


def _query_openlibrary_source(query: str) -> list[dict]:
    r = HTTP_GET.get(
        "https://openlibrary.org/search.json",
        params={"q": query[:120], "limit": 3},
        headers={"User-Agent": f"HekayaX-SourceVerifier/{APP_VERSION}"},
        timeout=8,
    )
    if not r.ok:
        return []
    docs = (r.json() or {}).get("docs") or []
    out = []
    for d in docs:
        title = str(d.get("title") or "").strip()
        authors = " ".join(str(a) for a in (d.get("author_name") or [])[:3])
        key = str(d.get("key") or "")
        first_sent = d.get("first_sentence")
        desc = first_sent[0] if isinstance(first_sent, list) and first_sent else (str(first_sent) if isinstance(first_sent, str) else "")
        if title:
            out.append({
                "provider": "openlibrary",
                "title": f"{title} — {authors}".strip(" —"),
                "text": f"{title} {authors}. {desc} {' '.join(str(s) for s in (d.get('subject') or [])[:6])}",
                "url": f"https://openlibrary.org{key}" if key else "https://openlibrary.org",
            })
    return out


def _query_crossref_source(query: str) -> list[dict]:
    r = HTTP_GET.get(
        "https://api.crossref.org/works",
        params={"query": query[:120], "rows": 3},
        headers={"User-Agent": f"HekayaX-SourceVerifier/{APP_VERSION}"},
        timeout=8,
    )
    if not r.ok:
        return []
    items = ((r.json() or {}).get("message") or {}).get("items") or []
    out = []
    for it in items:
        titles = it.get("title") or []
        title = str(titles[0] if titles else "").strip()
        authors = " ".join(
            f"{a.get('given', '')} {a.get('family', '')}".strip()
            for a in (it.get("author") or [])[:3]
        )
        doi = str(it.get("DOI") or "")
        if title:
            out.append({
                "provider": "crossref",
                "title": title,
                "text": f"{title} {authors}. {it.get('abstract', '')}",
                "url": f"https://doi.org/{doi}" if doi else "",
            })
    return out


def _fetch_source_candidates(src: str) -> tuple[list[dict], int, int]:
    low_src = src.lower()
    queries_to_run = [
        ("wikipedia_ar", lambda: _query_wikipedia_source(src, "ar")),
        ("wikipedia_en", lambda: _query_wikipedia_source(src, "en")),
    ]
    if any(k in low_src for k in ("كتاب", "ديوان", "رواية", "مؤلف", "ابن ", "book", "author")):
        queries_to_run.append(("openlibrary", lambda: _query_openlibrary_source(src)))
    if any(k in low_src for k in ("دراسة", "جامعة", "مجلة", "تقرير", "معهد", "study", "journal", "harvard", "stanford", "oxford", "nature")):
        queries_to_run.append(("crossref", lambda: _query_crossref_source(src)))

    candidates: list[dict] = []
    network_errors = 0
    for prov_name, fn in queries_to_run:
        try:
            hits = fn()
            candidates.extend(hits)
        except Exception as exc:
            network_errors += 1
            log_warning("brain", f"verify_source_reference ({prov_name})", exc)
    return candidates, network_errors, len(queries_to_run)


def _authoritative_source_check(src: str) -> dict:
    """V4.80 (بند ١٧٧): الفحص المرجعي الوحيد لوجود المصدر (Crossref/ويكيبيديا) — مصدر واحد
    للوج والتقرير المخزّن مع بعض.

    بيحترم نفس مفتاح التحقق (SOURCE_VERIFICATION_ENABLED) — لو مقفول (زي الاختبارات المعزولة)
    مفيش أي نداء شبكة ومفيش نتيجة.
    """
    if not str(src or "").strip():
        return {}
    if not SOURCE_VERIFICATION_ENABLED:
        return {}
    try:
        from core.quote_guard import verify_source_title as _vst
        _auth = _vst(str(src)) or {}
    except Exception as _exc:  # noqa: BLE001
        log_warning("brain", "authoritative_source_check_failed", _exc)
        return {}
    print(f"SOURCE_CHECK: source_found={bool(_auth.get('source_exists'))} "
          f"provider={_auth.get('provider') or '-'} status={_auth.get('status')} "
          f"crossref_hits={_auth.get('crossref_hits', 0)}", flush=True)
    return _auth


def verify_source_reference(source_ref: str, title: str = "", core_concept: str = "", **kwargs) -> dict:
    """غلاف: فحص مرجعي واحد + ضمان إن النتيجة المخزّنة فيها نفس `source_check`."""
    _auth = _authoritative_source_check(source_ref)
    out = _verify_source_reference_core(source_ref, title, core_concept, _auth_in=_auth, **kwargs)
    if isinstance(out, dict):
        out.setdefault("source_check", _auth)
    return out


def _verify_source_reference_core(
    source_ref: str,
    title: str = "",
    core_concept: str = "",
    *,
    claim_verifier_fn=None,
    extra_claims: list[str] | None = None,
    advice_skipped: list[str] | None = None,
    _auth_in: dict | None = None,
) -> dict:
    src = (source_ref or "").strip()
    adv_list = list(advice_skipped or [])

    raw_claims: list[str] = []
    primary_claim = f"{title}. {core_concept}".strip(". ")
    if primary_claim:
        p_kind, p_claims, p_adv = analyze_sentence_advice_and_claims(primary_claim)
        for pc in p_claims:
            if pc not in raw_claims:
                raw_claims.append(pc)
        for pa in p_adv:
            if pa not in adv_list:
                adv_list.append(pa)
    for ec in (extra_claims or []):
        ec_s = str(ec or "").strip()
        if not ec_s:
            continue
        _, ec_claims, ec_adv = analyze_sentence_advice_and_claims(ec_s)
        for c_item in ec_claims:
            if c_item not in raw_claims:
                raw_claims.append(c_item)
        for a_item in ec_adv:
            if a_item not in adv_list:
                adv_list.append(a_item)

    if not raw_claims and not src and not adv_list:
        # V4.78 (بند ١١٧): مصدر فاضي + مفيش ادعاء واقعي = محتوى تحريري داخلي مقبول.
        # (المصدر الفاضي بقى هو علامة «مفيش مصدر» بدل العبارة المرفوضة.)
        return {
            "verified": True,
            "source_exists": False,
            "claim_supported": True,
            "status": "editorial_internal",
            "label_ar": "محتوى تحريري داخلي — بلا مصدر خارجي ولا ادعاء واقعي",
            "provider": "internal_editorial",
            "matched_title": "",
            "evidence_url": "",
            "evidence_excerpt": "",
            "claims_checked": 0,
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [],
            "contradicted_claims": [],
            "stopped_claims": [],
            "confidence": 1.0,
            "reason": "مفيش مصدر ومفيش ادعاء واقعي — محتوى تحريري داخلي.",
        }
    if not raw_claims and adv_list:
        return {
            "verified": True,
            "source_exists": False,
            "claim_supported": True,
            "status": "advice_only_no_claim",
            "label_ar": "نصيحة عملية خالصة (لا تتضمن ادعاءً واقعياً يحتاج مصدراً)",
            "provider": "advice_classifier",
            "matched_title": "",
            "evidence_url": "advice://no-factual-claim",
            "evidence_excerpt": adv_list[0][:240],
            "claims_checked": 0,
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [],
            "contradicted_claims": [],
            "stopped_claims": [],
            "confidence": 1.0,
            "reason": f"نصيحة عملية خالصة خالية من الحقائق والأرقام ({len(adv_list)} جملة نصيحة) — لا تحتاج مصدراً خارجياً.",
        }

    if not src:
        # V4.78 (بند ١١٧): مصدر فاضي = مسار المحتوى التحريري الداخلي (كان معلَّم بعبارة «صياغة أصلية»
        # اللي المالك رفضها). الادعاءات المحافظة بتتسجل في التقرير، والحزمة ماتفشلش عشانها.
        return {
            "verified": True,
            "source_exists": False,
            "claim_supported": False,
            "status": "editorial_internal",
            "label_ar": "محتوى تحريري داخلي — بلا مصدر خارجي",
            "provider": "internal_editorial",
            "matched_title": "",
            "evidence_url": "",
            "evidence_excerpt": "",
            "claims_checked": len(raw_claims),
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [c[:180] for c in raw_claims],
            "contradicted_claims": [],
            "stopped_claims": [],
            "confidence": 0.6,
            "reason": "مصدر فاضي — محتوى تحريري داخلي (بلا ادعاء خارجي متحقق).",
        }
    if False:
        stopped = [{"claim": c[:180], "status": "unsupported", "reason": "المصدر فارغ.", "evidence_excerpt": ""} for c in raw_claims]
        return {
            "verified": False,
            "source_exists": False,
            "claim_supported": False,
            "status": "unverified",
            "label_ar": "غير متحقق منها",
            "provider": "",
            "matched_title": "",
            "evidence_url": "",
            "evidence_excerpt": "",
            "claims_checked": len(raw_claims),
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [c[:180] for c in raw_claims],
            "contradicted_claims": [],
            "stopped_claims": stopped,
            "confidence": 0.0,
            "reason": "المصدر فارغ.",
        }

    # V4.52 (بند 1ج): «صياغة أصلية» = نص غير مقتبس (المسار المسموح بعد رفض اقتباس) — مفيش مصدر خارجي يتطلب إسناد.
    if any(k in src for k in ("بيان التأسيس", "تعليق المتابع", "أرشيف حكاية", "أرشيف حكاية وفكرة", "صياغة أصلية")):
        return {
            "verified": True,
            "source_exists": True,
            "claim_supported": True,
            "status": "editorial_internal",
            "label_ar": "محتوى تحريري داخلي",
            "provider": "internal",
            "matched_title": src,
            "evidence_url": "",
            "evidence_excerpt": src,
            "claims_checked": 0,
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [],
            "contradicted_claims": [],
            "stopped_claims": [],
            "confidence": 1.0,
            "reason": "صيغة تحريرية داخلية لا تتطلب مرجعاً خارجياً.",
        }

    if not SOURCE_VERIFICATION_ENABLED:
        stopped = [{"claim": c[:180], "status": "unverified", "reason": "التحقق الخارجي معطّل.", "evidence_excerpt": ""} for c in raw_claims]
        return {
            "verified": False,
            "source_exists": False,
            "claim_supported": False,
            "status": "unverified",
            "label_ar": "غير متحقق منها",
            "provider": "",
            "matched_title": "",
            "evidence_url": "",
            "evidence_excerpt": "",
            "claims_checked": len(raw_claims),
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [c[:180] for c in raw_claims],
            "contradicted_claims": [],
            "stopped_claims": stopped,
            "confidence": 0.0,
            "reason": "التحقق الخارجي من المصادر معطّل في الإعدادات — محوّل للمراجعة اليدوية.",
        }

    src_tokens = _verif_tokens(src)
    if not src_tokens:
        return {
            "verified": False,
            "source_exists": False,
            "claim_supported": False,
            "status": "unverified",
            "label_ar": "غير متحقق منها",
            "provider": "",
            "matched_title": "",
            "evidence_url": "",
            "evidence_excerpt": "",
            "claims_checked": len(raw_claims),
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [c[:180] for c in raw_claims],
            "contradicted_claims": [],
            "stopped_claims": [{"claim": c[:180], "status": "unsupported", "reason": "اسم المصدر بلا كلمات مفتاحية صالحة.", "evidence_excerpt": ""} for c in raw_claims],
            "confidence": 0.0,
            "reason": "لا توجد كلمات مفتاحية صالحة للبحث في المصدر.",
        }

    # V4.80 (بند ١٧٧): مرجع واحد لوجود المصدر — نفس الفاحص اللي بيطبع SOURCE_CHECK،
    # عشان التقرير المخزّن واللوج مايتناقضوش (كان التقرير source_not_found واللوج source_found).
    _auth: dict = dict(_auth_in or {})

    candidates, network_errors, total_queries = _fetch_source_candidates(src)
    # V4.80 (بند ١٧٧): لو كل مزوّدين التحقق وقعوا (شبكة/وضع معزول) ممنوع نعتبر المصدر موجوداً
    # بسبب فحص خارجي اشتغل بالصدفة — الحالة تفضل «غير متحقق» زي ما كانت.
    if total_queries and network_errors >= total_queries:
        _auth = {}

    existing_sources: list[tuple[float, dict]] = []
    for cand in candidates:
        cand_tokens = _verif_tokens(cand.get("text", ""))
        if not cand_tokens:
            continue
        src_overlap = len(src_tokens & cand_tokens) / float(max(1, len(src_tokens)))
        if src_overlap >= 0.50 and cand.get("url"):
            existing_sources.append((src_overlap, cand))
    existing_sources.sort(key=lambda x: x[0], reverse=True)

    if not existing_sources and _auth.get("source_exists"):
        # الفاحص المرجعي أثبت وجود المرجع — بنكمّل بيه بدل ما نرفض.
        existing_sources = [(float(_auth.get("score") or 0.5), {
            "title": str(_auth.get("matched_title") or ""),
            "url": str(_auth.get("url") or ""),
            "provider": str(_auth.get("provider") or "crossref"),
            "text": str(_auth.get("matched_title") or ""),
        })]

    if not existing_sources:
        reason_txt = (
            "تعذر الاتصال بخدمات التحقق الخارجي من المصادر — عُلّمت «غير متحقق منها» وأُوقف النشر التلقائي."
            if network_errors >= total_queries
            else f"لم يُثبت وجود المرجع المذكور ({src[:80]}) في قواعد البيانات المرجعية — عُلّمت «غير متحقق منها» للمراجعة اليدوية."
        )
        return {
            "verified": False,
            "source_exists": False,
            "claim_supported": False,
            "status": "service_error" if network_errors >= total_queries else "source_not_found",
            "source_check": _auth,
            "label_ar": "غير متحقق منها",
            "provider": "",
            "matched_title": "",
            "evidence_url": "",
            "evidence_excerpt": "",
            "claims_checked": len(raw_claims),
            "advice_skipped": adv_list,
            "supported_claims": [],
            "unsupported_claims": [c[:180] for c in raw_claims],
            "contradicted_claims": [],
            "stopped_claims": [{"claim": c[:180], "status": "source_not_found", "reason": reason_txt, "evidence_excerpt": ""} for c in raw_claims],
            "confidence": 0.0,
            "reason": reason_txt,
        }

    top_ref = existing_sources[0][1]
    supported_claims: list[dict] = []
    unsupported_claims: list[str] = []
    contradicted_claims: list[dict] = []
    stopped_claims: list[dict] = []

    for cl in raw_claims:
        cl_best_cand = None
        cl_best_score = 0.0
        cl_best_excerpt = ""
        cl_contradicted_cand = None
        cl_contradicted_excerpt = ""
        cl_contradict_reason = ""
        cl_insuff_reason = ""

        for src_ov, cand in existing_sources:
            sup_ok, sup_status, excerpt, cov_score, det_reason = _evaluate_excerpt_supports_claim(cl, src, cand.get("text", ""))
            if sup_ok and claim_verifier_fn is not None:
                verdict = claim_verifier_fn(cl, excerpt, cand)
                if not verdict or not verdict.get("supports_claim") or verdict.get("contradicts"):
                    sup_ok = False
                    sup_status = "contradicted" if (verdict and verdict.get("contradicts")) else "insufficient"
                    det_reason = str((verdict or {}).get("reason") or "رفض المحكّم الدلالي هذا الادعاء.")

            if sup_ok:
                combined = round(0.40 * src_ov + 0.60 * cov_score, 3)
                if combined > cl_best_score:
                    cl_best_score = combined
                    cl_best_cand = cand
                    cl_best_excerpt = excerpt
            elif sup_status == "contradicted" and cl_contradicted_cand is None:
                cl_contradicted_cand = cand
                cl_contradicted_excerpt = excerpt
                cl_contradict_reason = det_reason
            else:
                if not cl_insuff_reason:
                    cl_insuff_reason = det_reason

        if cl_best_cand is not None and cl_best_excerpt:
            supported_claims.append({
                "claim": cl[:180],
                "provider": cl_best_cand["provider"],
                "url": cl_best_cand["url"],
                "excerpt": cl_best_excerpt,
                "score": cl_best_score,
            })
        elif cl_contradicted_cand is not None:
            rec = {
                "claim": cl[:180],
                "status": "contradicted",
                "provider": cl_contradicted_cand["provider"],
                "url": cl_contradicted_cand.get("url", ""),
                "excerpt": cl_contradicted_excerpt,
                "evidence_excerpt": cl_contradicted_excerpt,
                "reason": cl_contradict_reason or "تعارض صريح مع المقطع المرجعي.",
            }
            contradicted_claims.append(rec)
            stopped_claims.append(rec)
        else:
            unsupported_claims.append(cl[:180])
            stopped_claims.append({
                "claim": cl[:180],
                "status": "unsupported",
                "reason": cl_insuff_reason or "المرجع لا يحتوي دليلاً كافياً يُسند هذا الادعاء.",
                "evidence_excerpt": "",
            })

    if contradicted_claims:
        first_c = contradicted_claims[0]
        return {
            "verified": False,
            "source_exists": True,
            "claim_supported": False,
            "status": "claim_contradicted",
            "label_ar": "المرجع يناقض الادعاء صراحة",
            "provider": first_c["provider"],
            "matched_title": top_ref["title"][:120],
            "evidence_url": first_c.get("url", ""),
            "evidence_excerpt": first_c.get("excerpt", ""),
            "claims_checked": len(raw_claims),
            "advice_skipped": adv_list,
            "supported_claims": supported_claims,
            "unsupported_claims": unsupported_claims,
            "contradicted_claims": contradicted_claims,
            "stopped_claims": stopped_claims,
            "confidence": 0.0,
            "reason": f"توقّف الادعاء «{first_c['claim'][:80]}»: {first_c['reason']}",
        }

    if supported_claims and not unsupported_claims:
        lead = supported_claims[0]
        avg_conf = round(sum(x["score"] for x in supported_claims) / len(supported_claims), 3)
        return {
            "verified": True,
            "source_exists": True,
            "claim_supported": True,
            "status": "verified",
            "label_ar": "موثّق ومتحقق منه",
            "provider": lead["provider"],
            "matched_title": top_ref["title"][:120],
            "evidence_url": lead["url"],
            "evidence_excerpt": lead["excerpt"],
            "claims_checked": len(raw_claims),
            "advice_skipped": adv_list,
            "supported_claims": supported_claims,
            "unsupported_claims": [],
            "contradicted_claims": [],
            "stopped_claims": [],
            "confidence": avg_conf,
            "reason": f"تم التحقق من وجود المرجع وسنده لجميع الادعاءات ({len(supported_claims)}/{len(raw_claims)}) عبر {lead['provider']}.",
        }

    first_stop = stopped_claims[0] if stopped_claims else {"claim": "", "reason": "المرجع لا يسند الادعاء"}
    return {
        "verified": False,
        "source_exists": True,
        "claim_supported": False,
        "status": "source_exists_claim_unsupported",
        "label_ar": "المرجع لا يثبت الإسناد — محوّل للمراجعة",
        "provider": top_ref["provider"],
        "matched_title": top_ref["title"][:120],
        "evidence_url": top_ref.get("url", ""),
        "evidence_excerpt": supported_claims[0]["excerpt"] if supported_claims else "",
        "claims_checked": len(raw_claims),
        "advice_skipped": adv_list,
        "supported_claims": supported_claims,
        "unsupported_claims": unsupported_claims,
        "contradicted_claims": [],
        "stopped_claims": stopped_claims,
        "confidence": 0.0,
        "reason": f"توقّف الادعاء «{first_stop['claim'][:80]}»: {first_stop['reason']}",
    }


def extract_content_claims_and_advice(content: dict) -> tuple[list[str], list[str]]:
    claims: list[str] = []
    advice: list[str] = []
    seen_c: set[str] = set()
    seen_a: set[str] = set()

    def _add(txt: str, *, is_practical: bool = False):
        for seg in _split_sentences(txt):
            clean = seg.strip()
            if not clean:
                continue
            _, cl_list, adv_list = analyze_sentence_advice_and_claims(clean, is_practical_section=is_practical)
            for c_it in cl_list:
                if c_it not in seen_c:
                    seen_c.add(c_it)
                    claims.append(c_it)
            for a_it in adv_list:
                if a_it not in seen_a:
                    seen_a.add(a_it)
                    advice.append(a_it)

    for sc in (content.get("scenes") or []):
        if isinstance(sc, dict):
            _add(str(sc.get("narration") or ""))

    for sl in (content.get("slides") or []):
        if isinstance(sl, dict):
            _add(str(sl.get("heading") or sl.get("title") or ""))
            _add(str(sl.get("body") or sl.get("text") or sl.get("content") or ""))
        elif isinstance(sl, str):
            _add(sl)

    for key in ("quote", "reflection", "post_body", "closing_takeaway"):
        if content.get(key):
            _add(str(content[key]))

    cap = str(content.get("caption") or "")
    for line in cap.splitlines():
        ln = line.strip()
        if not ln or ln.startswith("#"):
            continue
        is_app_line = "التطبيق العملي:" in ln
        ln = re.sub(r"^[•\-\*✨🎬📚🖼️📖✍️\s]*(?:الفكرة|الدليل والمصدر|التطبيق العملي)\s*:\s*", "", ln)
        _add(ln, is_practical=is_app_line)

    return claims[:12], advice[:12]


def extract_content_claims(content: dict) -> list[str]:
    claims, _ = extract_content_claims_and_advice(content)
    return claims


def verify_content_claims(content: dict, *, claim_verifier_fn=None) -> dict:
    extra_claims, advice_skipped = extract_content_claims_and_advice(content)
    return verify_source_reference(
        str(content.get("source_reference") or ""),
        title=str(content.get("title") or ""),
        core_concept=str(content.get("core_concept") or ""),
        claim_verifier_fn=claim_verifier_fn,
        extra_claims=extra_claims,
        advice_skipped=advice_skipped,
    )


def generate_local_offline_fixture(content_format: str, topic: str = "") -> dict:
    fmt = (content_format or "reel").strip().lower()
    t_label = (topic or "قوة الهدوء وضبط النفس").strip()[:80]
    # V4.62: ممنوع أي نسبة لكتاب أو مؤلف في أي مسودة محلية — النص كله صياغة أصلية بلا اقتباس.
    src_ref = ORIGINAL_WRITING_SOURCE
    _fx_tags, _ = build_clean_hashtags(["#الهدوء", "#ضبط_النفس"], "wisdom", evidence=src_ref)
    cap = build_structured_caption(
        f"🧪 {t_label}",
        "الهدوء عند الغضب يحفظ قرارك وهيبتك في كل موقف.",
        "",  # V4.78 (بند ١١٧): فاضي = بلا مصدر وبلا سطر مصدر — العبارة القديمة مرفوضة
        "خذ نفساً عميقاً قبل أول رد انفعالي اليوم.",
        "ما الموقف الذي غيّر فيه هدوؤك النتيجة بالكامل؟",
        _fx_tags,
        "wisdom",
    )
    base = {
        "format": fmt if fmt in ("reel", "carousel", "card", "story_photo", "text_post") else "card",
        "pillar": "wisdom",
        "badge_ar": "ميزان الحكمة",
        "hook_style": "paradox",
        "evo_tag": "local_test_fixture",
        "title": t_label,
        "core_concept": "الهدوء وضبط النفس يحفظان القرار والهيبة",
        "source_reference": src_ref,
        "source_verified": False,
        "source_verification_label": "غير متحقق منها (اختبار محلي معزول)",
        "source_verification": {
            "verified": False,
            "source_exists": False,
            "claim_supported": False,
            "status": "local_offline_fixture",
            "label_ar": "غير متحقق منها (اختبار محلي معزول)",
            "evidence_url": "",
            "evidence_excerpt": "",
            "stopped_claims": [],
            "reason": "مدخل محلي للاختبار المعزول بلا اتصال بالشبكة.",
        },
        "caption": cap,
        "hashtags_list": _fx_tags.split(),
        "closing_question": "ما الموقف الذي غيّر فيه هدوؤك النتيجة بالكامل؟",
        "safety_flags": [],
        "body_excerpt": "الهدوء عند الغضب يحفظ قرارك وهيبتك.",
    }
    if base["format"] == "reel":
        base["duration_variant"] = "long"
        base["visual_family"] = "calm library evening"
        base["cover_hook"] = "قوة الهدوء"
        base["cover_subtitle"] = "عينة استمرارية 45-60 ثانية (7 مشاهد بلا تكرار)"
        base["scenes"] = [
            {"narration": "في لحظة الغضب العابر يفقد المتعجل نصف حجته قبل أن يكمل جملته.", "narration_tts": "فِي لَحْظَةِ الْغَضَبِ الْعَابِرِ يَفْقِدُ الْمُتَعَجِّلُ نِصْفَ حُجَّتِهِ قَبْلَ أَنْ يُكْمِلَ جُمْلَتَهُ.", "stock_query": "calm desk 1", "mood": "deep", "sfx": "none"},
            {"narration": "الصمت الهادئ لا يعني ضعفاً بل يمنحك ثوانٍ ثمينة لقراءة الموقف بوضوح.", "narration_tts": "الصَّمْتُ الْهَادِئُ لَا يَعْنِي ضَعْفًا، بَلْ يَمْنَحُكَ ثَوَانِيَ ثَمِينَةً لِقِرَاءَةِ الْمَوْقِفِ بِوُضُوحٍ.", "stock_query": "calm desk 2", "mood": "deep", "sfx": "none"},
            {"narration": "الكلمة التي تخرج بعد تروٍ تصل أعمق وتبقى أثبت من صوت مرتفع.", "narration_tts": "الْكَلِمَةُ الَّتِي تَخْرُجُ بَعْدَ تَرَوٍّ تَصِلُ أَعْمَقَ وَتَبْقَى أَثْبَتَ مِنْ صَوْتٍ مُرْتَفِعٍ.", "stock_query": "calm desk 3", "mood": "warm", "sfx": "none"},
            {"narration": "حين تتحكم في نبرتك يتحول النقاش من صراع أصوات إلى حوار أفكار.", "narration_tts": "حِينَ تَتَحَكَّمُ فِي نَبْرَتِكَ يَتَحَوَّلُ النِّقَاشُ مِنْ صِرَاعِ أَصْوَاتٍ إِلَى حِوَارِ أَفْكَارٍ.", "stock_query": "calm desk 4", "mood": "deep", "sfx": "none"},
            {"narration": "جرّب أن تتوقف لحظة وتستمع للفكرة كاملة قبل أن تجيب.", "narration_tts": "جَرِّبْ أَنْ تَتَوَقَّفَ لَحْظَةً وَتَسْتَمِعَ لِلْفِكْرَةِ كَامِلَةً قَبْلَ أَنْ تُجِيبَ.", "stock_query": "calm desk 5", "mood": "warm", "sfx": "none"},
            {"narration": "بهذه العادة البسيطة تحفظ هيبتك وتمنع الندم اللاحق.", "narration_tts": "بِهَذِهِ الْعَادَةِ الْبَسِيطَةِ تَحْفَظُ هَيْبَتَكَ وَتَمْنَعُ النَّدَمَ اللَّاحِقَ.", "stock_query": "calm desk 6", "mood": "deep", "sfx": "none"},
            {"narration": "والآن بعد هذه الفكرة، ما الموقف الذي غيّر فيه هدوؤك النتيجة بالكامل؟", "narration_tts": "وَالْآنَ بَعْدَ هَذِهِ الْفِكْرَةِ، مَا الْمَوْقِفُ الَّذِي غَيَّرَ فِيهِ هُدُوءُكَ النَّتِيجَةَ بِالْكَامِلِ؟", "stock_query": "sunrise calm horizon", "mood": "warm", "sfx": "none"},
        ]
    elif base["format"] == "carousel":
        base["cover_hook"] = "قوة الهدوء"
        base["cover_subtitle"] = "أربع قواعد عملية لضبط النفس"
        base["slides"] = [
            {"heading": "القاعدة الأولى", "body": "توقف لحظة للتنفس قبل أول رد انفعالي حتى تملك قرارك."},
            {"heading": "القاعدة الثانية", "body": "استمع للفكرة كاملة قبل الحكم على قائلها أو مقاطعته."},
            {"heading": "القاعدة الثالثة", "body": "النبرة الهادئة تصل أسرع وتترك أثراً أعمق من الصوت المرتفع."},
            {"heading": "القاعدة الرابعة", "body": "اجعل الصمت الواعي مساحتك الآمنة لترتيب أولوياتك."},
        ]
        base["closing_takeaway"] = "الهدوء عند الغضب ليس ضعفاً بل أعلى درجات القوة والوعي."
    elif base["format"] in ("card", "story_photo"):
        # V4.62: كان هنا اقتباس مُختلق منسوب لابن المقفع — اتشال نهائياً. النص صياغة أصلية بلا اقتباس.
        base["quote"] = ""
        base["reflection"] = "في لحظة الهدوء وحدها تتضح القرارات التي لا نندم عليها."
        base["source_attribution"] = ""
        base["cover_hook"] = "قوة الهدوء"
    else:
        base["post_body"] = cap
    return base


def _cap_scenes_preserving_ending(scenes: list[dict], max_scenes: int) -> list[dict]:
    """
    دالة قص موحّدة لكل الأوضاع (short / standard / long) ولأي حقن خطاف:
    تحتفظ دائماً بالمشهد الأول وبالمشهد الأخير (السؤال التفاعلي)، وتقصّ الزيادة من قبل النهاية فقط!
    """
    limit = max(2, min(int(max_scenes), MAX_REEL_SCENES))
    if len(scenes) <= limit:
        return list(scenes)
    return list(scenes[: limit - 1]) + [scenes[-1]]


# ==================== V4.51 (بند 1): إصلاح التشكيل التلقائي قبل الرفض ====================
# العيب المرصود في تشغيل حي: أي مشهد بيوصل للنطق بنسبة تشكيل تحت 0.48 كان بيترمي فوراً
# (ValueError من audio_studio.prepare_narration_for_tts) والحزمة كلها بتتلغي بلا أي محاولة إصلاح.
# هنا بنعمل خطوة إصلاح: النص لوحده للنموذج بطلب تشكيل كامل، والقبول مشروط بنسبة عدّت الحد
# **و** إن الكلام نفسه ما اتغيّرش (مقارنة النص من غير التشكيل قبل وبعد).
TTS_DIACRITICS_MIN_RATIO = 0.48
TTS_DIACRITICS_REPAIR_ATTEMPTS = 3


def _diacritics_plain(text: str) -> str:
    """النص من غير تشكيل للمقارنة: إزالة الحركات + توحيد المسافات + شيل المسافة قبل الترقيم."""
    from core.audio_studio import strip_arabic_diacritics

    s = strip_arabic_diacritics(text or "").replace("\u0640", "")
    s = re.sub(r"\s+([،؛؟!:.,])", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def _diacritics_ratio(text: str) -> float:
    from core.audio_studio import compute_arabic_diacritics_ratio

    return float(compute_arabic_diacritics_ratio(text or ""))


def build_diacritics_repair_prompt(text: str) -> str:
    """طلب صريح: نفس النص بالتشكيل الكامل بس، بلا أي زيادة أو شرح."""
    return f"""أنت مدقّق تشكيل عربي. النص التالي مكتوب بلا تشكيل أو بتشكيل ناقص، والمطلوب تشكيله بالكامل قبل النطق.

قواعد صارمة (أي مخالفة لها تُرفض نتيجتها):
1. أعد **نفس النص** بنفس الكلمات ونفس الترتيب ونفس علامات الترقيم والأرقام.
2. ممنوع إضافة أي كلمة أو حذف أي كلمة أو تغيير أي حرف.
3. ضع تشكيلاً كاملاً وصحيحاً حسب السياق لكل الحروف العربية (فتحة/ضمة/كسرة/سكون/شدة/تنوين).
4. ممنوع أي شرح أو مقدمة أو تعليق أو ترقيم إضافي.

أعد JSON صالحاً فقط بالشكل:
{{"text": "النص نفسه مشكّلاً بالكامل"}}

النص:
{text}
"""


def _llm_rediacritize_text(text: str) -> str:
    """نداء النموذج لإصلاح التشكيل (دالة قابلة للاستبدال في الاختبارات)."""
    res = generate_json_from_llm(build_diacritics_repair_prompt(text), "text", temperature=0.0)
    return str(res.get("text") or "").strip()


def build_diacritics_batch_prompt(texts: list[str]) -> str:
    """V4.83 (بند ١٩٧): نداء تشكيل واحد لكل المشاهد الناقصة بدل نداء لكل مشهد.

    الواقع: سقف التشكيل كان ٢٤ نداء للحزمة، وحزمة ب٧ مشاهد ناقصة كانت بتاكل ٧–١٤ نداء
    على نفس السبب. النداء المجمّع بيرجّع مصفوفة بنفس الترتيب، والتحقق (النسبة + إن الكلام
    نفسه ما اتغيّرش) بيتعمل لكل نص على حدة زي الأول بالظبط.
    """
    numbered = "\n".join(f"[{i}] {t}" for i, t in enumerate(texts, 1))
    return f"""أنت مدقّق تشكيل عربي. عندك {len(texts)} نص، كل واحد مكتوب بلا تشكيل أو بتشكيل ناقص.

قواعد صارمة (أي مخالفة تُرفض نتيجتها):
1. لكل نص: أعد **نفس الكلمات ونفس الترتيب ونفس الترقيم والأرقام** مشكّلة بالكامل.
2. ممنوع إضافة أو حذف أي كلمة، وممنوع أي شرح.
3. عدد العناصر في المصفوفة لازم يكون {len(texts)} بنفس الترتيب.

أعد JSON صالحاً فقط بالشكل:
{{"texts": ["النص الأول مشكّلاً", "النص التاني مشكّلاً"]}}

النصوص:
{numbered}
"""


def _llm_rediacritize_batch(texts: list[str]) -> list[str]:
    """نداء واحد لكل النصوص الناقصة (دالة قابلة للاستبدال في الاختبارات)."""
    if not texts:
        return []
    res = generate_json_from_llm(build_diacritics_batch_prompt(texts), "texts", temperature=0.0)
    arr = res.get("texts")
    if not isinstance(arr, list):
        return []
    return [str(x or "").strip() for x in arr]


def repair_tts_diacritization(
    texts: list[str],
    *,
    llm_fn=None,
    max_attempts: int | None = None,
    min_ratio: float | None = None,
    batch_llm_fn=None,
) -> tuple[list[str], dict]:
    """
    V4.51 (بند 1): يحاول إصلاح التشكيل لكل نص تحت الحد، ويرجع (النصوص النهائية، تقرير).

    - النص اللي عدّى الحد من الأول بيتساب زي ما هو (صفر نداءات للنموذج).
    - المحاولة بتتقبل بس لو النسبة عدّت الحد **و** النص من غير تشكيل مطابق للأصل.
    - بعد استنفاد المحاولات النص بيرجع زي ما هو ومكانه بيتسجل في failed_indices (الرفض قرار المستدعي).
    """
    eff_llm = llm_fn or _llm_rediacritize_text
    # لو المستدعي حقن llm_fn (اختبار/مسار بديل)، الدفعة بتتبني منه — عشان السلوك والعدد
    # ما يتغيّروش في المسارات المحقونة. المسار الحقيقي بياخد النداء المجمّع.
    if batch_llm_fn is not None:
        eff_batch_llm = batch_llm_fn
    elif llm_fn is not None:
        # مسار محقون (اختبار/بديل): مفيش دفعة — السلوك القديم بالظبط (نداء لكل نص عند الحاجة).
        eff_batch_llm = lambda texts: []  # noqa: E731
    else:
        eff_batch_llm = _llm_rediacritize_batch
    eff_attempts = int(max_attempts if max_attempts is not None else TTS_DIACRITICS_REPAIR_ATTEMPTS)
    eff_min = float(min_ratio if min_ratio is not None else TTS_DIACRITICS_MIN_RATIO)
    out: list[str] = []
    scenes_report: list[dict] = []
    failed_indices: list[int] = []
    repaired_scenes: list[int] = []
    batch_calls = 0

    # V4.83 (بند ١٩٧): لو أكتر من مشهد محتاج تشكيل، نداء واحد مجمّع الأول — وبعدها
    # المحاولات الفردية للحاجات اللي لسه تحت الحد بس. النداء المجمّع مش بيتحسب مرتين.
    _need = [i for i, t in enumerate(texts, 1) if _diacritics_ratio(str(t or "").strip()) < eff_min]
    _batch_fixed: dict[int, str] = {}
    # الدفعة في المسار الحقيقي بس (أو لو المستدعي حَقن batch_llm_fn بنفسه).
    _use_batch = (batch_llm_fn is not None) or (llm_fn is None)
    if len(_need) >= 2 and _use_batch:
        try:
            batch_calls = 1
            _batch = eff_batch_llm([str(texts[i - 1] or "").strip() for i in _need])
            if len(_batch) == len(_need):
                for _pos, _i in enumerate(_need):
                    _cand = str(_batch[_pos] or "").strip()
                    _orig = str(texts[_i - 1] or "").strip()
                    if _diacritics_ratio(_cand) >= eff_min and _diacritics_plain(_cand) == _diacritics_plain(_orig):
                        _batch_fixed[_i] = _cand
            print(f"DIACRITICS_BATCH: texts={len(_need)} fixed={len(_batch_fixed)} calls={batch_calls}", flush=True)
        except Exception as _batch_exc:  # noqa: BLE001 - فشل النداء المجمّع بيرجع للمحاولات الفردية
            log_warning("brain", "diacritics_batch_failed", _batch_exc)

    for idx, raw in enumerate(texts, 1):
        original = str(raw or "").strip()
        before = _diacritics_ratio(original)
        entry = {
            "scene": idx,
            "ratio_before": before,
            "ratio_after": before,
            "attempts": 0,
            "repaired": False,
            "rejected_reasons": [],
        }
        if before >= eff_min:
            out.append(original)
            scenes_report.append(entry)
            continue

        if idx in _batch_fixed:
            entry["ratio_after"] = _diacritics_ratio(_batch_fixed[idx])
            entry["repaired"] = True
            entry["via"] = "batch"
            repaired_scenes.append(idx)
            out.append(_batch_fixed[idx])
            scenes_report.append(entry)
            continue

        plain_before = _diacritics_plain(original)
        fixed_text = original
        for attempt in range(1, eff_attempts + 1):
            entry["attempts"] = attempt
            try:
                candidate = str(eff_llm(original) or "").strip()
            except Exception as exc:  # عطل مزوّد/شبكة: محاولة فاشلة، مش استثناء بيوقف الحزمة هنا
                entry["rejected_reasons"].append(f"محاولة {attempt}: تعذّر النداء ({redact_secrets(str(exc))[:120]})")
                continue
            cand_ratio = _diacritics_ratio(candidate)
            if cand_ratio < eff_min:
                entry["rejected_reasons"].append(f"محاولة {attempt}: نسبة التشكيل {cand_ratio:.2f} < {eff_min:.2f}")
                continue
            if _diacritics_plain(candidate) != plain_before:
                entry["rejected_reasons"].append(f"محاولة {attempt}: الكلام نفسه اتغيّر بعد التشكيل")
                continue
            fixed_text = candidate
            entry["ratio_after"] = cand_ratio
            entry["repaired"] = True
            repaired_scenes.append(idx)
            break

        if not entry["repaired"]:
            entry["ratio_after"] = _diacritics_ratio(fixed_text)
            failed_indices.append(idx)
        out.append(fixed_text)
        scenes_report.append(entry)

    report = {
        "min_ratio": eff_min,
        "attempts_allowed": eff_attempts,
        "repaired_scenes": repaired_scenes,
        "failed_indices": failed_indices,
        "scenes": scenes_report,
        # V4.72: عدد نداءات الإصلاح الفعلية (لسه نداء لكل مشهد — دمج النداءات معروض على عبدالله ومستني قراره).
        "llm_calls": batch_calls + sum(int(sc.get("attempts") or 0) for sc in scenes_report),
        "batch_calls": batch_calls,
    }
    return out, report


def _diacritize_hook_once(hook: str) -> str:
    """V4.70 (بند أ): تشكيل الخطاف مرة واحدة قبل الحقن في المشهد الأول.

    خطافات memory/hook_bank.json بتتخزن بلا تشكيل، فحقنها الخام بيخلّي نسبة تشكيل المشهد الأول ≈0.
    محاولة واحدة بس (نداء رخيص)؛ لو فشلت أو النص اتغيّر، بنرجّع الخطاف زي ما هو وبنسجّل تحذير —
    ممنوع إلغاء ريل بسبب تشكيل خطاف.
    """
    raw = str(hook or "").strip()
    if not raw:
        return raw
    try:
        if _diacritics_ratio(raw) >= float(TTS_DIACRITICS_MIN_RATIO):
            return raw
        if not llm_optional_call_allowed() or not llm_optional_time_allowed():
            # V4.74 (بند ١): نداء اختياري والتشكيل مش أساسي — بننشر الخطاف زي ما هو بتشكيل أقل.
            log_warning("brain", "hook_diacritics_skipped_no_budget", "مفيش نداء متاح — الخطاف اتنشر زي ما هو")
            return raw
        fixed, report = repair_tts_diacritization([raw], max_attempts=1)
        candidate = str((fixed or [raw])[0] or raw)
        if report.get("failed_indices"):
            log_warning("brain", "hook_diacritics_degraded", f"الخطاف اتنشر بتشكيل أقل: {raw[:60]}")
            return raw
        return candidate or raw
    except Exception as exc:  # noqa: BLE001
        log_warning("brain", "hook_diacritics_failed", exc)
        return raw


def apply_tts_diacritics_guard(
    scenes: list[dict],
    *,
    llm_fn=None,
    max_attempts: int | None = None,
    min_ratio: float | None = None,
) -> tuple[list[dict], dict]:
    """
    V4.51 (بند 1): حارس التشكيل على **كل** مشاهد الريل قبل النطق.

    بيصلّح المشهد اللي تحت الحد، وبيرفض الحزمة (RuntimeError برسالة واضحة فيها أرقام المشاهد)
    بس لو كل المحاولات فشلت. النص المعروض على الشاشة بيتحدّث من نفس النص المشكّل بعد الإصلاح.
    """
    from core.audio_studio import strip_arabic_diacritics

    out = [dict(sc) for sc in (scenes or [])]
    texts = [str(sc.get("narration_tts") or sc.get("narration") or "").strip() for sc in out]
    # V5.25 (بند ٣٣٢): عناصر المكتبة متشكّلة أصلاً ⇒ مفيش أي نداء نموذج للتشكيل.
    if _LIB_FALLBACK_MARK.get("id"):
        print("TASHKEEL_SOURCE: library", flush=True)
        for sc, txt in zip(out, texts):
            sc["narration_tts"] = txt
        return out, {"degraded": False, "failed_indices": [], "attempts": 0, "source": "library",
                     "repaired_scenes": []}
    # V5.26 (بند ٣٣٩): لو النموذج كتب النص متشكّل أصلاً ⇒ TASHKEEL_SOURCE=llm، والمحلي للتحقق والإصلاح بس.
    try:
        from core.pronunciation import tashkeel_coverage as _tcov_llm
        _covs = [_tcov_llm(t).get("coverage", 0.0) for t in texts]
        _min_cov = min(_covs) if _covs else 0.0
        if _covs and _min_cov >= float(getattr(_cfgmod, "TASHKEEL_MIN_COVERAGE", 0.95)):
            print("TASHKEEL_SOURCE: llm", flush=True)
            print(f"TASHKEEL_PIPELINE: source=llm repaired=0 coverage={round(_min_cov, 3)}", flush=True)
            for sc, txt in zip(out, texts):
                sc["narration_tts"] = txt
            return out, {"degraded": False, "failed_indices": [], "attempts": 0, "source": "llm",
                         "repaired_scenes": []}
    except Exception as _tllm_exc:  # noqa: BLE001
        log_warning("brain", "tashkeel_llm_source_check_failed", _tllm_exc)
    # V5.25 (بند ٣٣٢): المحرك المحلي خطوة أساسية قبل أي نموذج — وممنوع فشل النموذج يوقف الحزمة.
    try:
        from core.tashkeel_engine import diacritize as _eng_d, engine_name as _eng_n
        _new_texts = []
        _used = 0
        for _t in texts:
            _e = _eng_d(_t)
            if _e:
                _new_texts.append(_e)
                _used += 1
            else:
                _new_texts.append(_t)
        if _used:
            print(f"TASHKEEL_SOURCE: {_eng_n()}", flush=True)
            try:
                from core.pronunciation import tashkeel_coverage as _tcov2
                print(f"TASHKEEL_PIPELINE: source={_eng_n()} repaired={_used} "
                      f"coverage={round(min(_tcov2(t).get('coverage', 0.0) for t in _new_texts), 3)}", flush=True)
            except Exception:  # noqa: BLE001
                pass
            for sc, txt in zip(out, _new_texts):
                sc["narration_tts"] = txt
            texts = _new_texts
        else:
            print("TASHKEEL_SOURCE: rules", flush=True)
    except Exception as _eng_exc:  # noqa: BLE001
        log_warning("brain", "tashkeel_engine_guard_failed", _eng_exc)
    # V4.74 (بند ١): إصلاح التشكيل نداء **اختياري** — لو سقف الحزمة مافيش فيه مساحة، بنكمّل
    # بتشكيل أقل مع تحذير (القاعدة: التشكيل الناقص مش سبب لإلغاء ريل)، وبنسيب النداء للمراجعة.
    if not llm_optional_call_allowed():
        report_skip = {"degraded": True, "failed_indices": [], "attempts": 0,
                       "reason": "no_llm_budget", "llm_skipped": True}
        for sc, txt in zip(out, texts):
            sc["narration_tts"] = txt
        return out, report_skip
    repaired_texts, report = repair_tts_diacritization(
        texts, llm_fn=llm_fn, max_attempts=max_attempts, min_ratio=min_ratio,
    )
    # V4.70 (بند أ): التشكيل الناقص مش سبب كافٍ لإلغاء ريل كامل. المشهد اللي فشل إصلاحه بيتنشر
    # بتشكيل أقل مع تحذير مسجّل، وباقي الحزمة بتكمّل. (قبل كده كان بيرمي QualityGateError ويلغي كل حاجة.)
    if report["failed_indices"]:
        details = "; ".join(
            f"مشهد {s['scene']}: نسبة {s['ratio_before']:.2f} → {s['ratio_after']:.2f} "
            f"(استُخدمت {s['attempts']} من {report['attempts_allowed']} محاولات)"
            for s in report["scenes"] if s["scene"] in report["failed_indices"]
        )
        report["degraded"] = True
        report["degraded_reason"] = details
        log_warning("brain", "tts_diacritics_degraded",
                    f"مشاهد بتشكيل أقل من الحد ({report['min_ratio']:.2f}): {report['failed_indices']} — {details}")
        try:
            append_audit_log({
                "action": "tts_diacritics_degraded",
                "failed_indices": report["failed_indices"],
                "min_ratio": report["min_ratio"],
                "attempts_allowed": report["attempts_allowed"],
                "scenes": [
                    {"scene": sc["scene"], "ratio_before": sc["ratio_before"], "ratio_after": sc["ratio_after"],
                     "attempts": sc["attempts"], "rejected_reasons": sc.get("rejected_reasons") or []}
                    for sc in report["scenes"] if sc["scene"] in report["failed_indices"]
                ],
            })
        except Exception:  # noqa: BLE001 - التسجيل مش حرج للنشر
            pass
    else:
        report["degraded"] = False
    for sc, txt in zip(out, repaired_texts):
        sc["narration_tts"] = txt
        # نص العرض بيتساب زي ما هو لو موجود (نفس كلامه) — بنملاه بس لو كان فاضي.
        if not str(sc.get("narration") or "").strip():
            sc["narration"] = strip_arabic_diacritics(txt)
    return out, report


def llm_semantic_equivalence_judge(candidate: dict, gray_matches: list[dict]) -> dict | None:
    if not gray_matches:
        return {"is_duplicate": False, "matched_id": "", "matched_title": "", "reason": ""}
    prev_lines = "\n".join(
        f"- [{m.get('pkg_id', '')}] ({m.get('format', '')}) {m.get('title', '')} | المعنى: {m.get('core_concept', '')}"
        for m in gray_matches[:15]
    )
    prompt = f"""
أنت محكّم تحريري صارم لمنع تكرار الأفكار **بالمعنى** (وليس الألفاظ) بين أي منشورين.
الفكرة الجديدة المرشحة:
- العنوان: {candidate.get('title', '')}
- المعنى الجوهري: {candidate.get('core_concept', '')}
- الملخص: {candidate.get('body', '')[:250]}

الأفكار المنشورة سابقاً في المنطقة الرمادية:
{prev_lines}

قاعدة الحكم:
- إذا كانت الفكرة الجديدة توصل نفس الرسالة الجوهرية أو نفس الدرس العملي لإحدى الأفكار السابقة حتى لو تغيّرت الألفاظ والصيغة -> `is_duplicate: true`.
- إذا اشتركت فقط في موضوع عام لكن الرسالة والقصة والتطبيق مختلفان -> `is_duplicate: false`.

أعد JSON صالحاً فقط:
{{"is_duplicate": false, "matched_id": "", "matched_title": "", "reason": "سبب مختصر وواضح"}}
"""
    try:
        res = generate_json_from_llm(prompt, "reason", temperature=0.0)
        return {
            "is_duplicate": bool(res.get("is_duplicate", False)),
            "matched_id": str(res.get("matched_id") or ""),
            "matched_title": str(res.get("matched_title") or ""),
            "reason": str(res.get("reason") or ""),
        }
    except Exception as exc:
        log_warning("brain", "llm_semantic_equivalence_judge", exc)
        return None


# V4.62: مخزون هاشتاجات آمن للتكميل لحد 5 بالظبط (مفيش تكرار، ومفيش تعارض وعي/تطوير الذات).
HASHTAG_FILLERS = ("#حكمة", "#قصص_ملهمة", "#إنتاجية", "#وعي", "#تطوير_الذات", "#هدوء", "#تفكير")


def badge_claims_verification(badge_ar: str) -> bool:
    """V4.77 (بند ١٢): هل الشارة دي فيها ادعاء توثيق/مصدر («معلومة موثّقة»)؟"""
    badge = str(badge_ar or "")
    return any(marker in badge for marker in VERIFICATION_CLAIM_MARKERS)


def unverified_badge_ar(pillar: str, badge_ar: str) -> str:
    """الشارة البديلة بلا ادعاء توثيق: «معلومة موثّقة» ⟵ «معلومة»."""
    safe = str(PILLAR_BADGE_UNVERIFIED_AR.get(str(pillar or "")) or "").strip()
    if safe:
        return safe
    # محور جديد مالوش بديل مكتوب: بنشيل **الكلمة/العبارة** اللي فيها الادعاء كاملة (مش الحروف بس —
    # «دراسة موثّقة» كانت بتطلع «دراسة ة» والهاشتاج يبقى #دراسة_ة)، وأي توكن حرف واحد فاضل،
    # ولو فضلت فاضية «معلومة».
    tokens = [t for t in re.split(r"\s+", str(badge_ar or "").strip()) if t]
    keep = [len(t) >= 2 and not any(marker in t for marker in VERIFICATION_CLAIM_MARKERS) for t in tokens]
    # حرف جر فضل معلّق جنب كلمة اتشالت («تحليل من مصدر رسمي» ⟵ «تحليل من رسمي») بيتشال هو كمان.
    connectors = {"من", "في", "على", "عن", "إلى", "مع", "ب", "ل", "ال"}
    for i, tok in enumerate(tokens):
        if not keep[i] or tok not in connectors:
            continue
        if (i > 0 and not keep[i - 1]) or (i + 1 < len(tokens) and not keep[i + 1]):
            keep[i] = False
    cleaned = re.sub(r"\s+", " ", " ".join(t for t, k in zip(tokens, keep) if k)).strip(" -_")
    return cleaned if len(cleaned) >= 2 else "معلومة"


def effective_badge_ar(pillar: str, badge_ar: str, evidence: str) -> str:
    """V4.77 (بند ١٢): الشارة **الفعّالة** — المرجع الوحيد للشارة المرسومة على الكارت وهاشتاج المحور.

    لو الشارة بتدّعي توثيق/مصدر ومفيش مصدر متحقق فعلاً (نفس مفهوم الكابشن: evidence_is_real)
    بترجع البديل بلا ادعاء («معلومة» لـfacts)، غير كده بترجع الشارة زي ما هي. الاتنين بينادوا
    الدالة دي بنفس المدخلات، فمستحيل يختلفوا.
    """
    badge = str(badge_ar or "")
    if badge_claims_verification(badge) and not evidence_is_real(evidence):
        return unverified_badge_ar(pillar, badge)
    return badge


def build_clean_hashtags(ai_tags: list[str] | None, pillar: str, include_fyp: bool | None = None,
                         evidence: str = "") -> tuple[str, bool]:
    """
    بناء الهاشتاجات النهائية (V4.43 — بند 7):
      1. `#fyp` أول هاشتاج (اتفاق عبدالله) بدل ما كان آخر واحد.
      2. 2-3 مواقع من الخمسة لهاشتاجات الموضوع اللي الموديل بيولّدها (أولوية على الثوابت).
      3. الثوابت العامة اتقلّت: هوية واحدة للعلامة، ومفيش `#وعي` و`#تطوير_الذات` مع بعض في نفس البوست،
         والواحد منهم بياخد موقع فاضي بس.
      4. سقف `MAX_HASHTAGS` (5) زي ما هو — بوابة الجودة ما اتغيّرتش.
    """
# V4.49 (بند 14): #fyp أول هاشتاج دايماً — مفيش تبادل ولا إيقاف حتى لو المتصل طلب غير كده.
    use_fyp = True
    # V4.77 (بند ١٢): الشارة هاشتاج بس لو الحزمة فيها مصدر متحقق فعلاً — نفس المفهوم اللي الكابشن
    # بيستخدمه (evidence_is_real). «معلومة موثّقة» لحزمة بلا مصدر = ادعاء كاذب في محتوى عبدالله،
    # فبتبقى «#معلومة». عدد الهاشتاجات وسقف MAX_HASHTAGS و#fyp زي ما هم.
    badge_ar = str(PILLARS.get(pillar, PILLARS["story_moral"])["badge_ar"])
    verified = evidence_is_real(evidence)
    effective_badge = effective_badge_ar(pillar, badge_ar, evidence)
    if effective_badge != badge_ar:
        log_warning("brain", "hashtag_verification_claim_downgraded",
                    f"محور {pillar}: «{badge_ar}» ⟵ «{effective_badge}» (مفيش مصدر متحقق في الحزمة)")
    pillar_tag = "#" + effective_badge.replace(" ", "_")
    if not verified:
        # نفس القاعدة على وسوم الموديل: وسم فيه ادعاء توثيق مايعدّيش في حزمة مش متحققة.
        ai_tags = [t for t in (ai_tags or [])
                   if not badge_claims_verification(str(t or "").replace("_", " "))]
    brand_tag = f"#{BRAND_NAME_EN}"
    generic_tag = "#تطوير_الذات" if pillar == "society" else "#وعي"
    seen, out = set(), []

    def add(raw: str):
        t = str(raw or "").strip().replace(" ", "_")
        if not t:
            return
        if not t.startswith("#"):
            t = "#" + t
        t = re.sub(r"[^#\w\u0600-\u06FF]", "", t)
        if len(t) >= 2 and t.lower() not in seen:
            if t.lower() == "#fyp" and not use_fyp:
                return
            seen.add(t.lower())
            out.append(t)

    if use_fyp:
        add("#fyp")
    add(brand_tag)
    # مواقع هاشتاجات الموضوع: 3 من غير #fyp، و2 معاه (عشان يفضل موقع للعلامة وشارة المحور)
    topic_target = 2 if use_fyp else 3
    topic_added = 0
    for tag in (ai_tags or []):
        if topic_added >= topic_target or len(out) >= MAX_HASHTAGS:
            break
        before = len(out)
        add(tag)
        if len(out) > before:
            topic_added += 1
    add(pillar_tag)
    if len(out) < MAX_HASHTAGS:
        add(generic_tag)
    # V4.62: العدد لازم يكون MAX_HASHTAGS بالظبط (5) و#fyp أولهم — بنكمّل من مخزون آمن بدل ما نسيبها أقل.
    # V4.78 (بند ٢٥): مفيش هاشتاج من محور تاني (ممنوع #حكمة على حزمة تاريخ مثلاً)
    _other_pillar_tags = {("#" + PILLARS[k]["badge_ar"].replace(" ", "_")).lower()
                          for k in PILLARS if k != pillar}
    _other_pillar_tags |= {"#حكمة", "#حكم", "#معلومة_موثقة", "#تاريخ", "#جغرافيا", "#قصص_ملهمة"}
    _other_pillar_tags.discard(("#" + PILLARS[pillar]["badge_ar"].replace(" ", "_")).lower())
    for filler in HASHTAG_FILLERS:
        if len(out) >= MAX_HASHTAGS:
            break
        if filler.lower() in _other_pillar_tags:
            continue
        if filler.lower() == "#تطوير_الذات" and pillar == "society":
            continue
        if filler.lower() == "#وعي" and pillar != "society" and generic_tag == "#تطوير_الذات":
            continue
        add(filler)

    final_tags = out[:MAX_HASHTAGS]
    return " ".join(final_tags), any(t.lower() == "#fyp" for t in final_tags)


def normalize_search_phrase(raw_phrase, title: str) -> str:
    """
    V4.43 (بند 8): تنظيف «عبارة البحث» اللي الموديل بيولّدها قبل ما تتكتب أول سطر في الكابشن:
      - بلا هاشتاجات/إيموجي/أسطر متعددة، ومسافات موحّدة.
      - بحد أقصى 12 كلمة عشان كل العبارة تقع فعلاً في أول 10-12 كلمة من الكابشن.
      - لو الموديل رجّعها فاضية أو قصيرة جداً: بنستخدم العنوان نفسه (جملة عربية طبيعية فيها كلمات الموضوع)
        بدل ما نخترع عبارة أو نحشو كلمات.
    """
    txt, _flags = clean_monetization_safe_arabic(str(raw_phrase or ""))
    txt = re.sub(r"#[\w\u0600-\u06FF]+", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip(" .،,;:-—\t")
    words = txt.split()
    if len(words) > 12:
        txt = " ".join(words[:12])
        words = txt.split()
    if len(words) < 3:
        # V4.43: لو الموديل ما رجّعش عبارة صالحة، مفيش سطر بحث أصلاً — ممنوع نخترع أو نكرر العنوان
        return ""
    return txt


GENERIC_EVIDENCE_MARKERS = (
    "التجارب الإنسانية المتراكمة",
    "عبر التاريخ",
    "منذ القدم",
    "أجمع الحكماء",
    "يقول الحكماء",
    "من المعروف أن",
    "من المعروف علمياً",
    "تشير الدراسات",
    "أثبتت الدراسات",
)


def evidence_is_real(evidence: str) -> bool:
    """V4.64 (بند ٥أ): هل ده مصدر حقيقي ولا كلام عام؟

    المرجع الحقيقي لازم فيه اسم مصدر أو رابط أو رقم صفحة/سنة. الكلام العام
    («التجارب الإنسانية المتراكمة عبر التاريخ…») مش مصدر وبيتشال خالص بدل ما يتطبع.
    """
    ev = str(evidence or "").strip()
    if len(ev) < 4:
        return False
    low = ev.lower()
    real_markers = ("http", "www.", "كتاب", "مرجع", "صفحة", "سنة", "رواه", "أخرجه", "تقرير", "دراسة", "مصدر")
    has_real = any(k in low for k in real_markers)
    if any(m in ev for m in GENERIC_EVIDENCE_MARKERS) and not has_real:
        return False
    return has_real


# V4.78 (بند ١٣٨): الحقول اللي «الفكرة/الدليل/التطبيق» بتتجمّع منها — مصدر واحد للإنتاج
# وللفحص على المكتبة كلها. عناصر المكتبة مفاتيحها `angle` / `body` / `source_note`، مش
# `caption_idea` / `caption_evidence`؛ وكان العنوان هو القيمة الافتراضية لـ«الفكرة»،
# فالعنوان بيتكرر جوه الكابشن والبوابة ترفض الحزمة. العنوان ممنوع هنا كقيمة افتراضية.
CAPTION_APPLICATION_DEFAULT = "جرّب تطبيق هذه القاعدة في أول موقف يواجهك اليوم ولاحظ الفرق."
CAPTION_CLOSING_DEFAULT = "ما أكثر موقف أثبت لك هذه القاعدة؟"


def _cap_norm(v) -> str:
    return re.sub(r"[\s\u064B-\u065F\u0670]+", " ", str(v or "")).strip(" .،؟!:؛")


def _first_sentence_of(txt) -> str:
    t = re.sub(r"\s+", " ", str(txt or "")).strip()
    if not t:
        return ""
    return re.split(r"(?<=[.!؟…])\s+", t)[0].strip()


def _cap_source_is_placeholder(v: str) -> bool:
    try:
        from core.source_grounding import is_placeholder_source as _is_ph
    except Exception:  # noqa: BLE001
        return not str(v or "").strip()
    try:
        return bool(_is_ph(str(v or "")))
    except Exception:  # noqa: BLE001
        return not str(v or "").strip()


def caption_fields_from_raw(raw: dict, title: str) -> tuple[dict, list]:
    """يرجّع ({idea, evidence, application, closing_question, source_reference, core_concept}, safety_flags).

    - «الفكرة» ← caption_idea ← caption ← angle ← أول جملة من body ← أول مشهد ← hook.
    - «الدليل والمصدر» ← caption_evidence ← source_reference ← source_note (والمصدر الوهمي بيتجاهل).
    - «التطبيق العملي» ← caption_application وإلا الجملة الافتراضية.
    - العنوان ممنوع يبقى قيمة أي حقل: لو الحقل طلع هو العنوان بالظبط بيتشال وبيتبدّل ببديل حقيقي.
    """
    raw = raw if isinstance(raw, dict) else {}
    _tnorm = _cap_norm(title)
    _scenes = raw.get("scenes") or []
    _first_scene = ""
    if _scenes:
        _s0 = _scenes[0]
        _first_scene = str((_s0.get("narration") if isinstance(_s0, dict) else _s0) or "")
    _body = raw.get("body")
    _body_txt = " ".join(str(x) for x in _body) if isinstance(_body, (list, tuple)) else str(_body or "")

    def _not_title(v: str) -> bool:
        nv = _cap_norm(v)
        return bool(nv) and nv != _tnorm

    idea = ""
    for _cand in (raw.get("caption_idea"), raw.get("caption"), raw.get("angle"),
                  _first_sentence_of(_body_txt), _first_sentence_of(_first_scene), raw.get("hook")):
        _c = str(_cand or "").strip()
        if _c and _not_title(_c):
            idea = _c
            break

    source_ref = ""
    for _cand in (raw.get("source_reference"), raw.get("source_note")):
        _c = str(_cand or "").strip()
        if _c and not _cap_source_is_placeholder(_c) and _not_title(_c):
            source_ref = _c
            break

    evidence = ""
    for _cand in (raw.get("caption_evidence"), source_ref):
        _c = str(_cand or "").strip()
        if _c and not _cap_source_is_placeholder(_c) and _not_title(_c):
            evidence = _c
            break

    application = str(raw.get("caption_application") or "").strip()
    if not _not_title(application):
        application = CAPTION_APPLICATION_DEFAULT

    closing = strip_question_filler(str(raw.get("closing_question") or "").strip())
    if not _not_title(closing):
        closing = CAPTION_CLOSING_DEFAULT

    core = str(raw.get("core_concept") or "").strip()
    if not _not_title(core):
        core = idea

    fields = {}
    flags: list = []
    for _key, _val in (("idea", idea), ("evidence", evidence), ("application", application),
                       ("closing_question", closing), ("source_reference", source_ref),
                       ("core_concept", core)):
        _clean, _fl = clean_monetization_safe_arabic(_val)
        fields[_key] = _clean
        flags.extend(_fl)
    return fields, flags


# V4.78 (بند ١٤١): الليبل المحروق بيتولد من محور المحتوى النهائي، والعنوان ممنوع يبقى فاضي.
# V4.78 (بند ١٤٦): ممنوع «الموسم والحلقة» في الليبل المحروق ولا الكابشن — الليبل تصنيف بس،
# مشتق من محور الحلقة نفسها.
PILLAR_LABEL_AR = {
    "wisdom": "حكمة",
    "geography": "جغرافيا",
    "history": "تاريخ",
    "facts": "حقائق ومعلومات موثّقة",
    "society": "مجتمع",
    "story_moral": "قصة وعبرة",
}
# حشو سؤال النهاية اللي بيتحط لتعويض المدة — بيتشال (بند ١٤٧).
_QUESTION_FILLERS = ("شاركنا رأيك", "اكتب رأيك", "اكتب في التعليقات", "أخبرنا", "قل لنا",
                     "احفظ الفكرة", "علّق", "علق")


def pillar_label_ar(pillar: str) -> str:
    return PILLAR_LABEL_AR.get(str(pillar or ""), "")


def strip_question_filler(q: str) -> str:
    """سؤال النهاية ممنوع أي حشو أو CTA مضاف لتعويض المدة."""
    out = str(q or "").strip()
    for _f in _QUESTION_FILLERS:
        _i = out.find(_f)
        if _i > 0:
            out = out[:_i].strip(" —-،,.:؛")
    return out.strip()


def arc_name_for_pillar(pillar: str) -> str:
    try:
        from core.memory import DEFAULT_ARCS
        for _a in DEFAULT_ARCS:
            if str(_a.get("pillar")) == str(pillar):
                return str(_a.get("name") or "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def _title_never_empty(title: str, raw: dict) -> str:
    """العنوان ممنوع يبقى فاضي: بنشتقه من الخطاف/الزاوية/أول مشهد، وبنطبع السطر اللي بيقول ده."""
    t = str(title or "").strip()
    if t:
        return t
    _scenes = (raw or {}).get("scenes") or []
    _first_scene = ""
    if _scenes:
        _s0 = _scenes[0]
        _first_scene = str((_s0.get("narration") if isinstance(_s0, dict) else _s0) or "")
    # V4.79 (بند ١٧٥): «والآن،» وأمثالها مش عنوان — بنشيل الحشو من الأول وبنرفض اللي يفضل فاضي.
    _FILLERS = ("والآن،", "والآن", "الآن،", "الآن", "في هذا الفيديو", "تابع معنا", "نبدأ بـ", "هيا بنا")
    for _cand in ((raw or {}).get("hook"), (raw or {}).get("angle"),
                  _first_sentence_of((raw or {}).get("body")), _first_sentence_of(_first_scene)):
        _c = str(_cand or "").strip()
        for _f in _FILLERS:
            if _c.startswith(_f):
                _c = _c[len(_f):].strip(" ،,.:؛-—")
        if len(_c) < 4:
            if _cand:
                print(f"TITLE_EMPTY_FALLBACK_REJECTED: {str(_cand)[:60]!r} (حشو مش عنوان)", flush=True)
            continue
        print(f"TITLE_EMPTY_FALLBACK: {_c[:60]!r}", flush=True)
        return _c
    print("TITLE_EMPTY_FALLBACK: العنصر مالوش أي نص يصلح عنوان — لازم يتخطى", flush=True)
    return ""


def build_structured_caption(
    header_line: str,
    idea: str,
    evidence: str,
    application: str,
    closing_question: str,
    hashtags: str,
    pillar: str,
    seo_line: str = "",
    evidence_trusted: bool = False,
) -> str:
    """`evidence_trusted` = الدليل جاي من عنصر مكتبة مُسلَّم (source_note مكتوب بيد بشر)،
    فبيتكتب زي ما هو بدل ما يتحاكم على كلمات مفتاحية (بند ١٣٩)."""
    parts = []
    # V4.78 (بند ١٢٩): العنوان يتكتب **مرة واحدة** في الكابشن. كان بيتكرر: مرة في سطر البحث
    # (seo) ومرة في الهيدر ومرة في أول «الفكرة»، والبوابة كانت بترفض الحزمة كلها.
    def _plain_title(t: str) -> str:
        return re.sub(r"^[^\w\u0600-\u06FF]+", "", str(t or "")).strip()

    _title_plain = _plain_title(header_line)
    _norm = lambda v: re.sub(r"[\s\u064B-\u065F\u0670]+", " ", str(v or "")).strip(" .،؟!:؛")  # noqa: E731
    _seo = str(seo_line or "").strip()
    if _seo and _norm(_seo) != _norm(_title_plain) and _norm(_title_plain) not in _norm(_seo):
        # V4.43 (بند 8): عبارة البحث أول سطر في الكابشن — إلا لو هي نفس العنوان
        parts.append(_seo)
    def _title_like(v: str) -> bool:
        """V4.78 (بند ١٣٥): الحقل بيساوي العنوان أو بيبدأ بيه بعد التطبيع ⇒ ممنوع يتكتب."""
        nv = _norm(v)
        nt = _norm(_title_plain)
        if not nv or not nt:
            return False
        return nv == nt or nv.startswith(nt)

    _idea = str(idea or "").strip()
    # V4.78 (بند ١٣٣): العنوان بيتشال من «الفكرة» **في أي مكان** مش في الأول بس.
    # بنبني نمط من حروف العنوان بيسمح بتشكيل/تطويل/مسافات مختلفة، فالتكرار في وسط الجملة بيتشال.
    if _title_plain:
        _pat_parts = []
        for _ch in _title_plain:
            if _ch.isspace():
                _pat_parts.append(r"\s+")
            elif re.match(r"[\u064B-\u065F\u0670\u0640]", _ch):
                continue
            else:
                _pat_parts.append(re.escape(_ch) + r"[\u064B-\u065F\u0670\u0640]*")
        try:
            _idea = re.sub("".join(_pat_parts), " ", _idea)
        except re.error:  # noqa: BLE001
            pass
        _idea = re.sub(r"\s{2,}", " ", _idea)
        _idea = re.sub(r"^[\s—:،.\-–]+", "", _idea).strip()
    parts += [
        header_line.strip(),
        f"• الفكرة: {_idea}",
    ]
    # V4.64 (بند ٥أ): مفيش مصدر متحقق = مفيش سطر «الدليل والمصدر» خالص.
    evid_clean = str(evidence or "").strip()
    # V4.78 (بند ١٣٩): دليل المكتبة (source_note) مكتوب بيد ومُسلَّم مع العنصر — بيتكتب زي ما هو
    # بدل ما يتشال لأن اسم وزارة/مؤسسة مش في قائمة الكلمات المفتاحية.
    if evidence_is_real(evid_clean) or (evidence_trusted and len(evid_clean) >= 4):
        # V4.78 (بند ٩٣): مصدر فاضي أو علامة «صياغة أصلية» ⇒ مفيش سطر خالص.
        try:
            from core.source_grounding import is_placeholder_source as _is_ph
        except Exception:  # noqa: BLE001
            _is_ph = lambda v: not str(v or "").strip()  # noqa: E731
        if not _is_ph(evid_clean) and not _title_like(evid_clean):
            parts.append(f"• الدليل والمصدر: {evid_clean}")
    _app = str(application or "").strip()
    # V4.78 (بند ١٣٧): لو التطبيق بيبدأ بالعنوان (فبيتشال بالقاعدة العامة) والفكرة موجودة،
    # بنستخدم الفكرة كتطبيق بدل ما الحقل يختفي وتقع «البنية المطلوبة».
    if _app and _title_like(_app) and _idea:
        _app = _idea
    if _app and not _title_like(_app):
        parts.append(f"• التطبيق العملي: {_app}")
    # V4.78 (بند ١٣٥): القاعدة العامة مرة واحدة على **كل** حقل بيدخل الكابشن — أي حقل بيساوي
    # العنوان أو بيبدأ بيه مايتكتبش (سؤال النهاية اللي هو نفس العنوان كان بيوقع الحزمة).
    # V5.12 (بند ٢٩٤): الختام لازم يضيف قيمة مش سؤال معلّق. لو السؤال لوحده، بنحط قبله سطر
    # خلاصة من التطبيق العملي (محتوى موجود أصلاً، مفيش أي اختراع).
    if closing_question.strip() and _app and not _title_like(_app):
        _cl_norm = _norm(closing_question)
        _app_norm = _norm(_app)
        if _app_norm and _app_norm not in _cl_norm and len(_app_norm) >= 12:
            parts.append(f"✅ الخلاصة: {_app.strip()}")
    if closing_question.strip() and not _title_like(closing_question):
        parts.append(f"💬 {closing_question.strip()}")
    elif closing_question.strip():
        print(f"CAPTION_FIELD_DROPPED: closing_question يساوي العنوان — اتشال من الكابشن", flush=True)
    # V4.94 (بند ٢٤٣): العنوان مرة واحدة **بس** — القالب كان بيحط سطر «العنوان» وسطر
    # «🎬 العنوان (قصة وعبرة)» في نفس الكابشن، والبوابة ترفضه كتكرار. بنسيب السطر الأغنى
    # (اللي فيه الإيموجي/التصنيف) ونشيل التاني.
    try:
        if _title_plain:
            # العنوان الأساسي بلا تصنيف بين قوسين: «العنوان (قصة وعبرة)» ⇒ «العنوان»
            _bare = re.sub(r"\s*[\(\[].*?[\)\]]\s*$", "", _title_plain).strip() or _title_plain
            _nt = _norm(_bare)
            _hits = [i for i, p in enumerate(parts) if _norm(_plain_title(p)).startswith(_nt)]
            if len(_hits) > 1:
                def _richness(idx: int) -> tuple:
                    ln = parts[idx]
                    return (1 if re.match(r"^[^\w\u0600-\u06FF]", ln.strip()) else 0,
                            1 if re.search(r"[()\u0600-\u06FF]{0,1}\(", ln) else 0, len(ln))
                _keep = max(_hits, key=_richness)
                for i in reversed(_hits):
                    if i != _keep:
                        print(f"CAPTION_TITLE_DEDUPED: {parts[i][:60]!r} — اتشال (العنوان مرة واحدة)",
                              flush=True)
                        parts.pop(i)
    except Exception as _dedup_exc:  # noqa: BLE001 - التنظيف مش حرج
        log_warning("brain", "caption_title_dedup_failed", _dedup_exc)
    parts.append(hashtags.strip())
    # V4.78 (بند ١٤١): أي إيموجي بيتشال بيسيب مسافة بادئة — بنظّف بداية كل سطر.
    from core.safety import tidy_line_spacing as _tidy
    return _tidy(_apply_psychology_disclaimer("\n\n".join(p for p in parts if p), pillar))


# ==================== V4.54 (بند 1): قواعد الدقة الإحداشر جوه برومبت التوليد ====================
# عبدالله كتب القواعد دي في 15 ديسمبر 2026 (قواعد الدقة — مشروع HekayaX) وطلب إنها تتحفظ في
# البرومبت اللي المنصة بتبعته للموديل، مش في تطبيق Gemini. النص هنا تعليمات للموديل نفسه،
# وكل قاعدة محافظة على معناها الأصلي (الترقيم 1..11 زي ما هو عشان يسهل مطابقتها).
ACCURACY_RULES_AR = """
قواعد الدقة — إلزامية في كل حزمة (مصدرها صاحب المشروع: الإحداشر في 15 ديسمبر 2026، والستة في 20 ديسمبر 2026):

أ) الإحداشر:
1. لو مش متأكد من معلومة أو مصدر أو نسبة قول: اكتب «مش متأكد» في الحقل المخصص، أو اكتب الفكرة بصياغتك من غير نسبة. ممنوع التخمين اللي شكله حقيقة.
2. كل ادعاء علمي أو تاريخي أو رقمي لازم يبان نوع دليله: منقول من مصدر مسمّى، أو استنتاج، أو معرفة عامة من الذاكرة. الاستنتاج والمعرفة العامة ممنوع يتنسبوا لمصدر.
3. ممنوع تقول إن حاجة «اتأكدت» أو «اتجربت» أو «حصلت فعلاً» إلا لو فيه مصدر أو واقعة موثّقة في الحزمة نفسها.
4. ممنوع تدّعي إنك شغّلت أداة أو فحصت موقع أو شفت صفحة أو قريت كتاب. لو المعلومة محتاجة تحقق ومش متاح، اكتبها كفكرة أو استنتاج، أو سيبها.
5. ممنوع تذكر رقم صفحة أو باب أو فقرة من كتاب إلا لو النص منقول حرفياً من المصدر. غير كده اذكر اسم الكتاب أو المؤلف بس، من غير أرقام.
6. ممنوع تقول «دراسة أكدت» أو «مثبت علمياً» إلا لو فيه مرجع حقيقي مذكور في source_reference. وممنوع تختلق اسم دراسة أو جامعة أو باحث.
7. ممنوع تخترع رابط (URL) أو DOI أو ISBN. لو مفيش رابط متحقق، سيب source_url فاضي.
8. فرّق بين اللي اتجرب واللي محاكاة واللي متذكر من معرفة عامة. الفكرة القائمة على معرفة عامة غير متحققة تتكتب كحكمة أو رأي، مش كخبر.
9. ممنوع تنسب للحزمة مصدراً أو ملفاً أو وسيطاً مش موجود. الاقتباس الحرفي لازم يتحقق حرفياً، وإلا اكتب الفكرة بصياغتك بلا علامات تنصيص.
10. لو فيه غموض في المعلومة، اختار الصياغة الآمنة اللي ما تدّعيش معرفة، بدل تخمين يبان حقيقة.
11. قبل ما تسلّم، راجع كل حقل فيه ادعاء: هل فيه مصدر؟ هل المصدر متحقق؟ لو لأ، حوّله لصياغة أصلية أو احذف الادعاء، وسجّل الوضع الحقيقي في source_reference.

ب) الستة المؤكدة:
1. ممنوع تنسب كلاماً لأي شخص أو كتاب إلا لو النص منقول حرفياً من مصدر بترجعه في نفس اللحظة ومعاه رابطه. غير كده اكتب الفكرة بأسلوبك، بلا علامات تنصيص وبلا اسم.
2. ممنوع تخترع عنوان كتاب أو مؤلف أو رقم صفحة أو رابط. لو مفيش مصدر حقيقي، سيب `source_reference` **فاضي** (ممنوع تكتب «صياغة أصلية» أو «بدون مصدر»).
3. كل كلمة لازم تكون عربية صحيحة. ممنوع كلمة مخترعة أو مشوّهة. لو مش متأكد من كلمة، استخدم مرادف متأكد منه.
4. النحو: طابق الصفة والموصوف، واضبط الهمزات، وعرّف الصح.
5. أي ادعاء علمي أو رقم أو تاريخ لازم مصدر. من غير مصدر اكتبه كملاحظة أو سؤال، مش كحقيقة.
6. لو مش متأكد، اكتب «مش متأكد». ممنوع تخمين.

تنفيذ البند (ب/5) مع بوابة المصدر: لو الادعاء العلمي أو الرقم أو التاريخ مالوش مصدر متحقق، اكتبه كملاحظة أو سؤال أو بصيغة تحفظ الاحتمال، وسجّل source_reference = "" (فاضي). كده الحزمة بتعدي كـ«محتوى تحريري داخلي» وما بتفشلش، والمحتوى بيفضل أمين.

قاعدة إضافية صريحة (مطلوبة بالاسم): ممنوع تدّعي مصدراً أو عنوان كتاب أو رقم صفحة مش متحقق. ولو مش متأكد: قول «مش متأكد» أو اكتب الفكرة بصياغتك بلا نسبة. وممنوع اختراع أي رابط.
"""


def _deep_writing_constitution(avoid_titles: list[str]) -> str:
    bank = load_hook_bank()
    learned = [x["title"] for x in (bank.get("learned_top_hooks") or [])[:6]]
    examples = (learned + (bank.get("seed_hooks") or [])[:6])[:8]
    examples_str = "\n".join(f"  - {e}" for e in examples)
    avoid_str = " | ".join(avoid_titles[-25:]) if avoid_titles else "لا يوجد بعد"
    occ_hint = get_upcoming_occasion_hint()
    occ_line = f"\n- رادار المناسبات القادم: {occ_hint}" if occ_hint else ""
    # V4.65: نوع المناسبة هو اللي بيحدد عدد البوستات المتأثرة.
    try:
        from core import occasions as _occ65

        _plan = _occ65.day_plan()
        if _plan.get("occasion") and _plan.get("confirmed"):
            _name = str((_plan.get("occasion") or {}).get("name") or "")
            if _plan.get("type") == "religious":
                occ_line += (f"\n- مناسبة اليوم (دينية): «{_name}» — اليوم كله شغل على المناسبة، "
                             f"وزاوية البوست بتتغيّر (تهنئة/حديث أو أثر/تاريخ/جغرافيا)، والقالب: {_plan.get('shape')}.")
            else:
                occ_line += (f"\n- مناسبة اليوم (وطنية): «{_name}» — أول بوست وتاني بوست بس على المناسبة، "
                             f"والباقي شغل عادي، والقالب: {_plan.get('shape')}.")
    except Exception:
        pass

    return f"""
الدستور التحريري الثابت لمنصة «{BRAND_NAME_EN} | {BRAND_NAME_AR}»:
1. الشخصية الصوتية: راوٍ عربي واحد ناضج ودافئ وحكيم — العربية البيضاء السهلة المفهومة في الخليج ومصر وكل الدول العربية.
2. قواعد الكتابة العميقة:
   - الافتتاحية: أول جملة تبدأ برقم أو مفارقة أو سؤال مباشر (ممنوع الجمل الوصفية الباردة).
   - الإيقاع: كل 3 جمل قصيرة وسريعة تليها جملة تأملية أطول قليلاً.
   - النهاية: صورة ذهنية عالقة أو سؤال نقاش مفتوح (ممنوع الوعظ المباشر).
   - الأصل الحقيقي (إلزامي): كل معلومة بمصدرها، كل حكمة بأصلها وقائلها الحقيقي، وكل قصة بمرجعها التاريخي أو الواقعي الموثّق (ممنوع اختراع أقوال، وممنوع أي سطر إفصاح AI في الكابشن).
3. أمثلة من نبرة عناوين المنصة:
{examples_str}
4. بوابة أمان الأرباح: ممنوع الشتائم أو العنف أو اليأس المرضي أو استجداء التفاعل.{occ_line}
5. ممنوع تكرار أي فكرة من آخر 30 يوماً: [{avoid_str}]
6. عبارة البحث (SEO داخل الكابشن — إلزامي): اكتب حقل `search_phrase` = جملة عربية طبيعية واحدة من 6 إلى 12 كلمة، فيها الكلمات اللي الناس فعلاً بتكتبها في بحث إنستجرام أو جوجل عن الموضوع (اسم الموضوع + السؤال أو الحاجة اللي بيدور عليها + الفائدة)، من غير حشو كلمات، ومن غير هاشتاجات أو إيموجي. الجملة دي بتتكتب أول سطر في الكابشن، فكل كلماتها المهمة لازم تقع في أول 10-12 كلمة.
6. ممنوع علامة التنصيص (") داخل القيم النصية (استخدم « »).
7. الاقتباس الحرفي (بين « » أو منسوب لشخص/كتاب) ممنوع إلا لو منقول **باللفظ** من مصدر حقيقي بيتجاب في نفس اللحظة، ولازم معاه `source_url` لصفحة فيها النص بالحرف. لو مش متأكد من النص بالحرف: اكتب الفكرة بصياغتك الأصلية بلا علامات تنصيص وبلا نسبة لأي شخص. ممنوع اختراع عنوان كتاب أو مؤلف أو رابط.
8. اللغة: عربية فصحى سليمة إملائياً ونحوياً — الصفة تطابق الموصوف (جمع غير العاقل ياخد صفة مفردة مؤنثة: «الألوان الباردة» مش «الألوان البارد»)، وهمزة القطع في مكانها («كالأزرق» مش «كالازرق»). راجع كل جملة قبل ما تسلّمها.
{ACCURACY_RULES_AR}"""


def _extract_body_excerpt(content: dict) -> str:
    fmt = content.get("format", "")
    if fmt == "reel":
        return " ".join(sc.get("narration", "") for sc in (content.get("scenes") or [])[:4])[:220]
    if fmt == "carousel":
        return " ".join(f"{s.get('heading','')} {s.get('body','')}" for s in (content.get("slides") or [])[:3])[:220]
    if fmt in ("card", "story_photo"):
        return f"{content.get('quote', '')} {content.get('reflection', '')}"[:220]
    return str(content.get("post_body") or "")[:220]


def _is_llm_outage_error(exc: Exception) -> bool:
    """V4.44 (بند 11): هل الاستثناء معناه إن كل مزودي الـAI وقعوا (مش عطل فكرة/تكرار/مصدر)؟"""
    msg = str(exc or "")
    return any(marker in msg for marker in LLM_OUTAGE_MARKERS)


# ==================== V4.52 (بند 1): إعادة التوليد بلا اقتباس بعد رفض الاقتباس ====================
# V4.78 (بند ١١٧): فاضي = مفيش مصدر خارجي. «صياغة أصلية» مرفوضة بالحرف من المالك.
ORIGINAL_WRITING_SOURCE = ""
QUOTE_REGEN_FEEDBACK = (
    "ممنوع أي اقتباس حرفي أو نسبة لشخص أو كتاب: أعد كتابة الفكرة بأسلوبك الأصلي بلا أي علامات تنصيص "
    "وبلا نسبة لأي قائل، واجعل source_reference = \"\" (فاضي) وsource_attribution فارغاً "
    "وsource_url فارغاً. ممنوع تخترع بديل للاقتباس أو تنسب الكلام لحد."
)


def _regenerate_without_quote(content_format, topic, strategy, avoid_titles, ep_ctx, *,
                              multiplied_from, series_ctx, rejected: dict, original_title: str):
    """
    (ج) لو الاقتباس أو المصدر فشل: محاولة إعادة توليد واحدة بنص غير مقتبس.
    النجاح مشروط بثلاثة شروط: مفيش أي اقتباس حرفي، المصدر معلَّم «صياغة أصلية»، والنص عدّى حارس الحروف.
    بيرجع (res, verification, "") أو (None, verification, سبب الفشل).
    """
    feedback = f"{QUOTE_REGEN_FEEDBACK} سبب الرفض: {str(rejected.get('reason') or '')[:240]}"
    try:
        res2 = _generate_single_attempt(
            content_format, topic, strategy, avoid_titles, ep_ctx,
            retry_feedback=feedback, multiplied_from=multiplied_from, series_ctx=series_ctx,
        )
    except Exception as exc:
        return None, rejected, f"إعادة التوليد بلا اقتباس فشلت: {str(exc)[:160]}"
    res2["body_excerpt"] = _extract_body_excerpt(res2)
    try:
        res2["text_integrity"] = sanitize_content(res2)
        _ti.audit_sanitized(res2["text_integrity"], content_format=content_format)
    except TextIntegrityError as ti_exc:
        return None, rejected, f"النص البديل فيه حرف غريب: {ti_exc}"
    res2["source_attribution"] = ""
    res2["source_url"] = ""
    if not is_original_writing_source(res2):
        res2["source_reference"] = ORIGINAL_WRITING_SOURCE  # فاضي = بلا مصدر
    ver2 = verify_content_quotes(res2)
    if ver2.get("status") != "no_quote":
        return None, ver2, f"النص البديل لسه فيه اقتباس/نسبة ({ver2.get('status')})"
    ok_src2, src_msg2 = validate_grounded_source(
        res2.get("source_reference", ""),
        " ".join(str(res2.get(k) or "") for k in ("title", "core_concept", "body_excerpt")))
    if not ok_src2:
        return None, ver2, f"مصدر النص البديل غير مقبول: {src_msg2}"
    ver2["regenerated_from"] = {
        "rejected_status": rejected.get("status"),
        "rejected_source": rejected.get("source", ""),
        "rejected_quote": (rejected.get("quotes") or [{}])[0].get("text", "") if rejected.get("quotes") else "",
        "rejected_title": original_title,
        "reason": rejected.get("reason", ""),
    }
    ver2["status"] = "regenerated_without_quote"
    ver2["ok"] = True
    res2["quote_verification"] = ver2
    res2["quote_regenerated"] = True
    append_audit_log({
        "action": "quote_regenerated_without_quote",
        "format": content_format,
        "rejected_status": rejected.get("status"),
        "rejected_source": str(rejected.get("source") or "")[:200],
        "new_title": str(res2.get("title") or "")[:120],
    })
    return res2, ver2, ""


# ==================== V4.52 (بند 3): إعادة توليد واحدة بعد كلمة عربية مشوّهة ====================
BAD_WORDS_REGEN_FEEDBACK = (
    "النص اللي كتبته فيه كلمات عربية مشوّهة/مخترعة (حروف زيادة أو مبدّلة خرّبت الكلمة — مثال حقيقي: "
    "«أحدهق» بدل «أحد»). أعد كتابة النص كله بكلمات عربية سليمة ومفردات مألوفة، بلا أي حرف زيادة، "
    "ومتحاولش تخمين كلمة ناقصة أو تختصر كلمة عشان تعدّي. ممنوع تغيّر المعنى أو الموضوع."
)


def _regenerate_after_bad_words(content_format, topic, strategy, avoid_titles, ep_ctx, *,
                                multiplied_from, series_ctx, unresolved: list[dict], original: dict):
    """
    (ج) كلمة مشوّهة التصحيح مش واضح فيها: إعادة توليد **مرة واحدة** للنص كله بملاحظات،
    وبعدها الحزمة بتفشل برسالة واضحة (في generate_content).
    النص الجديد لازم يعدّي كل البوابات: حروف غريبة + كلمات + اقتباس حرفي + مصدر موثّق.
    بيرجع (res, "") أو (None, سبب الفشل).
    """
    words = "، ".join(f"«{u.get('word', '')}»" for u in (unresolved or [])[:5])
    feedback = f"{BAD_WORDS_REGEN_FEEDBACK} الكلمات المشوّهة: {words}."
    try:
        res2 = _generate_single_attempt(
            content_format, topic, strategy, avoid_titles, ep_ctx,
            retry_feedback=feedback, multiplied_from=multiplied_from, series_ctx=series_ctx,
        )
    except Exception as exc:
        return None, f"إعادة التوليد فشلت: {str(exc)[:160]}"
    res2["body_excerpt"] = _extract_body_excerpt(res2)
    try:
        res2["text_integrity"] = sanitize_content(res2)
        _ti.audit_sanitized(res2["text_integrity"], content_format=content_format)
    except TextIntegrityError as ti_exc:
        return None, f"النص الجديد فيه حرف غريب: {ti_exc}"
    try:
        det2 = _text_review.deterministic_review(res2)
        ed2 = _text_review.editorial_review(res2, deterministic=det2)
        review2 = _text_review.combine_reports(det2, ed2)
    except WordIntegrityError as wi_exc:
        return None, f"النص الجديد لسه فيه كلمة مشوّهة: {wi_exc}"
    res2["text_review"] = review2
    res2["text_integrity"] = review2.get("text_integrity") or {}
    res2["word_integrity"] = review2.get("word_integrity") or {}
    res2["grammar_guard"] = review2.get("grammar_guard") or {}
    ver2 = verify_content_quotes(res2)
    res2["quote_verification"] = ver2
    if not ver2.get("ok"):
        return None, f"النص الجديد فشل تحقق الاقتباس ({ver2.get('status')})"
    ok_src2, src_msg2 = validate_grounded_source(
        res2.get("source_reference", ""),
        " ".join(str(res2.get(k) or "") for k in ("title", "core_concept", "body_excerpt")))
    if not ok_src2:
        return None, f"مصدر النص الجديد غير مقبول: {src_msg2}"
    append_audit_log({
        "action": "word_integrity_regenerated",
        "format": content_format,
        "bad_words": [str(u.get("word") or "") for u in (unresolved or [])[:5]],
        "new_title": str(res2.get("title") or "")[:120],
    })
    return res2, ""


def _text_review_key(text: str) -> str:
    """تطبيع بسيط لمقارنة العناوين (تشكيل/همزات/ترقيم) — بيستخدم في إعادة صياغة نفس الفكرة."""
    import re as _re
    s = _re.sub(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]", "", str(text or ""))
    s = _re.sub(r"[أإآٱ]", "ا", s).replace("ى", "ي").replace("ة", "ه")
    s = _re.sub(r"[^\w\u0600-\u06FF]+", " ", s)
    return _re.sub(r"\s+", " ", s).strip()


# ==================== V4.55 (بند 6): ادعاء واقعي بلا مصدر -> إعادة صياغة تأملية واحدة ====================
UNSUPPORTED_CLAIM_REGEN_FEEDBACK = (
    "الحزمة فيها ادعاء واقعي (رقم/تاريخ/سبب علمي/نتيجة مؤكدة) مالوش مصدر حقيقي بيسنده. "
    "أعد كتابة الجمل دي كملاحظة أو رأي أو سؤال تأملي («كثيراً ما نشعر أن…»، «يبدو أن…») بدل ما تقولها "
    "كحقيقة علمية: ممنوع أي رقم أو نسبة أو «العلم بيقول» أو «ثبت أن» أو نسبة لجهة. أو غيّر الفكرة كلها "
    "لزاوية تأملية بلا أي ادعاء واقعي. ممنوع تخترع مصدراً أو رابطاً."
)


def _regenerate_reflective_claims(content_format, topic, strategy, avoid_titles, ep_ctx, *,
                                  multiplied_from, series_ctx, unsupported: list[dict], original: dict):
    """
    (د) لو مفيش مصدر يدعم الادعاء: إعادة توليد **مرة واحدة** تخلي الجملة تأملية مش ادعاء حقيقة.
    النص الجديد لازم يعدّي كل البوابات تاني (مرورين + اقتباس + مصدر). بيرجع (res, "") أو (None, سبب).
    """
    sample = "، ".join(f"«{(u.get('claim') or '')[:70]}»" for u in (unsupported or [])[:3])
    feedback = f"{UNSUPPORTED_CLAIM_REGEN_FEEDBACK} الادعاءات: {sample}."
    try:
        res2 = _generate_single_attempt(
            content_format, topic, strategy, avoid_titles, ep_ctx,
            retry_feedback=feedback, multiplied_from=multiplied_from, series_ctx=series_ctx,
        )
    except Exception as exc:
        return None, f"إعادة الصياغة التأملية فشلت: {str(exc)[:160]}"
    res2["body_excerpt"] = _extract_body_excerpt(res2)
    try:
        det2 = _text_review.deterministic_review(res2)
    except TextIntegrityError as ti_exc:
        return None, f"النص الجديد فيه حرف غريب: {ti_exc}"
    ver2 = verify_content_quotes(res2)
    res2["quote_verification"] = ver2
    if not ver2.get("ok"):
        return None, f"النص الجديد فشل تحقق الاقتباس ({ver2.get('status')})"
    try:
        ed2 = _text_review.editorial_review(res2, deterministic=det2)
    except WordIntegrityError as wi_exc:
        return None, f"النص الجديد لسه فيه كلمة مشوّهة: {wi_exc}"
    except LLMCallCapExceeded as cap_exc:
        # V4.75 (بند ٢): إعادة الصياغة خطوة **اختيارية** — سقف النداءات مايقتلش الحزمة ولا يعمل retry.
        return None, f"cap_exhausted: {str(cap_exc)[:160]}"
    review2 = _text_review.combine_reports(det2, ed2)
    res2["text_review"] = review2
    res2["text_integrity"] = review2.get("text_integrity") or {}
    res2["word_integrity"] = review2.get("word_integrity") or {}
    res2["grammar_guard"] = review2.get("grammar_guard") or {}
    ground2 = _source_grounding.ground_content(
        res2, extra_claims=[i.get("text", "") for i in (review2.get("claims_flagged") or [])],
    )
    res2["source_grounding"] = ground2
    if ground2.get("status") == "unsupported":
        return None, f"النص الجديد لسه فيه ادعاء واقعي بلا مصدر: {ground2.get('reason', '')[:160]}"
    append_audit_log({
        "action": "unsupported_claim_regenerated_reflective",
        "format": content_format,
        "claims": [str(u.get("claim") or "")[:120] for u in (unsupported or [])[:3]],
        "new_title": str(res2.get("title") or "")[:120],
        "grounding_status": ground2.get("status"),
    })
    return res2, ""


def regenerate_reel_script_for_duration(content: dict, duration_s: float, *, min_s: float | None = None,
                                       max_s: float | None = None) -> dict | None:
    """
    V4.61: لما سكريبت الريل يطلع بره نطاق المدة، العلاج الوحيد هو **إعادة توليد كاملة من الأول**
    بتعليمة تصحيحية صريحة فيها الفرق بالثواني وبالحروف — مفيش «إضافة مشاهد بعد كده» في أي مسار.
    """
    from core import duration_guard as dg

    lo = float(min_s if min_s is not None else dg.MIN_REEL_SEC)
    hi = float(max_s if max_s is not None else dg.MAX_REEL_SEC)
    rendered = float(duration_s or 0.0)
    if rendered <= 0:
        return None
    target = min(hi - 1.5, lo + 3.0)
    if rendered < lo:
        need_chars = max(60, int(round((target - rendered) * dg.ARABIC_CHARS_PER_SEC)))
        fix = (
            f"السكربت السابق طلع {rendered:.2f}ث فقط (المطلوب {lo:g}–{hi:g}ث). أعد كتابة السكربت **من الأول** "
            f"بحيث يكون أطول بحوالي {round(target - rendered, 1)} ثانية، أي **{need_chars} حرفاً عربياً إضافياً** "
            "موزعة على المشاهد (نفس الفكرة والركيزة والأسلوب، بلا حشو ولا تكرار وبلا أي معلومة جديدة غير مدعومة)."
        )
    else:
        need_chars = max(60, int(round((rendered - target) * dg.ARABIC_CHARS_PER_SEC)))
        fix = (
            f"السكربت السابق طلع {rendered:.2f}ث (المطلوب {lo:g}–{hi:g}ث). أعد كتابة السكربت **من الأول** "
            f"بحيث يكون أقصر بحوالي {round(rendered - target, 1)} ثانية، أي **{need_chars} حرفاً عربياً أقل** "
            "(نفس الفكرة والركيزة والأسلوب، مع الحفاظ على مشهد السؤال الأخير)."
        )
    topic_directive = ""
    if content.get("title") or content.get("core_concept"):
        topic_directive = (
            f"الموضوع المطلوب (نفس الفكرة، إعادة كتابة كاملة): {content.get('title') or ''} — "
            f"{content.get('core_concept') or ''}"
        )
    # V4.78 (بند ٥٣): الميزانية الجديدة بتتحسب من **الرقم المقاس** (مدة الصوت الحقيقي) مش من التقدير.
    try:
        from core import duration_guard as _dg_rb
        _cur_chars = len(_dg_rb.narration_text(content.get("scenes") or []))
        _next_budget = _dg_rb.next_script_budget(
            _dg_rb.script_char_budget(), measured_sec=float(rendered or 0.0), chars=_cur_chars)
        print(f"SCRIPT_BUDGET_SHRINK: measured={round(float(rendered or 0.0), 2)}s chars={_cur_chars} "
              f"→ limit={_next_budget} chars", flush=True)
        new_content = _generate_reel_script(
            str(content.get("pillar") or ""), str(content.get("badge_ar") or ""),
            str(content.get("hook_style") or ""), str(content.get("evo_tag") or ""),
            topic_directive, "", None, _length_hint=fix, _char_budget=_next_budget,
        )
    except Exception as exc:  # noqa: BLE001
        log_warning("brain", "reel_regenerate_for_duration_failed", exc)
        return None
    if not isinstance(new_content, dict) or not new_content.get("scenes"):
        return None
    new_report = dg.duration_report(new_content.get("scenes") or [])
    append_audit_log({
        "action": "reel_script_regenerated_for_duration",
        "previous_duration_s": round(rendered, 2),
        "new_estimated_s": new_report["estimated_s"],
        "new_status": new_report["status"],
        "scenes": len(new_content.get("scenes") or []),
    })
    log_warning("brain", "reel_script_regenerated_for_duration",
                f"إعادة توليد كاملة: {rendered:.2f}ث → تقدير {new_report['estimated_s']}ث ({new_report['status']})")
    return new_content


def generate_content(content_format: str, topic: str = "", pkg_id: str = "", *, dry_plan: bool = False,
                     rephrase_of: str = "", rephrase_title: str = "") -> dict:
    """V4.72 (بند ٣): كل نداءات الـAI لحزمة واحدة بتتشارك ميزانية واحدة محدودة (LLM_GENERATION_BUDGET_SEC)،
    والباقي من زمن الـjob محجوز لمراحل الصوت والفيديو."""
    begin_package_llm_scope()
    try:
        with llm_budget_scope(LLM_GENERATION_BUDGET_SEC):
            return _generate_content_impl(
                content_format, topic, pkg_id, dry_plan=dry_plan,
                rephrase_of=rephrase_of, rephrase_title=rephrase_title,
            )
    finally:
        end_package_llm_scope()


def _generate_content_impl(content_format: str, topic: str = "", pkg_id: str = "", *, dry_plan: bool = False,
                           rephrase_of: str = "", rephrase_title: str = "") -> dict:
    # V4.63 (بند ٨): living_archive اتشال — مولّدها كان بيكمّل الشرائح بنصوص مكتوبة بالإيد (محتوى مختلق).
    if content_format in ("comment_card", "episode_zero", "response_episode"):
        if content_format == "comment_card":
            res_sp = _build_comment_card(topic)
        elif content_format == "episode_zero":
            res_sp = _generate_episode_zero()
        else:
            res_sp = _generate_response_episode(topic, pkg_id=pkg_id, dry_plan=dry_plan)
        ground_sp = _source_grounding.ground_content(res_sp)
        res_sp["source_grounding"] = ground_sp
        sv_sp = verify_content_claims(res_sp)
        if ground_sp.get("status") == "unsupported":
            # (د) ادعاء واقعي بلا مصدر في محتوى مولّد محلياً: يوقف للنشر للمراجعة اليدوية
            res_sp["source_grounding_manual_review"] = True
            res_sp.setdefault("safety_flags", [])
            res_sp["safety_flags"].append("review_required:unsupported_factual_claim")
        res_sp["source_verification"] = sv_sp
        res_sp["source_verified"] = bool(sv_sp.get("verified"))
        res_sp["source_verification_label"] = str(sv_sp.get("label_ar") or "غير متحقق منها")
        return res_sp

    strategy = load_strategy()
    avoid_titles = recent_titles_and_topics(80)
    ep_ctx = peek_next_episode_context() if content_format == "reel" else None
    global_deadline = time.monotonic() + LLM_TOTAL_BUDGET_SEC

    # V4.49 (بند 9): جزء سلسلة مستحق بياخد الأولوية قبل أي فكرة جديدة.
    series_due = get_due_series_part() if (content_format == "reel" and not topic and not dry_plan) else None
    # V4.49 (بند 1): إعادة استخدام فكرة ريل ناجحة مسموحة بس لو فجوة 40 ريل متحققة.
    multiplied_from = None if topic else peek_multiplier_idea(content_format)
    if multiplied_from:
        gap_ok, gap_reason, gap_n = multiplier_source_gap(multiplied_from.get("source_pkg"))
        if not gap_ok:
            append_audit_log({
                "action": "multiplier_gap_blocked",
                "source_pkg": multiplied_from.get("source_pkg"),
                "reason": gap_reason,
                "reels_since": gap_n,
            })
            multiplied_from = None

    rejection_reasons: list[str] = []
    # V4.63: محاولة إعادة توليد واحدة بس لسبب «كلمة إنجليزية في النص».
    language_retry_used = False
    # V4.73 (بند ٣): إعادة صياغة واحدة للكلمات غير المعروفة (تنبيه في التقرير، مش إيقاف نشر).
    unknown_retry_used = False
    for attempt in range(1, MAX_IDEA_RETRIES + 1):
        if time.monotonic() >= global_deadline - 3.0:
            raise LLMBudgetExhausted(f"انتهت الميزانية الزمنية ({int(LLM_TOTAL_BUDGET_SEC)}ث) أثناء محاولة التوليد رقم {attempt}.")

        try:
            res = _generate_single_attempt(
                content_format, topic, strategy, avoid_titles, ep_ctx,
                retry_feedback="; ".join(rejection_reasons[-2:]),
                multiplied_from=multiplied_from, series_ctx=series_due,
            )
        except ProviderOutageError as outage_exc:
            # V4.62: انقطاع كل المزوّدين = فشل الحزمة. ممنوع أي مسودة محلية تكتب نصاً أو تنسب لكتاب.
            log_warning("brain", "all_llm_providers_down_package_failed", outage_exc)
            raise
        except RuntimeError as llm_exc:
            raise
        res["body_excerpt"] = _extract_body_excerpt(res)

        # ==================== V4.55 (بند 1): المرور الحتمي الواحد (حروف + كلمات + همزات/إملاء/مطابقة) ====================
        try:
            det_review = _text_review.deterministic_review(res)
        except TextIntegrityError as ti_exc:
            rejection_reasons.append(f"محاولة {attempt}: {ti_exc}")
            avoid_titles.append(f"{res.get('title', '')} (مرفوض: حرف غريب في النص)")
            append_audit_log({"action": "text_integrity_rejected", "format": content_format, "reason": str(ti_exc)[:300]})
            continue
        _det_engines = det_review.get("engines") or {}
        # V4.63: كل رمز زخرفي/إيموجي اتشال بيتسجل (action=text_sanitized) بالحرف وعدده.
        try:
            _ti.audit_sanitized(_det_engines.get("chars") or {}, content_format=content_format)
        except Exception:
            pass
        res["text_integrity"] = _det_engines.get("chars") or {}
        res["word_integrity"] = _det_engines.get("words") or {}
        res["grammar_guard"] = _det_engines.get("grammar") or {}


        # ==================== V4.52 (بند 1): تحقق حرفي من الاقتباس + وجود عنوان المصدر ====================
        quote_ver = verify_content_quotes(res)
        if not quote_ver.get("ok"):
            append_audit_log({
                "action": "quote_verification_rejected",
                "format": content_format,
                "status": quote_ver.get("status"),
                "source": str(res.get("source_reference") or "")[:200],
                "reason": str(quote_ver.get("reason") or "")[:300],
            })
            regen, regen_ver, regen_err = _regenerate_without_quote(
                content_format, topic, strategy, avoid_titles, ep_ctx,
                multiplied_from=multiplied_from, series_ctx=series_due,
                rejected=quote_ver, original_title=str(res.get("title") or ""),
            )
            if regen is None:
                rejection_reasons.append(
                    f"محاولة {attempt}: اقتباس/مصدر مرفوض ({quote_ver.get('status')}) — {regen_err}"
                )
                avoid_titles.append(f"{res.get('title', '')} (مرفوض: اقتباس غير مطابق أو مصدر مخترع)")
                continue
            res = regen
            quote_ver = regen_ver
        res["quote_verification"] = quote_ver

        # ==================== V4.55 (بند 1): المراجعة التحريرية الواحدة (نداء LLM واحد لكل قواعد الدقة) ====================
        try:
            ed_review = _text_review.editorial_review(res, deterministic=det_review)
        except WordIntegrityError as wi_exc:
            append_audit_log({
                "action": "word_integrity_rejected",
                "format": content_format,
                "reason": str(wi_exc)[:300],
            })
            regen_w, regen_w_err = _regenerate_after_bad_words(
                content_format, topic, strategy, avoid_titles, ep_ctx,
                multiplied_from=multiplied_from, series_ctx=series_due,
                unresolved=getattr(wi_exc, "unresolved", []) or [],
                original=res,
            )
            if regen_w is None:
                raise GeneratorFaultError(
                    f"الحزمة اتلغت: كلمة عربية مشوّهة التصحيح مش واضح فيها — {wi_exc} "
                    f"| إعادة التوليد مرة واحدة ما صلّحتهاش: {regen_w_err}"
                )
            res = regen_w
            quote_ver = res.get("quote_verification") or quote_ver
            det_review = (res.get("text_review") or {}).get("deterministic") or det_review
            ed_review = (res.get("text_review") or {}).get("editorial") or _text_review.skipped_editorial("بعد إعادة التوليد")

        text_review_report = _text_review.combine_reports(det_review, ed_review)
        res["text_review"] = text_review_report
        res["text_integrity"] = text_review_report.get("text_integrity") or {}
        res["word_integrity"] = text_review_report.get("word_integrity") or {}
        res["grammar_guard"] = text_review_report.get("grammar_guard") or {}
        if text_review_report.get("corrections") or text_review_report.get("issues"):
            append_audit_log({
                "action": "text_review_passes",
                "format": content_format,
                "corrections": text_review_report.get("corrections", [])[:12],
                "issues": text_review_report.get("issues", [])[:8],
                "llm_status": (text_review_report.get("llm") or {}).get("status"),
            })

        # ==================== V4.73 (بند ٣): كلمة مش في المعجم = مراجعة مطلوبة + إعادة صياغة واحدة ====================
        _unknown_words = list((text_review_report.get("word_integrity") or {}).get("unknown_review") or [])
        if _unknown_words:
            _unknown_sample = "، ".join(f"«{w.get('word')}»" for w in _unknown_words[:3])
            if not unknown_retry_used:
                # إعادة صياغة **الجملة** مرة واحدة (مش إعادة توليد الحزمة) — بلا استهلاك محاولة توليد.
                unknown_retry_used = True
                _rep = _wi.rephrase_unknown_words(res, _unknown_words)
                append_audit_log({
                    "action": "unknown_word_rephrased" if _rep.get("applied") else "unknown_word_rephrase_failed",
                    "format": content_format, "field": _rep.get("field", ""),
                    "words": [w.get("word") for w in _unknown_words[:8]],
                    "count": len(_unknown_words), "reason": str(_rep.get("reason") or "")[:200],
                })
                if _rep.get("applied"):
                    log_warning("brain", "unknown_word_rephrased",
                                f"كلمات غير معروفة ({_unknown_sample}) — الجملة اتعادت صياغتها مرة واحدة")
                    _unknown_words = list((_wi.unknown_word_review(res)) or [])
                    if not _unknown_words:
                        res["word_integrity"]["unknown_review"] = []
                        res["word_integrity"]["review_required"] = False
                        text_review_report["word_integrity"] = res["word_integrity"]
                else:
                    log_warning("brain", "unknown_word_rephrase_failed",
                                f"كلمات غير معروفة ({_unknown_sample}) — إعادة الصياغة مش متاحة: {_rep.get('reason')}")
        if _unknown_words:
            res["unknown_words_review"] = _unknown_words
            res["unknown_words_review_reason"] = "كلمة غير معروفة"
            append_audit_log({
                "action": "unknown_word_review_required", "format": content_format,
                "words": [w.get("word") for w in _unknown_words[:8]], "count": len(_unknown_words),
            })
            log_warning("brain", "unknown_word_review_required",
                        f"كلمات غير معروفة باقية بعد إعادة الصياغة ({len(_unknown_words)}) — تنبيه في التقرير بلا إيقاف نشر")

        # ==================== V4.55 (بند 6): كل ادعاء واقعي لازم مصدر متحقق ====================
        ground = _source_grounding.ground_content(
            res, extra_claims=[i.get("text", "") for i in (text_review_report.get("claims_flagged") or [])],
        )
        res["source_grounding"] = ground
        if ground.get("status") == "unsupported":
            append_audit_log({
                "action": "source_grounding_unsupported",
                "format": content_format,
                "claims": [str(u.get("claim") or "")[:140] for u in (ground.get("unsupported") or [])[:3]],
                "reason": str(ground.get("reason") or "")[:300],
            })
            regen_g, regen_g_err = _regenerate_reflective_claims(
                content_format, topic, strategy, avoid_titles, ep_ctx,
                multiplied_from=multiplied_from, series_ctx=series_due,
                unsupported=ground.get("unsupported") or [], original=res,
            )
            _cap_regen = str(regen_g_err or "").startswith("cap_exhausted")
            if regen_g is None and _cap_regen:
                # V4.75 (بند ٢): إعادة الصياغة اختيارية وسقف النداءات منعها — بنسجّل تحذير ونكمّل،
                # ومفيش retry للحزمة بسبب خطوة اختيارية.
                append_audit_log({
                    "action": "source_grounding_rephrase_skipped_no_budget",
                    "format": content_format,
                    "reason": str(regen_g_err)[:200],
                })
                log_warning("brain", "source_grounding_rephrase_skipped_no_budget",
                            f"إعادة صياغة الادعاء اتخطت (سقف النداءات): {str(regen_g_err)[:120]}")
            elif regen_g is None:
                # لسه بتدّعي حقيقة بلا مصدر -> الحزمة تتوقف للمراجعة اليدوية برسالة واضحة (مش تتنشر)
                res["source_grounding_manual_review"] = True
                res.setdefault("safety_flags", [])
                if "review_required:unsupported_factual_claim" not in res["safety_flags"]:
                    res["safety_flags"].append("review_required:unsupported_factual_claim")
                append_audit_log({
                    "action": "source_grounding_manual_review",
                    "format": content_format,
                    "reason": f"{ground.get('reason', '')} | إعادة الصياغة: {regen_g_err}"[:400],
                })
            else:
                res = regen_g
                ground = res.get("source_grounding") or ground
                text_review_report = res.get("text_review") or text_review_report
                quote_ver = res.get("quote_verification") or quote_ver

        _src_ctx = " ".join(str(res.get(k) or "") for k in
                            ("title", "core_concept", "body_excerpt", "angle"))
        ok_src, src_msg = validate_grounded_source(res.get("source_reference", ""), _src_ctx)
        if not ok_src:
            rejection_reasons.append(f"محاولة {attempt}: {src_msg} — قدّم فكرة بأصل ومصدر حقيقي موثّق")
            avoid_titles.append(f"{res.get('title', '')} (مرفوض: بلا مصدر موثّق)")
            continue

        is_dup, matched, cand_emb, dedup_meta = check_idea_duplicate_two_stage(
            res.get("title", ""),
            res.get("core_concept", ""),
            res.get("body_excerpt", ""),
            llm_judge_fn=llm_semantic_equivalence_judge,
        )
        if cand_emb:
            res["idea_embedding"] = cand_emb
            res["embedding_model"] = GEMINI_EMBEDDING_MODEL
            res["embedding_dim"] = int(EMBEDDING_DIM)
        res["dedup_meta"] = dedup_meta

        # V4.49 (بند 1 + 15): تخطي فحص التكرار مسموح فقط لإعادة نشر فكرة ناجحة (بفجوة 40 ريل وعنوان/صياغة جديدين)
        # أو لحلقة استمرار حقيقية في سلسلة — مش لأي بوست بموضوع.
        allow_dup_reason = ""
        if res.get("multiplier_source_pkg"):
            src_pkg = res["multiplier_source_pkg"]
            gap_ok, gap_reason, gap_n = multiplier_source_gap(src_pkg)
            reph_ok, reph_reason = _validate_multiplier_rephrase(res, find_published_item(src_pkg))
            if not (gap_ok and reph_ok):
                rejection_reasons.append(
                    f"محاولة {attempt}: إعادة استخدام فكرة سابقة مرفوضة ({gap_reason}; {reph_reason})"
                )
                avoid_titles.append(f"{res.get('title', '')} (مرفوض: إعادة استخدام بلا فجوة/صياغة جديدة)")
                continue
            allow_dup_reason = "multiplier_repost"
        elif res.get("series_continuation"):
            allow_dup_reason = "series_continuation"
        elif ep_ctx and int(ep_ctx.get("arc_episode") or 1) > 1 and not topic and not multiplied_from:
            allow_dup_reason = "series_continuation"

        if is_dup and not allow_dup_reason:
            _matched_pkg = str((dedup_meta or {}).get("matched_pkg_id") or "")
            if rephrase_of and _matched_pkg == str(rephrase_of):
                # V4.55 (بند 2): إعادة صياغة نفس الفكرة مسموحة مقابل نفس الحزمة الأصلية —
                # بشرط عنوان وصياغة مختلفين فعلاً (مش نفس النص).
                _orig_norm = _text_review_key(rephrase_title)
                _new_norm = _text_review_key(str(res.get("title") or ""))
                if _orig_norm and _new_norm and _orig_norm == _new_norm:
                    rejection_reasons.append(
                        f"محاولة {attempt}: إعادة صياغة نفس الفكرة لازم بعنوان وصياغة مختلفين — العنوان لسه نفسه"
                    )
                    avoid_titles.append(f"{res.get('title', '')} (نفس عنوان الحزمة الأصلية)")
                    continue
                allow_dup_reason = "rephrase_same_idea"
                append_audit_log({
                    "action": "rephrase_same_idea_allowed",
                    "original_pkg": str(rephrase_of),
                    "new_title": str(res.get("title") or "")[:120],
                })
            else:
                rejection_reasons.append(
                    f"محاولة {attempt}: الفكرة مكررة بالمعنى مع «{matched}» — غيّر المجال والزاوية جذرياً"
                )
                avoid_titles.append(f"{res.get('title', '')} (مكرر بالمعنى مع: {matched})")
                continue
        if allow_dup_reason:
            res["dedup_skip_reason"] = allow_dup_reason

        if content_format == "reel" and not dry_plan:
            reserved_ctx = reserve_next_episode_context(pkg_id=pkg_id)
            res["episode_number"] = reserved_ctx["episode_number"]
            arc_short = (reserved_ctx.get("arc_name") or "").strip()
            res["episode_label"] = pillar_label_ar(str(res.get("pillar") or reserved_ctx.get("arc_pillar") or ""))
            # V4.49 (بند 9): كل جزء سلسلة بيتسجل مربوط بالحزمة عشان ميتنسيش.
            if series_due:
                res["series_id"] = series_due["series_id"]
                res["series_part"] = int(series_due["part"])
            else:
                res["series_id"] = f"arc:{arc_short or 'default'}"
                res["series_part"] = int(reserved_ctx.get("arc_episode") or 0)
            register_series_part(
                res["series_id"], res["series_part"], pkg_id,
                title=str(res.get("title") or ""), series_name=arc_short,
                pillar=str(res.get("pillar") or reserved_ctx.get("arc_pillar") or ""),
            )

        if res.get("multiplier_source_pkg") and not dry_plan:
            consume_multiplier_idea(res["multiplier_source_pkg"])
        src_ver = verify_content_claims(res)
        res["source_verification"] = src_ver
        res["source_verified"] = bool(src_ver.get("verified"))
        res["source_verification_label"] = str(src_ver.get("label_ar") or "غير متحقق منها")
        # V4.73 (بند ٢): البوابتان لازم يتفقوا. لو التحقق قال «تحريري داخلي» أو «المرجع موجود ويُسند الادعاء»
        # الحالة تتحسب **مقبول** وسببها يتكتب في التقرير، ومفيش مراجعة يدوية ولا إيقاف نشر.
        if res.get("source_grounding_manual_review") and _source_grounding.grounding_review_needed(res) is False:
            res.pop("source_grounding_manual_review", None)
            res["safety_flags"] = [f for f in (res.get("safety_flags") or [])
                                   if f != "review_required:unsupported_factual_claim"]
            _sv_status_g = str(src_ver.get("status") or "")
            res["source_grounding_accepted_reason"] = (
                "مقبول — تصنيف تحريري داخلي لا يتطلب مرجعاً خارجياً"
                if _sv_status_g in ("editorial_internal", "advice_only_no_claim")
                else "مقبول — المرجع موجود ويُسند الادعاء"
            )
            append_audit_log({
                "action": "source_grounding_accepted", "format": content_format,
                "status": _sv_status_g, "reason": res["source_grounding_accepted_reason"],
            })
        elif res.get("source_grounding_manual_review"):
            # V4.55 (بند 6د): ادعاء واقعي بلا مصدر متحقق = توقف للمراجعة اليدوية مهما كانت بوابة المصدر القديمة.
            res["source_verified"] = False
            res["source_verification_label"] = "ادعاء واقعي بلا مصدر متحقق — محتاج مراجعة يدوية"
        if res.get("safety_flags") and not dry_plan:
            log_safety_events(res["safety_flags"], res.get("title", ""))
        # ==================== V4.63: عربي فقط في الكلام ====================
        # اللاتيني مسموح في الهاشتاجات/الأرقام/الروابط بس. أول مرة: إعادة توليد بتعليمة تصريحية.
        # لو رجعت تاني: الكلمة تتشال وتتسجل.
        _latin_words = _ti.find_latin_words_in_content(res)
        if _latin_words:
            if not language_retry_used:
                language_retry_used = True
                append_audit_log({
                    "action": "language_regenerate", "format": content_format,
                    "attempt": attempt, "words": _latin_words[:8], "count": len(_latin_words),
                })
                rejection_reasons.append("اكتب عربي فقط، بدون أي كلمة إنجليزية")
                log_warning("brain", "language_regenerate",
                            f"كلمات لاتينية في النص ({', '.join(_latin_words[:5])}) — إعادة توليد بتعليمة «عربي فقط»")
                continue
            _removed_words = _ti.strip_latin_words_from_content(res)
            append_audit_log({
                "action": "text_sanitized", "format": content_format, "reason": "latin_word_removed",
                "words": _removed_words[:8], "count": len(_removed_words),
            })
            log_warning("brain", "latin_words_stripped",
                        f"الكلمات اللاتينية رجعت بعد إعادة التوليد — اتشالت ({', '.join(_removed_words[:5])})")

        # V4.78 (بند ٢٥): المحور والشارة والهاشتاج يتبعوا المحتوى الفعلي (مش اختيار عشوائي سابق)
        try:
            res = finalize_content_pillar(res, topic)
        except Exception as exc:  # noqa: BLE001
            log_warning("brain", "pillar_finalize_failed", exc)
        return res

    # V4.49 (بند 7): لو الأفكار خلصت، خطوة بحث عن موضوع جديد — مش إعادة تدوير كروت قديمة ولا ضياع للسلوت.
    if not topic:
        fresh_topic = _research_fresh_topic(content_format, avoid_titles)
        if fresh_topic:
            try:
                res2 = _generate_single_attempt(
                    content_format, fresh_topic, strategy, avoid_titles, ep_ctx,
                    retry_feedback="موضوع جديد بعد استنفاد الأفكار — قدّم زاوية أصلية بمصدر موثّق",
                    multiplied_from=None, series_ctx=series_due,
                )
                ok_src2, src_msg2 = validate_grounded_source(
        res2.get("source_reference", ""),
        " ".join(str(res2.get(k) or "") for k in ("title", "core_concept", "body_excerpt")))
                if ok_src2:
                    res2["body_excerpt"] = _extract_body_excerpt(res2)
                    res2["topic_research_step"] = True
                    if content_format == "reel" and not dry_plan:
                        reserved_ctx2 = reserve_next_episode_context(pkg_id=pkg_id)
                        res2["episode_number"] = reserved_ctx2["episode_number"]
                        arc_short2 = (reserved_ctx2.get("arc_name") or "").strip()
                        res2["episode_label"] = pillar_label_ar(str(res2.get("pillar") or reserved_ctx2.get("arc_pillar") or ""))
                        res2["series_id"] = f"arc:{arc_short2 or 'default'}"
                        res2["series_part"] = int(reserved_ctx2.get("arc_episode") or 0)
                        register_series_part(res2["series_id"], res2["series_part"], pkg_id, title=str(res2.get("title") or ""), series_name=arc_short2, pillar=str(res2.get("pillar") or ""))
                    src_ver2 = verify_content_claims(res2)
                    res2["source_verification"] = src_ver2
                    res2["source_verified"] = bool(src_ver2.get("verified"))
                    res2["source_verification_label"] = str(src_ver2.get("label_ar") or "غير متحقق منها")
                    append_audit_log({"action": "generator_research_recovery", "format": content_format, "topic": fresh_topic})
                    return res2
                rejection_reasons.append(f"موضوع البحث الجديد «{fresh_topic}»: {src_msg2}")
            except Exception as research_exc:
                rejection_reasons.append(f"موضوع البحث الجديد فشل: {str(research_exc)[:160]}")

    err_detail = f"فشل المولّد {MAX_IDEA_RETRIES} مرات متتالية في إنتاج فكرة غير مكررة بمصدر حقيقي: {' | '.join(rejection_reasons[-3:])}"
    append_audit_log({"action": "generator_fault", "format": content_format, "attempts": MAX_IDEA_RETRIES, "reasons": rejection_reasons})
    raise GeneratorFaultError(err_detail)


def _generate_single_attempt(content_format: str, topic: str, strategy: dict, avoid_titles: list[str], ep_ctx: dict | None, retry_feedback: str = "", *, multiplied_from: dict | None = None, series_ctx: dict | None = None) -> dict:
    if multiplied_from is None and not topic:
        multiplied_from = peek_multiplier_idea(content_format)
    pillar, hook_style, bucket, exp_hint = pick_pillar_and_hook(strategy, content_format)

    if multiplied_from:
        pillar = multiplied_from.get("pillar", "story_moral")
        hook_style = "paradox"
        bucket = "multiplier"
        topic_directive = f"أعد صياغة وتعميق هذه الفكرة الناجحة بأسلوب {content_format} قابل للحفظ بزاوية جديدة: «{multiplied_from.get('title', '')}»"
    elif topic:
        # V4.49 (بند 5): المحور يتبع الموضوع نفسه مش الأوزان العشوائية.
        topic_pillar = pick_pillar_for_topic(topic)
        if topic_pillar:
            pillar = topic_pillar
        topic_directive = f"الموضوع المطلوب تحديداً: «{topic}»"
    elif series_ctx and series_ctx.get("series_id"):
        # V4.49 (بند 9): الجزء المستحق من السلسلة بياخد الأولوية.
        if series_ctx.get("pillar") in PILLARS:
            pillar = normalize_pillar_key(series_ctx["pillar"])
        topic_directive = (
            f"الجزء {series_ctx['part']} المستحق من سلسلة «{series_ctx.get('name') or 'الحكاية'}» — "
            f"كمّل الحكاية من حيث توقفت بزاوية جديدة، واربط الافتتاحية بسؤال الجزء السابق."
        )
    elif bucket == "experiment_10" and exp_hint:
        ep_note = f" (ضمن الموسم {ep_ctx['season_number']} «{ep_ctx['season_name']}» - الحلقة {ep_ctx['episode_number']})" if ep_ctx else ""
        topic_directive = f"زاوية تجريبية جديدة (بند الـ 10% للتطوير): {exp_hint}{ep_note}"
    elif ep_ctx:
        pillar = ep_ctx["arc_pillar"]
        conn_line = f"واربط الافتتاحية بسلاسة بسؤال الحلقة السابقة: «{ep_ctx['prev_closing_question']}»" if ep_ctx.get("prev_closing_question") else ""
        if ep_ctx["is_pattern_break"]:
            topic_directive = f"الحلقة {ep_ctx['episode_number']} (كسر توقع خفيف/طريف أو «الحكمة التي أخطأت» بأسلوب راقٍ) ضمن الموسم {ep_ctx['season_number']} «{ep_ctx['season_name']}». {conn_line}"
        elif bucket == "engagement_20":
            topic_directive = f"الحلقة {ep_ctx['arc_episode']}/5 من سلسلة «{ep_ctx['arc_name']}» بزاوية حوارية تفاعلية تطرح مفارقة تدعو للنقاش. {conn_line}"
        else:
            topic_directive = f"الحلقة {ep_ctx['arc_episode']}/5 من سلسلة «{ep_ctx['arc_name']}» (الموسم {ep_ctx['season_number']} «{ep_ctx['season_name']}» - الحلقة {ep_ctx['episode_number']}). {conn_line}"
    else:
        topic_directive = f"اختر فكرة أصلية ضمن محور «{PILLARS[pillar]['badge_ar']}»: {PILLARS[pillar]['desc_ar']}"

    if retry_feedback:
        topic_directive = f"{topic_directive}\n⚠️ تصحيح إلزامي للمحاولة الجديدة: {retry_feedback}"
    badge_ar = PILLARS[pillar]["badge_ar"]
    constitution = _deep_writing_constitution(avoid_titles)

    if content_format == "reel":
        out = _generate_reel_script(pillar, badge_ar, hook_style, bucket, topic_directive, constitution, ep_ctx)
    elif content_format == "carousel":
        out = _generate_carousel(pillar, badge_ar, hook_style, bucket, topic_directive, constitution)
    elif content_format == "card":
        out = _generate_wisdom_card(pillar, badge_ar, hook_style, bucket, topic_directive, constitution)
    elif content_format == "story_photo":
        out = _generate_story_photo(pillar, badge_ar, hook_style, bucket, topic_directive, constitution)
    elif content_format == "text_post":
        out = _generate_text_post(pillar, badge_ar, hook_style, bucket, topic_directive, constitution)
    else:
        raise ValueError(f"Unsupported format: {content_format}")
    if multiplied_from and multiplied_from.get("source_pkg"):
        out["multiplier_source_pkg"] = multiplied_from["source_pkg"]
    if series_ctx and series_ctx.get("series_id"):
        out["series_continuation"] = True
        out["series_id"] = series_ctx["series_id"]
        out["series_part"] = int(series_ctx["part"])
    return out
    raise ValueError(f"Unsupported format: {content_format}")


# ==================== V4.78 (بند ٢٣): الخطاف جوه أول ٣ ثواني ====================
def _speech_sec(text: str) -> float:
    from core.duration_guard import estimate_speech_sec
    try:
        speed = float(_cfgmod.VOICE_SPEED)
    except Exception:  # noqa: BLE001
        speed = 1.0
    return estimate_speech_sec(text, speed)


def fit_hook_to_window(text: str, max_sec: float | None = None) -> tuple[str, float, str]:
    """يقصّ الخطاف لحد حد جملة جوه نافذة أول ٣ ثواني.

    يرجّع (النص، مدته المقدّرة، إجراء: kept / trimmed / unfit).
    القصّ حتمي (مفيش نداء نموذج) وبيقطع عند فاصل جملة، ومش بيسيب نص ناقص بلا معنى.
    """
    limit = float(max_sec if max_sec is not None else _cfgmod.HOOK_MAX_SEC)
    # V4.78 (بند ١٦٤): النافذة معدّلة بالكلمات (سرعة كلام ثابتة) مش بالمدة المقاسة،
    # وفيه تسامح ±HOOK_TOLERANCE_SEC — خطاف ٣.٠٥ث على حد ٣.٢٥ بيتقبل بدل ما الحزمة تتلغى.
    def _hook_sec(t: str) -> float:
        txt = str(t or "")
        words = txt.split()
        if not words:
            return 0.0
        avg_len = sum(len(w) for w in words) / float(len(words))
        char_sec = _speech_sec(txt)
        if avg_len > 12:      # نص ملزوق بلا فواصل — معدّل الحروف أدق من عدّ الكلمات
            return char_sec
        word_sec = len(words) / float(getattr(_cfgmod, "HOOK_WORDS_PER_SEC", 2.6))
        return min(char_sec, word_sec)

    # V4.85 (بند ٢١٥): القص كان بيستهدف الحد بالظبط، والقياس الحقيقي بعد النطق بيطلع أعلى
    # بـ٠.٠٤ث (`sec=3.29` على حد 3.25 وaction=trimmed) — فالتشغيل الحقيقي كان بيفشل.
    # بنستهدف الحد ناقص هامش صغير، فالقياس الحقيقي يفضل جوه النافذة.
    limit = max(0.5, limit - float(getattr(_cfgmod, "HOOK_TRIM_SAFETY_SEC", 0.15)))
    # HOOK_MAX_SEC نفسه بقى ٣.٢٥ = ٣.٠٠ + تسامح ٠.٢٥، فمفيش تسامح إضافي فوقه (السقف الصلب).
    raw = str(text or "").strip()
    if not raw:
        return raw, 0.0, "kept"
    sec = _hook_sec(raw)
    if sec <= limit:
        return raw, sec, "kept"
    parts = [part for part in re.split(r"(?<=[،؛:.!؟…])\s+", raw) if part.strip()]
    acc = ""
    for part in parts:
        cand = f"{acc} {part}".strip() if acc else part
        if _hook_sec(cand) <= limit:
            acc = cand
        else:
            break
    acc = acc.strip().rstrip("،؛:, ")
    if acc and _hook_sec(acc) <= limit and acc != raw:
        return acc, _hook_sec(acc), "trimmed"
    # V4.78: مفيش فاصل جملة ينفع -> قصّ عند آخر كلمة تدخل في النافذة (حتمي)
    words = raw.split()
    cut = ""
    for word in words:
        cand = f"{cut} {word}".strip() if cut else word
        if _hook_sec(cand) > limit:
            break
        cut = cand
    if cut and len(cut) >= 8 and cut != raw:
        cut = cut.rstrip("،؛:, ") + "…"
        return cut, _hook_sec(cut), "trimmed"
    return raw, sec, "unfit"


def _regenerate_short_hook(hook: str, max_sec: float, context: str = "") -> str:
    """نداء واحد لإعادة توليد خطاف أقصر (دالة قابلة للاستبدال في الاختبارات)."""
    max_chars = max(12, int(float(max_sec) * 20.0))
    prompt = f"""أنت محرر عناوين عربية. اكتب خطافاً واحداً أقصر من هذا، بنفس المعنى والجاذبية.
الشرط الصارم: لا يزيد عن {max_chars} حرفاً (يتنطق في {float(max_sec):g} ثانية أو أقل)، جملة واحدة عربية فصحى.
الخطاف الطويل: «{str(hook or '').strip()}»
{f"السياق: {context}" if context else ""}
أعد JSON صالحاً فقط: {{"hook": "الخطاف الأقصر"}}"""
    res = generate_json_from_llm(prompt, "hook", temperature=0.4)
    return str(res.get("hook") or "").strip()


def enforce_hook_window(hook: str, context: str = "") -> tuple[str, float, str]:
    """يضمن خطافاً ينطق في أول ٣ ثواني: قصّ حتمي، وإلا إعادة توليد مرة، وإلا رفض واضح."""
    text, sec, action = fit_hook_to_window(hook)
    if action == "unfit":
        try:
            candidate = _regenerate_short_hook(hook, float(_cfgmod.HOOK_MAX_SEC), context)
        except Exception as exc:  # noqa: BLE001
            log_warning("brain", "hook_regenerate_failed", exc)
            candidate = ""
        if candidate:
            text, sec, action2 = fit_hook_to_window(candidate)
            if action2 != "unfit":
                action = "regenerated"
    if action == "unfit":
        append_audit_log({
            "action": "hook_window_rejected", "hook": str(hook or "")[:160],
            "sec": sec, "limit": float(_cfgmod.HOOK_MAX_SEC),
        })
        raise RuntimeError(
            f"الخطاف أطول من أول {float(_cfgmod.HOOK_MAX_SEC):g} ثواني ({sec}ث) ومش قابل للقص "
            f"ولا لإعادة التوليد: «{str(hook or '')[:80]}» — الريل مايطلعش بخطاف بره النافذة."
        )
    print(f"HOOK_WINDOW: sec={sec} limit={float(_cfgmod.HOOK_MAX_SEC):g} action={action}", flush=True)
    return text, sec, action


# ==================== V4.78 (بند ٢٥): المحور يتبع المحتوى فعلاً ====================
def _content_pillar_text(content: dict) -> str:
    parts = [
        str(content.get("title") or ""),
        str(content.get("cover_hook") or ""),
        str(content.get("core_concept") or ""),
        str(content.get("body_excerpt") or ""),
        str(content.get("quote") or ""),
    ]
    for sc in (content.get("scenes") or [])[:3]:
        if isinstance(sc, dict):
            parts.append(str(sc.get("narration") or ""))
    for sl in (content.get("slides") or [])[:3]:
        if isinstance(sl, dict):
            parts.append(str(sl.get("heading") or sl.get("title") or ""))
    return " ".join(p for p in parts if p.strip())


def resolve_content_pillar(content: dict, topic: str = "") -> tuple[str, str]:
    """المحور اللي المحتوى فعلاً ينتمي له، مش المحور اللي اتختار عشوائي قبل التوليد.

    يرجّع (المحور، السبب): corrected = المحتوى خالف المحور المختار فاتصحّح، derived = من نص المحتوى،
    stated = المحتوى متسق مع المحور المختار، fallback = مفيش أي دليل (بنرجع للمحور الآمن).
    """
    stated = normalize_pillar_key(str(content.get("pillar") or "")) if content.get("pillar") else ""
    if stated not in PILLARS:
        stated = ""
    derived = pick_pillar_for_topic(_content_pillar_text(content)) or ""
    if not derived and topic:
        derived = pick_pillar_for_topic(str(topic)) or ""
    if derived and stated and derived != stated:
        return derived, "corrected"
    if derived:
        return derived, "derived"
    if stated:
        return stated, "stated"
    return str(_cfgmod.SAFE_PILLAR_FALLBACK), "fallback"


def _replace_hashtag_block(caption: str, tags: str) -> str:
    """يبدّل بلوك الهاشتاجات ببلوك واحد بس — أي بلوكات هاشتاجات تانية بتتشال.

    V4.78 (بند ١٥٠): تغيير المحور كان بيضيف بلوك هاشتاجات تاني (١٠ بدل ٥) لأن الدالة كانت
    بتستبدل آخر بلوك وتسيب اللي قبله. ممنوع أكتر من بلوك واحد في الكابشن مهما اتغير المحور.
    """
    blocks = str(caption or "").split("\n\n")
    kept: list[str] = []
    removed_blocks = 0
    for block in blocks:
        stripped = block.strip()
        if stripped.startswith("#") and all(tok.startswith("#") for tok in stripped.split()):
            removed_blocks += 1
            continue
        kept.append(block)
    body = "\n\n".join(b for b in kept if b.strip()).rstrip()
    if removed_blocks > 1:
        print(f"HASHTAG_BLOCKS_COLLAPSED: {removed_blocks} بلوك ⟵ ١", flush=True)
    return f"{body}\n\n{tags}" if body else tags


def finalize_content_pillar(content: dict, topic: str = "") -> dict:
    """يخلي الشارة والهاشتاج والكابشن كلهم على المحور الحقيقي للمحتوى."""
    before = str(content.get("pillar") or "")
    pillar, reason = resolve_content_pillar(content, topic)
    content["pillar_resolution"] = {"from": before, "to": pillar, "reason": reason}
    if pillar == before:
        return content
    content["pillar"] = pillar
    evidence = str(content.get("source_reference") or "")
    content["badge_ar"] = effective_badge_ar(pillar, PILLARS[pillar]["badge_ar"], evidence)
    tags, has_fyp = build_clean_hashtags(None, pillar, evidence=evidence)
    content["hashtags_list"] = tags.split()
    content["has_fyp"] = has_fyp
    content["caption"] = _replace_hashtag_block(content.get("caption") or "", tags)
    try:
        append_audit_log({
            "action": "pillar_corrected", "from": before, "to": pillar, "reason": reason,
            "format": content.get("format", ""), "title": str(content.get("title") or "")[:120],
        })
    except Exception:  # noqa: BLE001
        pass
    log_warning("brain", "pillar_corrected", f"المحور اتغيّر من {before} إلى {pillar} ({reason})")
    return content


def script_min_chars_report(scenes: list[dict], min_scenes: int) -> dict:
    """V4.79 (بند ١٧٥): تقرير الحد الأدنى للنص — الحزمة اللي أقل منه تترفض قبل أي TTS."""
    chars = sum(len(str((sc or {}).get("narration") or "")) for sc in (scenes or []))
    per_scene = int(_cfgmod.SCRIPT_MIN_CHARS_PER_SCENE)
    need = int(min_scenes) * per_scene
    return {"chars": chars, "min": need, "per_scene_min": per_scene,
            "scenes": len(scenes or []), "too_short": chars < need}


def enforce_script_char_budget(scenes: list[dict], budget: int, *, min_scenes: int,
                               regen_left: int, budget_allows: bool = True) -> tuple[list[dict], dict, int | None]:
    """V4.78 (بند ٥١-٥٣): ميزانية الحروف على **النص** قبل أي TTS.

    يرجّع (المشاهد، التقرير، ميزانية جديدة أو None). لو النص فوق الميزانية وفيه محاولة متبقية:
    ميزانية أصغر فعلاً (×0.85) عشان إعادة التوليد تاخد رقم مختلف مش نفس الطول. لو مفيش محاولات:
    قصّ حرفي على حدود الجمل — ريل داخل السقف أهون من حزمة ضايعة.
    """
    from core import duration_guard as _dg
    rep = _dg.script_char_report(scenes, budget)
    print(f"SCRIPT_BUDGET: chars={rep['chars']} limit={rep['limit']} scenes={rep['scenes']} "
          f"per_scene_cap={rep['per_scene_cap']}", flush=True)
    if not rep["over"]:
        return scenes, rep, None
    try:
        append_audit_log({"action": "script_over_budget", **_short_rep(rep)})
    except Exception:  # noqa: BLE001
        pass
    if regen_left > 0 and budget_allows:
        nxt = _dg.next_script_budget(budget)
        print(f"SCRIPT_BUDGET_SHRINK: {budget} → {nxt} chars (النص {rep['chars']} حرف فوق السقف) — "
              "إعادة توليد بميزانية أصغر", flush=True)
        try:
            append_audit_log({"action": "script_budget_shrink", "from": budget, "to": nxt,
                              "chars": rep["chars"]})
        except Exception:  # noqa: BLE001
            pass
        return scenes, rep, nxt
    out, trep = _dg.hard_truncate_scenes(scenes, budget, min_scenes=min_scenes)
    for ev in trep["events"]:
        print(f"POST_TTS_HARD_TRUNCATE: scene={ev['scene']} chars={ev['chars']} → {ev['after']}", flush=True)
    # V5.25 (بند ٣٢٨): أي مشهد بينتهي بكلمة معلّقة أو جملة ناقصة = نص مقطوع ⇒ يترفض.
    try:
        for _si, _sc in enumerate(out, 1):
            if _dg.scene_text_truncated(_dg.scene_narration(_sc)):
                print(f"SCENE_TEXT_TRUNCATED: scene={_si} tail={str(_dg.scene_narration(_sc))[-60:]!r}", flush=True)
                append_audit_log({"action": "scene_text_truncated", "scene": _si})
                raise GeneratorFaultError(f"مشهد {_si} بينتهي بجملة مقطوعة — النص محتاج إعادة توليد")
    except GeneratorFaultError:
        raise
    except Exception as _tr_exc:  # noqa: BLE001
        log_warning("brain", "scene_text_truncated_check_failed", _tr_exc)
    if trep["events"]:
        try:
            append_audit_log({"action": "script_hard_truncated", **trep})
        except Exception:  # noqa: BLE001
            pass
    rep2 = _dg.script_char_report(out, budget)
    print(f"SCRIPT_BUDGET: chars={rep2['chars']} limit={rep2['limit']} scenes={rep2['scenes']} "
          "(بعد القص الحرفي)", flush=True)
    return out, rep2, None


def _short_rep(rep: dict) -> dict:
    return {k: rep.get(k) for k in ("chars", "limit", "scenes", "per_scene_cap", "over")}


# V4.78 (بند ١٠٩): علامة إن النص الحالي جه من المكتبة (fallback) — بتتفضى في أول كل توليد.
LIBRARY_FALLBACK_MIN_SEC = 25.0
_LIB_FALLBACK_MARK: dict = {}


def build_content_from_library_item(item: dict, pillar: str = "", fmt: str = "reel",
                                    ep_ctx: dict | None = None) -> dict:
    """V4.78 (بند ١٤٠): حزمة كاملة من عنصر مكتبة **بلا أي نداء LLM**.

    المسار ده بيشتغل لما كل المزوّدين يقعوا: المكتبة (١١٩٦ عنصر) هي شبكة الأمان، والطابور
    آخر حل بعدها. بيرجّع نفس شكل `_generate_reel_script` عشان باقي الخط يفضل أنبوبي واحد،
    والكابشن بيتبني من angle / source_note / الهاشتاجات (بند ١٣٨).
    """
    item = dict(item or {})
    # V4.95 (بند ٢٤٧): المسار ده (main → المكتبة عند LLM_PROVIDERS_EXHAUSTED) ما كانش بيحط علامة
    # العنصر، فكل مسارات الترجيع كانت بتطبع no_library_item والعنصر يتحرق من غير أي أثر.
    _LIB_FALLBACK_MARK["id"] = str(item.get("id") or "")
    _LIB_FALLBACK_MARK["accepted"] = True
    _LIB_FALLBACK_MARK["path"] = "main_library_fallback"
    title, _f1 = clean_monetization_safe_arabic(str(item.get("title") or ""))
    pillar = str(pillar or item.get("pillar") or "")
    fields, _flags = caption_fields_from_raw(item, title)
    from core.audio_studio import strip_arabic_diacritics as _strip

    raw_scenes = item.get("scenes") or []
    scenes: list[dict] = []
    for sc in raw_scenes:
        nar = str((sc.get("narration") if isinstance(sc, dict) else sc) or "").strip()
        if not nar:
            continue
        scenes.append({"narration": _strip(nar), "narration_tts": nar,
                       "stock_query": scene_query_from_narration(nar, "cinematic dark portrait"),
                       "mood": "deep", "sfx": "none"})
    if len(scenes) < 3:
        raise RuntimeError(
            f"عنصر المكتبة {item.get('id')} فيه {len(scenes)} مشهد صالح — أقل من ٣، مش صالح للرندر.")
    scenes = scenes[:MAX_REEL_SCENES]

    # V4.98 (بند ٢٦٢): نفس السطر لمسار المكتبة — الاستعلام لكل مشهد لازم يبان.
    for _qi, _qsc in enumerate(scenes, 1):
        print(f"SCENE_STOCK_QUERY: n={_qi} q={str(_qsc.get('stock_query') or '')} source=library", flush=True)

    closing_q = fields["closing_question"]
    if "؟" not in scenes[-1]["narration"] and "?" not in scenes[-1]["narration"]:
        _q = closing_q if ("؟" in closing_q or "?" in closing_q) else f"{closing_q}؟"
        scenes[-1]["narration"] = f"{scenes[-1]['narration'].rstrip('. ')} — {_q}"
        scenes[-1]["narration_tts"] = f"{scenes[-1]['narration_tts'].rstrip('. ')} — {_q}"

    # V4.97 (بند ٢٦٠) — سياسة المصدر لعناصر المكتبة (قرار المالك): المحاور غير الواقعية
    # (حكمة/قصة وعبرة/مجتمع) محتوى تحريري داخلي: تتنشر بلا مصدر وبلا أي ادّعاء توثيق.
    # المحاور الواقعية (facts/history/geography) لازم مصدر حقيقي متحقق، وإلا مفيش ادّعاء ومفيش نشر موثّق.
    _FACTUAL_PILLARS = ("facts", "history", "geography")
    _src_url = str(item.get("source_url") or "").strip()
    _src_label = str(item.get("source_label") or "").strip()
    _editorial_internal = str(pillar) not in _FACTUAL_PILLARS
    if _editorial_internal:
        evidence = ""
    elif _src_url:
        evidence = _src_label or evidence
    print(f"LIBRARY_SOURCE_POLICY: item={item.get('id')} pillar={pillar} "
          f"editorial_internal={_editorial_internal} source_url={_src_url or '-'}", flush=True)
    evidence = fields["evidence"] or fields["source_reference"] if not _editorial_internal else ""
    hashtags, has_fyp = build_clean_hashtags(item.get("hashtags"), pillar, evidence=evidence)
    badge = effective_badge_ar(pillar, "", evidence)
    hook_raw = str(item.get("hook") or "").strip() or scenes[0]["narration_tts"]
    hook_disp = _strip(hook_raw)
    cover_hook = _compact_cover_hook(hook_disp, title)
    title = _title_never_empty(title, item)
    if not title:
        raise RuntimeError(f"عنصر المكتبة {item.get('id')} مالوش عنوان صالح — لازم يتخطى.")
    # V4.78 (بند ١٤٦): الليبل تصنيف بس — مفيش موسم ولا حلقة.
    ep_label = pillar_label_ar(str(pillar))
    # V4.97: محور واقعي بلا مصدر متحقق — الليبل نفسه مايدّعيش توثيق («حقائق ومعلومات موثّقة»).
    if (not _editorial_internal) and not _src_url and ep_label:
        _safe_label = unverified_badge_ar(str(pillar), ep_label)
        if _safe_label and _safe_label != ep_label:
            print(f"LIBRARY_LABEL_DOWNGRADED: {ep_label!r} → {_safe_label!r} (بلا مصدر متحقق)", flush=True)
            ep_label = _safe_label
    header_line = f"🎬 {title} ({ep_label})" if ep_label else f"🎬 {title}"
    caption = build_structured_caption(header_line, fields["idea"], evidence,
                                      fields["application"], closing_q, hashtags, pillar,
                                      evidence_trusted=bool(evidence))
    try:
        append_audit_log({"action": "library_fallback_used", "item": str(item.get("id") or ""),
                          "reason": "providers_exhausted", "format": fmt})
    except Exception:  # noqa: BLE001
        pass
    return {
        "format": fmt,
        "duration_variant": pick_reel_duration_variant(),
        "core_concept": fields["core_concept"],
        "source_reference": ("" if _editorial_internal else (fields["source_reference"] or _src_label)),
        "source_url": ("" if _editorial_internal else _src_url),
        # V5.11 (بند ٢٩١): عناصر المكتبة كانت بتتولد `source_verified=False` حتى للمحاور التحريرية
        # الداخلية (حكمة/قصة/مجتمع)، فبوابة المصدر بتحوّلها «مراجعة يدوية» و**مافيش عنصر مكتبة
        # بينشر تلقائيًا** — البوابة كانت بتقفل كل حاجة عمليًا. المحتوى الداخلي مش محتاج مصدر
        # خارجي (status=editorial_internal) فبيبقى متحقق؛ المحاور الواقعية لسه شرطها مصدر حقيقي.
        "source_verified": bool(_editorial_internal or (bool(_src_url) and not _editorial_internal)),
        "source_verification": {
            "status": ("editorial_internal" if _editorial_internal
                       else ("verified" if _src_url else "unsupported")),
            "source_exists": bool(_src_url), "claim_supported": bool(_src_url or _editorial_internal),
            "evidence_url": ("" if _editorial_internal else _src_url),
            "evidence_excerpt": ("" if _editorial_internal else str(item.get("source_excerpt") or "")[:400]),
            "verified": bool(_editorial_internal or _src_url),
            "label_ar": ("مقبول — محتوى تحريري داخلي" if _editorial_internal
                         else ("موثّق ومتحقق منه" if _src_url else "غير متحقق منها")),
        },
        "visual_family": "cinematic dark portrait",
        "has_fyp": has_fyp,
        "pillar": pillar,
        "badge_ar": badge,
        "episode_label": ep_label,
        "episode_number": ep_ctx["episode_number"] if ep_ctx else 0,
        "season_name": ep_ctx["season_name"] if ep_ctx else "",
        "arc_name": ep_ctx["arc_name"] if ep_ctx else "",
        "hook_style": "library",
        "evo_tag": "library_fallback",
        "cover_hook": cover_hook,
        "winning_hook": hook_disp,
        "hook_window": {"hook": hook_disp, "sec": None, "limit": None, "action": "library"},
        "winning_hook_score": 0,
        "title": title,
        "cover_subtitle": cover_hook,
        "closing_question": closing_q,
        "caption": caption,
        "caption_idea": fields["idea"],
        "caption_evidence": fields["evidence"],
        "caption_application": fields["application"],
        "hashtags_list": hashtags.split(),
        # V4.78 (بند ١٥٢): حقول الكارت/الستوري موجودة دايماً في حزمة المكتبة.
        "quote": fields["idea"],
        "reflection": fields["application"],
        "body_excerpt": _first_sentence_of(
            (item.get("body") or [""])[0] if isinstance(item.get("body"), list) else item.get("body")),
        "scenes": scenes,
        "safety_flags": [],
        "tts_diacritics": {"library": True},
        "library_item_id": str(item.get("id") or ""),
    }



def _closing_repeats_opening(closing: str, opening_texts) -> bool:
    """V5.10 (بند ٢٨٣): السؤال الختامي ممنوع يكرّر الافتتاحية (أو العنوان).

    عبدالله شاف ريل بيتكلم عن التمهل والسؤال الختامي بيرجّع نفس كلمات الافتتاحية — ده تكرار
    مش سؤال تفاعل. القاعدة: ٤ كلمات متتالية مشتركة (بعد التطبيع)، أو نص كلمات السؤال موجود
    في الافتتاحية ⇒ تكرار.
    """
    _DIAC = "\u064B\u064C\u064D\u064E\u064F\u0650\u0651\u0652\u0670\u0640"
    _PUNCT = "؟،؛۔٪«»\u061F\u060C\u061B"

    def _toks(text: str) -> list[str]:
        t = str(text or "")
        t = "".join(ch for ch in t if ch not in _DIAC)
        t = "".join(ch if (ch.isalnum() or ch.isspace() or "\u0600" <= ch <= "\u06FF") else " " for ch in t)
        t = "".join(" " if ch in _PUNCT else ch for ch in t)
        out = []
        for w in t.split():
            w = w.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ى", "ي").replace("ة", "ه")
            if w.startswith("ال") and len(w) > 4:
                w = w[2:]
            if len(w) > 2:
                out.append(w[:5])
        return out

    _c = _toks(closing)
    if len(_c) < 3:
        return False
    for _raw in (opening_texts or []):
        _o = _toks(_raw)
        if not _o:
            continue
        for _i in range(max(0, len(_c) - 3)):
            _gram = _c[_i:_i + 4]
            if len(_gram) < 4:
                break
            for _j in range(max(0, len(_o) - 3)):
                if _o[_j:_j + 4] == _gram:
                    return True
        if len(set(_c) & set(_o)) / float(max(1, len(set(_c)))) >= 0.5:
            return True
    return False


def _generate_reel_script(pillar: str, badge_ar: str, hook_style: str, evo_tag: str, topic_directive: str, constitution: str, ep_ctx: dict | None, _length_hint: str = "", _regen_left: int = LLM_REEL_REGEN_MAX, _char_budget: int | None = None) -> dict:
    # V4.78 (بند ١٠٩): كل توليد جديد بيبدأ بلا علامة مكتبة — العلامة بتتحط في مسار الـfallback بس.
    if not _length_hint:
        _LIB_FALLBACK_MARK.clear()
    sfx_list = ", ".join(SFX_CATALOG.keys())
    # V4.78 (بند ١٤٦): الليبل المحروق تصنيف الحلقة نفسها، مفيش «الموسم X - الحلقة Y».
    ep_label = pillar_label_ar(str(pillar))
    # V4.49 (بند 4): مدة واحدة ثابتة 45–60 ثانية لكل الريلز — مفيش 25–35 ولا 60–85.
    duration_variant = pick_reel_duration_variant()
    # V4.60 (بند 1): التوليد بيستهدف النطاق من الأول — عدد المشاهد وطول كل مشهد محسوبين من معدل النطق
    from core import duration_guard as _dg
    from core import schema as _schema

    _target_spec = _dg.generation_target_spec()
    # V4.78 (بند ٥١): ميزانية حروف صريحة في البرومبت — المدة بتتحكم من النص مش من القص بعد التسجيل.
    _script_budget = int(_char_budget) if _char_budget else int(_dg.script_char_budget())
    duration_instruction = (
        f"المطلوب: سكريبت ريلز عميق ومشوق {_dg.describe_target_for_prompt(_target_spec)}"
        + f"\n{_dg.describe_script_budget(_script_budget, _target_spec['scenes'])}"
        + (f"\n{_length_hint}" if _length_hint else "")
        + "\n" + _dg.describe_short_reel_rule()
        + ":"
    )
    max_scenes, min_scenes = MAX_REEL_SCENES, MIN_REEL_SCENES

    # V4.78 (بند ١٠٥): الطول بالأرقام — الموديل كان بيكتب ٣٥–٦٠ حرف للمشهد بدل ~١٦٥،
    # فالسكربت يوصل ٢٤٢–٤١٤ حرف والمدة ١٢–٢١ث. الرقم الصريح مقيس بالحرف هو اللي بيتنفّذ.
    _per_scene_cap = _dg.scene_char_cap(_script_budget, _target_spec['scenes'])
    _scene_chars_lo = max(40, int(_per_scene_cap) - 5)
    _scene_chars_hi = int(_per_scene_cap) + 5
    _total_chars_lo = _scene_chars_lo * int(_target_spec['scenes'])
    _total_chars_hi = min(int(_script_budget), _scene_chars_hi * int(_target_spec['scenes']))
    _scenes_ar = {5: "خمسة", 6: "ستة", 7: "سبعة", 8: "ثمانية", 9: "تسعة"}.get(
        int(_target_spec['scenes']), str(_target_spec['scenes']))

    prompt = f"""
أنت كاتب ومخرج ريلز عربي لمنصة «{BRAND_NAME_EN} | {BRAND_NAME_AR}».
{constitution}
{topic_directive}
أسلوب الافتتاحية: {hook_style}

{duration_instruction}
1. `hook_candidates`: اكتب **3 خطافات** قصيرة (كل واحد أقل من 12 كلمة) تجمع صراعاً أو ظلماً + غموضاً + شخصاً محدداً — النظام بيختار أعلاها تقييماً.
2. `cover_hook`: **كلمتان إلى 4 كلمات ضخمة وخاطفة** للغلاف تعبّر عن أقوى خطاف.
3. **قاعدة العدد والطول إلزامية:** اكتب **{_target_spec['scenes']} مشاهد بالظبط**. كل مشهد **من {_scene_chars_lo} إلى {_scene_chars_hi} حرف (٣٠–٣٥ كلمة تقريباً)**، وإجمالي المشاهد ال{_scenes_ar} **من {_total_chars_lo} إلى {_total_chars_hi} حرف**. الرقم صريح ومقيس بالحرف — مش «مفصّل» ولا «مختصر». المشهد الأول هو الخطاف، والمشهد الأخير ينتهي بسؤال. اكتب النص بالتشكيل الكامل، وأخرج JSON بالشكل `{{"scenes": ["...", "...", ...]}}` وفيه {_target_spec['scenes']} عناصر — مش أقل ومش أكتر.
4. **قصة كاملة في فيديو واحد (مشهد ⟵ أزمة ⟵ حل):** لا تقسم القصة لعدة أجزاء قبل بناء جمهور؛ قدّم بداية خاطفة، ثم تصاعد أزمة واضحة، ثم حلاً ذكياً مقنعاً في نفس الفيديو.
5. التزم بقاعدة الإيقاع (3 جمل قصيرة ثم جملة تأملية أطول) بلغة عربية بيضاء واضحة، واكتب لكل مشهد حقل `narration_tts` مشكّلاً تشكيلاً كاملاً وسليماً حسب السياق قبل النطق لجميع الأصوات الأربعة (حامد، علي، معاذ، شاكر)، مع إبقاء حقل `narration` بنفس الكلمات من غير تشكيل للعرض على الشاشة، وأعد صياغة أي كلمة قد تُسمع ملتبسة بنفس المعنى تماماً (مثل: «قَبْلَ أَنْ تُجِيبَ» بدل «قَبْلَ أَوَّلِ رَدٍّ»).
6. **نهاية تفاعلية في آخر 3 ثوانٍ:** اجعل المشهد الأخير ينتهي بسؤال رأي مباشر وقوي يحفّز التعليقات (مثل: «لو كنت مكانه، هتسامح ولا هتقطع العلاقة؟») — وممنوع تماماً صيغ استجداء التفاعل مثل «اكتب تم» أو «اضغط لايك».
7. اكتب `narration` **متشكّلًا بالكامل** (حركات على كل كلمة) في نفس الـJSON — التشكيل جزء من الكتابة مش خطوة تانية.
8. اكتب `visual_family` (2–3 كلمات إنجليزية) مرة واحدة، و**لكل مشهد** اكتب `stock_query`: ٢–٤ كلمات إنجليزية ملموسة توصف **اللي بيتشاف** في الجملة (شخص/مكان/فعل/شيء) — مثال: «man praying mosque» أو «empty street rain». ممنوع كلمات عامة لوحدها (man/night/room) أو «scene» أو أرقام؛ لو مش واثق سيبه فاضي والنظام هيبنيه. ممنوع `mood` أو `sfx` (صفر موسيقى نهائياً).

أعد JSON صالحاً فقط:
{{
  "hook_candidates": [
    "خطاف 1 يجمع صراع + غموض + شخص محدد",
    "خطاف 2...",
    "خطاف 3..."
  ],
  "core_concept": "المعنى الجوهري للفكرة في 4-6 كلمات (لفحص التكرار الدلالي)",
  "source_reference": "الأصل الحقيقي: اسم الكتاب أو الدراسة أو الواقعة التاريخية ومصدرها",
  "visual_family": "2-3 كلمات إنجليزية موحّدة لعائلة البحث البصرية",
  "cover_hook": "2 إلى 4 كلمات خاطفة",
  "title": "عنوان الحلقة الكامل",
  "cover_subtitle": "سطر فرعي قصير للغلاف المنفصل",
  "caption_idea": "الفكرة الأساسية في سطرين واضحين",
  "caption_evidence": "الدليل الواقعي أو العلمي أو المرجع الموثّق الذي يثبت الفكرة",
  "caption_application": "خطوة تطبيقية عملية يبدأ بها القارئ اليوم",
  "closing_question": "سؤال رأي مباشر لآخر 3 ثوانٍ يفتح التعليقات بأمان",
  "uncertain_words": ["كلمات مش واثق في تشكيلها"],
  "self_check": {{"coverage_estimate": 0.0, "notes": "ملاحظات المراجعة التحريرية"}},
  "search_phrase": "جملة بحث طبيعية من 6 إلى 12 كلمة فيها كلمات البحث الحقيقية عن الموضوع",
  "hashtags": ["#وسم1", "#وسم2", "#وسم3"],
  "scenes": [
    {{"narration": "جملة واحدة قصيرة بالعربية البيضاء", "narration_tts": "الْجُمْلَةُ نَفْسُهَا مُشَكَّلَةً بِالْكَامِلِ", "stock_query": "man praying mosque"}}
  ]
  ,"extra_scripts": [
    {{"title": "عنوان سكربت إضافي مختلف تماماً", "cover_hook": "افتتاحية مختلفة",
      "core_concept": "فكرته الجوهرية", "caption": "كابشن كامل بسؤال ختامي",
      "hashtags": ["#وسم1", "#وسم2", "#وسم3", "#وسم4", "#وسم5"],
      "scenes": [{{"narration": "جملة سردية قصيرة بالعربية البيضاء"}}]}}
  ]
}}
"""
    # V5.27 (بند ٣٤١): نداء واحد بيطلّع ٣–٤ سكربتات: الأول للحزمة، والباقي مخزون مكتبة.
    prompt += (
        "\n\nمهم جداً: في نفس الرد، وبعد حقول السكربت الأساسي، أضف مفتاح `extra_scripts` "
        "فيه **٢ إلى ٣** سكربتات إضافية كاملة (٤ إجمالاً مع الأساسي) بأفكار وزوايا مختلفة تماماً "
        "عن بعضها وعن السكربت الأساسي — كل واحد بنفس حقول المشاهد (narration قصيرة) والكابشن "
        "والهاشتاجات. دي مخزون المكتبة للحلقات الجاية، فممنوع تكرار الفكرة."
    )
    # V4.78 (بند ٨٩): سقوط مرحلة النصوص لوحدها — لو كل المزوّدين وقعوا، المكتبة بتشيل النصوص
    # والحزمة بتكمّل للصوت والرندر عادي. مفيش عنصر معتمد ⇒ معاينة pending (مايتنشرش) أو نفاد.
    # V4.95 (بند ٢٤٤): سقف زمني لنداء السكريبت نفسه — المكتبة خط الإنتاج، والـLLM محاولة
    # إضافية رخيصة فوقها. من غير السقف ده سلسلة المزوّدين كانت بتاكل ٢٠ دقيقة وتحطّم التشغيل.
    _gate_reason = ""
    try:
        with llm_budget_scope(LLM_SCRIPT_ATTEMPT_BUDGET_SEC):
            raw = generate_json_from_llm(prompt, "scenes")
        # V4.95 (بند ٢٤٥): بوابة العربي على مخرج الـLLM — أول نص مكسور ⇒ المكتبة بسبب
        # arabic_quality (قرار ٨:٣٤م)، مش إعادة تانية على جرّوب.
        _llm_scenes_txt = [
            {"narration": str((_sc.get("narration") if isinstance(_sc, dict) else _sc) or "")}
            for _sc in (raw.get("scenes") or [])
        ]
        _llm_scenes_txt = [_s for _s in _llm_scenes_txt if _s["narration"].strip()]
        if _llm_scenes_txt:
            from core import arabic_quality as _aq
            _aqr = _aq.script_quality(_llm_scenes_txt)
            print(f"ARABIC_GATE: source=llm scenes={len(_llm_scenes_txt)} ok={_aqr.get('ok')} "
                  f"bad={len(_aqr.get('bad_scenes') or [])}", flush=True)
            if not _aqr.get("ok"):
                _bad0 = (_aqr.get("bad_scenes") or [{}])[0]
                _gate_reason = "arabic_quality"
                raise QualityGateError(
                    f"نص الـLLM ما عدّاش بوابة العربي (مشهد {_bad0.get('scene')}): "
                    + " | ".join(str(x) for x in (_bad0.get("reasons") or []))[:240])
    except (ProviderOutageError, RuntimeError, LLMBudgetExhausted, LLMCallCapExceeded) as _llm_exc:
        try:
            from core import library as _lib
            # V4.78 (بند ١٠٢): المكتبة المُسلَّمة (١١٩٦ عنصر) بتتستهلك بالدور الأول —
            # مفيش عنصر يتكرر قبل ما الكل يخلص. وبعدها مراحل المكتبة القديمة للتوافق.
            _next = None
            try:
                if _lib.library_health().get("ok"):
                    _next = _lib.take_next_with_source(pillar, reason=_gate_reason or "providers_exhausted")
            except Exception:  # noqa: BLE001
                _next = None
            if _next:
                _pick = {"mode": "approved", "item": _next["item"], "remaining": _next["remaining"]}
            else:
                _pick = _lib.stage_fallback("items", aliases=("scripts",))
        except Exception:  # noqa: BLE001
            _pick = {"mode": "exhausted", "item": None}
        if _pick.get("mode") == "approved" and isinstance(_pick.get("item"), dict):
            # V4.78 (بند ١٠٩): عناصر المكتبة ~٦٨٧ حرف (٢٥–٣١ث) — أقصر من ريل التوليد (١١٦٠ حرف).
            # المكتبة شبكة أمان بس، فممنوع تتقاس ببوابة المدة العادية: ليها حد أدنى منفصل ٢٥ث
            # وسطر LIBRARY_FALLBACK_SHORT عشان الطول الأقصر يبان في اللوج.
            _LIB_FALLBACK_MARK["id"] = str(_pick["item"].get("id") or "")
            # V4.88 (بند ٢٣٠): علامة "مقبول" بتتحط هنا **مش** بعد بوابة المدة. في Actions الحزمة
            # بتمر بمسار مختلف (ميزانية/إعادة توليد) فبوابة المدة ما كانتش بتحط العلامة،
            # وحقن الخطاف كان بيرجع يغيّر المشهد الأول (`test_319` في smoke 1344).
            _LIB_FALLBACK_MARK["accepted"] = True
            print(f"LIBRARY_SCRIPT_USED: item={_pick['item'].get('id')} "
                  f"remaining={_pick.get('remaining')}", flush=True)
            append_audit_log({"action": "library_script_used", "item": _pick["item"].get("id"),
                              "stage": "scripts", "reason": _gate_reason or f"{type(_llm_exc).__name__}"})
            raw = {k: v for k, v in _pick["item"].items()
                   if k not in ("id", "status", "batch_id", "used_at")}
            # V4.78 (بند ١٤١): محور المحتوى النهائي هو محور العنصر — الليبل والهاشتاجات بيتولّدوا منه.
            _item_pillar = str(_pick["item"].get("pillar") or "")
            if _item_pillar and _item_pillar != str(pillar):
                print(f"PILLAR_FROM_LIBRARY_ITEM: item={_pick['item'].get('id')} "
                      f"pillar={_item_pillar} requested={pillar}", flush=True)
                pillar = _item_pillar
        elif _pick.get("mode") == "pending":
            raise QualityGateError(
                "توليد النصوص وقع ومفيش سكريبت معتمد في المكتبة — اتبعتت معاينة عنصر pending "
                "لل اعتماد ومفيش نشر."
            ) from _llm_exc
        else:
            raise
    # V4.78 (بند ٨٣): الطلب بقى صغير (نص المشهد + التشكيل) — الهيكل الكامل بيتكمّل هنا لأي مزوّد.
    raw = _normalize_wide_payload(raw)
    # V4.78 (بند ١٤١): الليبل بيتولد من محور المحتوى النهائي — مش من خريطة الموسم لو اختلفوا.
    _label_final = pillar_label_ar(str(pillar))
    if _label_final and ep_label != _label_final:
        print(f"EPISODE_LABEL_PILLAR_SYNCED: label={_label_final!r} pillar={pillar}", flush=True)
        ep_label = _label_final
    scenes_in = raw.get("scenes") or []
    # V4.62 (بند 14): تحقق pydantic من شكل الرد قبل أي استخدام — مشهد فاضي أو عدد ناقص
    # بيتكشف هنا بدل ما يوصل للرندر. وسكريبت أقصر من الحد مش عطل كود: إعادة توليد واحدة
    # بتعليمة تصريحية، وبعدها QualityGateError (حزمة واحدة) مش RuntimeError يوقّع الـjob.
    _schema_ok, _schema_issues = _schema.validate_reel_script(raw)
    # V4.77 (بند ٩): القسمة الحتمية **قبل** إعادة التوليد — بتوفّر نداء كامل من سقف الـ٣.
    # الموديل بيرجّع ٥/٤/٣ مشاهد كتير، والقسمة (4.73) أثبتت إنها بتوصل للحد بلا أي نداء.
    # V4.78 (بند ٩٨): إعادة التوليد التصحيحية الأول (لو فيه ميزانية) — والقسمة الحتمية بتبقى
    # الملاذ الأخير بعد فشل المحاولتين، أو فوراً لو مفيش ميزانية إعادة.
    _cannot_regen = (_regen_left <= 0 or not llm_budget_allows(LLM_BUDGET_SHORT_REEL_SEC))
    if _cannot_regen and scenes_in and len(scenes_in) < min_scenes:
        _padded0, _splits0 = scenes_in, 0
        for _try in range(8):
            if len(_padded0) >= min_scenes:
                break
            _next0, _n0 = _dg.pad_scenes_to_min(_padded0, min_scenes)
            if not _n0 or len(_next0) <= len(_padded0):
                _next0, _n0 = _split_longest_scene(_padded0)
            if not _n0 or len(_next0) <= len(_padded0):
                break
            _padded0, _splits0 = _next0, _splits0 + _n0
        if _splits0:
            append_audit_log({
                "action": "reel_scenes_padded", "stage": "before_regen",
                "scenes_before": len(scenes_in), "scenes_after": len(_padded0),
                "splits": _splits0, "scenes_min": min_scenes,
            })
            log_warning("brain", "reel_scenes_padded_before_regen",
                        f"{len(scenes_in)} مشهد — القسمة الحتمية وصلت لـ{len(_padded0)} بلا إعادة توليد")
            print(f"SCENES_SPLIT: from={len(scenes_in)} to={len(_padded0)} stage=before_regen "
                  f"splits={_splits0}", flush=True)
            raw["scenes"] = _padded0
            _schema_ok, _schema_issues = _schema.validate_reel_script(raw)
            scenes_in = _padded0
    # إعادة التوليد تتحفظ للحالة الوحيدة اللي القسمة مش بتقدر تحلّها: النص كله قصير أوي
    # ومفيهوش حد جملة يتقسم عليه (أو الشكل نفسه غير صالح).
    if (not _schema_ok) or len(scenes_in) < min_scenes:
        short_feedback = (
            f"رجّعت {len(scenes_in)} مشاهد فقط. عايز {min_scenes} بالظبط، كل واحد ٩–١٢ كلمة. "
            + (
            f"الرد السابق فيه {len(scenes_in)} مشهد والمطلوب {min_scenes} مشهد على الأقل "
            f"({_target_spec['scenes']} مشهد هو الهدف، ومجموع النص {_target_spec['chars_total_min']}–"
            f"{_target_spec['chars_total_max']} حرف). اكتب السكريبت كامل من الأول بعدد المشاهد المطلوب بالظبط، "
            "بلا اختصار وبلا دمج مشاهد، واحتفظ ببنية (مشهد ⟵ أزمة ⟵ حل) وسؤال تفاعلي في آخر مشهد."
            )
        )
        if _schema_issues:
            short_feedback += "\nأخطاء الشكل المطلوب تصحيحها: " + " | ".join(_schema_issues[:4])
        append_audit_log({
            "action": "reel_script_too_short_regenerate",
            "scenes_got": len(scenes_in),
            "scenes_min": min_scenes,
            "scenes_target": _target_spec["scenes"],
            "schema_ok": bool(_schema_ok),
            "schema_issues": _schema_issues[:4],
        })
        # V4.72 (بند ١+٣): إعادة التوليد محاولة واحدة مشتركة، ومش بتتنفذ لو الميزانية قربت تخلص —
        # الريل ينزل نسخة أقصر بدل ما يموت على الميزانية.
        if _regen_left <= 0 or not llm_budget_allows(LLM_BUDGET_SHORT_REEL_SEC):
            append_audit_log({
                "action": "reel_short_script_accepted",
                "reason": "no_regeneration_budget" if _regen_left <= 0 else "budget_low",
                "scenes_got": len(scenes_in),
                "scenes_min": min_scenes,
                "budget_remaining_s": (None if llm_budget_remaining() is None
                                       else round(llm_budget_remaining(), 1)),
            })
            log_warning("brain", "reel_short_script_accepted",
                        f"{len(scenes_in)} مشهد (الحد {min_scenes}) — مفيش ميزانية إعادة توليد، بنكمّل بنسخة أقصر")
        else:
            raw = generate_json_from_llm(prompt + "\n\n" + short_feedback, "scenes")
            raw = _normalize_wide_payload(raw)
            scenes_in = raw.get("scenes") or []
            _schema_ok, _schema_issues = _schema.validate_reel_script(raw)
            _regen_left -= 1
            # V4.73 (بند ١) + V4.77: قسمة حتمية كمان بعد إعادة التوليد، بلا نداء إضافي.
            if scenes_in and len(scenes_in) < min_scenes:
                # V4.78 (بند ٩٨): القسمة بتتكرر لحد الوصول للعدد (أو ما يبقاش فيه حد جملة).
                _padded, _splits = scenes_in, 0
                for _try in range(8):
                    if len(_padded) >= min_scenes:
                        break
                    _next, _n = _dg.pad_scenes_to_min(_padded, min_scenes)
                    if not _n or len(_next) <= len(_padded):
                        _next, _n = _split_longest_scene(_padded)
                    if not _n or len(_next) <= len(_padded):
                        break
                    _padded, _splits = _next, _splits + _n
                if _splits:
                    append_audit_log({
                        "action": "reel_scenes_padded", "stage": "after_regen",
                        "scenes_before": len(scenes_in), "scenes_after": len(_padded),
                        "splits": _splits, "scenes_min": min_scenes,
                    })
                    log_warning("brain", "reel_scenes_padded",
                                f"{len(scenes_in)} مشهد — اتقسم أطول مشهد {_splits} مرة للوصول لـ{len(_padded)}")
                    print(f"SCENES_SPLIT: from={len(scenes_in)} to={len(_padded)} stage=after_regen "
                          f"splits={_splits}", flush=True)
                    raw["scenes"] = _padded
                    _schema_ok, _schema_issues = _schema.validate_reel_script(raw)
                    scenes_in = _padded
    if (not _schema_ok) or len(scenes_in) < min_scenes:
        # نسخة أقصر مقبولة لو فيه مشاهد كافية للرندر (٣ على الأقل) وباقي الشكل سليم.
        if len(scenes_in) >= SHORT_REEL_MIN_SCENES and _schema_ok:
            append_audit_log({
                "action": "reel_degraded_short",
                "scenes_got": len(scenes_in),
                "scenes_min": min_scenes,
                "budget_remaining_s": (None if llm_budget_remaining() is None
                                       else round(llm_budget_remaining(), 1)),
            })
            log_warning("brain", "reel_degraded_short",
                        f"سكريبت أقصر من الحد ({len(scenes_in)}/{min_scenes}) — بنكمّل بنسخة أقصر بدل إلغاء الحزمة")
        else:
            raise QualityGateError(
                f"سكريبت الريلز مش صالح حتى بعد إعادة التوليد — القسمة الحتمية مقدرتش تكمّل العدد: {len(scenes_in)} مشهد والمطلوب "
                f"{min_scenes} على الأقل (الهدف {_target_spec['scenes']})"
                + (f" — أخطاء الشكل: {' | '.join(_schema_issues[:3])}" if _schema_issues else "")
                + ("" if not _schema_ok else
                   " — القسمة الحتمية اتجربت وملقتش مشهد طويل فيه حد جملة يتقسم عنده (النص أقصر من إنه ينقسم).")
                + " محتاج مراجعة يدوية للفكرة."
            )

    raw_cover_hook, f0 = clean_monetization_safe_arabic(raw.get("cover_hook", raw.get("title", "فكرة تغيّر نظرتك")))
    title, f1 = clean_monetization_safe_arabic(raw.get("title", raw_cover_hook))
    title = _title_never_empty(title, raw)
    winning_hook, scored_hooks = select_best_hook(raw.get("hook_candidates"), raw_cover_hook, episode_title=title)
    if hook_duplicates_title(winning_hook, title):
        # V4.78 (بند ١٣٢): خطاف = عنوان ⇒ مرفوض. بنشتقه من أول جملة في أول مشهد (أول سطر
        # بيشد المتفرج)، ولو مفيش مشهد نستخدم أول مرشح مختلف عن العنوان.
        _alt = ""
        for _sc in (raw.get("scenes") or []):
            _txt = str((_sc or {}).get("narration") or (_sc if isinstance(_sc, str) else "") or "").strip()
            if _txt:
                _alt = re.split(r"(?<=[.!؟…])\s+", _txt)[0].strip()
                if _alt and not hook_duplicates_title(_alt, title):
                    break
                _alt = ""
        if not _alt:
            for _cand in (raw.get("hook_candidates") or []):
                _c = str(_cand or "").strip()
                if _c and not hook_duplicates_title(_c, title):
                    _alt = _c
                    break
        print(f"HOOK_EQUALS_TITLE: hook={str(winning_hook)[:50]!r} — "
              f"{'اشتققنا من أول مشهد' if _alt else 'مفيش بديل، الخطاف بيتشال من الوصف'}"
              f"{': ' + _alt[:50] if _alt else ''}", flush=True)
        try:
            append_audit_log({"action": "hook_equals_title", "title": title[:80],
                              "hook": str(winning_hook)[:80], "replacement": _alt[:80]})
        except Exception:  # noqa: BLE001
            pass
        winning_hook = _alt
    win_score = scored_hooks[0]["score"] if scored_hooks else 0
    cover_hook = _compact_cover_hook(winning_hook, raw_cover_hook)
    cover_sub, f2 = clean_monetization_safe_arabic(raw.get("cover_subtitle", "تفصيلة صغيرة تصنع الفارق"))
    # إذا كان الخطاف الفائز أطول من 5 كلمات، نضعه فعلياً كسطر الغلاف الفرعي ليظهر للمشاهد في أول ثانية!
    if winning_hook and len(winning_hook.split()) > 5:
        cover_sub = winning_hook
    # V4.78 (بند ١٣٨): حقول الكابشن بتتجمّع من دالة واحدة (نفس اللي بيستخدمها فحص المكتبة)،
    # والعنوان ممنوع يبقى قيمة افتراضية لأي حقل — كان بيبقى «الفكرة» فيتكرر في الكابشن.
    _capf, _capf_flags = caption_fields_from_raw(raw, title)
    closing_q = _capf["closing_question"]
    # V5.10 (بند ٢٨٣): السؤال الختامي لو بيكرّر الافتتاحية/العنوان بيتشال (الكابشن بيتخطاه أصلاً)
    _opening_src = [title, cover_hook]
    try:
        _first_nar = str(((raw.get("scenes") or [{}])[0] or {}).get("narration") or "")
    except Exception:  # noqa: BLE001
        _first_nar = ""
    _opening_src.append(_first_nar)
    _closing_q_final = closing_q
    if closing_q and _closing_repeats_opening(closing_q, _opening_src):
        print(f"CLOSING_REPEATS_OPENING: closing={closing_q[:60]!r} — اتشال من الكابشن", flush=True)
        try:
            append_audit_log({"action": "closing_repeats_opening", "closing": closing_q[:120]})
        except Exception:  # noqa: BLE001
            pass
        _closing_q_final = ""
    source_ref = _capf["source_reference"]
    core_concept = _capf["core_concept"]
    visual_family = re.sub(r"[^a-zA-Z0-9 ]", " ", str(raw.get("visual_family", "cinematic dark portrait"))).strip()[:40] or "cinematic dark portrait"
    cap_idea = _capf["idea"]
    cap_evid = _capf["evidence"]
    cap_app = _capf["application"]
    safety_flags = list(f0 + f1 + f2) + list(_capf_flags)

    # V5.26 (بند ٣٤٠): المراجعة والتشكيل في نفس نداء الكتابة — النموذج بيرجّع الكلمات المشكوك فيها.
    try:
        _uncertain = [str(w) for w in (raw.get("uncertain_words") or []) if str(w).strip()][:20]
        if _uncertain:
            print(f"TASHKEEL_SELF_FLAGGED: n={len(_uncertain)} words={'، '.join(_uncertain[:8])}", flush=True)
    except Exception:  # noqa: BLE001
        _uncertain = []
    # V5.27 (بند ٣٤١): الزيادة بقت مخزون المكتبة — نفس النداء، بلا نداء إضافي.
    try:
        _extras = raw.get("extra_scripts")
        if isinstance(_extras, list) and _extras:
            from core import library as _lib
            _stock = []
            for _ex in _extras:
                if not isinstance(_ex, dict):
                    continue
                _sc = [x for x in (_ex.get("scenes") or [])
                       if isinstance(x, dict) and str(x.get("narration") or "").strip()]
                if not _sc:
                    continue
                _stock.append({
                    "title": str(_ex.get("title") or "").strip()[:120],
                    "hook": str(_ex.get("cover_hook") or _ex.get("hook") or "").strip()[:120],
                    "angle": str(_ex.get("core_concept") or _ex.get("angle") or "").strip()[:160],
                    "scenes": [{"narration": str(x.get("narration") or "").strip()} for x in _sc],
                    "caption": str(_ex.get("caption") or "").strip(),
                    "hashtags": list(_ex.get("hashtags") or [])[:6],
                    "source": "llm_batch",
                })
            if _stock:
                _st = _lib.add_items(_lib.PRIMARY_STAGE, _stock)
                print(f"LIBRARY_STOCK_ADDED: items={_st.get('added', 0)} skipped={_st.get('skipped', 0)} "
                      f"remaining={len(_lib.items(_lib.PRIMARY_STAGE))}", flush=True)
    except Exception as _ex_err:  # noqa: BLE001
        print(f"LIBRARY_STOCK_FAILED: {type(_ex_err).__name__}", flush=True)
    cleaned_scenes = []
    empty_nar_count = 0
    prev_sfx, sfx_count = "none", 0
    # تنظيف جميع المشاهد الواردة أولاً بدون قصّ مسبق حتى لا يُسقط مشهد النهاية أبداً!
    for sc in scenes_in:
        nar, fl = clean_monetization_safe_arabic(sc.get("narration", ""))
        if not nar:
            empty_nar_count += 1
            continue
        safety_flags.extend(fl)
        sq = re.sub(r"[^a-zA-Z0-9 ]", " ", str(sc.get("stock_query", "calm dark desk"))).strip()[:50] or "calm dark desk"
        mood = str(sc.get("mood", "deep")).strip().lower()
        if mood not in ("deep", "tense", "shocked", "warm", "reflective"):
            mood = "deep"
        verified_sfx = validate_scene_sfx(str(sc.get("sfx", "none")), nar, sq, mood, prev_sfx, sfx_count)
        if verified_sfx != "none":
            sfx_count += 1
        prev_sfx = verified_sfx
        from core.audio_studio import rephrase_ambiguous_tts_phrases as _reph_tts, strip_arabic_diacritics as _strip_diac
        nar_tts, _ = _reph_tts(str(sc.get("narration_tts") or nar).strip())
        nar_disp = _strip_diac(nar_tts)
        cleaned_scenes.append({"narration": nar_disp, "narration_tts": nar_tts, "stock_query": sq, "mood": mood, "sfx": verified_sfx})

    if len(cleaned_scenes) < min_scenes:
        # V4.73 (بند ١): حزمة ماتموتش على عدد المشاهد لو ينفع تكمّل — قسمة حتمية قبل أي رفض.
        _padded_c, _splits_c = _dg.pad_scenes_to_min(cleaned_scenes, min_scenes)
        if _splits_c:
            append_audit_log({
                "action": "reel_scenes_padded_after_clean",
                "scenes_before": len(cleaned_scenes), "scenes_after": len(_padded_c), "splits": _splits_c,
            })
            log_warning("brain", "reel_scenes_padded_after_clean",
                        f"بعد التنظيف: {len(cleaned_scenes)} مشهد — قسمة حتمية وصلت لـ{len(_padded_c)}")
            cleaned_scenes = _padded_c
    if len(cleaned_scenes) < min_scenes:
        raise RuntimeError(
            f"نصوص المشاهد فارغة أو ناقصة بعد التنظيف: حُذف {empty_nar_count} مشاهد بلا نص وتبقّى {len(cleaned_scenes)} فقط (الحد الأدنى {min_scenes})، والقسمة الحتمية ملقتش مشهد طويل ينقسم عند حد جملة."
        )

    # V4.79 (بند ١٧٥): نص أقل من الحد الأدنى الواقعي (٤٠ حرف/مشهد) مرفوض من الأول —
    # Groq رجّع ١٠١ حرف لـ٧ مشاهد والحزمة كمّلت لحد بوابة المدة وفشلت هناك.
    _smin = script_min_chars_report(cleaned_scenes, min_scenes)
    _min_chars, _actual_chars = _smin["min"], _smin["chars"]
    print(f"SCRIPT_MIN_CHECK: chars={_actual_chars} min={_min_chars} scenes={len(cleaned_scenes)}", flush=True)
    if _smin["too_short"]:
        append_audit_log({"action": "script_too_short_rejected", "chars": _actual_chars,
                          "min": _min_chars, "scenes": len(cleaned_scenes),
                          "regen_left": int(_regen_left)})
        if _regen_left > 0:
            print(f"SCRIPT_TOO_SHORT_REGEN: chars={_actual_chars} min={_min_chars} "
                  f"left={int(_regen_left) - 1}", flush=True)
            return _generate_reel_script(
                pillar, badge_ar, hook_style, evo_tag, topic_directive, constitution, ep_ctx,
                _length_hint=(f"عندك {_actual_chars} حرف في {len(cleaned_scenes)} مشهد — "
                              f"محتاج {_min_chars} حرف على الأقل "
                              f"({int(_cfgmod.SCRIPT_MIN_CHARS_PER_SCENE)} حرف على الأقل لكل مشهد). "
                              f"اكتب الـ{len(cleaned_scenes)} مشاهد من الأول بالكامل، مش عناوين."),
                _regen_left=_regen_left - 1, _char_budget=_char_budget,
            )
        raise RuntimeError(
            f"النص أقصر من الحد الأدنى بعد إعادة التوليد: {_actual_chars} حرف "
            f"لـ{len(cleaned_scenes)} مشهد (الحد {_min_chars}) — الحزمة اتلغت بدل ما تكمّل "
            "لحد بوابة المدة وتفشل هناك."
        )

    # V4.78 (بند ٥١-٥٣): ميزانية الحروف على النص الفعلي قبل أي TTS.
    _budgeted, _srep, _next_budget = enforce_script_char_budget(
        cleaned_scenes, _script_budget, min_scenes=min_scenes, regen_left=_regen_left,
        budget_allows=llm_budget_allows(LLM_BUDGET_SHORT_REEL_SEC),
    )
    if _next_budget is not None:
        return _generate_reel_script(
            pillar, badge_ar, hook_style, evo_tag, topic_directive, constitution, ep_ctx,
            _length_hint=(f"النص السابق طلع {_srep['chars']} حرف (السقف {_script_budget}) — "
                          f"لازم النص الجديد ≤ {_next_budget} حرف إجمالاً و≤ "
                          f"{__import__('core.duration_guard', fromlist=['x']).scene_char_cap(_next_budget, _srep['scenes'])} "
                          "حرف لكل مشهد."),
            _regen_left=_regen_left - 1, _char_budget=_next_budget,
        )
    cleaned_scenes = _budgeted
    # V4.60 (بند 1): تحقق من المدة **وقت التوليد** — سكربت بره النطاق بيتعاد توليده مرة واحدة بتعليمة تصحيحية
    # صريحة، والتطويل في video_studio يبقى احتياطي بس.
    _dur_report = _dg.duration_report(cleaned_scenes)
    # V4.78 (بند ١٠٩): نص من المكتبة (fallback) بيتقاس بحد أدنى ٢٥ث بدل ٤٤.٥ — ريل ٢٨ث أحسن
    # من مفيش ريل، وممنوع نعيد توليد نص مكتبة أو نرفضه بسبب الطول.
    if _LIB_FALLBACK_MARK.get("id") and not _length_hint:
        if float(_dur_report.get("estimated_s") or 0.0) >= LIBRARY_FALLBACK_MIN_SEC:
            print(f"LIBRARY_FALLBACK_SHORT: id={_LIB_FALLBACK_MARK['id']} "
                  f"est={_dur_report.get('estimated_s')}s (الحد {LIBRARY_FALLBACK_MIN_SEC:g}ث بدل "
                  f"{_target_spec['min_s']:g}ث)", flush=True)
            append_audit_log({"action": "library_fallback_short", "item": _LIB_FALLBACK_MARK["id"],
                              "estimated_s": _dur_report.get("estimated_s")})
            _LIB_FALLBACK_MARK["accepted"] = True
        else:
            log_warning("brain", "library_fallback_too_short",
                        f"نص المكتبة {_LIB_FALLBACK_MARK['id']} طلع {_dur_report.get('estimated_s')}ث "
                        f"(أقل من {LIBRARY_FALLBACK_MIN_SEC:g}ث) — بنكمّل، تطويل الرندر بيغطي الفرق")
            _LIB_FALLBACK_MARK["accepted"] = True
    # V4.78 (بند ٣٠ب): الطويل بيتقصّ حتمياً الأول — إعادة التوليد آخر حل مش أول حل.
    if _dur_report["status"] == "long" and not _length_hint:
        _trimmed, _trim_rep = _dg.trim_scenes_to_target(cleaned_scenes)
        if _trim_rep["dropped_scenes"] or _trim_rep["trimmed_sentences"]:
            append_audit_log({"action": "reel_duration_trimmed", **_trim_rep})
            log_warning("brain", "reel_duration_trimmed",
                        f"المدة {_trim_rep['before_s']}ث → {_trim_rep['after_s']}ث بقصّ حتمي "
                        f"(مشاهد محذوفة {_trim_rep['dropped_scenes']}، جمل مقصوصة {_trim_rep['trimmed_sentences']})")
        if _trim_rep["in_range"]:
            cleaned_scenes = _trimmed
            _dur_report = _dg.duration_report(cleaned_scenes)
    if _LIB_FALLBACK_MARK.get("accepted"):
        # نص المكتبة مقبول بطوله — مفيش إعادة توليد ومفيش قصّ (بند ١٠٩)
        pass
    elif (_dur_report["status"] != "in_range" and not _length_hint
            and (_regen_left <= 0 or not llm_budget_allows(LLM_BUDGET_SHORT_REEL_SEC))):
        # V4.72 (بند ٣): ميزانية قربت تخلص أو استهلكنا إعادة التوليد — بننزل بالمدة الحالية
        # (نسخة أقصر) بدل ما نعيد التوليد ونموت. تطويل المدة في video_studio بيغطي الفرق.
        append_audit_log({
            "action": "reel_duration_degraded",
            "estimated_s": _dur_report["estimated_s"],
            "status": _dur_report["status"],
            "scenes": len(cleaned_scenes),
            "budget_remaining_s": (None if llm_budget_remaining() is None
                                   else round(llm_budget_remaining(), 1)),
        })
        log_warning("brain", "reel_duration_degraded",
                    f"تقدير المدة {_dur_report['estimated_s']}ث ({_dur_report['status']}) — بنكمّل بلا إعادة توليد")
    if (not _LIB_FALLBACK_MARK.get("accepted") and _dur_report["status"] != "in_range"
            and not _length_hint and (_regen_left > 0 and llm_budget_allows(LLM_BUDGET_SHORT_REEL_SEC))):
        # V4.78 (بند ١٠٦): التصحيح بيقول الفرق بالظبط («عندك ٣٨٦، محتاج ١١٥٠») بدل كلمة «short»،
        # وبيتبعت كطلب مستقل كامل (الـprompt كله بيتبني من الأول تحت) مش تعليق على الرد القديم.
        _now_chars = int(sum(len(str(sc.get("narration") or "")) for sc in cleaned_scenes))
        _need_chars = _dg.chars_needed_for(cleaned_scenes, min(_target_spec['max_s'] - 1.5,
                                                              _target_spec['min_s'] + 3.0))
        _fix = (
            f"عندك {_now_chars} حرف، ومحتاج {_need_chars} حرف على الأقل (المدة الحالية "
            f"{_dur_report['estimated_s']:g}ث والمطلوب {_target_spec['min_s']:g}–{_target_spec['max_s']:g}ث). "
            + (f"طوّل كل مشهد لـ{_dg.scene_char_cap(_script_budget, len(cleaned_scenes))} حرف: "
               "ضيف تفاصيل وأمثلة وأسماء وأرقام، ومتكررش نفس الجملة."
               if _dur_report["status"] == "short"
               else f"اقصّ كل مشهد لحد {_dg.scene_char_cap(_script_budget, len(cleaned_scenes))} حرف.")
            + " اكتب الـ7 مشاهد من الأول بالكامل (مش تعليق على اللي فات)، وبإجمالي "
              f"{_total_chars_lo}–{_total_chars_hi} حرف."
        )
        append_audit_log({
            "action": "reel_script_off_target_regenerate",
            "estimated_s": _dur_report["estimated_s"],
            "status": _dur_report["status"],
            "scenes": len(cleaned_scenes),
        })
        log_warning("brain", "reel_script_off_target",
                    f"تقدير المدة {_dur_report['estimated_s']}ث ({_dur_report['status']}) — إعادة توليد واحدة مستهدفة")
        return _generate_reel_script(
            pillar, badge_ar, hook_style, evo_tag, topic_directive, constitution, ep_ctx,
            _length_hint=_fix, _regen_left=_regen_left - 1,
        )

    # حقن الخطاف الفائز أولاً ثم تطبيق دالة القصّ الموحّدة _cap_scenes_preserving_ending مرة واحدة لجميع الأوضاع (short/standard/long)!
    hook_window: dict = {"hook": "", "sec": 0.0, "limit": float(_cfgmod.HOOK_MAX_SEC), "action": "none"}
    # V4.88 (بند ٢٢٩): نص المكتبة مايتلمسش — حقن الخطاف كان بيغيّر نص المشهد الأول في مسار
    # الـlibrary fallback (smoke على 4.87: `test_319` وقع لأن المشهد الأول اتغيّر). المشهد الأول
    # في نص المكتبة هو الخطاف اللي عبدالله وافق عليه، فممنوع إعادة صياغته.
    if cleaned_scenes and winning_hook and win_score > 0 and not _LIB_FALLBACK_MARK.get("id"):
        scene1_nar = cleaned_scenes[0]["narration"]
        scene1_score = score_hook_candidate(scene1_nar)["score"]
        if win_score > scene1_score and winning_hook not in scene1_nar:
            # V4.78 (بند ٢٣): الخطاف لازم ينطق كامل جوه أول ٣ ثواني — قصّ حتمي، وإلا إعادة توليد، وإلا رفض.
            winning_hook, hook_sec, hook_action = enforce_hook_window(winning_hook, context=title)
            hook_window = {"hook": winning_hook, "sec": hook_sec,
                           "limit": float(_cfgmod.HOOK_MAX_SEC), "action": hook_action}
            combined_words = len(winning_hook.split()) + len(scene1_nar.split())
            # V4.51 (بند 1): أي حقن للخطاف لازم يتحقن في `narration_tts` كمان، وإلا المشهد
            # بيوصل للنطق بنص غير مشكّل (ده كان سبب نسبة التشكيل 0.00 في تشغيل حي).
            scene1_tts = str(cleaned_scenes[0].get("narration_tts") or "")
            # V4.70 (بند أ): خطافات البنك بتتخزن بلا تشكيل، فلو حقنّاها زي ما هي المشهد الأول بيطلع
            # نسبة تشكيل ≈0 وبيتلغى الريل. بنشكّلها هنا مرة واحدة؛ ولو فشل الإصلاح بنكمّل بتحذير.
            hook_tts = _diacritize_hook_once(winning_hook)
            if combined_words <= 22:
                sep = " " if winning_hook.endswith(("؟", "!", ".", "…")) else ". "
                cleaned_scenes[0]["narration"] = f"{winning_hook}{sep}{scene1_nar}"
                cleaned_scenes[0]["narration_tts"] = f"{hook_tts}{sep}{scene1_tts or scene1_nar}"
            else:
                cleaned_scenes.insert(
                    0,
                    {
                        "narration": winning_hook,
                        "narration_tts": hook_tts,
                        "stock_query": cleaned_scenes[0]["stock_query"],
                        "mood": "tense",
                        "sfx": "none",
                    },
                )

    if cleaned_scenes and not hook_window["hook"]:
        # مفيش خطاف محقون: الافتتاحية نفسها هي الخطاف — بنقيسها ونقصّها لنفس النافذة.
        opening = str(cleaned_scenes[0]["narration"] or "")
        opening_fit, opening_sec, opening_action = fit_hook_to_window(opening)
        if opening_action == "trimmed":
            # V4.78 (بند ١٤٧): الباقي من الافتتاحية بيتنقل للمشهد اللي بعده بدل ما يضيع —
            # تعويض الطول من المشاهد نفسها، وممنوع نطوّل سؤال النهاية عشان نعوّض.
            # الباقي بالكلمات (القصّ بيرجع بادئة كلمات + «…»)، فمقارنة الحروف مش مضمونة.
            _fit_words = len(opening_fit.split())
            _rest = " ".join(opening.split()[_fit_words:]).strip(" —-،,.:؛…")
            cleaned_scenes[0]["narration"] = opening_fit
            if str(cleaned_scenes[0].get("narration_tts") or ""):
                cleaned_scenes[0]["narration_tts"] = opening_fit
            if _rest and len(cleaned_scenes) > 1:
                _nxt = cleaned_scenes[1]
                _nxt_tts = str(_nxt.get("narration_tts") or "")
                # بيتزود في آخر المشهد التالي (مش في أوله) عشان نص المشهد يفضل زي ما هو من الأول.
                from core.duration_guard import ensure_terminal_punctuation as _ensure_end
                _nxt["narration"] = _ensure_end(f"{_nxt['narration'].rstrip('. ')} — {_rest}".strip())
                if _nxt_tts:
                    _nxt["narration_tts"] = _ensure_end(f"{_nxt_tts.rstrip('. ')} — {_rest}".strip())
                print(f"HOOK_WINDOW_REMAINDER_MOVED: chars={len(_rest)} إلى المشهد ٢", flush=True)
            append_audit_log({"action": "hook_window_trimmed_opening",
                              "sec_before": _speech_sec(opening), "sec_after": opening_sec,
                              "remainder_chars": len(_rest)})
        hook_window = {"hook": opening_fit, "sec": opening_sec,
                       "limit": float(_cfgmod.HOOK_MAX_SEC), "action": f"opening_{opening_action}"}
        print(f"HOOK_WINDOW: sec={opening_sec} limit={float(_cfgmod.HOOK_MAX_SEC):g} "
              f"action=opening_{opening_action}", flush=True)

    # نقطة القصّ الموحّدة الوحيدة: تضمن الاحتفاظ بالمشهد الأول والمشهد الأخير (السؤال التفاعلي) دائماً!
    cleaned_scenes = _cap_scenes_preserving_ending(cleaned_scenes, max_scenes)

    if cleaned_scenes and ("؟" not in cleaned_scenes[-1]["narration"] and "?" not in cleaned_scenes[-1]["narration"]):
        q_tail = closing_q if ("؟" in closing_q or "?" in closing_q) else f"{closing_q}؟"
        last_tts = str(cleaned_scenes[-1].get("narration_tts") or cleaned_scenes[-1]["narration"])
        cleaned_scenes[-1]["narration"] = f"{cleaned_scenes[-1]['narration'].rstrip('. ')} — {q_tail}"
        # V4.51 (بند 1): السؤال التفاعلي بيتزود على النص المنطوق كمان (كان بيتزود على العرض بس).
        cleaned_scenes[-1]["narration_tts"] = f"{last_tts.rstrip('. ')} — {q_tail}"

    # V4.51 (بند 1): حارس التشكيل قبل النطق — إصلاح تلقائي لكل المشاهد، والرفض بس لو كل المحاولات فشلت.
    cleaned_scenes, tts_diacritics_report = apply_tts_diacritics_guard(cleaned_scenes)

    # V4.77 (بند ١٢): الشارة المرسومة والهاشتاج من نفس الدالة — نفس القيمة بالظبط.
    badge_ar = effective_badge_ar(pillar, badge_ar, cap_evid or source_ref)
    hashtags, has_fyp = build_clean_hashtags(raw.get("hashtags"), pillar, evidence=cap_evid or source_ref)
    header_line = f"🎬 {title} ({ep_label})" if ep_label else f"🎬 {title}"
    seo_phrase = normalize_search_phrase(raw.get("search_phrase"), title)
    full_caption = build_structured_caption(header_line, cap_idea, cap_evid or source_ref, cap_app, closing_q,
                                            hashtags, pillar, seo_line=seo_phrase,
                                            evidence_trusted=bool(_LIB_FALLBACK_MARK.get("id")))

    # V4.81 (بند ١٨٧): مرور أخير — ممنوع مشهد بينتهي بلا علامة ترقيم.
    try:
        from core.duration_guard import ensure_terminal_punctuation as _ensure_end2
        for _sc in cleaned_scenes:
            if isinstance(_sc, dict) and str(_sc.get("narration") or "").strip():
                _fixed = _ensure_end2(str(_sc["narration"]))
                if _fixed != _sc["narration"]:
                    print(f"SCENE_END_FIXED: {str(_sc['narration'])[-40:]!r} → {_fixed[-40:]!r}", flush=True)
                    _sc["narration"] = _fixed
                if str(_sc.get("narration_tts") or "").strip():
                    _sc["narration_tts"] = _ensure_end2(str(_sc["narration_tts"]))
    except Exception as _end_exc:  # noqa: BLE001
        log_warning("brain", "ensure_terminal_punctuation_failed", _end_exc)

    # V4.84 (بند ٢١٣): مصدر السكريبت صريح في اللوج — llm لما التوليد اشتغل فعلاً.
    # V4.98 (بند ٢٦٢): الاستعلام النهائي لكل مشهد في اللوج — كان بيتحسب وبيضيع.
    # V5.23 (بند ٣١٩): ممنوع القالب العام في stock_query («documentary still»، «last close up»…).
    # لو المشهد مالوش اسم ملموس: آخر اسم ملموس في الريل (أو موضوع الحلقة) + فعل/وصف المشهد،
    # ولو مفيش ولا اسم ملموس في الريل كله ⇒ عيب سكربت يرجع للتوليد.
    try:
        from core.stock_keywords import query_has_concrete as _qhc, concrete_keywords as _ckw, visual_hints_for as _vhf
        _last_concrete = ""
        _fallback_scenes = []
        for _qi, _qsc in enumerate(cleaned_scenes, 1):
            _sq = str((_qsc or {}).get("stock_query") or "")
            _nar = str((_qsc or {}).get("narration") or "")
            _own = _ckw(_nar, limit=3)
            if _own:
                _last_concrete = " ".join(_own[:2])
            if _qhc(_sq):
                continue
            _used = ""
            if _own:
                _used = " ".join(_own[:2])
            elif _last_concrete:
                _hints = [h for h in _vhf(_nar, limit=2) if _qhc(h)]
                _used = (_last_concrete + " " + (_hints[0] if _hints else "")).strip()
            if _used:
                # V5.28 (بند ٣٥٢): كلمة واحدة عامة مش كويري بصري — بنكمّلها بوصف من الجملة
                # أو «close up» بدل ما الاستعلام يبقى «anger» لوحده.
                if len(_used.split()) == 1:
                    _h2 = [h for h in _vhf(_nar, limit=2) if h not in _used.split()]
                    _used = (_used + " " + (_h2[0] if _h2 else "close up")).strip()
                print(f"SCENE_QUERY_GENERIC_FALLBACK: scene={_qi} old={_sq!r} used={_used!r}", flush=True)
                _qsc["stock_query"] = _used
            else:
                _fallback_scenes.append(_qi)
        if _fallback_scenes:
            # V5.25 (بند ٣٣٤): ممنوع الرفض — كويري من مستوى أعلى: العنوان/المكتبة/الكلمة الأكثر تكرارًا.
            _topic_q, _topic_src = "", ""
            _vf = str(raw.get("visual_family") or "")
            _en = re.findall(r"[A-Za-z]+", _vf)
            if _en:
                _topic_q, _topic_src = " ".join(_en[:2]), "title"
            if not _topic_q:
                try:
                    from core import library as _lib_mod
                    _it = {}
                    for _stg in ("scripts", "carousels", "cards", "text_posts"):
                        try:
                            _it = _lib_mod.get_item(_stg, _LIB_FALLBACK_MARK.get("id") or "") or {}
                        except Exception:  # noqa: BLE001
                            _it = {}
                        if _it:
                            break
                    _tags = _it.get("tags") or _it.get("stock_query") or []
                    _en2 = [str(t) for t in _tags if re.search(r"[A-Za-z]", str(t))]
                    if _en2:
                        _topic_q, _topic_src = " ".join(_en2[:2]), "library"
                except Exception:  # noqa: BLE001
                    pass
            if not _topic_q:
                from collections import Counter as _Ctr
                _toks = [t for t in re.findall(r"[\u0600-\u06FF]+", " ".join(str((sc or {}).get("narration") or "") for sc in cleaned_scenes)) if len(t) > 2]
                if _toks:
                    _top = _Ctr(_toks).most_common(1)[0][0]
                    _en3 = _ckw(_top, limit=1) or [_top]
                    _topic_q, _topic_src = ("documentary " + " ".join(_en3)).strip(), "frequency"
            if not _topic_q:
                _topic_q, _topic_src = "documentary detail", "frequency"
            for _qi in _fallback_scenes:
                print(f"SCENE_QUERY_TOPIC_FALLBACK: scene={_qi} used={_topic_q!r} source={_topic_src}", flush=True)
                cleaned_scenes[_qi - 1]["stock_query"] = _topic_q
    except GeneratorFaultError:
        raise
    except Exception as _qg_exc:  # noqa: BLE001
        log_warning("brain", "scene_query_generic_fallback_failed", _qg_exc)

    try:
        for _qi, _qsc in enumerate(cleaned_scenes, 1):
            print(f"SCENE_STOCK_QUERY: n={_qi} q={str((_qsc or {}).get('stock_query') or '')}", flush=True)
    except Exception as _q_exc:  # noqa: BLE001
        log_warning("brain", "scene_stock_query_log", _q_exc)

    # V4.97 (بند ٢٥٩): حقل واحد بيتحكم — `source_verification` المحسوب في الآخر. كان ممكن
    # `source_verified=true` يفضل من مسار قديم مع `source_exists=false`، وده تناقض بيوصل للكابشن.
    try:
        _sv_final = res.get("source_verification") or {}
        _sv_status = str(_sv_final.get("status") or "")
        _sv_ok = bool(_sv_final.get("verified")) and (
            _sv_status in ("editorial_internal", "advice_only_no_claim")
            or (bool(_sv_final.get("source_exists")) and bool(_sv_final.get("claim_supported"))
                and bool(str(_sv_final.get("evidence_url") or "").strip()))
        )
        if bool(res.get("source_verified")) != _sv_ok:
            print(f"SOURCE_VERIFIED_RECONCILED: was={bool(res.get('source_verified'))} now={_sv_ok} "
                  f"status={_sv_status or '-'} exists={bool(_sv_final.get('source_exists'))} "
                  f"supported={bool(_sv_final.get('claim_supported'))} "
                  f"url={bool(str(_sv_final.get('evidence_url') or '').strip())}", flush=True)
        res["source_verified"] = _sv_ok
        if not _sv_ok:
            _lbl = str(res.get("source_verification_label") or "")
            if _lbl in ("موثّق ومتحقق منه", "موثّق ومتحقَّق منه"):
                res["source_verification_label"] = "غير متحقق منها"
    except Exception as _sv_exc:  # noqa: BLE001 - المصالحة مش حرجة للبناء
        log_warning("brain", "source_verified_reconcile", _sv_exc)

    # V4.95 (بند ٢٤٦): السطر ده كان بيكتب llm والنص من المكتبة — اللوج كده بيكذب.
    _src_chars = sum(len(str(sc.get("narration") or "")) for sc in cleaned_scenes)
    if _LIB_FALLBACK_MARK.get("id"):
        print(f"SCRIPT_SOURCE: library id={_LIB_FALLBACK_MARK.get('id')} "
              f"scenes={len(cleaned_scenes)} chars={_src_chars}", flush=True)
    else:
        print(f"SCRIPT_SOURCE: llm scenes={len(cleaned_scenes)} chars={_src_chars}", flush=True)
    return {
        "format": "reel",
        "duration_variant": duration_variant,
        "core_concept": core_concept,
        "source_reference": source_ref,
        "visual_family": visual_family,
        "has_fyp": has_fyp,
        "pillar": pillar,
        "badge_ar": badge_ar,
        "episode_label": ep_label,
        "episode_number": ep_ctx["episode_number"] if ep_ctx else 0,
        "season_name": ep_ctx["season_name"] if ep_ctx else "",
        "arc_name": ep_ctx["arc_name"] if ep_ctx else "",
        "hook_style": hook_style,
        "evo_tag": evo_tag,
        "cover_hook": cover_hook,
        "winning_hook": winning_hook,
        "hook_window": hook_window,
        "winning_hook_score": scored_hooks[0]["score"] if scored_hooks else 0,
        "title": title,
        "cover_subtitle": cover_sub,
        "closing_question": _closing_q_final,
        "caption": full_caption,
        "caption_idea": cap_idea,
        "caption_evidence": cap_evid,
        "caption_application": cap_app,
        "hashtags_list": hashtags.split(),
        "scenes": cleaned_scenes,
        "safety_flags": sorted(set(safety_flags)),
        "tts_diacritics": tts_diacritics_report,
        "tashkeel_self_flagged": len(_uncertain),
    }


def _generate_carousel(pillar: str, badge_ar: str, hook_style: str, evo_tag: str, topic_directive: str, constitution: str) -> dict:
    prompt = f"""
أنت محرر محتوى مرئي لمنصة «{BRAND_NAME_EN} | {BRAND_NAME_AR}».
{constitution}
{topic_directive}

المطلوب: ألبوم كاروسيل قابل للحفظ مكون من **6 شرائح**:
- الغلاف: `cover_hook` من **2 إلى 4 كلمات قوية** + سطر فرعي قصير.
- 4 شرائح داخلية: عنوان فرعي (3–5 كلمات) + شرح مركز (18–26 كلمة).
- الخاتمة: خلاصة بصورة ذهنية + سؤال نقاش طبيعي.

أعد JSON صالحاً فقط:
{{
  "core_concept": "المعنى الجوهري للفكرة",
  "source_reference": "المصدر أو المرجع الموثّق للفكرة",
  "source_url": "رابط صفحة حقيقية فيها نص أي اقتباس حرفي بالحرف (إجباري لو فيه اقتباس، وإلا فاضي)",
  "cover_hook": "2 إلى 4 كلمات قوية",
  "title": "عنوان الألبوم الكامل",
  "caption_idea": "الفكرة الأساسية في سطرين",
  "caption_evidence": "الدليل والمصدر الموثّق",
  "caption_application": "تطبيق عملي مباشر لليوم",
  "cover_subtitle": "سطر فرعي يشجع على القراءة",
  "caption": "وصف مختصر ينتهي بسؤال نقاش طبيعي",
  "search_phrase": "جملة بحث طبيعية من 6 إلى 12 كلمة فيها كلمات البحث الحقيقية عن الموضوع",
  "hashtags": ["#وسم1", "#وسم2", "#وسم3"],
  "slides": [{{"heading": "عنوان الشريحة", "body": "شرح عملي وواضح من 18 إلى 26 كلمة"}}],
  "closing_takeaway": "خلاصة ذهنية عالقة",
  "closing_question": "سؤال نقاش طبيعي",
  "uncertain_words": ["كلمات مش واثق في تشكيلها"],
  "self_check": {{"coverage_estimate": 0.0, "notes": "ملاحظات المراجعة التحريرية"}}
}}
"""
    raw = generate_json_from_llm(prompt, "slides")
    hook, f0 = clean_monetization_safe_arabic(raw.get("cover_hook", raw.get("title", "قواعد الهدوء")))
    title, f1 = clean_monetization_safe_arabic(raw.get("title", hook))
    sub, f2 = clean_monetization_safe_arabic(raw.get("cover_subtitle", "خلاصة عملية في دقيقة"))
    cap, f3 = clean_monetization_safe_arabic(raw.get("caption", "أي نقطة لامست واقعك أكثر؟"))
    takeaway, f4 = clean_monetization_safe_arabic(raw.get("closing_takeaway", "الهدوء الواعي يصنع ما لا يصنعه الضجيج."))
    question, f5 = clean_monetization_safe_arabic(raw.get("closing_question", "أي قاعدة ستبدأ بتطبيقها اليوم؟"))
    flags = list(f0 + f1 + f2 + f3 + f4 + f5)

    clean_slides = []
    for sl in (raw.get("slides") or [])[:5]:
        h, fh = clean_monetization_safe_arabic(sl.get("heading", ""))
        b, fb = clean_monetization_safe_arabic(sl.get("body", ""))
        flags.extend(fh + fb)
        if h and b:
            clean_slides.append({"heading": h, "body": b})
    if len(clean_slides) < 3:
        raise RuntimeError("شرائح الكاروسيل المولدة غير كافية.")

    src_ref, fs = clean_monetization_safe_arabic(raw.get("source_reference", ""))
    src_url = _extract_source_url(raw.get("source_url"))
    core_c, _ = clean_monetization_safe_arabic(raw.get("core_concept", title))
    c_idea, fi = clean_monetization_safe_arabic(raw.get("caption_idea", cap))
    c_evid, fe = clean_monetization_safe_arabic(raw.get("caption_evidence", src_ref))
    c_app, fa = clean_monetization_safe_arabic(raw.get("caption_application", takeaway))
    flags.extend(fs + fi + fe + fa)
    # V5.19 (بند ٣١٤): الغلاف مش العنوان، والخلاصة مش التطبيق العملي.
    # (١) cover_hook == title أو == cover_subtitle ⇒ خد الـangle (core_concept) أو عنوان أول شريحة.
    if hook_duplicates_title(hook, title) or hook_duplicates_title(hook, sub):
        _cand = ""
        for _c in (core_c, clean_slides[0]["heading"] if clean_slides else ""):
            _c = str(_c or "").strip()
            if _c and not hook_duplicates_title(_c, title) and not hook_duplicates_title(_c, sub):
                _cand = _c
                break
        if _cand:
            print(f"CAROUSEL_HOOK_DEDUPED: old={hook[:60]!r} new={_cand[:60]!r} "
                  f"reason=hook_equals_title_or_subtitle", flush=True)
            hook = _cand
    # (٢) closing_takeaway == caption_application أو جواها أو بيكرر شريحة/العنوان ⇒ يتشال.
    _tk_n, _app_n = _norm_hook(takeaway), _norm_hook(c_app)
    _tk_dup = ""
    if _tk_n and _app_n and (_tk_n == _app_n or (len(_tk_n) >= 12 and (_tk_n in _app_n or _app_n in _tk_n))):
        _tk_dup = "equals_caption_application"
    elif takeaway.strip() and _closing_repeats_opening(
            takeaway, [title, sub, core_c] + [sl["heading"] for sl in clean_slides]
            + [sl["body"] for sl in clean_slides]):
        _tk_dup = "repeats_title_or_slide"
    if _tk_dup:
        print(f"CAROUSEL_TAKEAWAY_DUPLICATE: reason={_tk_dup} takeaway={takeaway[:60]!r}", flush=True)
        takeaway = ""
    badge_ar = effective_badge_ar(pillar, badge_ar, c_evid or src_ref)
    hashtags, has_fyp = build_clean_hashtags(raw.get("hashtags"), pillar, evidence=c_evid or src_ref)
    seo_phrase = normalize_search_phrase(raw.get("search_phrase"), title)
    full_cap = build_structured_caption(f"📚 {title}", c_idea, c_evid or src_ref, c_app, question, hashtags, pillar, seo_line=seo_phrase)
    return {
        "format": "carousel",
        "pillar": pillar,
        "badge_ar": badge_ar,
        "hook_style": hook_style,
        "evo_tag": evo_tag,
        "core_concept": core_c,
        "source_reference": src_ref,
        "source_url": src_url,
        "has_fyp": has_fyp,
        "cover_hook": hook,
        "title": title,
        "cover_subtitle": sub,
        "slides": clean_slides,
        "closing_takeaway": takeaway,
        "closing_question": question,
        "caption": full_cap,
        "hashtags_list": hashtags.split(),
        "safety_flags": sorted(set(flags)),
    }


def _extract_source_url(raw_value) -> str:
    """V4.52 (بند 1): رابط صفحة المصدر اللي بيتقارن بيه الاقتباس حرفياً — أول رابط http(s) صالح بس."""
    m = re.search(r"https?://[^\s\"'<>«»،]+", str(raw_value or ""))
    return m.group(0).rstrip(".,;:!?)]}") if m else ""


def _generate_wisdom_card(pillar: str, badge_ar: str, hook_style: str, evo_tag: str, topic_directive: str, constitution: str) -> dict:
    prompt = f"""
أنت محرر بطاقات حكمة مصممة للسكرين شوت والمشاركة لمنصة «{BRAND_NAME_EN} | {BRAND_NAME_AR}».
{constitution}
{topic_directive}

المطلوب: بطاقة حكمة واحدة (تراث عربي كلاسيكي مع المصدر أو صياغة أصلية):
- `quote`: حكمة مركّزة (10 إلى 19 كلمة).
- `reflection`: سطر تأمل واقعي قصير (10 إلى 16 كلمة).
- `source_attribution`: المصدر الكلاسيكي أو فارغ إن كانت أصلية.

أعد JSON صالحاً فقط:
{{
  "core_concept": "المعنى الجوهري للحكمة",
  "source_reference": "أصل الحكمة ومصدرها الحقيقي الموثّق",
  "source_url": "رابط صفحة حقيقية فيها نص الاقتباس بالحرف (إجباري لو فيه اقتباس حرفي، وإلا فاضي)",
  "title": "عنوان مختصر للبطاقة",
  "quote": "نص الحكمة المركّز",
  "caption_idea": "شرح الفكرة بوضوح",
  "caption_evidence": "أصل الحكمة والدليل من الواقع أو التراث (بدون اقتباس حرفي بين علامات تنصيص إلا لو الاقتباس منقول بالحرف من source_url)",
  "caption_application": "كيف تطبقها في يومك",
  "reflection": "سطر تأمل واقعي قصير",
  "source_attribution": "",
  "caption": "تعليق قصير مع سؤال نقاش هادئ",
  "search_phrase": "جملة بحث طبيعية من 6 إلى 12 كلمة فيها كلمات البحث الحقيقية عن الموضوع",
  "hashtags": ["#وسم1", "#وسم2", "#وسم3"]
}}
"""
    raw = generate_json_from_llm(prompt, "quote")
    title, f1 = clean_monetization_safe_arabic(raw.get("title", "وقفة وعي"))
    quote, f2 = clean_monetization_safe_arabic(raw.get("quote", ""))
    refl, f3 = clean_monetization_safe_arabic(raw.get("reflection", ""))
    src, f4 = clean_monetization_safe_arabic(raw.get("source_attribution", ""))
    cap, f5 = clean_monetization_safe_arabic(raw.get("caption", "كلمات تستحق التأمل."))
    flags = list(f1 + f2 + f3 + f4 + f5)
    src_ref, fs = clean_monetization_safe_arabic(raw.get("source_reference", src))
    src_url = _extract_source_url(raw.get("source_url"))
    core_c, _ = clean_monetization_safe_arabic(raw.get("core_concept", title))
    c_idea, fi = clean_monetization_safe_arabic(raw.get("caption_idea", quote))
    c_evid, fe = clean_monetization_safe_arabic(raw.get("caption_evidence", src_ref))
    c_app, fa = clean_monetization_safe_arabic(raw.get("caption_application", refl or cap))
    flags.extend(fs + fi + fe + fa)
    badge_ar = effective_badge_ar(pillar, badge_ar, c_evid or src_ref)
    hashtags, has_fyp = build_clean_hashtags(raw.get("hashtags"), pillar, evidence=c_evid or src_ref)
    seo_phrase = normalize_search_phrase(raw.get("search_phrase"), title)
    full_cap = build_structured_caption(f"✨ {title}", c_idea, c_evid or src_ref, c_app, cap, hashtags, pillar, seo_line=seo_phrase)
    return {
        "format": "card",
        "pillar": pillar,
        "badge_ar": badge_ar,
        "hook_style": hook_style,
        "evo_tag": evo_tag,
        "core_concept": core_c,
        "source_reference": src_ref,
        "source_url": src_url,
        "has_fyp": has_fyp,
        "title": title,
        "quote": quote,
        "reflection": refl,
        "source_attribution": src or src_ref[:40],
        "caption": full_cap,
        "hashtags_list": hashtags.split(),
        "safety_flags": sorted(set(flags)),
    }


def _generate_story_photo(pillar: str, badge_ar: str, hook_style: str, evo_tag: str, topic_directive: str, constitution: str) -> dict:
    prompt = f"""
أنت كاتب «حكاية في صورة» لمنصة «{BRAND_NAME_EN} | {BRAND_NAME_AR}».
{constitution}
{topic_directive}

المطلوب:
- بطاقة صورة واحدة تحمل `cover_hook` (2–4 كلمات) وجملة افتتاحية فضولية `quote` (10–16 كلمة).
- `story_caption`: حكاية قصيرة مشوقة بفقرات قصيرة (130 إلى 180 كلمة) تنتهي بصورة ذهنية وسؤال نقاش طبيعي.

أعد JSON صالحاً فقط:
{{
  "core_concept": "المعنى الجوهري للحكاية",
  "source_reference": "مرجع القصة التاريخي أو الواقعي الموثّق",
  "source_url": "رابط صفحة حقيقية فيها نص أي اقتباس حرفي بالحرف (إجباري لو فيه اقتباس، وإلا فاضي)",
  "cover_hook": "2 إلى 4 كلمات خاطفة",
  "title": "عنوان الحكاية",
  "caption_application": "الدرس التطبيقي العملي من القصة",
  "quote": "الجملة التشويقية داخل البطاقة",
  "story_caption": "الحكاية الكاملة بفقرات قصيرة",
  "search_phrase": "جملة بحث طبيعية من 6 إلى 12 كلمة فيها كلمات البحث الحقيقية عن الموضوع",
  "hashtags": ["#وسم1", "#وسم2", "#وسم3"]
}}
"""
    raw = generate_json_from_llm(prompt, "story_caption")
    hook, f0 = clean_monetization_safe_arabic(raw.get("cover_hook", "حكاية قصيرة"))
    title, f1 = clean_monetization_safe_arabic(raw.get("title", hook))
    quote, f2 = clean_monetization_safe_arabic(raw.get("quote", ""))
    story_cap, f3 = clean_monetization_safe_arabic(raw.get("story_caption", ""))
    flags = list(f0 + f1 + f2 + f3)
    src_ref, fs = clean_monetization_safe_arabic(raw.get("source_reference", ""))
    src_url = _extract_source_url(raw.get("source_url"))
    core_c, _ = clean_monetization_safe_arabic(raw.get("core_concept", title))
    c_app, fa = clean_monetization_safe_arabic(raw.get("caption_application", "تأمل كيف يمكنك تطبيق هذا الدرس في مواقفك اليومية."))
    flags.extend(fs + fa)
    hashtags, has_fyp = build_clean_hashtags(raw.get("hashtags"), pillar, evidence=src_ref)
    seo_phrase = normalize_search_phrase(raw.get("search_phrase"), title)
    full_cap = build_structured_caption(f"📖 {title}", story_cap, src_ref, c_app, "ما أكثر تفصيلة استوقفتك في هذه القصة؟", hashtags, pillar, seo_line=seo_phrase)
    return {
        "format": "story_photo",
        "pillar": pillar,
        "badge_ar": "حكاية في صورة",
        "hook_style": hook_style,
        "evo_tag": evo_tag,
        "core_concept": core_c,
        "source_reference": src_ref,
        "source_url": src_url,
        "has_fyp": has_fyp,
        "cover_hook": hook,
        "title": title,
        "quote": quote,
        "reflection": "اقرأ الحكاية كاملة في الوصف",
        "show_down_arrow": True,
        "source_attribution": src_ref[:40],
        "caption": full_cap,
        "hashtags_list": hashtags.split(),
        "safety_flags": sorted(set(flags)),
    }


def _generate_text_post(pillar: str, badge_ar: str, hook_style: str, evo_tag: str, topic_directive: str, constitution: str) -> dict:
    prompt = f"""
أنت كاتب منشورات نصية تفاعلية لفيسبوك لمنصة «{BRAND_NAME_EN} | {BRAND_NAME_AR}».
{constitution}
{topic_directive}

المطلوب: منشور نصي ذكي (65 إلى 110 كلمات) بفقرات قصيرة، يبدأ بسؤال أو مفارقة، وينتهي بسؤال مفتوح حقيقي.
أعد JSON صالحاً فقط:
{{
  "core_concept": "المعنى الجوهري للمنشور",
  "source_reference": "المرجع أو الأصل الموثّق للفكرة",
  "source_url": "رابط صفحة حقيقية فيها نص أي اقتباس حرفي بالحرف (إجباري لو فيه اقتباس، وإلا فاضي)",
  "title": "عنوان مختصر للمنشور",
  "post_body": "الفكرة والتوضيح",
  "caption_application": "تطبيق عملي مختصر",
  "closing_question": "سؤال نقاش مفتوح",
  "search_phrase": "جملة بحث طبيعية من 6 إلى 12 كلمة فيها كلمات البحث الحقيقية عن الموضوع",
  "hashtags": ["#وسم1", "#وسم2"]
}}
"""
    raw = generate_json_from_llm(prompt, "post_body")
    title, f1 = clean_monetization_safe_arabic(raw.get("title", "سؤال للنقاش"))
    body, f2 = clean_monetization_safe_arabic(raw.get("post_body", ""))
    flags = list(f1 + f2)
    src_ref, fs = clean_monetization_safe_arabic(raw.get("source_reference", ""))
    src_url = _extract_source_url(raw.get("source_url"))
    core_c, _ = clean_monetization_safe_arabic(raw.get("core_concept", title))
    c_app, fa = clean_monetization_safe_arabic(raw.get("caption_application", "طبّق هذه القاعدة في موقف واحد اليوم وراقب النتيجة."))
    c_q, fq = clean_monetization_safe_arabic(raw.get("closing_question", "ما تجربتك الشخصية مع هذه الفكرة؟"))
    flags.extend(fs + fa + fq)
    badge_ar = effective_badge_ar(pillar, badge_ar, src_ref)
    hashtags, has_fyp = build_clean_hashtags(raw.get("hashtags"), pillar, evidence=src_ref)
    seo_phrase = normalize_search_phrase(raw.get("search_phrase"), title)
    full_text = build_structured_caption(f"✍️ {title}", body, src_ref, c_app, c_q, hashtags, pillar, seo_line=seo_phrase)
    return {
        "format": "text_post",
        "pillar": pillar,
        "badge_ar": badge_ar,
        "hook_style": hook_style,
        "evo_tag": evo_tag,
        "core_concept": core_c,
        "source_reference": src_ref,
        "source_url": src_url,
        "has_fyp": has_fyp,
        "title": title,
        "post_body": full_text,
        "caption": full_text,
        "hashtags_list": hashtags.split(),
        "safety_flags": sorted(set(flags)),
    }


def _build_comment_card(raw_input: str) -> dict:
    if "|" in (raw_input or ""):
        author, quote = [x.strip() for x in raw_input.split("|", 1)]
    else:
        author, quote = "أحد متابعي حكاية X", (raw_input or "").strip()
    author, f1 = clean_monetization_safe_arabic(author)
    quote, f2 = clean_monetization_safe_arabic(quote)
    if not quote:
        raise ValueError("اكتب التعليق بصيغة: تعليق: اسم المتابع | نص التعليق")
    hashtags, has_fyp = build_clean_hashtags(["#صوت_المتابعين", "#حكمة_اليوم"], "wisdom")
    return {
        "format": "card",
        "pillar": "wisdom",
        "badge_ar": "صوت المتابعين",
        "hook_style": "question",
        "evo_tag": "community_comment",
        "title": f"كلمة من {author}",
        "quote": quote,
        "reflection": "أجمل الأفكار تأتي أحياناً من تعليق صادق واحد.",
        "source_attribution": f"- {author}",
        "source_reference": f"تعليق المتابع: {author}",
        "has_fyp": has_fyp,
        "caption": build_structured_caption(f"💬 من تعليقاتكم الذكية — شكر خاص لـ {author}", f"«{quote}»", f"مشاركة حقيقية من المتابع {author} على منشورات حكاية X.", "اقرأ الجملة بتأنٍّ واختر موقفاً واحداً تطبقها فيه اليوم.", "ما الجملة التي تتمنى أن تراها في بطاقة الأسبوع القادم؟", hashtags, "wisdom"),
        "hashtags_list": hashtags.split(),
        "safety_flags": sorted(set(f1 + f2)),
    }


def _generate_episode_zero() -> dict:
    hashtags, has_fyp = build_clean_hashtags(["#الحلقة_صفر", "#البداية"], "story_moral")
    scenes = [
        {"narration": "وسط ضجيج ألف فيديو كل يوم، متى كانت آخر مرة سمعت فيها فكرة تهدّئ عقلك؟", "stock_query": "busy city lights night", "mood": "deep", "sfx": "none"},
        {"narration": "أغلب ما نمر عليه سريع. يصنع ضجة لحظية. ثم يختفي دون أثر.", "stock_query": "fast moving traffic blur", "mood": "reflective", "sfx": "none"},
        {"narration": "هنا في حكاية X اخترنا طريقاً مختلفاً تماماً؛ دقيقة واحدة هادئة بلا موسيقى وبلا صراخ.", "stock_query": "calm open book warm lamp", "mood": "warm", "sfx": "page_turn"},
        {"narration": "كل سلسلة من خمس حلقات نفتح فيها ملفاً واحداً من حياتك؛ الهيبة، الوقت، الفشل، وفهم الناس.", "stock_query": "person writing journal desk", "mood": "deep", "sfx": "paper_rustle"},
        {"narration": "نبحث في قصص حقيقية وحكم عربية أصيلة لنخرج بفكرة واحدة تبقى معك بعد أن تغلق الهاتف.", "stock_query": "quiet library sunlight", "mood": "warm", "sfx": "none"},
        {"narration": "نعتمد في كل فكرة على مصدر حقيقي وقصة موثّقة وتطبيق عملي يفيد يومك.", "stock_query": "notebook pen coffee desk", "mood": "warm", "sfx": "none"},
        {"narration": "إن كنت تبحث عن مساحة تحترم عقلك ووقتك، ما أول موضوع تتمنى أن نبدأ به؟", "stock_query": "sunrise calm horizon", "mood": "warm", "sfx": "none"},
    ]
    return {
        "format": "reel",
        "duration_variant": "short",
        "pillar": "story_moral",
        "badge_ar": "الحلقة صفر",
        "episode_label": "الحلقة التعريفية المثبّتة",
        "episode_number": 0,
        "arc_name": "التعريف بالمنصة",
        "hook_style": "question",
        "evo_tag": "pinned_intro",
        "cover_hook": "لماذا نحن هنا؟",
        "title": "أهلاً بك في حكاية X",
        "cover_subtitle": "دقيقة هادئة تحترم عقلك ووقتك",
        "closing_question": "ما أول موضوع تتمنى أن نخصص له سلسلة من 5 حلقات؟",
        "source_reference": "بيان التأسيس الرسمي لمنصة HekayaX | حكاية X",
        "visual_family": "calm library warm light",
        "has_fyp": has_fyp,
        "caption": build_structured_caption(f"🏛️ أهلاً بك في {BRAND_NAME_EN} | {BRAND_NAME_AR}", "مساحة عربية هادئة للقصص الموثّقة، وفهم النفس، والحكمة العملية — بدون موسيقى وبدون ضجيج.", "كل حلقة تستند لمصدر حقيقي أو دراسة موثّقة أو أصل تاريخي واضح.", "خصّص دقيقة واحدة يومياً لفكرة واحدة تطبّقها في واقعك.", "ما أول موضوع تتمنى أن نخصص له سلسلة كاملة؟", hashtags, "story_moral"),
        "hashtags_list": hashtags.split(),
        "scenes": scenes,
        "safety_flags": [],
    }


def _generate_response_episode(raw_comment: str, pkg_id: str = "", *, dry_plan: bool = False) -> dict:
    if "|" in (raw_comment or ""):
        author, comment_txt = [x.strip() for x in raw_comment.split("|", 1)]
    else:
        author, comment_txt = "أحد متابعي حكاية X", (raw_comment or "").strip()
    author, _ = clean_monetization_safe_arabic(author)
    comment_txt, _ = clean_monetization_safe_arabic(comment_txt)
    if not comment_txt:
        raise ValueError("اكتب التعليق بصيغة: رد: اسم المتابع | نص التعليق")

    ep_ctx = peek_next_episode_context()
    constitution = _deep_writing_constitution(recent_titles_and_topics(25))
    directive = (
        f"هذه «حلقة استجابة» ترد بذكاء ودفء على تعليق المتابع ({author}) الذي كتب: «{comment_txt}». "
        f"ابدأ المشهد الأول بذكر فكرة التعليق وسؤال المتابع، ثم أجب عليه بقصة قصيرة أو تحليل عميق واضح."
    )
    res = _generate_reel_script("society", "حلقة الاستجابة", "question", "response_episode", directive, constitution, ep_ctx)
    if not dry_plan:
        reserved = reserve_next_episode_context(pkg_id=pkg_id)
        res["episode_number"] = reserved["episode_number"]
    res["badge_ar"] = "حلقة الاستجابة"
    return res

# v5.25.1


def llm_daily_budget_plan() -> dict:
    """V5.26 (بند ٣٣٥): ميزانية نداءات يومية موزّعة — المتاح من حصص المزوّدين ÷ الحزم المتبقية."""
    caps = {p: provider_daily_cap(p) for p in _cfgmod.LLM_PROVIDER_ORDER}
    used = {p: provider_quota_used(p) for p in _cfgmod.LLM_PROVIDER_ORDER}
    cap = int(sum(caps.values()))
    used_t = int(sum(used.values()))
    remaining = max(0, cap - used_t)
    try:
        pk_left = int(_cfgmod.packages_left_today())
    except Exception:  # noqa: BLE001
        pk_left = 1
    pk_left = max(1, pk_left)
    share = max(1, remaining // pk_left) if remaining else 1
    return {"cap": cap, "used": used_t, "remaining": remaining,
            "packages_left": pk_left, "share": share}


def print_llm_daily_budget() -> dict:
    plan = llm_daily_budget_plan()
    print(f"LLM_DAILY_BUDGET: cap={plan['cap']} used={plan['used']} remaining={plan['remaining']} "
          f"packages_left={plan['packages_left']} share={plan['share']}", flush=True)
    print(f"QUOTA_RESERVE: slots_left={plan['packages_left']} share={plan['share']} used={plan['used']}", flush=True)
    return plan

# V5.29: تحقق سلامة البلوب بعد شفاء التخزين
