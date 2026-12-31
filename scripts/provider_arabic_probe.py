#!/usr/bin/env python3
"""V4.83 (بند ٢٠٠): مقارنة عربي بين مزوّدين LLM — **يدوي بس** (dispatch يدوي، مش جزء من خط النشر).

بياخد نص عربي قصير، بيبعته لكل مزوّد مفتاحه موجود في الـenv، وبيطبع:
النص الخام زي ما رجع + نسبة التشكيل + هل الكلام عن نفس الموضوع + الزمن.
**ممنوع يطبع أي مفتاح** — بيطبع اسم متغير المفتاح و yes/no بس.

    python3 scripts/provider_arabic_probe.py
    python3 scripts/provider_arabic_probe.py --providers nvidia,cloudflare
"""
from __future__ import annotations

import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_PROMPT = (
    "اكتب سطرين عربيين فقط عن رجل وقف عند باب المحكمة يسأل عن حقه، "
    "بأسلوب قصصي هادئ. من غير مقدمة ولا شرح."
)
# كلمات الموضوع — لو واحدة منهم ظهرت يبقى الموديل رد في الموضوع
TOPIC_WORDS = ("المحكمة", "المحكمه", "حق", "باب", "رجل", "قاض")


def _providers() -> list[dict]:
    from core import config as cfg

    out = []
    for entry in cfg.LLM_OPENAI_COMPATIBLE_PROVIDERS:
        key_env = str(entry.get("api_key_env") or "")
        if not key_env:
            ready = True
        else:
            ready = bool(str(os.environ.get(key_env, "")).strip())
            for extra in entry.get("extra_env") or []:
                ready = ready and bool(str(os.environ.get(extra, "")).strip())
        out.append({"name": entry["name"], "models": list(entry.get("models") or []),
                    "key_env": key_env, "ready": ready})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", default="", help="أسماء مفصولة بفاصلة (افتراضي: كل اللي مفتاحه موجود)")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT)
    ap.add_argument("--max-models", type=int, default=1, help="كام موديل لكل مزوّد")
    args = ap.parse_args()

    from core import brain
    from core.audio_studio import compute_arabic_diacritics_ratio

    wanted = {p.strip() for p in args.providers.split(",") if p.strip()}
    rows = []
    print(f"PROBE_PROMPT_CHARS: {len(args.prompt)}")
    for prov in _providers():
        if wanted and prov["name"] not in wanted:
            continue
        print(f"PROBE_PROVIDER_READY: name={prov['name']} key={prov['key_env'] or 'no-key-needed'} "
              f"ready={'yes' if prov['ready'] else 'no'}", flush=True)
        if not prov["ready"]:
            rows.append((prov["name"], "", "skipped:no-key", 0.0, 0.0, ""))
            continue
        for model in prov["models"][: max(1, args.max_models)]:
            entry = dict(brain.provider_registry_entry(prov["name"]) or {})
            entry["models"] = [model]
            t0 = time.monotonic()
            try:
                raw = brain._call_openai_compatible(entry, args.prompt, temperature=0.4, deadline_mono=None)
                # النداء بيرجّع str في المسار العادي، وبيرجّع (نص, سبب) أو dict في مسارات تانية.
                if isinstance(raw, tuple):
                    raw = raw[0] if raw else ""
                if isinstance(raw, dict):
                    raw = raw.get("text") or raw.get("content") or ""
                text = str(raw or "").strip()
                status = "ok" if text else "empty"
            except Exception as exc:  # noqa: BLE001 - البروب بيقيس، مش بيفشل التشغيل
                text, status = "", f"error:{type(exc).__name__}"
            elapsed = round(time.monotonic() - t0, 1)
            ratio = round(compute_arabic_diacritics_ratio(text), 2) if text else 0.0
            on_topic = any(w in text for w in TOPIC_WORDS)
            rows.append((prov["name"], model, status, elapsed, ratio, text))
            print(f"PROBE_RESULT: provider={prov['name']} model={model} status={status} "
                  f"elapsed={elapsed}s diacritics={ratio} on_topic={on_topic} chars={len(text)}", flush=True)
            if text:
                print("PROBE_TEXT_START", flush=True)
                print(text, flush=True)
                print("PROBE_TEXT_END", flush=True)

    ok = [r for r in rows if r[2] == "ok"]
    print(f"PROBE_SUMMARY: tried={len(rows)} ok={len(ok)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
