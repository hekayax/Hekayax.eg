"""V4.78 (بند ٦٤): بوابة واحدة لكل تنبيهات تليجرام.

العيب المرصود: تقرير الصحة بيتبعت كل ساعة (worker scheduled كل ساعة → check_tokens →
check_system_health)، وتنبيه الحزمة الميتة بيتكرر كل دورة، وتنبيه «بدأ النشر» بيتبعت بـ
timestamp قديم من غير فحص. النتيجة: ٢٠+ رسالة متطابقة في دقيقة عند المستخدم.

القاعدة: أي تنبيه لازم يمر على `should_send_alert(key, window)` بمفتاح ثابت.
"""
import datetime
import time
from pathlib import Path

from core import config
from core import memory as _mem

DEFAULT_WINDOW_SEC = 24 * 3600
_ALERTS_FILE_NAME = "alerts_state.json"


def _state_path() -> Path:
    return Path(config.MEMORY_DIR) / _ALERTS_FILE_NAME


def _load_state() -> dict:
    try:
        data = _mem._read_json(_state_path(), {}, critical=False)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_state(state: dict) -> None:
    try:
        _mem._write_json(_state_path(), state)
    except Exception:  # noqa: BLE001
        pass


def today_key(now_ts: int | None = None) -> str:
    """تاريخ اليوم بتوقيت القاهرة — أساس أي مفتاح يومي."""
    now_val = int(now_ts if now_ts is not None else time.time())
    try:
        return datetime.datetime.fromtimestamp(now_val, config.CAIRO_TZ).date().isoformat()
    except Exception:  # noqa: BLE001
        return datetime.date.fromtimestamp(now_val).isoformat()


def alert_key(*parts) -> str:
    return ":".join(str(p).strip() for p in parts if str(p).strip())


def should_send_alert(key: str, window_sec: int = DEFAULT_WINDOW_SEC, *, now_ts: int | None = None) -> bool:
    """هل نرسل تنبيه بالمفتاح ده دلوقتي؟ بيرجّع False لو اتبعت جوه النافذة، ويسجّل الوقت لو True."""
    now_val = int(now_ts if now_ts is not None else time.time())
    k = str(key or "").strip()
    if not k:
        return True
    state = _load_state()
    last = 0
    try:
        last = int((state.get(k) or 0))
    except Exception:  # noqa: BLE001
        last = 0
    if last and (now_val - last) < int(window_sec):
        print(f"HEALTH_ALERT_DEDUPED: kind={k} date={today_key(now_val)} last={last}", flush=True)
        print(f"ALERT_DEDUPED: key={k} last={last} window={int(window_sec)}", flush=True)
        return False
    state[k] = now_val
    _save_state(state)
    print(f"ALERT_SENT: key={k}", flush=True)
    return True


def reset_alert(key: str) -> None:
    state = _load_state()
    if str(key) in state:
        state.pop(str(key), None)
        _save_state(state)


def reset_all_alerts_for_tests() -> None:
    _save_state({})


def is_stale_attempt(attempt_ts, *, now_ts: int | None = None, max_age_sec: int = 900) -> bool:
    """V4.78 (بند ٦٧): تنبيه «بدأ النشر» بيتبعت بس لو المحاولة حديثة (≤15 دقيقة)."""
    try:
        attempt_val = int(attempt_ts or 0)
    except Exception:  # noqa: BLE001
        return True
    if attempt_val <= 0:
        return False
    now_val = int(now_ts if now_ts is not None else time.time())
    return abs(now_val - attempt_val) > int(max_age_sec)
