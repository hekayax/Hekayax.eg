"""V5.29 (طلب المالك): كاتم تكرار لرسائل البوت.

القاعدة اللي طلبها عبدالله: أي رسالة من نفس النوع لنفس الحزمة متتكررش. أول رسالة
بتتبعت، اللي بعدها بيتجمّع في عدّاد، ورسالة واحدة مجمّعة بتتبعت بعد ساعة لو الحالة
لسه مستمرة (أو أول ما الحالة تتغيّر).

**ممنوع الكتم** لرسائل الفشل النهائي والرسائل اللي محتاجة قرار منه — دي بتتبعت دايمًا
(`FINAL_KINDS`). الكاتم للرسائل المعلوماتية/العابرة بس.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from core import config as _cfg

# أنواع ممنوع كتمها أبداً (فشل نهائي / قرار مطلوب)
FINAL_KINDS = frozenset({
    "final_failure", "needs_decision", "publish_failed", "package_failed",
    "kill_switch", "approval_required", "token_rejected",
})

DIGEST_AFTER_SEC = 3600


def _path() -> Path:
    try:
        return Path(_cfg.MEMORY_DIR) / "message_gate.json"
    except Exception:  # noqa: BLE001
        return Path("memory") / "message_gate.json"


def _read() -> dict:
    try:
        p = _path()
        if not p.exists():
            return {}
        data = json.loads(p.read_text(encoding="utf-8") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write(data: dict) -> None:
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


def allow(kind: str, pkg_id: str = "", *, now_ts: int | None = None,
          digest_after_sec: int = DIGEST_AFTER_SEC) -> tuple:
    """هل نبعت الرسالة دي دلوقتي؟ بيرجّع (send: bool, info: dict).

    info فيه `repeat_count` (كام مرة اتكررت من غير ما تتبعت) و`digest` (True لو دي
    الرسالة المجمّعة بعد ساعة).
    """
    kind_v = str(kind or "info")
    pid = str(pkg_id or "")
    if kind_v in FINAL_KINDS:
        return True, {"repeat_count": 0, "digest": False, "final": True}
    now = int(now_ts or time.time())
    key = f"{kind_v}:{pid}"
    data = _read()
    entry = data.get(key) or {}
    last_sent = int(entry.get("last_sent") or 0)
    repeats = int(entry.get("repeats") or 0)
    if not last_sent:
        data[key] = {"last_sent": now, "repeats": 0, "first_at": now}
        _write(data)
        return True, {"repeat_count": 0, "digest": False}
    if (now - last_sent) >= int(digest_after_sec):
        # الحالة لسه مستمرة بعد ساعة ⇒ رسالة واحدة مجمّعة بعدد التكرارات
        data[key] = {"last_sent": now, "repeats": 0, "first_at": entry.get("first_at") or now}
        _write(data)
        return True, {"repeat_count": repeats, "digest": True}
    data[key] = {"last_sent": last_sent, "repeats": repeats + 1,
                 "first_at": entry.get("first_at") or now}
    _write(data)
    print(f"MESSAGE_THROTTLED: kind={kind_v} pkg={pid or '-'} repeats={repeats + 1}", flush=True)
    return False, {"repeat_count": repeats + 1, "digest": False}


def reset(kind: str = "", pkg_id: str = "") -> None:
    """تصفير العدّاد (لما الحالة تتغيّر: نجاح بعد فشل، إلخ)."""
    data = _read()
    if not kind and not pkg_id:
        _write({})
        return
    key = f"{kind}:{pkg_id}"
    if key in data:
        data.pop(key, None)
        _write(data)
