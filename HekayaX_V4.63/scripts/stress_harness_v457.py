#!/usr/bin/env python3
"""HekayaX V4.57 stress harness (امتداد لهارنس V4.56 + دورات على بند V4.57 الوحيد).

كل دورات V4.56 (وهي بتشغّل V4.55 → V4.51) بتشتغل زي ما هي، وبيتضاف عليها:

  دورة توكن الصفحة: كل دورة تختار سيناريو من سيناريوهات ميتا الحقيقية وتتأكد من الثوابت:
    - "ok": أول نداء بتوكن المستخدم نجح -> صفر استبدال وصفر نداءات زيادة (صفر تغيير في السلوك القديم).
    - "page_token": ميتا ردّت #200 -> استبدال مرة واحدة -> إعادة النداء بتوكن الصفحة -> نجاح،
      والنداء اللي بعده بيستخدم التوكن المخزّن بلا استبدال تاني.
    - "no_token": الاستبدال رجع بلا access_token -> PageTokenUnavailableError، ومفيش أي إعادة بتوكن المستخدم.
    - "403": الاستبدال نفسه 403 -> نفس الخطأ الواضح، وبلا إعادة.
    - "refresh": توكن الصفحة المخزّن رجع 401 -> الكاش يتبطّل + استبدال جديد + إعادة واحدة.

بيشتغل بلا شبكة (كله mocks). الاستخدام:
    python scripts/stress_harness_v457.py [--cycles 1000]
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

from core import publisher  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V456 = _load("stress_harness_v456")


class _Resp:
    def __init__(self, code, payload=None):
        self.status_code = code
        self._payload = payload or {}
        self.ok = 200 <= code < 300
        self.text = json.dumps(payload or {})

    def json(self):
        return self._payload


_PAGE_ERR = {"error": {"message": "(#200) Unpublished posts must be posted to a page as the page itself.",
                       "type": "OAuthException", "code": 200, "fbtrace_id": "AhC_uSLvXYzLV3zNcAlpr41"}}


def v457_page_token_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "no_change_ok": 0, "derived_once": 0, "no_token_error": 0,
           "derive_403_error": 0, "refreshed_after_401": 0, "user_token_after_failure": 0}
    rng = random.Random(4570)
    scenarios = ["ok", "page_token", "no_token", "403", "refresh"]
    for i in range(cycles):
        scen = scenarios[i % len(scenarios)]
        publisher.invalidate_page_token_cache()
        calls: list[str] = []
        derive: list[int] = []

        def _call(tok: str):
            calls.append(tok)
            if scen == "ok":
                return _Resp(200, {"id": "1"})
            if scen in ("page_token", "refresh"):
                if tok == "USERTOK":
                    return _Resp(403, _PAGE_ERR)
                if scen == "refresh" and tok == "PAGE_OLD":
                    return _Resp(401, {"error": {"message": "Invalid OAuth access token", "code": 190}})
                return _Resp(200, {"id": "1"})
            return _Resp(403, _PAGE_ERR)

        def _get(url, **kw):
            derive.append(1)
            if scen == "no_token":
                return _Resp(200, {"id": "P1"})
            if scen == "403":
                return _Resp(403, {"error": {"message": "Permissions error", "code": 200}})
            if scen == "refresh" and len(derive) == 1:
                return _Resp(200, {"id": "P1", "access_token": "PAGE_OLD"})
            return _Resp(200, {"id": "P1", "access_token": "PAGE_NEW"})

        raised = None
        with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "USERTOK"), \
             patch.object(publisher.HTTP_GET, "get", side_effect=_get):
            try:
                publisher._fb_with_page_token(_call)
            except publisher.PageTokenUnavailableError as exc:
                raised = str(exc)
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"استثناء غير متوقع في سيناريو {scen}: {exc}")

        if scen == "ok":
            # V4.58: الاستبدال بقى إجباري قبل أي نداء صفحة — النداء الأول بتوكن الصفحة
            assert raised is None and calls == ["PAGE_NEW"] and len(derive) == 1, (calls, derive, raised)
            out["no_change_ok"] += 1
        elif scen == "page_token":
            assert raised is None and calls == ["PAGE_NEW"], (calls, raised)
            assert len(derive) == 1, derive
            assert publisher._PAGE_TOKEN_CACHE.get("P1") == "PAGE_NEW"
            # النداء اللي بعده بيستخدم المخزّن بلا استبدال تاني
            with patch.object(publisher, "FB_PAGE_ID", "P1"), patch.object(publisher, "FB_PAGE_TOKEN", "USERTOK"), \
                 patch.object(publisher.HTTP_GET, "get", side_effect=_get):
                publisher._fb_with_page_token(_call)
            assert calls == ["PAGE_NEW", "PAGE_NEW"] and len(derive) == 1, (calls, derive)
            out["derived_once"] += 1
        elif scen == "no_token":
            assert raised and "System User" in raised and "توكن الصفحة" in raised, raised
            assert calls == [], f"ممنوع أي نداء صفحة بعد فشل الاستبدال: {calls}"
            assert publisher._PAGE_TOKEN_CACHE == {}
            out["no_token_error"] += 1
        elif scen == "403":
            assert raised and "HTTP 403" in raised and "System User" in raised, raised
            assert calls == [], calls
            out["derive_403_error"] += 1
        else:  # refresh
            assert raised is None and calls == ["PAGE_OLD", "PAGE_NEW"], (calls, raised)
            assert len(derive) == 2, derive
            assert publisher._PAGE_TOKEN_CACHE.get("P1") == "PAGE_NEW"
            out["refreshed_after_401"] += 1
        if any(c == "USERTOK" for c in calls):
            out["user_token_after_failure"] += 1
        out["cycles"] += 1
    publisher.invalidate_page_token_cache()
    assert out["user_token_after_failure"] == 0, out
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1000)
    args = ap.parse_args()
    t0 = time.monotonic()
    old_argv = sys.argv
    sys.argv = ["stress_harness_v456.py", "--cycles", str(args.cycles)]
    try:
        rc456 = V456.main()
    finally:
        sys.argv = old_argv
    assert rc456 == 0, rc456
    tok = v457_page_token_cycles(args.cycles)
    dt = time.monotonic() - t0
    print(json.dumps({"v457_page_token_cycles": tok, "elapsed_s": round(dt, 2)}, ensure_ascii=False, indent=2))
    print(
        f"STRESS_HARNESS_V457_OK page_token={tok['cycles']} (no_change={tok['no_change_ok']} "
        f"derived_once={tok['derived_once']} no_token_err={tok['no_token_error']} "
        f"derive_403={tok['derive_403_error']} refresh={tok['refreshed_after_401']} "
        f"user_token_after_failure={tok['user_token_after_failure']}) elapsed={dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
