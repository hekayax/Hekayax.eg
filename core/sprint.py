"""V4.78 (بند ١٢١): sprint mode — عدد ريلز محدد في اليوم لمدة محددة، ويبدأ تلقائياً بعد أول ريل.

البداية: أول يوم كامل بعد أول ريل اتنشر بنجاح في published.json.
أثناء السباقت: ريلز بس (مفيش بوست/كاروسيل/كارت)، وبعدد محدد في اليوم.
بعد SPRINT_DAYS: رجوع تلقائي للمعدل العادي + سطر SPRINT_MODE_ENDED مرة واحدة.
"""
from __future__ import annotations

import datetime
import json

from pathlib import Path

from core import config as _cfg


def _published_path() -> Path:
    """من config وقت النداء (مش وقت الاستيراد) عشان الاختبارات تعزل الذاكرة."""
    return Path(_cfg.MEMORY_DIR) / "published.json"

REELS_ONLY_FORMATS = ("reel", "episode_zero", "response_episode")


def _records() -> list[dict]:
    try:
        raw = json.loads(_published_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    return raw if isinstance(raw, list) else []


def _date_of(rec: dict) -> datetime.date | None:
    for key in ("published_at", "ts", "at", "timestamp"):
        val = rec.get(key)
        if val is None:
            continue
        try:
            if isinstance(val, (int, float)) or str(val).isdigit():
                # V5.29 (بند ٥١٦): التواريخ بتتحسب بتوقيت القاهرة مش توقيت الـrunner.
                try:
                    return datetime.datetime.fromtimestamp(float(val), tz=_cfg.CAIRO_TZ).date()
                except Exception:  # noqa: BLE001
                    return datetime.datetime.fromtimestamp(float(val)).date()
            return datetime.datetime.fromisoformat(str(val)[:19]).date()
        except Exception:  # noqa: BLE001
            continue
    return None


def first_success_date() -> datetime.date | None:
    """أول يوم فيه نشر ناجح فعلاً (مش محاولة فاشلة)."""
    dates = []
    for rec in _records():
        status = str(rec.get("status") or rec.get("outcome") or "").lower()
        if status and status not in ("published", "success", "ok"):
            continue
        d = _date_of(rec)
        if d:
            dates.append(d)
    return min(dates) if dates else None


def _is_reel(rec: dict) -> bool:
    fmt = str(rec.get("format") or rec.get("content_format") or "").lower()
    return fmt in REELS_ONLY_FORMATS


def reels_on(day: datetime.date) -> int:
    return sum(1 for r in _records() if _date_of(r) == day and _is_reel(r)
               and str(r.get("status") or r.get("outcome") or "published").lower()
               in ("published", "success", "ok"))


def status(today: datetime.date | None = None) -> dict:
    # V5.29 (بند ٥١٦): «النهاردة» بيوم القاهرة، مش يوم الـrunner (UTC).
    today = today or _cfg.now_cairo().date()
    first = first_success_date()
    per_day = int(_cfg.SPRINT_REELS_PER_DAY)
    days = int(_cfg.SPRINT_DAYS)
    if first is None:
        return {"active": False, "ended": False, "reason": "no_publish_yet",
                "reels_today": 0, "per_day": per_day, "days": days, "day_index": 0}
    start = first + datetime.timedelta(days=1)   # أول يوم كامل بعد أول ريل
    if today < start:
        return {"active": False, "ended": False, "reason": "starts_tomorrow",
                "start": start.isoformat(), "reels_today": 0, "per_day": per_day,
                "days": days, "day_index": 0}
    day_index = (today - start).days + 1
    ended = day_index > days
    return {"active": (not ended), "ended": ended, "reason": "active" if not ended else "finished",
            "start": start.isoformat(), "day_index": day_index, "days": days,
            "reels_today": reels_on(today), "per_day": per_day}


_ENDED_PRINTED = {"done": False}


def reset_for_tests() -> None:
    _ENDED_PRINTED["done"] = False


def print_status(st: dict | None = None) -> dict:
    st = st or status()
    if st.get("active"):
        print(f"SPRINT_MODE: active day={st['day_index']}/{st['days']} "
              f"reels_today={st['reels_today']}/{st['per_day']}", flush=True)
    elif st.get("ended"):
        print("SPRINT_MODE: off", flush=True)
        if not _ENDED_PRINTED["done"]:
            _ENDED_PRINTED["done"] = True
            print(f"SPRINT_MODE_ENDED: after {st['days']} days — رجعنا للمعدل الطبيعي", flush=True)
    else:
        print(f"SPRINT_MODE: off ({st.get('reason')})", flush=True)
    return st


def allow_publish(content_format: str, today: datetime.date | None = None) -> tuple[bool, str]:
    """(مسموح؟، السبب). أثناء السباقت: ريلز بس وبالعدد المحدد — idempotent على مستوى اليوم."""
    st = status(today)
    if not st.get("active"):
        return True, "sprint_inactive"
    fmt = str(content_format or "").lower()
    if fmt not in REELS_ONLY_FORMATS:
        print(f"SPRINT_REELS_ONLY: format={fmt} — السباقت بينشر ريلز بس", flush=True)
        return False, "reels_only"
    if int(st["reels_today"]) >= int(st["per_day"]):
        print(f"SPRINT_DAILY_QUOTA: reels_today={st['reels_today']}/{st['per_day']} — مفيش نشر زيادة النهاردة",
              flush=True)
        return False, "daily_quota"
    return True, "ok"

# V5.29: تحقق سلامة البلوب
