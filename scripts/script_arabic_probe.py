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


def _message_text(raw: str) -> str:
    """نص رسالة الموديل من رد OpenAI-compatible خام."""
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return ""
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = (choices[0] or {}).get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return str(content or "")


def _scenes_of(raw: str) -> list[str]:
    """V4.95 (بند ٢٤٩): نفس تفكيك المسار الحقيقي (`brain.extract_json` + اشتقاق narration).

    قبل كده الـprobe كان بيعمل regex بسيط، فجرّوب رد ٢٠٠ وطلع `scenes=0` — والـpipeline
    الحقيقي بيطلّع ٧ مشاهد من نفس الرد. القياس كان بيحكم على الموديل من غير ما يشوف رده.
    """
    text = _message_text(raw)
    if not text.strip():
        return []
    try:
        from core import brain as _b
        obj = _b.extract_json(text)
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(obj, dict):
        return []
    out: list[str] = []
    for sc in obj.get("scenes") or []:
        nar = str((sc.get("narration") if isinstance(sc, dict) else sc) or "").strip()
        if nar:
            out.append(nar)
    return out


def _head(raw: str, n: int = 500) -> str:
    return str(raw or "")[:n].replace("\r", " ").replace("\n", " ⏎ ")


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
            if raw:
                # V4.95: الرد الخام لازم يبان — الحكم على الموديل من غير رده مش قياس.
                print(f"SCRIPT_PROBE_RAW: provider={name} model={model} chars={len(raw)} "
                      f"head={_head(raw)}", flush=True)
            if detail:
                print(f"SCRIPT_PROBE_DETAIL: provider={name} {detail}", flush=True)
            for i, s in enumerate(scenes[:3], 1):
                print(f"SCRIPT_PROBE_SCENE: provider={name} n={i} text={s}", flush=True)

    # V4.95 (بند ٢٥٠): جيميني مش OpenAI-compatible — بيتنادى بدالة المسار الحقيقي نفسها.
    if not wanted or "gemini" in wanted:
        try:
            from core import brain as _b
            t0 = time.monotonic()
            obj, kind = _b._call_gemini(BRIEF, temperature=0.7)
            elapsed = round(time.monotonic() - t0, 1)
            g_scenes = [str((sc.get("narration") if isinstance(sc, dict) else sc) or "").strip()
                        for sc in ((obj or {}).get("scenes") or [])]
            g_scenes = [x for x in g_scenes if x]
            g_rep = q.script_quality([{"narration": x} for x in g_scenes]) if g_scenes else {"ok": False}
            rows.append(("gemini", "auto", str(kind), elapsed, len(g_scenes)))
            print(f"SCRIPT_PROBE: provider=gemini model=auto status={kind} elapsed={elapsed}s "
                  f"scenes={len(g_scenes)} quality_ok={g_rep.get('ok')}", flush=True)
            if obj:
                print(f"SCRIPT_PROBE_RAW: provider=gemini chars={len(json.dumps(obj, ensure_ascii=False))} "
                      f"head={_head(json.dumps(obj, ensure_ascii=False))}", flush=True)
            for i, txt in enumerate(g_scenes[:3], 1):
                print(f"SCRIPT_PROBE_SCENE: provider=gemini n={i} text={txt}", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"SCRIPT_PROBE: provider=gemini model=auto status=error:{type(exc).__name__} "
                  f"scenes=0 quality_ok=False detail={str(exc)[:200]}", flush=True)

    ok = [r for r in rows if r[2] == "ok"]
    print(f"SCRIPT_PROBE_SUMMARY: tried={len(rows)} ok={len(ok)} "
          f"providers={','.join(sorted({r[0] for r in ok})) or 'none'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
