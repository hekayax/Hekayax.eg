#!/usr/bin/env python3
"""
بناء قايمة الكلمات العربية المستخدمة في فحص الكلمات (V4.52 بند 3).

بيحمّل قايمة تكرار الكلمات العربية من FrequencyWords (نفس المصدر المرخّص المكتوب في
assets/lexicon/LICENSE_FrequencyWords.txt)، بينقّيها لكلمات عربية خالصة (حروف عربية بس،
حرفين وأكتر، بلا تشكيل/تطويل/أرقام)، وبيكتب أول `--top` كلمة في assets/lexicon/ar_words.txt.

مش بيتنفّذ في التشغيل ولا في GitHub Actions — أداة تطوير بتتنفّذ مرة عند تحديث القايمة:

    python scripts/build_lexicon.py --top 150000 [--source-file ar_full.txt]
"""
from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "assets" / "lexicon" / "ar_words.txt"
SOURCE_URL = "https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/content/2018/ar/ar_full.txt"
PURE_ARABIC_WORD = re.compile(r"[\u0621-\u064A]{2,}")
HEADER = (
    "# HekayaX Arabic word list (word count) — derived from FrequencyWords ar_full, MIT/CC-BY-SA-4.0\n"
    "# source: https://github.com/hermitdave/FrequencyWords (content/2018/ar/ar_full.txt)\n"
    "# regenerate: python scripts/build_lexicon.py --top 150000\n"
)


def build(top: int, source_file: Path | None = None) -> dict:
    if source_file:
        fh = source_file.open("r", encoding="utf-8")
    else:
        print(f"downloading {SOURCE_URL} ...", file=sys.stderr)
        fh = urllib.request.urlopen(SOURCE_URL, timeout=120)  # noqa: S310 (مصدر ثابت معروف)
    kept = 0
    seen = set()
    lines: list[str] = []
    try:
        for i, raw in enumerate(fh):
            if i >= top:
                break
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            line = line.strip()
            parts = line.rsplit(" ", 1)
            if len(parts) != 2 or not parts[1].isdigit():
                continue
            word = parts[0]
            if not PURE_ARABIC_WORD.fullmatch(word) or word in seen:
                continue
            seen.add(word)
            lines.append(f"{word} {int(parts[1])}\n")
            kept += 1
    finally:
        fh.close()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(HEADER + "".join(lines), encoding="utf-8")
    return {"kept": kept, "path": str(OUT_PATH), "bytes": OUT_PATH.stat().st_size}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=150000, help="أول كام سطر من القايمة الأصلية")
    ap.add_argument("--source-file", type=Path, default=None, help="ملف محلي بدل التحميل")
    args = ap.parse_args()
    res = build(args.top, args.source_file)
    print(f"LEXICON_OK kept={res['kept']} bytes={res['bytes']} path={res['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
