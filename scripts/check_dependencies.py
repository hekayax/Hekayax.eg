#!/usr/bin/env python3
"""
V4.62 (بند 11): فحص اعتماديات أسبوعي — يقول إيه اللي طلع له إصدار أحدث، وإيه اللي وقف دعمه.

بيقرأ requirements.txt ويقارن كل حزمة بأحدث إصدار على PyPI (من /pypi/<name>/json).
بيرجّع exit code 0 دايمًا في وضع الفحص (التقرير هو المخرَج)، و2 لو الملف نفسه تالف.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REQ_LINE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*(?:==\s*([^\s#]+))?\s*(?:#.*)?$")


def parse_requirements(text: str) -> list[dict]:
    out: list[dict] = []
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = REQ_LINE.match(line)
        if not m:
            continue
        out.append({"name": m.group(1), "pinned": (m.group(2) or "").strip()})
    return out


def _version_tuple(v: str) -> tuple:
    parts = re.findall(r"\d+", str(v or ""))
    return tuple(int(p) for p in parts) if parts else (0,)


def compare_versions(pinned: str, latest: str) -> str:
    """'same' | 'outdated' | 'ahead' — ومقارنة رقمية مش نصية (0.10 > 0.9)."""
    if not pinned:
        return "unpinned"
    a, b = _version_tuple(pinned), _version_tuple(latest)
    if a == b:
        return "same"
    return "outdated" if a < b else "ahead"


def fetch_latest(name: str, *, timeout: float = 12.0) -> dict:
    """أحدث إصدار + علامات وقف الدعم من PyPI. أي فشل شبكة بيرجّع {'error': ...} بدل ما يرمي."""
    try:
        import requests

        r = requests.get(f"https://pypi.org/pypi/{name}/json", timeout=timeout)
        if r.status_code != 200:
            return {"error": f"HTTP {r.status_code}"}
        info = (r.json() or {}).get("info") or {}
        return {
            "latest": str(info.get("version") or ""),
            "yanked": bool(info.get("yanked")),
            "requires_python": str(info.get("requires_python") or ""),
            "summary": str(info.get("summary") or "")[:120],
        }
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}


def build_report(requirements_path: Path, *, fetch=fetch_latest) -> dict:
    text = requirements_path.read_text(encoding="utf-8")
    rows = []
    for dep in parse_requirements(text):
        info = fetch(dep["name"])
        state = compare_versions(dep["pinned"], info.get("latest", "")) if "error" not in info else "unknown"
        rows.append({
            "name": dep["name"],
            "pinned": dep["pinned"],
            "latest": info.get("latest", ""),
            "state": state,
            "yanked": bool(info.get("yanked")),
            "error": info.get("error", ""),
        })
    outdated = [r for r in rows if r["state"] == "outdated"]
    ahead = [r for r in rows if r["state"] == "ahead"]
    problems = [r for r in rows if r["yanked"]]
    return {"ok": not outdated and not problems, "rows": rows, "outdated": outdated,
            "ahead": ahead, "yanked": problems}


def format_report(rep: dict) -> str:
    lines = ["📦 فحص الاعتماديات الأسبوعي:"]
    if rep["ok"]:
        lines.append("✅ كل الحزم على أحدث إصدار (أو محدّثة يدوياً لأحدث من المتاح في الفهرس).")
    for r in rep.get("outdated") or []:
        lines.append(f"⬆️ {r['name']}: عندنا {r['pinned']} — الأحدث {r['latest']}")
    for r in rep.get("yanked") or []:
        lines.append(f"🚨 {r['name']} {r['pinned']}: الإصدار مسحوب (yanked) من PyPI — لازم تحديث فوراً")
    for r in rep.get("ahead") or []:
        lines.append(f"ℹ️ {r['name']}: المثبّت {r['pinned']} أحدث من المتاح في الفهرس ({r['latest']})")
    unknown = [r for r in rep.get("rows") or [] if r.get("state") == "unknown"]
    if unknown:
        lines.append("⚠️ تعذّر فحص: " + ", ".join(f"{r['name']} ({r['error']})" for r in unknown))
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--requirements", default=str(Path(__file__).resolve().parent.parent / "requirements.txt"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    path = Path(args.requirements)
    if not path.exists():
        print(f"requirements.txt not found at {path}")
        return 2
    rep = build_report(path)
    print(json.dumps(rep, ensure_ascii=False, indent=2) if args.json else format_report(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
