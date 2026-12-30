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


def _provider_models(name: str) -> list[str]:
    try:
        for _e in _cfg.LLM_OPENAI_COMPATIBLE_PROVIDERS:
            if str(_e.get("name")) == str(name):
                return [str(m) for m in (_e.get("models") or []) if str(m).strip()]
    except Exception:  # noqa: BLE001
        pass
    return []


def _body_status(name: str) -> str:
    try:
        from core import brain as _b
        return str(_b.LLM_LAST_STATUS.get(name) or "-")
    except Exception:  # noqa: BLE001
        return "-"


def _retry_with_second_model(name: str, prompt: str, started: float) -> dict | None:
    """موديل تاني مختلف لما الأول يفشل — قبل ما نعلن إن المزوّد واقع."""
    models = _provider_models(name)
    if len(models) < 2:
        return None
    from core import brain as _b
    entry = next((e for e in _cfg.LLM_OPENAI_COMPATIBLE_PROVIDERS
                  if str(e.get("name")) == str(name)), None)
    if not entry:
        return None
    second = dict(entry, models=[models[1]])
    _t0 = time.monotonic()
    try:
        res, kind = _b._call_openai_compatible(second, prompt, temperature=0.0,
                                               deadline_mono=started + CHECK_TIMEOUT_SEC)
    except Exception as exc:  # noqa: BLE001
        print(f"PROVIDER_CHECK_RETRY: name={name} model={models[1]} status=error "
              f"msg=exc={type(exc).__name__}: {str(exc)[:160]}", flush=True)
        return None
    if isinstance(res, dict) and res:
        return {"ok": True, "model": models[1], "latency": round(time.monotonic() - _t0, 2),
                "chars": len(str(res))}
    print(f"PROVIDER_CHECK_RETRY: name={name} model={models[1]} status=error kind={kind}", flush=True)
    return None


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
            _exc_detail = ""
            try:
                res, kind = fn(CHECK_PROMPT, deadline_mono=started + CHECK_TIMEOUT_SEC)
            except Exception as exc:  # noqa: BLE001
                # V4.78 (بند ١٤٨): من غير نوع الاستثناء ورسالته السبب مجهول خالص —
                # «بدون جسم رد» مش تشخيص.
                _exc_detail = f"{type(exc).__name__}: {str(exc)[:180]}".strip()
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
                # V4.78 (بند ١٤٨): موديل تاني قبل ما نحكم على المزوّد بالفشل.
                _retry = _retry_with_second_model(name, CHECK_PROMPT, started)
                if _retry and _retry.get("ok"):
                    ok += 1
                    print(f"PROVIDER_CHECK: name={name} model={_retry.get('model') or '-'} status=ok "
                          f"latency={_retry.get('latency')}s chars={_retry.get('chars')} "
                          f"model2_after_first_failed=1", flush=True)
                    rows.append({"name": name, "model": _retry.get("model"), "status": "ok",
                                 "latency_s": _retry.get("latency"), "second_model": True})
                    continue
                err += 1
                # V4.78 (بند ١٢٥): جسم الرد كامل عشان السبب الحقيقي يبان مش kind بس.
                _msg = _exc_detail or _body
                if not _msg:
                    _msg = f"empty_body status={_body_status(name)}"
                elif _exc_detail:
                    _msg = f"exc={_exc_detail}"
                print(f"PROVIDER_CHECK: name={name} model={model or '-'} status=error "
                      f"kind={kind} latency={elapsed}s msg={_msg}", flush=True)
                rows.append({"name": name, "model": model, "status": "error", "kind": kind,
                             "msg": _msg})
    finally:
        _b.GENERIC_PROVIDERS_NETWORK = prev_network
    print(f"PROVIDER_CHECK_SUMMARY: ok={ok} error={err} skipped={skipped}", flush=True)
    return {"ok": ok, "error": err, "skipped": skipped, "providers": rows}
