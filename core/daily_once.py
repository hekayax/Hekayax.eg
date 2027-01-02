"""V5.29 (بند ٥٠٤): حرّاس «مرة واحدة في اليوم القاهري».

الكرون بقى كل ساعة والقرار جوه الكود بـ`now_cairo` (زي المحرك الرئيسي). عشان الكرون
الساعي ميعملش تكرار، كل مهمة يومية بتسجّل إنها اشتغلت النهاردة بالتاريخ القاهري، وأي
تشغيل تاني في نفس اليوم بيرجع `skipped_already_done` بلا إشعار وبلا snapshot جديد.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from core import config as _cfg


def _state_path() -> Path:
    try:
        return Path(_cfg.MEMORY_DIR) / "daily_once.json"
    except Exception:  # noqa: BLE001
        return Path("memory") / "daily_once.json"


def _read() -> dict:
    try:
        p = _state_path()
        if not p.exists():
            return {}
        data = json.loads(p.read_text(encoding="utf-8") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write(data: dict) -> None:
    try:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


def cairo_today() -> str:
    return _cfg.now_cairo().date().isoformat()


def already_done(task: str, *, day: str | None = None, window: str = "") -> bool:
    """هل المهمة اتعملت النهاردة (أو النافذة دي بالتحديد)؟"""
    day = str(day or cairo_today())
    key = f"{task}:{window}" if window else str(task)
    data = _read()
    entry = data.get(key) or {}
    return str(entry.get("day") or "") == day


def mark_done(task: str, *, day: str | None = None, window: str = "", note: str = "") -> dict:
    day = str(day or cairo_today())
    key = f"{task}:{window}" if window else str(task)
    data = _read()
    entry = {"day": day, "window": window, "ts": int(time.time()), "note": str(note or "")[:200]}
    data[key] = entry
    # الاحتفاظ بآخر ٦٠ مفتاح بس
    if len(data) > 60:
        ordered = sorted(data.items(), key=lambda kv: int((kv[1] or {}).get("ts") or 0), reverse=True)
        data = dict(ordered[:60])
    _write(data)
    return entry


def once_per_day(task: str, *, day: str | None = None, window: str = "") -> tuple[bool, str]:
    """بيرجّع (لازم تشتغل؟, السبب). بيسجّل «اتعملت» لو لازم تشتغل."""
    day_v = str(day or cairo_today())
    if already_done(task, day=day_v, window=window):
        return False, "skipped_already_done"
    mark_done(task, day=day_v, window=window)
    return True, "first_run_today"
