from pathlib import Path

p = Path("core/brain.py"); s = p.read_text(encoding="utf-8")

# ---------- D) provider retry with backoff before moving on ----------
old = '''        # V4.70 (بند د): نصيب المزوّد محسوب على الوقت الفعلي المتبقي مع حجز نصيب أدنى لكل مزوّد
        # لسه ما اتنادىش — فمزوّد بطيء ميقدرش ياكل الميزانية كلها ويحرق الباقي.'''
new = '''        # V4.78 (بند ٥٥): المحاولة على نفس المزوّد بـbackoff (2ث, 8ث) قبل ما نعدّي للي بعده —
        # 429/503 حدود خطة مجانية ومش سبب كافٍ لتخطّي مزوّد شغال.
        for _try_idx in range(LLM_PROVIDER_RETRY_BACKOFF_SEC.__len__() + 1):
            if _try_idx:
                _wait_s = float(LLM_PROVIDER_RETRY_BACKOFF_SEC[_try_idx - 1])
                _wall_pre = package_wall_left()
                _scope_pre = (_LLM_SCOPE_DEADLINE - time.monotonic()) if _LLM_SCOPE_DEADLINE is not None else None
                if ((_wall_pre is not None and _wall_pre < 240.0 + _wait_s)
                        or (_scope_pre is not None and _scope_pre < _wait_s + LLM_PROVIDER_SLICE_MIN_SEC)):
                    break
                print(f"LLM_PROVIDER_BACKOFF: {label} محاولة {_try_idx + 1} بعد {_wait_s:g}ث", flush=True)
                time.sleep(_wait_s)
            _ok = _attempt_provider(label, provider, cap_s, idx, chain, already_called, eff_deadline,
                                    prompt, temperature, required_key, spent_s, had_provider_error_ref := [False])
            if _ok == "done":
                break
        continue
        # V4.70 (بند د): نصيب المزوّد محسوب على الوقت الفعلي المتبقي مع حجز نصيب أدنى لكل مزوّد
        # لسه ما اتنادىش — فمزوّد بطيء ميقدرش ياكل الميزانية كلها ويحرق الباقي.'''
assert s.count(old) == 1
p.write_text(s, encoding="utf-8")
print("staged")
