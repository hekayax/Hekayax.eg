#!/usr/bin/env python3
"""V4.83 (بند ٢٠٠/٢٠٤): مقارنة عربي بين مزوّدين LLM — **يدوي/قراءة فقط** (مش جزء من خط النشر).

بياخد نص عربي قصير، بيبعته لكل مزوّد مفتاحه موجود، وبيطبع النص الخام + نسبة التشكيل + هل الكلام
في الموضوع + الزمن، وتصنيف الفشل (إعدادات غلط ≠ مزوّد فاضي ≠ حصة).

ليه نداء مباشر مش `_call_openai_compatible`: المسار ده بيفرض `response_format=json_object`، وGroq
بيرفضه لو كلمة json مش في البرومبت (`'messages' must contain the word 'json'`). البروب بيقيس
**قدرة المزوّد على الكتابة العربية**، فمينفعش نقيّدها بصيغة JSON. وكمان `_call_openai_compatible`
بيخفي كود الخطأ الحقيقي في تصنيف عام.

**ممنوع يطبع أي مفتاح** — بيطبع اسم متغير المفتاح وyes/no بس.

    python3 scripts/provider_arabic_probe.py
    python3 scripts/provider_arabic_probe.py --providers groq,gemini
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_PROMPT = (
    "اكتب سطرين عربيين فقط عن رجل وقف عند باب المحكمة يسأل عن حقه، "
    "بأسلوب قصصي هادئ. من غير مقدمة ولا شرح."
)
TOPIC_WORDS = ("المحكمة", "المحكمه", "حق", "باب", "رجل", "قاض")
TIMEOUT_S = 60


def _classify_http(code: int, body: str) -> str:
    """تصنيف صادق: مشكلة إعدادات ≠ موديل مش موجود ≠ حصة ≠ خطأ شبكة."""
    low = (body or "").lower()
    if code in (401, 403):
        return "provider_misconfigured:auth"
    if code == 404 or "not found for account" in low:
        return "provider_misconfigured:model_not_found"
    if code == 402 and ("free limit" in low or "free_limit" in low):
        return "rate_limited:daily_free_limit"
    if code == 402 or "insufficient" in low or "credit" in low:
        return "provider_misconfigured:no_credit"
    if code == 429 or "rate limit" in low or "quota" in low:
        return "rate_limited"
    if code == 400 and "json" in low:
        return "provider_misconfigured:json_format"
    if code >= 500:
        return "provider_error:5xx"
    return f"provider_error:http_{code}"


def _post_chat(base_url: str, api_key: str, model: str, prompt: str) -> tuple[str, str, str]:
    """نداء دردشة عادي بلا response_format. بيرجع (status, text, detail)."""
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.4,
        "max_tokens": 400,
    }).encode("utf-8")
    # V4.85 (بند ٢١٤): Groq محجوب ورا Cloudflare وبيرفض UA السكربت (error 1010).
    from core import config as _cfg
    headers = {"Content-Type": "application/json",
               "User-Agent": f"HekayaX/{_cfg.APP_VERSION} (+https://github.com/hekayax/Hekayax.eg)"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(f"{base_url.rstrip('/')}/chat/completions",
                                 data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8", "replace")
            code = resp.status
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        return _classify_http(exc.code, body), "", body[:200]
    except Exception as exc:  # noqa: BLE001 - شبكة/مهلة
        return f"network:{type(exc).__name__}", "", str(exc)[:160]
    if code != 200:
        return _classify_http(code, raw), "", raw[:200]
    try:
        data = json.loads(raw)
        text = str(data["choices"][0]["message"]["content"] or "").strip()
    except Exception:  # noqa: BLE001
        return "provider_error:bad_response", "", raw[:200]
    return "ok", text, ""


def _providers(wanted: set[str]) -> list[dict]:
    from core import config as cfg

    rows = []
    for entry in cfg.LLM_OPENAI_COMPATIBLE_PROVIDERS:
        name = entry["name"]
        if wanted and name not in wanted:
            continue
        key_env = str(entry.get("api_key_env") or "")
        ready = True
        if key_env:
            ready = bool(str(os.environ.get(key_env, "")).strip())
        for extra in entry.get("extra_env") or []:
            ready = ready and bool(str(os.environ.get(extra, "")).strip())
        rows.append({"name": name, "kind": "openai", "models": list(entry.get("models") or []),
                     "base_url": str(entry.get("base_url") or ""), "key_env": key_env, "ready": ready})
    # V4.83 (بند ٢٠٤): جيميني مش في سجل المتوافقين مع OpenAI — له مسار خاص، ومحتاجين دليل عليه.
    if not wanted or "gemini" in wanted:
        rows.append({"name": "gemini", "kind": "gemini", "models": [str(cfg.PREFERRED_GEMINI_MODEL or "auto")],
                     "base_url": "https://generativelanguage.googleapis.com", "key_env": "GEMINI_API_KEY",
                     "ready": bool(str(os.environ.get("GEMINI_API_KEY", "")).strip())})
    return rows


def _call_gemini_probe(prompt: str) -> tuple[str, str, str]:
    """V4.85 (بند ٢١٦): جيميني كان بيرجع `provider_error` بلا أي تفاصيل — أعمى تمامًا.
    دلوقتي بنطبع status code + جسم الرد الخام (أول ٣٠٠ حرف) مع كل فشل."""
    from core import brain

    try:
        res, kind = brain._call_gemini(prompt, temperature=0.4, deadline_mono=None)
    except Exception as exc:  # noqa: BLE001
        return f"provider_error:{type(exc).__name__}", "", str(exc)[:300]
    if isinstance(res, dict):
        text = str(res.get("text") or res.get("content") or "").strip()
        if text:
            return "ok", text, ""
    detail = str((brain.LLM_LAST_FAILURES or [{}])[-1])[:300] if brain.LLM_LAST_FAILURES else str(kind)
    body = str((getattr(brain, "LLM_LAST_BODY", {}) or {}).get("gemini") or "")[:300]
    if body:
        detail = f"{detail} | body={body}"
    low = detail.lower()
    if "401" in detail or "403" in detail or "api key" in low:
        return "provider_misconfigured:auth", "", detail
    if "404" in detail or "not found" in low:
        return "provider_misconfigured:model_not_found", "", detail
    if "429" in detail or "quota" in low:
        return "rate_limited", "", detail
    return f"provider_error:{kind or 'unknown'}", "", detail


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", default="", help="أسماء مفصولة بفاصلة (افتراضي: كل اللي مفتاحه موجود)")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    ap.add_argument("--max-models", type=int, default=1, help="كام موديل لكل مزوّد")
    args = ap.parse_args()

    from core.audio_studio import compute_arabic_diacritics_ratio

    wanted = {p.strip() for p in args.providers.split(",") if p.strip()}
    rows = []
    print(f"PROBE_PROMPT_CHARS: {len(args.prompt)}", flush=True)
    for prov in _providers(wanted):
        print(f"PROBE_PROVIDER_READY: name={prov['name']} key={prov['key_env'] or 'no-key-needed'} "
              f"ready={'yes' if prov['ready'] else 'no'}", flush=True)
        if not prov["ready"]:
            rows.append((prov["name"], "", "skipped:no_key"))
            continue
        for model in prov["models"][: max(1, args.max_models)]:
            t0 = time.monotonic()
            if prov["kind"] == "gemini":
                status, text, detail = _call_gemini_probe(args.prompt)
            else:
                key = str(os.environ.get(prov["key_env"], "") or "").strip()
                base = prov["base_url"]
                try:
                    base = base.format(account_id=str(os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")))
                except Exception:  # noqa: BLE001
                    pass
                status, text, detail = _post_chat(base, key, model, args.prompt)
            elapsed = round(time.monotonic() - t0, 1)
            ratio = round(compute_arabic_diacritics_ratio(text), 2) if text else 0.0
            on_topic = any(w in text for w in TOPIC_WORDS)
            rows.append((prov["name"], model, status))
            print(f"PROBE_RESULT: provider={prov['name']} model={model} status={status} "
                  f"elapsed={elapsed}s diacritics={ratio} on_topic={on_topic} chars={len(text)}", flush=True)
            if detail:
                print(f"PROBE_DETAIL: provider={prov['name']} {detail}", flush=True)
            if text:
                print("PROBE_TEXT_START", flush=True)
                print(text, flush=True)
                print("PROBE_TEXT_END", flush=True)

    ok = [r for r in rows if r[2] == "ok"]
    misconfigured = [r for r in rows if str(r[2]).startswith("provider_misconfigured")]
    no_key = [r for r in rows if r[2] == "skipped:no_key"]
    print(f"PROBE_SUMMARY: providers_total={len(rows)} available={len(ok)} "
          f"misconfigured={len(misconfigured)} no_key={len(no_key)} "
          f"available_names={','.join(sorted({r[0] for r in ok})) or 'none'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
