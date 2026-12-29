"""
V4.62: فحص صحة حقيقي قبل التوليد — مش مجرد وجود مفاتيح في البيئة.

المشكلة اللي الفحص ده بيحلها: في التشغيل اللي طلّع البطاقة المختلقة، سلسلة المزوّدين كانت
**مزوّد واحد** فعلياً (Groq وOpenRouter مفاتيحهم مش موجودة = skipped)،
ومحدش عرف قبل ما الحزمة تتولّد. الفحص هنا بيعمل:
  1. وجود كل مفتاح (وبيقول بالاسم مين ناقص).
  2. نداء حي صغير جداً لكل مزوّد عنده مفتاح (مش بس قائمة موديلات).
  3. اشتقاق توكن الصفحة من توكن المستخدم.
  4. توكن نشر Cloudflare (لو مضبوط) — بيتحقق منه فعلياً.
  5. worker /ping.
وكل ده بيطلع في رسالة واحدة: إما «كله تمام» أو «الناقص بالظبط».
"""
from __future__ import annotations

import os
import time

from core import config
from core.config import HTTP_GET
from core.memory import log_warning

# أسماء المفاتيح المطلوبة فعلياً لتشغيل المحتوى (V4.63: التلاتة دول بس — Pollinations اتشال).
REQUIRED_PROVIDER_KEYS = {
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    # V4.63: Cloudflare Workers AI محتاج مفتاحين — الاسمين بيتشافوا في التقرير.
    "cloudflare": "CLOUDFLARE_API_TOKEN",
}
CLOUDFLARE_ACCOUNT_ENV = "CLOUDFLARE_ACCOUNT_ID"
OPTIONAL_PROVIDER_KEYS: dict = {}
PROBE_PROMPT = 'أعد JSON صالح فقط: {"ok": true}'
PROBE_TIMEOUT_SEC = 20.0


def _key_present(env_name: str) -> bool:
    return bool(str(os.environ.get(env_name) or "").strip())


def provider_keys_report() -> dict:
    """وجود المفاتيح بالاسم — من غير أي نداء شبكة."""
    required = {name: _key_present(env) for name, env in REQUIRED_PROVIDER_KEYS.items()}
    optional = {name: _key_present(env) for name, env in OPTIONAL_PROVIDER_KEYS.items()}
    missing = [env for name, env in REQUIRED_PROVIDER_KEYS.items() if not required[name]]
    # V4.63: Cloudflare كمان محتاج account id — بيتشاف بالاسم زي باقي المفاتيح.
    cf_account = _key_present(CLOUDFLARE_ACCOUNT_ENV)
    if not cf_account:
        missing.append(CLOUDFLARE_ACCOUNT_ENV)
    return {"required": required, "optional": optional, "missing": missing,
            "cloudflare_account": cf_account, "ok": len(missing) < len(required)}


def probe_providers_live(*, only_keyed: bool = True) -> list[dict]:
    """
    نداء حي صغير لكل مزوّد. بيرجّع سجل لكل مزوّد: ok / skipped (مفيش مفتاح) / error + التفصيل.
    أي مزوّد بمفتاح فاضي بيتسجل skipped من غير نداء — ده اللي بيوضّح إن السلسلة ناقصة.
    """
    from core import brain as br

    probes = (
        ("gemini", br._call_gemini),
        ("groq", br._call_groq),
        ("openrouter", br._call_openrouter),
        ("cloudflare", br._call_cloudflare),
    )
    out: list[dict] = []
    for name, fn in probes:
        env_name = REQUIRED_PROVIDER_KEYS.get(name) or OPTIONAL_PROVIDER_KEYS.get(name, "")
        if only_keyed and env_name and not _key_present(env_name):
            out.append({"provider": name, "ok": False, "kind": "skipped",
                        "detail": f"{env_name} مش مضبوط", "elapsed_s": 0.0})
            continue
        t0 = time.monotonic()
        try:
            res, kind = fn(PROBE_PROMPT, temperature=0.0, deadline_mono=time.monotonic() + PROBE_TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001
            out.append({"provider": name, "ok": False, "kind": "error",
                        "detail": f"{type(exc).__name__}: {str(exc)[:120]}",
                        "elapsed_s": round(time.monotonic() - t0, 2)})
            continue
        ok = isinstance(res, dict) and bool(res.get("ok", True))
        # V4.78 (بند ١٦): نجاح حي في preflight بيلغي أي تأجيل قديم — قبل كده السلسلة كانت بتستبعد
        # مزوّد عدّى الفحص للتو بسبب عقوبة من تشغيل سابق (openrouter لوحده اشتغل).
        if ok:
            try:
                br.clear_provider_deferral(name)
            except Exception:  # noqa: BLE001
                pass
        out.append({
            "provider": name,
            "ok": bool(ok),
            "kind": kind if not ok else "ok",
            "detail": br._LAST_PROVIDER_DETAIL.get(name, "") if not ok else "",
            "elapsed_s": round(time.monotonic() - t0, 2),
        })
    return out


def check_github_tokens() -> dict:
    """V4.64 (بند ٣): فحص صلاحية توكن GitHub الأساسي والاحتياطي — مع check_tokens اليومي.

    كل توكن بيتفحص بـ GET /user: 200 = صالح، 401/403 = مرفوض/منتهي، غياب المتغيّر = غير مضبوط.
    """
    out: dict = {}
    # V4.65: في GitHub Actions التوكن بييجي من actions/checkout مباشرة (مش متغير بيئة)،
    # والدفع شغال بيه. فالغياب هنا مش عطل — الحكم الحقيقي على فشل دفع فعلي، مش على وجود متغير.
    _in_actions = str(os.environ.get("GITHUB_ACTIONS", "") or "").strip().lower() == "true"
    for label, env_name in (("primary", "GITHUB_TOKEN"), ("backup", "GH_PAT_BACKUP")):
        tok = str(os.environ.get(env_name, "") or "").strip()
        if not tok:
            if label == "primary" and _in_actions:
                out[label] = {"env": env_name, "configured": True, "ok": True, "status": 0,
                              "detail": "توكن Actions المدمج (بيوفره actions/checkout) — مش محتاج متغيّر بيئة"}
            else:
                out[label] = {"env": env_name, "configured": False, "ok": False, "status": 0, "detail": "غير مضبوط"}
            continue
        try:
            r = HTTP_GET.get(
                "https://api.github.com/user",
                headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                timeout=10,
            )
            ok = r.status_code == 200
            out[label] = {"env": env_name, "configured": True, "ok": ok, "status": int(r.status_code),
                          "detail": "صالح" if ok else f"HTTP {r.status_code}"}
        except Exception as exc:  # noqa: BLE001
            out[label] = {"env": env_name, "configured": True, "ok": False, "status": 0,
                          "detail": f"{type(exc).__name__}: {str(exc)[:100]}"}
    out["ok"] = bool((out.get("primary") or {}).get("ok") or (out.get("backup") or {}).get("ok"))
    return out


def check_page_token() -> dict:
    """اشتقاق توكن الصفحة من توكن المستخدم — نفس المسار اللي النشر بيستخدمه."""
    try:
        from core import publisher as pub
        token = pub.get_page_access_token(force_refresh=False)
        return {"ok": bool(token), "detail": "توكن الصفحة اتجاب" if token else "توكن الصفحة فاضي"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"{type(exc).__name__}: {str(exc)[:160]}"}


CF_TOKEN_ENVS = ("CLOUDFLARE_API_TOKEN", "CF_API_TOKEN", "CLOUDFLARE_DEPLOY_TOKEN")


def check_cloudflare_token() -> dict:
    """توكن نشر Cloudflare: وجوده، ولو موجود بيتحقق منه فعلياً من /user/tokens/verify."""
    token = ""
    for env in CF_TOKEN_ENVS:
        token = str(os.environ.get(env) or "").strip()
        if token:
            break
    if not token:
        return {"ok": True, "configured": False,
                "detail": "مش مضبوط (النشر بيتم من الـworkflow — الفحص اختياري)"}
    try:
        r = HTTP_GET.get("https://api.cloudflare.com/client/v4/user/tokens/verify",
                         headers={"Authorization": f"Bearer {token}"}, timeout=10)
        d = r.json() if r.text else {}
        ok = bool(r.ok and (d.get("result") or {}).get("status") == "active")
        return {"ok": ok, "configured": True,
                "detail": "التوكن فعّال" if ok else f"التوكن مش فعّال ({r.status_code})"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "configured": True, "detail": f"فشل التحقق: {type(exc).__name__}: {str(exc)[:120]}"}


def check_worker_ping() -> dict:
    try:
        from core import publisher as pub
        ok, line = pub.check_worker_health()
        return {"ok": bool(ok), "detail": line}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": f"فشل فحص /ping: {type(exc).__name__}: {str(exc)[:120]}"}


def provider_audit_counters(hours: int = 24) -> dict:
    """
    V4.62: نفس مصدر الحقيقة اللي البانل لازم يقرأ منه — سجل التدقيق.
    بيرجّع لكل مزوّد: عدد مرات الاستخدام الناجح وعدد مرات الفشل في آخر (hours) ساعة.
    """
    from core.memory import load_audit_log_entries

    cutoff = int(time.time()) - int(hours) * 3600
    used: dict[str, int] = {}
    failed: dict[str, int] = {}
    for rec in load_audit_log_entries(limit=5000):
        ts = int(rec.get("ts") or 0)
        if ts < cutoff:
            continue
        action = str(rec.get("action") or "")
        if action == "llm_provider_used":
            name = str(rec.get("provider") or "?")
            used[name] = used.get(name, 0) + 1
        elif action == "warning" and str(rec.get("context") or "").startswith("llm_provider_exhausted("):
            name = str(rec.get("context") or "").split("(")[-1].rstrip(")")
            failed[name] = failed.get(name, 0) + 1
    return {"hours": int(hours), "used": used, "failed": failed,
            "total_failed": sum(failed.values()), "total_used": sum(used.values())}


def build_report(*, live_probe: bool = True, hours: int = 24) -> dict:
    keys = provider_keys_report()
    probes = probe_providers_live() if live_probe else []
    live_ok = [p for p in probes if p.get("ok")]
    counters = provider_audit_counters(hours=hours)
    page = check_page_token()
    cf = check_cloudflare_token()
    worker = check_worker_ping()
    # V4.64 (بند ٣): صلاحية توكن GitHub الأساسي والاحتياطي — فحص يومي مع check_tokens.
    gh_tokens = check_github_tokens()
    problems: list[str] = []
    if keys["missing"]:
        problems.append("مفاتيح ناقصة: " + ", ".join(keys["missing"]))
    if live_probe and not live_ok:
        problems.append("مفيش ولا مزوّد AI رد على نداء حي")
    if not page.get("ok"):
        problems.append(f"توكن الصفحة: {page.get('detail')}")
    if not cf.get("ok"):
        problems.append(f"توكن Cloudflare: {cf.get('detail')}")
    if not worker.get("ok"):
        problems.append(f"Worker /ping: {worker.get('detail')}")
    if not gh_tokens.get("ok"):
        problems.append(
            "توكن GitHub: الأساسي "
            f"{(gh_tokens.get('primary') or {}).get('detail')} | الاحتياطي GH_PAT_BACKUP "
            f"{(gh_tokens.get('backup') or {}).get('detail')}"
        )
    return {
        "ok": not problems,
        "problems": problems,
        "keys": keys,
        "probes": probes,
        "live_providers": [p["provider"] for p in live_ok],
        "audit": counters,
        "page_token": page,
        "cloudflare_token": cf,
        "worker_ping": worker,
        "github_tokens": gh_tokens,
        "checked_at": int(time.time()),
    }


def format_report(rep: dict) -> str:
    """رسالة واحدة قصيرة: كله تمام، أو الناقص بالظبط."""
    if rep.get("ok"):
        head = "✅ فحص الصحة قبل التوليد: كله تمام."
    else:
        head = "🚨 فحص الصحة قبل التوليد — فيه نواقص:"
    lines = [head]
    for p in rep.get("problems") or []:
        lines.append(f"• {p}")
    probes = rep.get("probes") or []
    if probes:
        parts = []
        for p in probes:
            mark = "✅" if p.get("ok") else ("⚪️" if p.get("kind") == "skipped" else "❌")
            parts.append(f"{mark} {p['provider']} ({p.get('elapsed_s', 0)}ث)")
        lines.append("🔌 المزوّدين (نداء حي): " + " | ".join(parts))
    audit = rep.get("audit") or {}
    if audit.get("total_failed") or audit.get("total_used"):
        lines.append(f"📋 آخر {audit.get('hours', 24)} ساعة (من سجل التدقيق): "
                     f"نجاح {audit.get('total_used', 0)} | فشل {audit.get('total_failed', 0)}")
    pt = rep.get("page_token") or {}
    lines.append(f"🔑 توكن الصفحة: {'✅' if pt.get('ok') else '❌'} {pt.get('detail', '')}".strip())
    cf = rep.get("cloudflare_token") or {}
    lines.append(f"☁️ توكن Cloudflare: {'✅' if cf.get('ok') else '❌'} {cf.get('detail', '')}".strip())
    wk = rep.get("worker_ping") or {}
    lines.append(f"📡 Worker: {'✅' if wk.get('ok') else '❌'} {wk.get('detail', '')}".strip())
    return "\n".join(lines)
