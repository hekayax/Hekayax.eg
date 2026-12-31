#!/usr/bin/env python3
"""V4.93 (بند ٢٤٢): نفس موجز الريل على كل مزوّد متاح — نصوص خام للمقارنة اليدوية.

بيطبع لكل مزوّد: الموديل، الزمن، أول ٣ مشاهد بالحرف، وقياس بوابة الجودة العربية.
يدوي/قراءة فقط، مش جزء من خط النشر.

    python3 scripts/script_arabic_probe.py
    python3 scripts/script_arabic_probe.py --providers groq,gemini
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

BRIEF = (
    "اكتب سكريبت ريل حكمة عن محاكمة سقراط، ٧ مشاهد، يتنطق في 45–60 ثانية، عربي فصحى بسيط.\n"
    "كل مشهد: narration (جملتين قصيرتين، 140–170 حرف)، stock_query (إنجليزي)، mood، sfx.\n"
    "أعد JSON صالحاً فقط بالشكل: {\"scenes\": [{\"narration\": \"...\", \"stock_query\": \"...\", "
    "\"mood\": \"deep\", \"sfx\": \"none\"}]}"
)
TIMEOUT_S = 90


def _post(base_url: str, api_key: str, model: str, prompt: str) -> tuple[str, str, str]:
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,
        "max_tokens": 1800,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json",
               "User-Agent": f"HekayaX/probe (+https://github.com/hekayax/Hekayax.eg)"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(f"{base_url.rstrip('/')}/chat/completions",
                                 data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return "ok", raw, ""
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        return f"http_{exc.code}", "", body[:300]
    except Exception as exc:  # noqa: BLE001
        return f"network:{type(exc).__name__}", "", str(exc)[:200]


def _scenes_of(raw: str) -> list[str]:
    try:
        data = json.loads(raw)
        msg = data["choices"][0]["message"]["content"]
        if isinstance(msg, list):
            msg = "".join(str(p.get("text") or "") for p in msg if isinstance(p, dict))
        import re
        m = re.search(r"\{.*\}", str(msg), re.S)
        if not m:
            return []
        obj = json.loads(m.group(0))
        return [str(s.get("narration") or "") for s in (obj.get("scenes") or [])]
    except Exception:  # noqa: BLE001
        return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", default="")
    args = ap.parse_args()
    from core import config as cfg
    from core import arabic_quality as q

    wanted = {p.strip() for p in args.providers.split(",") if p.strip()}
    print(f"SCRIPT_PROBE_BRIEF_CHARS: {len(BRIEF)}")
    rows = []
    for entry in cfg.LLM_OPENAI_COMPATIBLE_PROVIDERS:
        name = entry["name"]
        if wanted and name not in wanted:
            continue
        key_env = str(entry.get("api_key_env") or "")
        key = str(os.environ.get(key_env, "") or "").strip() if key_env else ""
        if key_env and not key:
            print(f"SCRIPT_PROBE_SKIP: provider={name} reason=no_key({key_env})", flush=True)
            continue
        base = str(entry.get("base_url") or "")
        try:
            base = base.format(account_id=str(os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")))
        except Exception:  # noqa: BLE001
            pass
        for model in (entry.get("models") or [])[:2]:
            t0 = time.monotonic()
            status, raw, detail = _post(base, key, model, BRIEF)
            elapsed = round(time.monotonic() - t0, 1)
            scenes = _scenes_of(raw)
            rep = q.script_quality([{"narration": s} for s in scenes]) if scenes else {"ok": False}
            rows.append((name, model, status, elapsed, len(scenes)))
            print(f"SCRIPT_PROBE: provider={name} model={model} status={status} elapsed={elapsed}s "
                  f"scenes={len(scenes)} quality_ok={rep.get('ok')}", flush=True)
            if detail:
                print(f"SCRIPT_PROBE_DETAIL: provider={name} {detail}", flush=True)
            for i, s in enumerate(scenes[:3], 1):
                print(f"SCRIPT_PROBE_SCENE: provider={name} n={i} text={s}", flush=True)

    ok = [r for r in rows if r[2] == "ok"]
    print(f"SCRIPT_PROBE_SUMMARY: tried={len(rows)} ok={len(ok)} "
          f"providers={','.join(sorted({r[0] for r in ok})) or 'none'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
