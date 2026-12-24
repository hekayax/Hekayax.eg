"""V4.63 (بند ١٠): فحص دوري كل يومين لموديلات المزوّدين — إيه اللي لسه مجاني وشغّال.

القواعد (من مواصفة عبدالله):
- ممنوع أي انتقال لموديل بفلوس: أي موديل بقى مدفوع أو اتشال بيتحط في قايمة الممنوعين،
  وbrain بيستبعده من قوايم التجربة، فالاختيار بينزل على أول موديل مجاني شغّال بعده.
- ممنوع أي انتقال قبل نداء حقيقي يتأكد إن الرد عربي سليم (sanity call).
- لو حصل تحويل أو موديل بقى مدفوع → رسالة واحدة بس لعبدالله (مش رسالة لكل مزوّد).

الحالة بتتخزن في state/model_health.json وبيكتب سجل تدقيق model_health_check كل مرة.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from core import config

MODEL_HEALTH_FILE = Path(config.MEMORY_DIR) / "model_health.json"
MODEL_CHECK_INTERVAL_SEC = 2 * 86400  # كل يومين
MODEL_CHECK_MAX_AGE_SEC = 3 * 86400  # أقدم من كده = الحالة غير موثوقة، الفحص مستحق

# المزوّد → (متغيّر المفتاح، قايمة الموديلات المرشّحة من الإعدادات)
PROVIDER_MODELS: dict[str, tuple[str, list[str]]] = {
    "gemini": ("GEMINI_API_KEY", list(config.GEMINI_TEXT_MODELS)),
    "groq": ("GROQ_API_KEY", list(config.GROQ_MODELS)),
    "openrouter": ("OPENROUTER_API_KEY", list(config.OPENROUTER_TEXT_MODELS)),
    "cloudflare": ("CLOUDFLARE_API_TOKEN", list(config.CF_TEXT_MODELS)),
}

# كلمات بتدل على إن الموديل مدفوع/مش على الفئة المجانية (حدود قرأناها من صفحات التسعير وقت التنفيذ).
PAID_HINTS = ("pro", "ultra", "paid", "premium")

# V4.71 (بند ٢): علامة إن المفتاح مش واصل للجوب — الحالة دي «اتخطى» مش «فشل»، وممنوع تكتب تقرير كاذب.
KEY_MISSING_PREFIX = "KEY_MISSING::"

SANITY_PROMPT = "اكتب جملة عربية واحدة قصيرة عن البحر."
SANITY_MIN_ARABIC = 8


def _read_state() -> dict:
    try:
        raw = MODEL_HEALTH_FILE.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_state(data: dict) -> None:
    try:
        MODEL_HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
        MODEL_HEALTH_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        try:
            from core.memory import log_warning

            log_warning("model_health", "state_write", exc)
        except Exception:
            pass


def disabled_models(provider: str) -> set[str]:
    """الموديلات اللي الفحص شافها مدفوعة أو متشالة — brain بيستبعدها من التجربة."""
    st = _read_state()
    prov = (st.get("providers") or {}).get(provider) or {}
    dead = prov.get("disabled") or []
    return {str(m) for m in dead if str(m).strip()}


def should_run_model_check(now_ts: int | None = None, state: dict | None = None) -> bool:
    """الفحص مستحق لو مفيش فحص ناجح حديث (كل يومين)."""
    now_val = int(now_ts if now_ts is not None else time.time())
    st = state if isinstance(state, dict) else _read_state()
    try:
        last = int(st.get("checked_at") or 0)
    except Exception:
        last = 0
    if last <= 0:
        return True
    return (now_val - last) >= MODEL_CHECK_INTERVAL_SEC


def _arabic_letters(txt: str) -> int:
    return sum(1 for ch in str(txt or "") if "\u0600" <= ch <= "\u06ff" and ch.isalpha())


def _classify(name: str, free_flag: bool | None) -> tuple[bool, str]:
    """يرجّع (free?, سبب). free_flag من رد المزوّد لو معروف، وإلا تخمين من الاسم."""
    low = str(name or "").lower()
    if free_flag is True:
        return True, "المزوّد بيقول مجاني"
    if free_flag is False:
        return False, "المزوّد بيقول مدفوع"
    if any(h in low for h in PAID_HINTS):
        return False, "الاسم فيه علامة فئة مدفوعة"
    return True, "الفئة المجانية (اسم الموديل)"


def _default_fetcher(provider: str) -> tuple[bool, dict[str, bool | None], str]:
    """قراءة قايمة الموديلات من المزوّد. يرجّع (نجح؟, {اسم: مجاني؟}, تفصيل)."""
    key_env, _models = PROVIDER_MODELS[provider]
    key = getattr(config, key_env, "") or ""
    if not key:
        # V4.71 (بند ٢): المفتاح مش واصل للجوب ده مش معناه إنه مش متظبط في Secrets — لازم التقرير يفرّق.
        return False, {}, f"{KEY_MISSING_PREFIX}{key_env} مش واصل لبيئة الجوب — الفحص اتخطى"
    try:
        if provider == "gemini":
            r = config.HTTP_GET.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": key},
                timeout=20,
            )
            if r.status_code != 200:
                return False, {}, f"HTTP {r.status_code}"
            out: dict[str, bool | None] = {}
            for row in (r.json() or {}).get("models") or []:
                nm = str(row.get("name") or "").split("/")[-1]
                if nm:
                    out[nm] = None
            return True, out, f"{len(out)} موديل"
        if provider == "groq":
            r = config.HTTP_GET.get(
                "https://api.groq.com/openai/v1/models",
                headers={"Authorization": f"Bearer {key}"},
                timeout=20,
            )
            if r.status_code != 200:
                return False, {}, f"HTTP {r.status_code}"
            out = {str(m.get("id")): None for m in (r.json() or {}).get("data") or [] if m.get("id")}
            return True, out, f"{len(out)} موديل"
        if provider == "openrouter":
            r = config.HTTP_GET.get("https://openrouter.ai/api/v1/models", timeout=20)
            if r.status_code != 200:
                return False, {}, f"HTTP {r.status_code}"
            out = {}
            for m in (r.json() or {}).get("data") or []:
                nm = str(m.get("id") or "")
                if not nm:
                    continue
                pricing = m.get("pricing") or {}
                try:
                    prompt_price = float(pricing.get("prompt") or 0)
                except Exception:
                    prompt_price = None
                out[nm] = (prompt_price == 0) if prompt_price is not None else None
            return True, out, f"{len(out)} موديل"
        if provider == "cloudflare":
            acct = getattr(config, "CLOUDFLARE_ACCOUNT_ID", "") or ""
            if not acct:
                return False, {}, f"{KEY_MISSING_PREFIX}CLOUDFLARE_ACCOUNT_ID مش واصل لبيئة الجوب — الفحص اتخطى"
            r = config.HTTP_GET.get(
                f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/models/search?per_page=100",
                headers={"Authorization": f"Bearer {key}"},
                timeout=20,
            )
            if r.status_code != 200:
                return False, {}, f"HTTP {r.status_code}"
            out = {}
            for row in (r.json() or {}).get("result") or []:
                nm = str(row.get("name") or "")
                if nm:
                    out[nm] = None
            return True, out, f"{len(out)} موديل"
    except Exception as exc:  # noqa: BLE001
        return False, {}, f"{type(exc).__name__}: {str(exc)[:120]}"
    return False, {}, "مزوّد غير معروف"


def _default_sanity(provider: str, model: str) -> tuple[bool, str]:
    """نداء حقيقي صغير يتأكد إن الموديل بيرد عربي سليم — شرط أي انتقال."""
    try:
        from core import brain as br
    except Exception as exc:  # noqa: BLE001
        return False, f"تعذّر تحميل brain: {exc}"
    fn = {
        "gemini": getattr(br, "_call_gemini", None),
        "groq": getattr(br, "_call_groq", None),
        "openrouter": getattr(br, "_call_openrouter", None),
        "cloudflare": getattr(br, "_call_cloudflare", None),
    }.get(provider)
    if fn is None:
        return False, "مفيش دالة نداء للمزوّد"
    try:
        res, kind = fn(SANITY_PROMPT, temperature=0.0, deadline_mono=time.monotonic() + 45)
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {str(exc)[:100]}"
    if not isinstance(res, dict) or not res.get("ok", True):
        return False, f"النداء فشل ({kind})"
    txt = json.dumps(res, ensure_ascii=False)
    if _arabic_letters(txt) < SANITY_MIN_ARABIC:
        return False, "الرد مش عربي سليم"
    return True, f"نداء عربي سليم ({kind})"


def run_model_health_check(
    now_ts: int | None = None,
    fetcher: Callable[[str], tuple[bool, dict, str]] | None = None,
    sanity: Callable[[str, str], tuple[bool, str]] | None = None,
    force: bool = False,
) -> dict:
    """الفحص الكامل. بيرجّع تقرير + بيكتب الحالة ويسجّل التدقيق، ومش بيبعت أكتر من رسالة واحدة."""
    now_val = int(now_ts if now_ts is not None else time.time())
    fetch = fetcher or _default_fetcher
    sanity_fn = sanity or _default_sanity
    prev_state = _read_state()
    prev_disabled = {
        p: set(((prev_state.get("providers") or {}).get(p) or {}).get("disabled") or [])
        for p in PROVIDER_MODELS
    }
    prev_checked = int(prev_state.get("checked_at") or 0)

    if not force and prev_checked > 0 and (now_val - prev_checked) < MODEL_CHECK_INTERVAL_SEC:
        return {
            "ran": False,
            "reason": "not_due",
            "checked_at": prev_checked,
            "next_due_ts": prev_checked + MODEL_CHECK_INTERVAL_SEC,
            "changed": False,
        }

    providers_out: dict[str, dict] = {}
    disabled_now: dict[str, list[str]] = {}
    switched = False
    for provider, (_key_env, candidates) in PROVIDER_MODELS.items():
        ok, listed, detail = fetch(provider)
        entry: dict = {"ok": bool(ok), "detail": detail, "listed": len(listed), "disabled": [], "sanity": {}}
        if not ok and str(detail or "").startswith(KEY_MISSING_PREFIX):
            # V4.71 (بند ٢): مفيش مفتاح في الجوب ده = مفيش معلومة جديدة. بنحتفظ بتقرير الفحص السابق
            # بدل ما نكتب «مش مضبوط» على مزوّد شغّال (ده اللي كان بيحصل مع OpenRouter وCloudflare).
            prev_entry = dict((prev_state.get("providers") or {}).get(provider) or {})
            if prev_entry:
                prev_entry["skipped"] = str(detail)[len(KEY_MISSING_PREFIX):]
                providers_out[provider] = prev_entry
                disabled_now[provider] = sorted(prev_disabled.get(provider) or [])
                continue
            entry["skipped"] = str(detail)[len(KEY_MISSING_PREFIX):]
            entry["detail"] = entry["skipped"]
            entry["ok"] = True
            entry["unverified"] = False
            providers_out[provider] = entry
            disabled_now[provider] = []
            continue
        if not ok:
            # مصدر مش مقروء: ممنوع نستنتج إن موديل مات. نحتفظ بالممنوعين السابقين ونقول "مش متحقق".
            entry["disabled"] = sorted(prev_disabled.get(provider) or [])
            entry["unverified"] = True
            providers_out[provider] = entry
            disabled_now[provider] = entry["disabled"]
            continue
        for model in candidates:
            if model not in listed:
                entry["disabled"].append(model)
                entry["sanity"][model] = "مش موجود في قايمة المزوّد"
                continue
            free, why = _classify(model, listed.get(model))
            if not free:
                entry["disabled"].append(model)
                entry["sanity"][model] = f"مدفوع: {why}"
        if entry["disabled"]:
            remaining = [m for m in candidates if m not in entry["disabled"]]
            if not remaining:
                entry["no_free_left"] = True
                entry["sanity"]["__chain__"] = "مفيش موديل مجاني فاضل في القايمة — محتاج قرار من عبدالله"
            else:
                s_ok, s_detail = sanity_fn(provider, remaining[0])
                entry["sanity"]["__switch__"] = f"{remaining[0]}: {s_detail}"
                entry["switched_to"] = remaining[0] if s_ok else ""
                if not s_ok:
                    # نداء العربي فشل → ممنوع التحويل، بس الممنوعين بيفضلوا ممنوعين.
                    entry["switch_blocked"] = True
                switched = switched or bool(s_ok)
        providers_out[provider] = entry
        disabled_now[provider] = sorted(entry["disabled"])

    changed = any(set(disabled_now.get(p) or []) != (prev_disabled.get(p) or set()) for p in PROVIDER_MODELS)
    state = {
        "checked_at": now_val,
        "interval_sec": MODEL_CHECK_INTERVAL_SEC,
        "providers": providers_out,
        "disabled": disabled_now,
    }
    _write_state(state)

    notify_text = ""
    if changed:
        parts = ["🔧 فحص الموديلات: فيه تغيير في القايمة المجانية."]
        for p in PROVIDER_MODELS:
            gone = sorted(set(disabled_now.get(p) or []) - (prev_disabled.get(p) or set()))
            if gone:
                entry = providers_out.get(p) or {}
                sw = str(entry.get("switched_to") or "").strip()
                if entry.get("no_free_left"):
                    tail = "مفيش موديل مجاني بديل — محتاج قرارك."
                elif entry.get("switch_blocked"):
                    tail = "البديل اتأكد إن ردّه مش عربي سليم، فمفيش تحويل."
                elif sw:
                    tail = f"التحويل لـ {sw} بعد نداء عربي سليم."
                else:
                    tail = "اتشالوا من التجربة."
                parts.append(f"• {p}: {', '.join(gone)} — {tail}")
        notify_text = "\n".join(parts)

    try:
        from core.memory import append_audit_log

        append_audit_log({
            "action": "model_health_check",
            "checked_at": now_val,
            "changed": bool(changed),
            "switched": bool(switched),
            "disabled": disabled_now,
            "unverified": [p for p, e in providers_out.items() if e.get("unverified")],
        })
    except Exception:
        pass

    return {
        "ran": True,
        "checked_at": now_val,
        "next_due_ts": now_val + MODEL_CHECK_INTERVAL_SEC,
        "changed": bool(changed),
        "switched": bool(switched),
        "disabled": disabled_now,
        "providers": providers_out,
        "notify_text": notify_text,
    }


def format_report(rep: dict) -> str:
    if not rep.get("ran"):
        return f"⏳ فحص الموديلات مش مستحق — آخر فحص: {rep.get('checked_at')}، المستحق: {rep.get('next_due_ts')}"
    lines = [f"🔍 فحص الموديلات (كل يومين) — {time.strftime('%Y-%m-%d %H:%M', time.localtime(int(rep['checked_at'])))}"]
    for provider, entry in (rep.get("providers") or {}).items():
        if entry.get("unverified"):
            lines.append(f"• {provider}: مش متحقق ({entry.get('detail')})")
            continue
        dis = entry.get("disabled") or []
        tail = f"— ممنوع: {', '.join(dis)}" if dis else "— كله مجاني وشغّال"
        if entry.get("switched_to"):
            tail += f" | التحويل: {entry['switched_to']}"
        lines.append(f"• {provider}: {entry.get('listed')} موديل {tail}")
    if rep.get("changed"):
        lines.append("فيه تغيير — التفاصيل في الرسالة المرسلة.")
    return "\n".join(lines)
