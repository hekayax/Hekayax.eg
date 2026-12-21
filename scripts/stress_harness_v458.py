#!/usr/bin/env python3
"""HekayaX V4.58 stress harness (امتداد لهارنس V4.57 + دورات على بنود V4.58 التلاتة).

  1) توكن الصفحة الصارم: كل دورة تختار نتيجة استبدال (نجاح/بلا access_token/403/500/استثناء شبكة/رد غريب)
     وتتأكد: إما توكن صفحة، أو PageTokenUnavailableError — **عمره ما يرجع None**، ومفيش أي نداء
     على endpoint صفحة بتوكن المستخدم.
  2) ميزانية الـAI: كل دورة تختار مزوّد ناجح عشوائي من الأربعة وتتأكد إن نصيب كل مزوّد ≤ 60ث،
     وإن المزوّد الناجح بيتوصل له وبيتسجل اسمه، وإن مجموع النصايب بيسيب وقت للباقي.
  3) أزرار النشر: كل دورة تبني دفعة عشوائية (مستنية/منشورة/بلا رسالة تحكم) وتتأكد إن
     إعادة التفعيل بترجّع أزرار الحزم المستنية بس.

الاستخدام:
    python scripts/stress_harness_v458.py [--cycles 1000]
"""
import argparse
import importlib.util
import json
import random
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main as app_main  # noqa: E402
from core import brain, config, publisher  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V457 = _load("stress_harness_v457")


class _Resp:
    def __init__(self, code, payload=None):
        self.status_code = code
        self._payload = payload or {}
        self.ok = 200 <= code < 300
        self.text = json.dumps(payload or {})

    def json(self):
        return self._payload


def v458_page_token_strict_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "token_ok": 0, "raised": 0, "none_returned": 0, "user_token_page_calls": 0}
    rng = random.Random(4580)
    outcomes = ["ok", "no_token", "403", "500", "exception", "weird"]
    for i in range(cycles):
        scen = outcomes[i % len(outcomes)]
        publisher.invalidate_page_token_cache()
        page_posts: list = []

        def _get(url, **kw):
            if scen == "ok":
                return _Resp(200, {"id": "P1", "access_token": f"PAGE{i}"})
            if scen == "no_token":
                return _Resp(200, {"id": "P1"})
            if scen == "403":
                return _Resp(403, {"error": {"message": "Permissions error", "code": 200}})
            if scen == "500":
                return _Resp(500, {"error": {"message": "boom"}})
            if scen == "exception":
                raise ConnectionError("Connection reset by peer")
            return _Resp(200, {"weird": "payload"})

        def _post(url, **kw):
            page_posts.append(dict(kw.get("data") or {}))
            return _Resp(200, {"id": "1"})

        got = None
        raised = None
        with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "USERTOK"), \
             patch.object(publisher.HTTP_GET, "get", side_effect=_get), \
             patch.object(publisher.HTTP_POST, "post", side_effect=_post):
            try:
                got = publisher.get_page_access_token(force_refresh=True)
            except publisher.PageTokenUnavailableError as exc:
                raised = str(exc)

        if scen == "ok":
            assert got == f"PAGE{i}" and raised is None, (got, raised)
            out["token_ok"] += 1
        else:
            assert got is None and raised, f"لازم استثناء واضح في {scen}: got={got} raised={raised}"
            assert "توكن الصفحة" in raised and "System User" in raised, raised
            out["raised"] += 1
        if got is None and raised is None:
            out["none_returned"] += 1
        if any(p.get("access_token") == "USERTOK" for p in page_posts):
            out["user_token_page_calls"] += 1
        out["cycles"] += 1
    publisher.invalidate_page_token_cache()
    assert out["none_returned"] == 0 and out["user_token_page_calls"] == 0, out
    return out


def v458_ai_budget_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "reached_winner": 0, "provider_recorded": 0, "slice_violations": 0, "budget_exhausted": 0}
    rng = random.Random(4581)
    labels = brain.LLM_PROVIDER_LABELS
    for _ in range(cycles):
        winner = rng.randrange(4)
        seen: list = []
        audit: list = []

        def _mk(idx):
            def _fn(prompt, temperature=0.78, deadline_mono=None):
                left = (deadline_mono - time.monotonic()) if deadline_mono else 0.0
                seen.append((labels[idx], left))
                if left > config.LLM_PROVIDER_SLICE_MAX_SEC + 1:
                    out["slice_violations"] += 1
                if idx == winner:
                    return {"ok": True}, "none"
                return None, "provider_error"
            return _fn

        fakes = [_mk(0), _mk(1), _mk(2), _mk(3)]
        t0 = time.monotonic()
        with patch.object(brain, "_call_groq", side_effect=fakes[0]), \
             patch.object(brain, "_call_gemini", side_effect=fakes[1]), \
             patch.object(brain, "_call_openrouter", side_effect=fakes[2]), \
             patch.object(brain, "_call_pollinations", side_effect=fakes[3]), \
             patch.object(brain, "append_audit_log", side_effect=lambda d: audit.append(d)), \
             patch.object(brain, "load_strategy", return_value={"consecutive_llm_failures": 0}), \
             patch.object(brain, "save_strategy"):
            try:
                res = brain.generate_json_from_llm("p", required_key="ok", deadline_mono=t0 + config.LLM_TOTAL_BUDGET_SEC)
                assert res == {"ok": True}, res
                out["reached_winner"] += 1
            except TimeoutError:
                out["budget_exhausted"] += 1
                continue
        assert [n for n, _ in seen] == list(labels[: winner + 1]), (winner, seen)
        assert brain.LLM_LAST_PROVIDER["provider"] == labels[winner], brain.LLM_LAST_PROVIDER
        assert any(a.get("action") == "llm_provider_used" and a.get("provider") == labels[winner] for a in audit), audit
        out["provider_recorded"] += 1
        out["cycles"] += 1
    assert out["slice_violations"] == 0 and out["budget_exhausted"] == 0, out
    return out


def v458_buttons_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "reactivated": 0, "skipped_published": 0, "skipped_no_msg": 0}
    rng = random.Random(4582)
    for _ in range(cycles):
        n = rng.randint(1, 8)
        pkgs = {}
        expect = []
        for k in range(n):
            pid = f"p{_}_{k}"
            kind = rng.choice(["pending", "pending", "published", "no_msg"])
            pkg = {"pkg_id": pid, "control_message_id": rng.randint(1, 99) if kind != "no_msg" else 0,
                   "published_state": "ig:1" if kind == "published" else ""}
            pkgs[pid] = pkg
            if kind == "pending":
                expect.append(pid)
        calls: list = []
        with patch.object(app_main, "load_batch_pkg_ids", return_value=list(pkgs)), \
             patch.object(app_main, "load_package", side_effect=lambda pid: pkgs.get(pid, {})), \
             patch.object(app_main, "activate_package_buttons", side_effect=lambda pkg: calls.append(pkg["pkg_id"])), \
             patch.object(app_main, "append_audit_log"):
            got = app_main._reactivate_batch_buttons("1")
        assert got == len(expect) and sorted(calls) == sorted(expect), (got, calls, expect)
        out["reactivated"] += len(expect)
        out["skipped_published"] += sum(1 for p in pkgs.values() if p["published_state"])
        out["skipped_no_msg"] += sum(1 for p in pkgs.values() if not p["control_message_id"])
        out["cycles"] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1000)
    args = ap.parse_args()
    t0 = time.monotonic()
    old_argv = sys.argv
    sys.argv = ["stress_harness_v457.py", "--cycles", str(args.cycles)]
    try:
        rc457 = V457.main()
    finally:
        sys.argv = old_argv
    assert rc457 == 0, rc457
    tok = v458_page_token_strict_cycles(args.cycles)
    ai = v458_ai_budget_cycles(args.cycles)
    btn = v458_buttons_cycles(max(1, args.cycles // 5))
    dt = time.monotonic() - t0
    print(json.dumps({"v458_page_token": tok, "v458_ai_budget": ai, "v458_buttons": btn, "elapsed_s": round(dt, 2)},
                     ensure_ascii=False, indent=2))
    print(f"STRESS_HARNESS_V458_OK page_token={tok['cycles']} (ok={tok['token_ok']} raised={tok['raised']} "
          f"none={tok['none_returned']} user_token_calls={tok['user_token_page_calls']}) "
          f"ai={ai['cycles']} (winner_reached={ai['reached_winner']} recorded={ai['provider_recorded']} "
          f"slice_violations={ai['slice_violations']}) buttons={btn['cycles']} "
          f"(reactivated={btn['reactivated']}) elapsed={dt:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
