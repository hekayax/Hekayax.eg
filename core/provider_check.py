"""V4.78 (بند ١١٩): `--mode provider_check` — نداء حقيقي واحد لكل مزوّد، بمفتاحه، على الشبكة.

تقرير مش اختبار نجاح/فشل: ميفشلش الـjob، ومابيلمسش أي state ولا بيبعت تيليجرام ولا بينشر.
"""
from __future__ import annotations

import time

from core import config as _cfg

CHECK_PROMPT = 'أعد JSON صالحاً فقط بالشكل {"ok": 1} — بلا أي كلمة إضافية.'
CHECK_TIMEOUT_SEC = 45.0


def _provider_callables():
    """(الاسم، الموديل المعروض، الدالة) بالترتيب المعتمد — نفس دوال brain الحقيقية."""
    from core import brain as _b
    from core import config as _c

    generic = {e["name"]: e for e in _c.LLM_OPENAI_COMPATIBLE_PROVIDERS}

    def _generic(name):
        entry = generic.get(name) or {}

        def _fn(prompt, temperature=0.0, deadline_mono=None):
            return _b._call_openai_compatible(entry, prompt, temperature=temperature,
                                              deadline_mono=deadline_mono)
        return _fn

    order = list(_cfg.LLM_PROVIDER_ORDER)
    built = {
        "groq": _b._call_groq,
        "gemini": _b._call_gemini,
        "openrouter": _b._call_openrouter,
    }
    out = []
    for name in order:
        fn = built.get(name) or _generic(name)
        entry = generic.get(name) or {}
        model = str((entry.get("models") or [""])[0])
        out.append((name, model, fn))
    return out


def run_provider_check() -> dict:
    from core import brain as _b

    prev_network = _b.GENERIC_PROVIDERS_NETWORK
    # الفحص ده هو المكان الوحيد اللي بيشغّل مزوّدين OpenAI-compatible على الشبكة الحقيقية.
    _b.GENERIC_PROVIDERS_NETWORK = True
    ok = err = skipped = 0
    rows: list[dict] = []
    try:
        for name, model, fn in _provider_callables():
            started = time.monotonic()
            try:
                res, kind = fn(CHECK_PROMPT, deadline_mono=started + CHECK_TIMEOUT_SEC)
            except Exception as exc:  # noqa: BLE001
                res, kind = None, f"exception:{type(exc).__name__}"
            elapsed = round(time.monotonic() - started, 2)
            _body = ""
            try:
                _body = str(_b.LLM_LAST_BODY.get(name) or "")
            except Exception:  # noqa: BLE001
                _body = ""
            if kind == "skipped":
                skipped += 1
                print(f"PROVIDER_CHECK: name={name} model={model or '-'} status=skipped "
                      f"reason=no_credentials", flush=True)
                rows.append({"name": name, "model": model, "status": "skipped"})
                continue
            if isinstance(res, dict) and res:
                ok += 1
                chars = len(str(res))
                print(f"PROVIDER_CHECK: name={name} model={model or '-'} status=ok "
                      f"latency={elapsed}s chars={chars}", flush=True)
                rows.append({"name": name, "model": model, "status": "ok", "latency_s": elapsed})
            else:
                err += 1
                # V4.78 (بند ١٢٥): جسم الرد كامل عشان السبب الحقيقي يبان مش kind بس.
                print(f"PROVIDER_CHECK: name={name} model={model or '-'} status=error "
                      f"kind={kind} latency={elapsed}s msg={_body or 'بدون جسم رد'}", flush=True)
                rows.append({"name": name, "model": model, "status": "error", "kind": kind,
                             "msg": _body})
    finally:
        _b.GENERIC_PROVIDERS_NETWORK = prev_network
    print(f"PROVIDER_CHECK_SUMMARY: ok={ok} error={err} skipped={skipped}", flush=True)
    return {"ok": ok, "error": err, "skipped": skipped, "providers": rows}
