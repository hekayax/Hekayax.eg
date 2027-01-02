from email.utils import parsedate_to_datetime
import requests
import shutil
import math
import hashlib
import contextlib
import datetime
import gzip
import json
import os
import random
import re
import tempfile
import time
import uuid
import zlib
from pathlib import Path

import core.config as _cfgmod

try:
    import fcntl
except ImportError:
    fcntl = None

from core.config import (
    ANALYTICS_HISTORY_FILE,
    AUDIT_LOG_ARCHIVE_APPEND_MIN_BYTES,
    AUDIT_LOG_ARCHIVE_APPEND_MIN_ENTRIES,
    AUDIT_LOG_ARCHIVE_FILE,
    AUDIT_LOG_ARCHIVE_MAX_ENTRIES,
    AUDIT_LOG_FILE,
    AUDIT_LOG_KEEP_ENTRIES,
    AUDIT_LOG_MAX_BYTES,
    AUDIT_LOG_MAX_ENTRIES,
    CAIRO_SLOT_GRACE_MIN,
    DAILY_SLOTS_SCHEDULE,
    EMBEDDING_DIM,
    EMBEDDINGS_STORE_FILE,
    EVERGREEN_FILE,
    FIRST_POSTS_APPROVAL_GATE,
    GEMINI_API_KEY,
    GEMINI_EMBEDDING_MODEL,
    HOOK_BANK_FILE,
    IDEA_ARCHIVE_INDEX_FILE,
    IDEA_REGISTRY_FILE,
    HOOK_STYLES,
    HTTP_POST,
    IG_QUOTA_CACHE_FILE,
    INCLUDE_FYP_HASHTAG,
    LAST_BATCH_MARKER,
    LAST_BUILD_REPORT_FILE,
    LEGACY_PILLAR_MAP,
    MAX_DAILY_POSTS,
    MAX_PUBLISH_DEFER_CYCLES,
    MAX_PUBLISH_RETRY_CYCLES,
    PUBLISH_RETRY_BASE_SEC,
    PUBLISH_RETRY_MAX_SEC,
    MEMORY_DIR,
    MONTHLY_HARVEST_DAYS,
    MULTIPLIER_MIN_REEL_GAP,
    OCCASIONS_FILE,
    PAUSED_FLAG_FILE,
    PILLARS,
    PUBLISH_INFLIGHT_FILE,
    PENDING_VOICE_REELS_FILE,
    VOICE_LABELS_AR,
    VOICE_ROTATION_IDS,
    VOICE_ROTATION_STATE_FILE,
    PUBLISHED_CORRUPT_LOCK_FILE,
    PUBLISHED_ACTIVE_CAP,
    PUBLISHED_ARCHIVE_FILE,
    PUBLISHED_FILE,
    QUEUE_DIR,
    REEL_DURATION_MODE,
    RETRY_QUEUE_FILE,
    GENERATION_RETRY_FILE,
    RETRY_QUEUE_MAX_AGE_HOURS,
    RETRY_QUEUE_MAX_ENTRIES,
    FAILED_TOPICS_FILE,
    FAILED_TOPIC_COOLDOWN_DAYS,
    GENERATION_RETRY_BACKOFF_SEC,
    REVENUE_FILE,
    SCHEDULE_STATE_FILE,
    SEASON_NAMES,
    SEMANTIC_DUP_HIGH,
    SEMANTIC_DUP_LOW,
    VOICE_HOLD_MAX_HOURS,
    VOICE_RETRY_BACKOFF_MAX_MIN,
    VOICE_RETRY_BACKOFF_MIN,
    TTS_PROBE_CACHE_SEC,
    TTS_PROBE_FILE,
    TTS_PROBE_HOST,
    TTS_PROBE_TIMEOUT_SEC,
    SERIES_PART_OVERDUE_DAYS,
    SERIES_STATE_FILE,
    STATE_LOCK_FILE,
    STRATEGY_70_20_10_DEFINITION,
    STRATEGY_FILE,
    USED_CLIPS_FILE,
    now_cairo,
    redact_secrets,
    today_cairo,
)


@contextlib.contextmanager
def _state_lock(lock_path: Path | None = None):
    lp = lock_path or STATE_LOCK_FILE
    lp.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    with open(lp, "a+", encoding="utf-8") as lfh:
        fcntl.flock(lfh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lfh.fileno(), fcntl.LOCK_UN)


_PROCESS_CLOCK_ANCHOR_WALL = time.time()
_PROCESS_CLOCK_ANCHOR_MONO = time.monotonic()
_SERVER_CLOCK_OFFSET_SEC: float | None = None
_HTTP_DATE_PROBE_DONE: bool = False
_HTTP_DATE_PROBE_RESULT_TS: float | None = None
LOCK_FUTURE_SKEW_TOLERANCE_SEC = 300  # 5 دقائق تسامح لانحراف الساعة في أقفال النشر
MAX_PUBLISHED_FUTURE_BOUND_SEC = 365 * 86400  # حد أقصى معقول (سنة من الآن) لرفض القيم العبثية دون تعطيل رصد رجوع الساعة
CLOCK_FORWARD_JUMP_THRESHOLD_SEC = 6 * 3600
HTTP_DATE_JUMP_THRESHOLD_SEC = 2 * 3600
OFFLINE_HISTORY_JUMP_THRESHOLD_SEC = 7 * 86400
MAX_SERVER_CLOCK_OFFSET_SEC = 7 * 86400  # سقف إزاحة الخادم المقبولة (±7 أيام — V4.29)
HTTP_DATE_OLDER_THAN_HIST_MARGIN_SEC = 600  # هامش 10 دقائق لرفض Date أقدم من أحدث published_at (V4.29)
CLOCK_PROBE_URL = "https://graph.facebook.com"
_LAST_DAILY_LIMIT_DETAIL: dict = {
    "count": 0,
    "wall_count": 0,
    "safe_count": 0,
    "clock_guard_triggered": False,
    "blocked_by_clock_guard": False,
    "jump_hours": 0.0,
    "source": "wall",
    "reason": "",
}


def get_last_daily_limit_detail() -> dict:
    return dict(_LAST_DAILY_LIMIT_DETAIL)


FUTURE_HISTORY_ROW_MARGIN_SEC = 600  # هامش 10 دقائق لتجاهل الصفوف المستقبلية في حساب max_hist_ts (V4.30)


def _compute_safe_max_hist_ts(hist: list[dict], now_wall: float | None = None) -> int:
    """
    يحسب أحدث `published_at` صالح من سجل المنشورات متجاهلاً أي صف تاريخه أكبر من `now + 10 دقائق`
    مع تسجيل تحذير `clock_history_future_row` حتى لا يُعمي صف مستقبلي واحد فحص `HTTP Date` (V4.30).
    """
    now_ref = float(now_wall) if now_wall is not None else float(time.time())
    cutoff_future = now_ref + FUTURE_HISTORY_ROW_MARGIN_SEC
    max_ts = 0
    for it in hist:
        if not isinstance(it, dict):
            continue
        ts = int(it.get("published_at") or 0)
        if ts <= 0:
            continue
        if float(ts) > cutoff_future:
            pid = str(it.get("pkg_id") or "?")
            log_warning(
                "memory",
                "clock_history_future_row",
                f"تم تجاهل صف بتاريخ مستقبلي في حساب max_hist_ts (pkg_id={pid}, published_at={ts}, now={int(now_ref)}, ahead_sec={int(ts - now_ref)})",
            )
            continue
        if ts > max_ts:
            max_ts = ts
    return max_ts


def _get_latest_published_ts_safe(now_wall: float | None = None) -> int:
    try:
        if PUBLISHED_FILE.exists():
            raw = json.loads(PUBLISHED_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return _compute_safe_max_hist_ts(raw, now_wall=now_wall)
    except Exception:
        pass
    return 0


def _validate_server_clock_ts(server_ts: float, now_wall: float, max_hist_ts: int) -> tuple[bool, str]:
    """
    يتحقق من معقولية ترويسة/إزاحة HTTP Date قبل اعتمادها (V4.29):
      1. يرفض أي Date أقدم من أحدث published_at بهامش 10 دقائق (مستحيل إذا كانت الساعة سليمة).
      2. يرفض أي إزاحة قيمتها المطلقة أكبر من 7 أيام (|server_ts - now_wall| > 7d).
    """
    offset_sec = float(server_ts) - float(now_wall)
    if abs(offset_sec) > MAX_SERVER_CLOCK_OFFSET_SEC:
        return (
            False,
            f"offset_exceeds_7d (offset_sec={int(offset_sec)}, server_ts={int(server_ts)}, local_ts={int(now_wall)})",
        )
    if max_hist_ts > 0 and float(server_ts) < float(max_hist_ts - HTTP_DATE_OLDER_THAN_HIST_MARGIN_SEC):
        return (
            False,
            f"date_older_than_latest_published (server_ts={int(server_ts)} < max_hist_ts={max_hist_ts} - {HTTP_DATE_OLDER_THAN_HIST_MARGIN_SEC}, offset_sec={int(offset_sec)})",
        )
    return True, "OK"


def _get_machine_boot_id() -> str:
    try:
        bp = Path("/proc/sys/kernel/random/boot_id")
        if bp.exists():
            return bp.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def _clock_anchor_path() -> Path:
    return PUBLISHED_FILE.with_name(".clock_anchor.json")


def _save_persisted_clock_anchor(*, wall_ts: int | None = None, server_utc_ts: float | None = None):
    """يحفظ مرجع ساعة متين يعيش بين العمليات (wall_ts + monotonic + boot_id + server_utc_ts) لرصد قفزات الساعة عبر العمليات (V4.26)."""
    try:
        ap = _clock_anchor_path()
        cur = {}
        if ap.exists():
            try:
                loaded = json.loads(ap.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cur = loaded
            except Exception:
                cur = {}
        now_m = float(time.monotonic())
        bid = _get_machine_boot_id()
        eff_wall = int(wall_ts) if wall_ts is not None else int(time.time())
        prev_w = int(cur.get("wall_ts") or 0)
        prev_m = float(cur.get("mono_ts") or 0.0)
        prev_b = str(cur.get("boot_id") or "")
        same_prev_boot = (not bid and not prev_b) or (bid == prev_b and bool(bid))
        is_forward_jump_write = (
            prev_w > 0
            and same_prev_boot
            and now_m >= prev_m
            and eff_wall > int(prev_w + (now_m - prev_m)) + CLOCK_FORWARD_JUMP_THRESHOLD_SEC
        )
        if wall_ts is not None:
            if not is_forward_jump_write:
                cur["wall_ts"] = eff_wall
                cur["mono_ts"] = now_m
                cur["boot_id"] = bid
        elif "wall_ts" not in cur:
            cur["wall_ts"] = eff_wall
            cur["mono_ts"] = now_m
            cur["boot_id"] = bid
        if server_utc_ts is not None and float(server_utc_ts) > 1577836800:
            cur["server_utc_ts"] = int(server_utc_ts)
            cur["server_mono_ts"] = now_m
            cur["server_boot_id"] = bid
        atomic_write_text(ap, json.dumps(cur, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _load_persisted_clock_anchor() -> dict:
    try:
        ap = _clock_anchor_path()
        if ap.exists():
            data = json.loads(ap.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def update_server_clock_hint(server_utc_ts: float):
    """يسجّل إزاحة الساعة مقابل توقيت خادم خارجي موثوق (HTTP Date) بعد التحقق من سقف ±7 أيام وعدم قدمه عن أحدث نشر (V4.29)."""
    global _SERVER_CLOCK_OFFSET_SEC
    try:
        s_ts = float(server_utc_ts)
        if s_ts <= 1577836800:  # >= 2020-01-01
            return
        now_w = float(time.time())
        max_h = _get_latest_published_ts_safe(now_wall=now_w)
        ok_v, rej_rsn = _validate_server_clock_ts(s_ts, now_w, max_h)
        if not ok_v:
            log_warning("memory", "http_date_clock_probe_rejected", f"تم رفض HTTP Date: {rej_rsn}")
            return
        _SERVER_CLOCK_OFFSET_SEC = s_ts - now_w
        _save_persisted_clock_anchor(server_utc_ts=s_ts)
    except Exception:
        pass


def reset_clock_guard(*, reason: str = "manual_resume") -> dict:
    """
    مسار تصفير صريح لمرجع الساعة المتجمّد (يُستدعى من `--mode resume` — V4.28):
      - يحذف `memory/.clock_anchor.json` ويعيد ضبط مراجع الساعة في الذاكرة.
      - يسجّل `clock_guard_reset_hist_ts` (آخر `published_at` موجود حالياً) داخل `strategy.json`
        ليمنح مخرجاً موثّقاً ودائماً من قفل مرجع `published.json` الأوفلاين (> 7 أيام) حتى النشر الجديد التالي.
    """
    global _PROCESS_CLOCK_ANCHOR_WALL, _PROCESS_CLOCK_ANCHOR_MONO
    global _SERVER_CLOCK_OFFSET_SEC, _HTTP_DATE_PROBE_DONE, _HTTP_DATE_PROBE_RESULT_TS

    ap = _clock_anchor_path()
    anchor_removed = ap.exists()
    ap.unlink(missing_ok=True)

    now_w = time.time()
    _PROCESS_CLOCK_ANCHOR_WALL = now_w
    _PROCESS_CLOCK_ANCHOR_MONO = time.monotonic()
    _SERVER_CLOCK_OFFSET_SEC = None
    _HTTP_DATE_PROBE_DONE = False
    _HTTP_DATE_PROBE_RESULT_TS = None

    ack_hist_ts = 0
    try:
        if PUBLISHED_FILE.exists():
            raw_hist = json.loads(PUBLISHED_FILE.read_text(encoding="utf-8"))
            if isinstance(raw_hist, list):
                ack_hist_ts = max(
                    (int(it.get("published_at") or 0) for it in raw_hist if isinstance(it, dict)),
                    default=0,
                )
    except Exception:
        ack_hist_ts = 0

    try:
        st = load_strategy()
        st["clock_guard_reset_hist_ts"] = ack_hist_ts
        st["clock_guard_reset_at"] = int(now_w)
        save_strategy(st)
    except Exception:
        pass

    append_audit_log({
        "action": "reset_clock_guard",
        "reason": str(reason or "manual_resume"),
        "anchor_removed": bool(anchor_removed),
        "ack_hist_ts": ack_hist_ts,
    })
    return {"anchor_removed": bool(anchor_removed), "ack_hist_ts": ack_hist_ts, "reset_at": int(now_w)}


def should_probe_server_clock_for_gap() -> bool:
    """
    يحدد ما إذا كان يجب إجراء فحص `HTTP Date` خفيف قبل قرار سقف الـ24 ساعة (V4.30):
      - يُفعَّل عند وجود أي فجوة أكبر من 6 ساعات (بلا سقف أعلى) عن آخر `published_at` صالح (بعد تجاهل الصفوف المستقبلية `> now + 10m`)
        دون مرجع `.clock_anchor.json` صالح لنفس الإقلاع ودون نتيجة فحص سابقة في هذه العملية (ودون إقرار سابق بنفس `max_hist_ts` عبر `--mode resume`).
    """
    if _HTTP_DATE_PROBE_DONE or _SERVER_CLOCK_OFFSET_SEC is not None:
        return False
    hist = load_published_history()
    if not hist:
        return False
    max_hist_ts = _compute_safe_max_hist_ts(hist, now_wall=float(time.time()))
    if max_hist_ts <= 0:
        return False
    try:
        reset_ack_ts = int((load_strategy() or {}).get("clock_guard_reset_hist_ts") or 0)
    except Exception:
        reset_ack_ts = 0
    if max_hist_ts <= reset_ack_ts:
        return False

    now_mono = float(time.monotonic())
    cur_boot_id = _get_machine_boot_id()
    persisted = _load_persisted_clock_anchor()
    if persisted:
        a_wall = int(persisted.get("wall_ts") or 0)
        a_mono = float(persisted.get("mono_ts") or 0.0)
        a_boot = str(persisted.get("boot_id") or "")
        same_boot = (not cur_boot_id and not a_boot) or (cur_boot_id == a_boot and bool(cur_boot_id))
        if a_wall > 0 and same_boot and now_mono >= a_mono:
            return False

    gap = int(time.time()) - max_hist_ts
    return gap > CLOCK_FORWARD_JUMP_THRESHOLD_SEC


def fetch_raw_server_clock_utc(
    url: str = CLOCK_PROBE_URL,
    *,
    timeout: float = 5.0,
) -> tuple[float | None, str, str]:
    """
    طلب HTTP HEAD واحد بمهلة قصيرة (<= 5s) وبلا إعادة محاولة لقراءة ترويسة `Date` الخام (V4.29).
    يعيد `(srv_ts, raw_date_hdr, err_reason)`.
    """
    eff_timeout = min(5.0, max(0.5, float(timeout)))
    try:
        resp = requests.head(url, timeout=eff_timeout, allow_redirects=False)
        hdrs = getattr(resp, "headers", None)
        date_hdr = (hdrs.get("Date") or hdrs.get("date")) if (hdrs and hasattr(hdrs, "get")) else None
        if not date_hdr:
            return None, "", f"ترويسة HTTP Date غير موجودة في رد فحص الساعة ({url})"
        raw_hdr_s = str(date_hdr)
        dt = parsedate_to_datetime(raw_hdr_s)
        if dt is None:
            return None, raw_hdr_s, f"تعذر تحليل ترويسة HTTP Date ({raw_hdr_s!r})"
        srv_ts = float(dt.timestamp())
        if srv_ts <= 1577836800:
            return None, raw_hdr_s, f"قيمة HTTP Date خارج النطاق المنطقي ({raw_hdr_s!r})"
        return srv_ts, raw_hdr_s, ""
    except Exception as exc:
        return None, "", f"تعذر إتمام فحص HTTP Date الخفيف ({type(exc).__name__}: {str(exc)[:120]})"


def probe_server_clock_once(
    url: str = CLOCK_PROBE_URL,
    *,
    timeout: float = 5.0,
    force: bool = False,
) -> float | None:
    """
    طلب HTTP HEAD خفيف لمرة واحدة في العملية لقراءة ترويسة `Date` قبل قرار سقف الـ24 ساعة (V4.29):
      - مهلة قصيرة (<= 5 ثوانٍ)، محاولة واحدة بلا أي إعادة محاولة (`requests.head` مباشرةً).
      - يرفض أي `Date` أقدم من أحدث `published_at` بهامش 10 دقائق أو بإزاحة `|offset| > 7 أيام` ويسجّل `http_date_clock_probe_rejected` (fail-open).
      - النتيجة تُخزّن في الذاكرة لبقية عمر العملية فلا يُكرَّر الطلب مع كل نداء نشر حتى `reset_clock_guard()`.
    """
    global _HTTP_DATE_PROBE_DONE, _HTTP_DATE_PROBE_RESULT_TS, _SERVER_CLOCK_OFFSET_SEC
    if _HTTP_DATE_PROBE_DONE and not force:
        return _HTTP_DATE_PROBE_RESULT_TS

    _HTTP_DATE_PROBE_DONE = True
    srv_ts, raw_hdr_s, err_rsn = fetch_raw_server_clock_utc(url=url, timeout=timeout)
    if srv_ts is None:
        _HTTP_DATE_PROBE_RESULT_TS = None
        log_warning(
            "memory",
            "http_date_clock_probe_failed",
            f"{err_rsn} — سيستمر التشغيل بالسلوك الحالي.",
        )
        return None

    now_w = float(time.time())
    max_h = _get_latest_published_ts_safe(now_wall=now_w)
    ok_v, rej_rsn = _validate_server_clock_ts(srv_ts, now_w, max_h)
    if not ok_v:
        _HTTP_DATE_PROBE_RESULT_TS = None
        log_warning(
            "memory",
            "http_date_clock_probe_rejected",
            f"تم رفض ترويسة HTTP Date ({rej_rsn}, raw_header={raw_hdr_s!r}) — سيستمر التشغيل بالساعة المحلية (fail-open).",
        )
        return None

    _HTTP_DATE_PROBE_RESULT_TS = srv_ts
    _SERVER_CLOCK_OFFSET_SEC = srv_ts - now_w
    _save_persisted_clock_anchor(server_utc_ts=srv_ts)
    return srv_ts


def cleanup_orphan_tmp_files(dirs: tuple[Path, ...] | None = None, *, min_age_sec: int = 0) -> int:
    """ينظّف ملفات .tmp اليتيمة (مثل ما يتركه SIGKILL) في memory/ وqueue/ قبل الحفظ أو الرفع (V4.25)."""
    removed = 0
    now_s = time.time()
    targets = dirs if dirs is not None else (MEMORY_DIR, QUEUE_DIR)
    for d in targets:
        if not d or not d.exists():
            continue
        for p in d.glob("*.tmp"):
            if not p.is_file():
                continue
            try:
                if min_age_sec > 0 and (now_s - p.stat().st_mtime) < min_age_sec:
                    continue
                p.unlink(missing_ok=True)
                removed += 1
            except Exception:
                pass
    return removed


def atomic_write_text(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _write_json(path: Path, data, *, compact: bool = False):
    if compact:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    else:
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text)


def _quarantine_corrupt_file(path: Path) -> Path | None:
    if not path.exists():
        return None
    quarantine = path.with_name(f"{path.name}.corrupt.{int(time.time())}.{uuid.uuid4().hex[:4]}")
    try:
        os.replace(str(path), str(quarantine))
        return quarantine
    except Exception:
        return None


def _notify_corrupt_queue_package(pkg_name: str, q_name: str):
    # V4.50 (بند 3): نفس مسار التنبيه الموحّد — سجل محلي في وضع الاختبار.
    dispatch_owner_alert(
        f"⚠️ تنبيه: تم رصد حزمة تالفة في الطابور ({pkg_name}) وعزلها في {q_name}. "
        f"راجع الحزمة أو أعد توليد المنشور.",
        silent=False,
        source="corrupt_queue_package",
    )


# ==================== V4.46 (بند 4): تدوير audit_log بلا فقد السجل المهم ====================
# أهم ما في السجل: النشر، الفشل، القرارات، التأجيلات، حدود الحصة، النسخ الاحتياطي/الاسترجاع،
# القاطع/الإيقاف، التنبيهات، تلف الملفات. أي إجراء فيه واحد من الوسوم دي بيتحفظ في الأرشيف المضغوط.
AUDIT_IMPORTANT_ACTION_TOKENS = (
    "publish", "fail", "error", "decision", "reject", "defer", "quota", "restore", "backup",
    "pause", "resume", "kill", "corrupt", "security", "token", "warning", "reel_attempt",
    "manual_approval", "health_check", "rotate", "voice_fallback", "memory_footprint",
)


def _audit_entry_is_important(entry: dict) -> bool:
    """V4.46 (بند 4): هل القيد ده من السجل المهم اللي ممنوع يضيع عند التدوير؟"""
    if not isinstance(entry, dict):
        return False
    action = str(entry.get("action") or "").strip().lower()
    if not action:
        return False
    return any(tok in action for tok in AUDIT_IMPORTANT_ACTION_TOKENS)


def _audit_entries_size_bytes(items: list[dict]) -> int:
    try:
        return len(json.dumps(items, ensure_ascii=False).encode("utf-8"))
    except Exception:
        return 0


def _read_audit_archive_entries() -> list[dict]:
    """قراءة أرشيف audit_log المضغوط (JSONL/gzip) — تلف الأرشيف مايكسرش أي حاجة، بيرجّع اللي اتقرأ."""
    if not AUDIT_LOG_ARCHIVE_FILE.exists():
        return []
    out: list[dict] = []
    try:
        with gzip.open(AUDIT_LOG_ARCHIVE_FILE, "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    out.append(obj)
    except Exception as exc:
        # ممنوع log_warning هنا: أي قيد جديد جوه التدوير معناه استدعاء append_audit_log من جديد.
        print(f"[memory] WARNING: read_audit_archive: {redact_secrets(str(exc))[:200]}")
    return out


def _audit_archive_index_path() -> Path:
    """V4.47 (بند 4): فهرس صغير جنب الأرشيف (عدد القيود + الحجم) عشان الإضافة ماتقرأش الأرشيف كله."""
    return AUDIT_LOG_ARCHIVE_FILE.with_name(AUDIT_LOG_ARCHIVE_FILE.name + ".index.json")


def _read_audit_archive_index() -> dict:
    """قراءة فهرس الأرشيف — أي تلف أو غياب بيرجّع {} (بلا رمي، بلا قيد في السجل)."""
    try:
        p = _audit_archive_index_path()
        if not p.exists():
            return {}
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_audit_archive_index(entries: int, size_bytes: int, *, clean: bool) -> None:
    """
    كتابة فهرس الأرشيف بعد كل تعديل — الفشل هنا مش قاتل (بيتحوّل لقراءة كاملة بعدها).
    `clean=True` معناها إن الملف مكتوب بالكامل بكتابة الكود نفسه (كتابة كاملة أو إضافة عضو gzip).
    `clean=False` معناها إن العدد اتحسب بقراءة كاملة بعد ما الفهرس مابقاش مطابق (تعديل خارجي/تلف)،
    وساعتها مسار الإضافة ممنوع يستخدم الملف لحد ما إعادة كتابة كاملة تنظّفه.
    """
    try:
        _write_json(
            _audit_archive_index_path(),
            {
                "file": AUDIT_LOG_ARCHIVE_FILE.name,
                "entries": int(entries),
                "bytes": int(size_bytes),
                "clean": bool(clean),
                "updated_ts": int(time.time()),
            },
            compact=True,
        )
    except Exception:
        pass


def _audit_archive_structure_ok() -> bool:
    """
    V4.47 (بند 4): فحص بنيوي — كل بايت في الأرشيف جوه أعضاء gzip مكتملة؟
    شرط مسار الإضافة (append): لو فيه عضو مقصوص أو بايتات زيادة بعد آخر عضو، الإضافة ممنوعة
    (عضو جديد بعد بايتات زيادة مش هيوصله قارئ) والكتابة الكاملة هي اللي بتنضّف الملف.
    """
    try:
        raw = AUDIT_LOG_ARCHIVE_FILE.read_bytes()
    except Exception:
        return False
    rest = raw
    try:
        while rest:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            d.decompress(rest)
            if not d.eof:
                return False
            rest = d.unused_data
            if rest and len(rest) < 2:
                return False
    except Exception:
        return False
    return True


def get_audit_archive_stats() -> dict:
    """
    V4.47 (بند 3+4): عدد قيود الأرشيف المضغوط وحجمه.
    - لو الفهرس موجود وحجمه المسجّل مطابق للحجم الفعلي، العدد بيتاخد من الفهرس بلا قراءة كاملة
      (index_trusted=True)، وده شرط مسار الإضافة append.
    - غير كده بيتقرا الأرشيف كله مرة واحدة ويتكتب الفهرس من جديد (index_trusted=False).
    """
    if not AUDIT_LOG_ARCHIVE_FILE.exists():
        return {"exists": False, "entries": 0, "bytes": 0, "size_kb": 0.0, "index_trusted": False}
    try:
        size = int(AUDIT_LOG_ARCHIVE_FILE.stat().st_size)
    except Exception:
        size = 0
    idx = _read_audit_archive_index()
    try:
        idx_entries = int(idx.get("entries")) if idx else -1
        idx_bytes = int(idx.get("bytes")) if idx else -1
    except Exception:
        idx_entries, idx_bytes = -1, -1
    if idx_entries >= 0 and idx_bytes == size and bool(idx.get("clean")):
        return {"exists": True, "entries": idx_entries, "bytes": size, "size_kb": round(size / 1024.0, 1), "index_trusted": True}
    entries = len(_read_audit_archive_entries())
    clean = _audit_archive_structure_ok()
    _write_audit_archive_index(entries, size, clean=clean)
    return {"exists": True, "entries": entries, "bytes": size, "size_kb": round(size / 1024.0, 1), "index_trusted": clean}


def _write_audit_archive_full(entries: list[dict]) -> None:
    """إعادة كتابة الأرشيف كله كعضو gzip واحد (كتابة ذرية) — المسار القديم، وبيستخدم عند القص/أول كتابة."""
    tmp_path = AUDIT_LOG_ARCHIVE_FILE.with_name(AUDIT_LOG_ARCHIVE_FILE.name + ".tmp")
    with gzip.open(tmp_path, "wt", encoding="utf-8") as fh:
        for ent in entries:
            fh.write(json.dumps(ent, ensure_ascii=False) + "\n")
    os.replace(tmp_path, AUDIT_LOG_ARCHIVE_FILE)
    try:
        _write_audit_archive_index(len(entries), int(AUDIT_LOG_ARCHIVE_FILE.stat().st_size), clean=True)
    except Exception:
        pass


def _append_audit_archive_member(entries: list[dict], prev_entries: int) -> None:
    """
    V4.47 (بند 4): إضافة عضو gzip جديد في آخر الأرشيف بدل إعادة كتابة الملف كله.
    الصيغة تفضل gzip JSONL: كل عضو فيه سطور JSON، و`gzip.open(..., "rt")` بيقرا كل الأعضاء بالترتيب
    زي ملف واحد — فمفيش قارئ حالي بيتكسر.
    """
    payload = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries).encode("utf-8")
    AUDIT_LOG_ARCHIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(AUDIT_LOG_ARCHIVE_FILE, "ab") as raw_fh:
        with gzip.GzipFile(fileobj=raw_fh, mode="wb", mtime=0) as gz:
            gz.write(payload)
        raw_fh.flush()
        os.fsync(raw_fh.fileno())
    try:
        _write_audit_archive_index(int(prev_entries) + len(entries), int(AUDIT_LOG_ARCHIVE_FILE.stat().st_size), clean=True)
    except Exception:
        pass


def _append_audit_archive(entries: list[dict]) -> int:
    """
    إضافة القيود المهمة للأرشيف المضغوط (gzip JSONL، بسقف عدد). بترجع عدد اللي اتضاف.
    V4.47 (بند 4): لو الأرشيف كبر عن AUDIT_LOG_ARCHIVE_APPEND_MIN_ENTRIES أو ..._MIN_BYTES، الإضافة
    بتبقى append لعضو gzip جديد (بلا قراءة/إعادة كتابة الأرشيف كله). القص عند تجاوز السقف العددي
    لسه إعادة كتابة كاملة ذرية. لو الفهرس مش مطابق لحجم الملف (تعديل خارجي/تلف) بنرجع للمسار الكامل.
    """
    new_entries = [e for e in entries if isinstance(e, dict)]
    if not new_entries:
        return 0
    cap = max(1, int(AUDIT_LOG_ARCHIVE_MAX_ENTRIES))
    try:
        AUDIT_LOG_ARCHIVE_FILE.parent.mkdir(parents=True, exist_ok=True)
        stats = get_audit_archive_stats()
        count = int(stats.get("entries") or 0)
        size = int(stats.get("bytes") or 0)
        big_enough = (
            count >= int(AUDIT_LOG_ARCHIVE_APPEND_MIN_ENTRIES)
            or size >= int(AUDIT_LOG_ARCHIVE_APPEND_MIN_BYTES)
        )
        if bool(stats.get("index_trusted")) and big_enough and (count + len(new_entries) <= cap):
            _append_audit_archive_member(new_entries, count)
            return len(new_entries)
        combined = (_read_audit_archive_entries() + new_entries)[-cap:]
        _write_audit_archive_full(combined)
    except Exception as exc:
        print(f"[memory] WARNING: append_audit_archive: {redact_secrets(str(exc))[:200]}")
        return 0
    return len(new_entries)


def rotate_audit_log_entries(items: list[dict]) -> tuple[list[dict], dict]:
    """
    V4.46 (بند 4): تدوير سجل التدقيق.
    - الملف الحالي بيفضل تحت سقف عدد الصفوف (AUDIT_LOG_MAX_ENTRIES) وسقف الحجم (AUDIT_LOG_MAX_BYTES).
    - الفايض: القيود المهمة (نشر/فشل/قرارات/تأجيل/حصة/نسخ احتياطي/إيقاف/تنبيهات) بتتنقل لأرشيف gzip،
      وغير المهم بيتقصّ (مع عدّاد في قيد التدوير نفسه).
    - التدوير بيحصل دفعة واحدة (بينزل للملف لـAUDIT_LOG_KEEP_ENTRIES) عشان مفيش قراءة/كتابة أرشيف كل قيد.
    """
    stats = {"rotated": False, "kept": len(items), "archived": 0, "dropped_unimportant": 0}
    if not isinstance(items, list) or not items:
        return items, stats
    max_entries = max(1, int(AUDIT_LOG_MAX_ENTRIES))
    keep_target = max(1, min(int(AUDIT_LOG_KEEP_ENTRIES), max_entries))
    max_bytes = max(1024, int(AUDIT_LOG_MAX_BYTES))
    over_entries = len(items) > max_entries
    over_size = _audit_entries_size_bytes(items) > max_bytes
    if not (over_entries or over_size):
        return items, stats

    kept = list(items[-keep_target:])
    overflow = list(items[:-keep_target])
    # لو الحجم لسه فوق السقف: ننقل الأقدم من اللي فاضل (بنسيب آخر 50 قيد على الأقل في الملف الحالي).
    while len(kept) > 50 and _audit_entries_size_bytes(kept) > max_bytes:
        overflow.append(kept.pop(0))
    important = [e for e in overflow if _audit_entry_is_important(e)]
    archived = _append_audit_archive(important)
    stats = {
        "rotated": True,
        "kept": len(kept),
        "archived": int(archived),
        "dropped_unimportant": int(len(overflow) - len(important)),
    }
    kept.append({
        "action": "audit_log_rotated",
        "kept_entries": len(kept),
        "archived_entries": int(archived),
        "dropped_unimportant": stats["dropped_unimportant"],
        "archive_file": AUDIT_LOG_ARCHIVE_FILE.name,
        "max_entries": max_entries,
        "max_bytes": max_bytes,
        "ts": int(time.time()),
    })
    return kept, stats


def load_audit_archive_entries(limit: int = 200) -> list[dict]:
    """قراءة آخر قيود الأرشيف المضغوط (للتشخيص فقط — القراء الحاليين بيفضلوا على audit_log.json زي ما هما)."""
    items = _read_audit_archive_entries()
    return items[-max(1, int(limit)):]


# ==================== V4.46 (بند 2+5): حالة كاش فحص حصة إنستجرام ====================
def load_ig_quota_cache() -> dict:
    """ملف حالة كاش فحص حصة إنستجرام (نتيجة ناجحة بدون تأجيل + وقت آخر قيد فشل). قراءة غير قاتلة."""
    data = _read_json(IG_QUOTA_CACHE_FILE, {}, critical=False)
    return data if isinstance(data, dict) else {}


def save_ig_quota_cache(state: dict) -> bool:
    try:
        _write_json(IG_QUOTA_CACHE_FILE, state if isinstance(state, dict) else {}, compact=True)
        return True
    except Exception as exc:
        print(f"[memory] WARNING: save_ig_quota_cache: {redact_secrets(str(exc))[:200]}")
        return False


def append_audit_log(entry: dict):
    with _state_lock(AUDIT_LOG_FILE.with_suffix(".lock")):
        AUDIT_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        items: list[dict] = []
        if AUDIT_LOG_FILE.exists():
            try:
                raw = json.loads(AUDIT_LOG_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    items = raw
                else:
                    raise ValueError("audit_log.json root is not a JSON list")
            except Exception as exc:
                q_path = _quarantine_corrupt_file(AUDIT_LOG_FILE)
                q_name = q_path.name if q_path else "unknown"
                warn_msg = f"Corrupt audit_log.json quarantined to {q_name}: {redact_secrets(str(exc))[:200]}"
                print(f"[memory] WARNING: {warn_msg}")
                items = [{
                    "action": "warning",
                    "component": "memory",
                    "context": "corrupt_audit_log_quarantined",
                    "quarantine_file": q_name,
                    "error": warn_msg,
                    "ts": int(time.time()),
                }]

        safe_entry = json.loads(redact_secrets(json.dumps(entry, ensure_ascii=False)))
        safe_entry["ts"] = int(time.time())
        items.append(safe_entry)
        # V4.46 (بند 4): بدل القص الأعمى على 500 قيد، تدوير بيحفظ المهم في أرشيف gzip.
        kept, _rot_stats = rotate_audit_log_entries(items)
        _write_json(AUDIT_LOG_FILE, kept, compact=True)


def log_warning(component: str, context: str, err: Exception | str):
    msg = redact_secrets(str(err))
    print(f"[{component}] {context}: {msg}")
    try:
        append_audit_log({"action": "warning", "component": component, "context": context, "error": msg[:400]})
    except Exception:
        pass


def _trip_published_corrupt_lock(reason: str):
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_text(PUBLISHED_CORRUPT_LOCK_FILE, f"{reason}\n")
    set_system_paused(True, reason)


def clear_published_corrupt_lock():
    PUBLISHED_CORRUPT_LOCK_FILE.unlink(missing_ok=True)


def _read_json(path: Path, fallback, *, critical: bool = False):
    if not path.exists():
        return fallback
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except PermissionError as exc:
        msg = f"تعذر قراءة الملف الحرج {path.name} بسبب الصلاحيات (PermissionError) — تم إيقاف النشر لمنع التكرار."
        log_warning("memory", msg, exc)
        if critical:
            if path.resolve() in (PUBLISHED_FILE.resolve(), PUBLISH_INFLIGHT_FILE.resolve()):
                _trip_published_corrupt_lock(msg)
            raise RuntimeError(msg) from exc
        return fallback
    except Exception as exc:
        q_path = _quarantine_corrupt_file(path)
        q_name = q_path.name if q_path else "unknown"
        msg = (
            f"ملف الحالة الحرج {path.name} تالف وتم عزله في {q_name}. "
            f"أُوقف النشر تلقائياً (Kill Switch + lock) — استرجعه عبر restore_backup لمنع التكرار."
        )
        log_warning("memory", f"Corrupt JSON detected in {path.name} (quarantined to {q_name})", exc)
        if critical:
            if path.resolve() in (PUBLISHED_FILE.resolve(), PUBLISH_INFLIGHT_FILE.resolve()):
                _trip_published_corrupt_lock(msg)
            raise RuntimeError(msg) from exc
        return fallback


def is_system_paused() -> tuple[bool, str]:
    if PUBLISHED_CORRUPT_LOCK_FILE.exists():
        reason = PUBLISHED_CORRUPT_LOCK_FILE.read_text(encoding="utf-8").strip() or "published.json معزول بسبب تلف"
        return True, reason
    if not PAUSED_FLAG_FILE.exists():
        return False, ""
    reason = PAUSED_FLAG_FILE.read_text(encoding="utf-8").strip() or "تم الإيقاف مؤقتاً من لوحة التحكم"
    return True, reason


def set_system_paused(paused: bool, reason: str = ""):
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    if paused:
        atomic_write_text(PAUSED_FLAG_FILE, (reason or f"Paused at {int(time.time())}") + "\n")
    else:
        PAUSED_FLAG_FILE.unlink(missing_ok=True)


def normalize_pillar_key(pillar: str) -> str:
    p = (pillar or "").strip().lower()
    if p in PILLARS:
        return p
    return LEGACY_PILLAR_MAP.get(p, "story_moral")


def default_strategy() -> dict:
    return {
        "version": 4,
        "updated_at": int(time.time()),
        "definition_70_20_10": STRATEGY_70_20_10_DEFINITION,
        "last_theme": "ivory",
        "last_reel_duration_variant": "standard",
        "last_fyp_variant": False,
        "recommended_prime_hour_cairo": None,
        "semantic_thresholds": {
            "high": SEMANTIC_DUP_HIGH,
            "low": SEMANTIC_DUP_LOW,
            "calibrated": False,
            "calibrated_on_posts": 0,
            "calibrated_at": "",
            "model": GEMINI_EMBEDDING_MODEL,
            "dim": EMBEDDING_DIM,
        },
        "consecutive_transient_failures": {"ig": 0, "fb": 0},
        "consecutive_llm_failures": 0,
        "pillar_weights": {
            "wisdom": 0.18,
            "facts": 0.17,
            "geography": 0.15,
            "history": 0.16,
            "society": 0.17,
            "story_moral": 0.17,
        },
        "hook_weights": {"paradox": 0.30, "question": 0.30, "hidden_rule": 0.20, "real_scene": 0.20},
        "experimental_angles": [
            "الحكمة التي أخطأت: إعادة نظر محترمة في نصيحة مشهورة يرددها الناس خطأً مع دليلها",
            "خريطة غيّرت التاريخ: ظاهرة جغرافية صنعت قراراً مصيرياً لأمة كاملة",
            "واقعة تاريخية موثّقة من التراث العربي أو العالمي بدرس عملي معاصر",
            "مفارقة اجتماعية ونفسية موثّقة تفسر سلوكاً يومياً يمر به الجميع",
            "معلومة علمية أو اقتصادية موثّقة بمصدرها وتطبيقها المباشر في حياتك",
        ],
        "multiplier_queue": [],
        "living_archive_due": False,
        "weekly_notes": "بداية التأسيس.",
    }


def load_strategy() -> dict:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    st = _read_json(STRATEGY_FILE, None, critical=False)
    if not isinstance(st, dict) or "pillar_weights" not in st:
        st = default_strategy()
        save_strategy(st)
    if not isinstance(st.get("consecutive_transient_failures"), dict):
        st["consecutive_transient_failures"] = {"ig": 0, "fb": 0}
    st.setdefault("consecutive_llm_failures", 0)
    st.setdefault("recommended_prime_hour_cairo", None)
    if not isinstance(st.get("semantic_thresholds"), dict):
        st["semantic_thresholds"] = {
            "high": SEMANTIC_DUP_HIGH, "low": SEMANTIC_DUP_LOW,
            "calibrated": False, "calibrated_on_posts": 0, "calibrated_at": "",
            "model": GEMINI_EMBEDDING_MODEL, "dim": EMBEDDING_DIM,
        }
    pw = st.get("pillar_weights") or {}
    if not all(k in pw for k in PILLARS):
        merged = {k: 0.0 for k in PILLARS}
        for old_k, val in pw.items():
            nk = normalize_pillar_key(old_k)
            merged[nk] += float(val or 0.0)
        for k in PILLARS:
            if merged[k] <= 0.0:
                merged[k] = 0.16
        tot = sum(merged.values()) or 1.0
        st["pillar_weights"] = {k: round(v / tot, 3) for k, v in merged.items()}
        save_strategy(st)
    return st


def save_strategy(strategy: dict):
    strategy["updated_at"] = int(time.time())
    _write_json(STRATEGY_FILE, strategy)


def next_editorial_theme(preferred: str = "auto") -> str:
    pref = (preferred or "auto").strip().lower()
    st = load_strategy()
    chosen = pref if pref in ("navy", "ivory") else ("navy" if st.get("last_theme", "ivory") == "ivory" else "ivory")
    st["last_theme"] = chosen
    save_strategy(st)
    return chosen


def pick_pillar_and_hook(strategy: dict, preferred_format: str = "reel") -> tuple[str, str, str, str]:
    p_weights = strategy.get("pillar_weights", {})
    valid_pillars = [k for k in PILLARS if k in p_weights] or list(PILLARS.keys())
    weights = [max(0.05, float(p_weights.get(k, 1.0 / len(valid_pillars)))) for k in valid_pillars]
    pillar = random.choices(valid_pillars, weights=weights, k=1)[0]

    h_weights = strategy.get("hook_weights", {})
    h_vals = [max(0.05, float(h_weights.get(k, 0.25))) for k in HOOK_STYLES]
    hook = random.choices(HOOK_STYLES, weights=h_vals, k=1)[0]

    roll = random.random()
    exp_hint = ""
    if roll < 0.10:
        angles = strategy.get("experimental_angles") or []
        exp_hint = random.choice(angles) if angles else ""
        bucket = "experiment_10"
    elif roll < 0.30:
        bucket = "engagement_20"
    else:
        bucket = "value_70"

    return pillar, hook, bucket, exp_hint


def peek_multiplier_idea(target_format: str) -> dict | None:
    if target_format not in ("carousel", "card", "story_photo"):
        return None
    st = load_strategy()
    for item in (st.get("multiplier_queue") or []):
        if item.get("target_format") in (target_format, "any"):
            return dict(item)
    return None


def consume_multiplier_idea(source_pkg: str) -> bool:
    if not source_pkg:
        return False
    st = load_strategy()
    q = st.get("multiplier_queue") or []
    new_q = [x for x in q if x.get("source_pkg") != source_pkg]
    if len(new_q) != len(q):
        st["multiplier_queue"] = new_q
        save_strategy(st)
        return True
    return False


def pop_multiplier_idea(target_format: str) -> dict | None:
    picked = peek_multiplier_idea(target_format)
    if picked and picked.get("source_pkg"):
        consume_multiplier_idea(picked["source_pkg"])
    return picked


DEFAULT_ARCS = [
    {"name": "الهيبة والوعي الاجتماعي", "pillar": "society"},
    {"name": "خرائط صنعت المصير", "pillar": "geography"},
    {"name": "دروس من التاريخ", "pillar": "history"},
    {"name": "حقائق ومعلومات موثّقة", "pillar": "facts"},
    {"name": "مواقف تغيّر الحياة", "pillar": "story_moral"},
    {"name": "حكم من التراث", "pillar": "wisdom"},
]


def load_series_state() -> dict:
    st = _read_json(SERIES_STATE_FILE, None, critical=False)
    if not isinstance(st, dict) or "episode_number" not in st:
        st = {
            "season_number": 1,
            "season_name": SEASON_NAMES[0],
            "episode_number": 0,
            "reserved_episode_number": 0,
            "recycled_episodes": [],
            "reserved_packages": {},
            "total_published_ever": 0,
            "last_archive_at_count": 0,
            "last_closing_question": "",
            "last_reel_title": "",
            "arcs": DEFAULT_ARCS,
        }
        _write_json(SERIES_STATE_FILE, st)
    st.setdefault("reserved_episode_number", st.get("episode_number", 0))
    st.setdefault("recycled_episodes", [])
    if not isinstance(st.get("reserved_packages"), dict):
        st["reserved_packages"] = {}
    st.setdefault("total_published_ever", 0)
    st.setdefault("last_archive_at_count", 0)
    # V4.49 (بند 2): حصاد الشهر بقى شهري بالتاريخ (مش كل 30 منشور).
    st.setdefault("last_archive_at_ts", 0)
    # V4.49 (بند 9): حالة السلسلة المحفوظة اللي تربط الأجزاء وتمنع نسيان جزء مستحق.
    if not isinstance(st.get("series_parts"), dict):
        st["series_parts"] = {}
    st.setdefault("series_parts_log", [])
    return st


def is_first_posts_approval_required() -> tuple[bool, int]:
    st = load_series_state()
    published_count = max(int(st.get("total_published_ever") or 0), len(load_published_history()))
    return published_count < FIRST_POSTS_APPROVAL_GATE, published_count


def peek_next_episode_context() -> dict:
    st = load_series_state()
    recycled = sorted({int(x) for x in (st.get("recycled_episodes") or []) if int(x) > 0})
    next_ep = recycled[0] if recycled else (max(int(st.get("episode_number", 0)), int(st.get("reserved_episode_number", 0))) + 1)
    season_num = ((next_ep - 1) // 30) + 1
    season_name = SEASON_NAMES[(season_num - 1) % len(SEASON_NAMES)]
    arcs = st.get("arcs") or DEFAULT_ARCS
    current_arc = arcs[((next_ep - 1) // 5) % len(arcs)]
    return {
        "episode_number": next_ep,
        "season_number": season_num,
        "season_name": season_name,
        "episode_in_season": ((next_ep - 1) % 30) + 1,
        "arc_name": current_arc["name"],
        "arc_pillar": normalize_pillar_key(current_arc["pillar"]),
        "arc_episode": ((next_ep - 1) % 5) + 1,
        "prev_closing_question": st.get("last_closing_question", ""),
        "is_pattern_break": (next_ep % 10 == 0),
    }


def reserve_next_episode_context(pkg_id: str = "") -> dict:
    with _state_lock(SERIES_STATE_FILE.with_suffix(".lock")):
        st = load_series_state()
        recycled = sorted({int(x) for x in (st.get("recycled_episodes") or []) if int(x) > 0})
        if recycled:
            next_ep = recycled.pop(0)
            st["recycled_episodes"] = recycled
        else:
            base = max(int(st.get("episode_number", 0)), int(st.get("reserved_episode_number", 0)))
            next_ep = base + 1
            st["reserved_episode_number"] = next_ep

        if pkg_id:
            rmap = st.get("reserved_packages") or {}
            rmap[pkg_id] = next_ep
            if len(rmap) > 200:
                for old_k in list(rmap.keys())[:-200]:
                    rmap.pop(old_k, None)
            st["reserved_packages"] = rmap

        season_num = ((next_ep - 1) // 30) + 1
        season_name = SEASON_NAMES[(season_num - 1) % len(SEASON_NAMES)]
        arcs = st.get("arcs") or DEFAULT_ARCS
        current_arc = arcs[((next_ep - 1) // 5) % len(arcs)]

        st["season_number"] = season_num
        st["season_name"] = season_name
        _write_json(SERIES_STATE_FILE, st)

        return {
            "episode_number": next_ep,
            "season_number": season_num,
            "season_name": season_name,
            "episode_in_season": ((next_ep - 1) % 30) + 1,
            "arc_name": current_arc["name"],
            "arc_pillar": normalize_pillar_key(current_arc["pillar"]),
            "arc_episode": ((next_ep - 1) % 5) + 1,
            "prev_closing_question": st.get("last_closing_question", ""),
            "is_pattern_break": (next_ep % 10 == 0),
        }


def release_episode_number(episode_number: int, pkg_id: str = "") -> bool:
    with _state_lock(SERIES_STATE_FILE.with_suffix(".lock")):
        ep = int(episode_number or 0)
        st = load_series_state()
        rmap = st.get("reserved_packages") or {}
        modified = False
        if pkg_id and pkg_id in rmap:
            if ep <= 0:
                ep = int(rmap.get(pkg_id) or 0)
            rmap.pop(pkg_id, None)
            st["reserved_packages"] = rmap
            modified = True

        if ep <= 0:
            if modified:
                _write_json(SERIES_STATE_FILE, st)
            return False

        published_ep = int(st.get("episode_number", 0))
        reserved_ep = int(st.get("reserved_episode_number", 0))
        if ep <= published_ep or ep > reserved_ep:
            if modified:
                _write_json(SERIES_STATE_FILE, st)
            return False

        recycled_set = {int(x) for x in (st.get("recycled_episodes") or []) if published_ep < int(x) <= reserved_ep}
        recycled_set.add(ep)

        while reserved_ep > published_ep and reserved_ep in recycled_set:
            recycled_set.remove(reserved_ep)
            reserved_ep -= 1

        st["reserved_episode_number"] = reserved_ep
        st["recycled_episodes"] = sorted(recycled_set)
        _write_json(SERIES_STATE_FILE, st)
        return True


def advance_series_state(episode_number: int, title: str, closing_question: str, pkg_id: str = ""):
    with _state_lock(SERIES_STATE_FILE.with_suffix(".lock")):
        st = load_series_state()
        if episode_number > 0:
            st["episode_number"] = max(int(st.get("episode_number", 0)), int(episode_number))
            st["reserved_episode_number"] = max(int(st.get("reserved_episode_number", 0)), st["episode_number"])
            season_num = ((st["episode_number"] - 1) // 30) + 1
            st["season_number"] = season_num
            st["season_name"] = SEASON_NAMES[(season_num - 1) % len(SEASON_NAMES)]
        if pkg_id:
            rmap = st.get("reserved_packages") or {}
            rmap.pop(pkg_id, None)
            st["reserved_packages"] = rmap
        st["last_reel_title"] = title
        st["last_closing_question"] = closing_question
        _write_json(SERIES_STATE_FILE, st)


def increment_total_published_and_check_archive() -> bool:
    """V4.49 (بند 2): «حصاد الشهر» بيستحق كل 30 يوماً فعلياً (بالتاريخ) مش كل 30 منشور."""
    with _state_lock(SERIES_STATE_FILE.with_suffix(".lock")):
        st = load_series_state()
        tot = int(st.get("total_published_ever", 0)) + 1
        st["total_published_ever"] = tot
        now_ts = int(time.time())
        last_ts = int(st.get("last_archive_at_ts") or 0)
        if last_ts <= 0:
            # ترحيل آمن من العدّاد القديم: آخر حصاد كان عند عدد المنشورات المسجّل.
            last_count = int(st.get("last_archive_at_count") or 0)
            if last_count > 0:
                for it in load_published_history():
                    if int(it.get("publish_index") or 0) == last_count:
                        last_ts = int(it.get("published_at") or 0)
                        break
            if last_ts <= 0:
                last_ts = now_ts  # أول تشغيل: العدّاد يبدأ من الآن
            st["last_archive_at_ts"] = last_ts
        due = (now_ts - last_ts) >= MONTHLY_HARVEST_DAYS * 86400
        _write_json(SERIES_STATE_FILE, st)
    if due:
        strat = load_strategy()
        strat["living_archive_due"] = True
        save_strategy(strat)
    return due


def mark_living_archive_completed():
    with _state_lock(SERIES_STATE_FILE.with_suffix(".lock")):
        st = load_series_state()
        st["last_archive_at_count"] = int(st.get("total_published_ever", 0))
        st["last_archive_at_ts"] = int(time.time())
        _write_json(SERIES_STATE_FILE, st)
    strat = load_strategy()
    strat["living_archive_due"] = False
    save_strategy(strat)


def load_hook_bank() -> dict:
    bank = _read_json(HOOK_BANK_FILE, None, critical=False)
    if not isinstance(bank, dict) or "seed_hooks" not in bank:
        bank = {
            "seed_hooks": [
                "لماذا يحترم الناس الصامت أكثر؟",
                "ثلاث كلمات تكشف معدن الشخص في دقيقة",
                "ممر مائي واحد غيّر خريطة التجارة العالمية",
                "معلومة تاريخية موثّقة قلبت فهم الناس لقرن كامل",
                "كيف ترد على الإهانة دون أن ترفع صوتك؟",
                "الفرق الخفي بين الطيبة وضعف الحدود",
                "حكمة عربية عمرها ألف عام.. ولماذا تصدق اليوم",
                "سؤال واحد يفرز الصديق الحقيقي من العابر",
            ],
            "learned_top_hooks": [],
            "recent_winning_hooks": [],
        }
        _write_json(HOOK_BANK_FILE, bank)
    return bank


# V4.62 (بند 17): أداء الخطافات من التحليلات — عشان اختيار الخطاف الجديد يتحيّز للنمط اللي جاب وصول.
def record_hook_reach(hook_text: str, reach: float) -> dict:
    """تسجيل وصول حقيقي لخطاف (EMA) — الخطاف هو النص الفائز المحفوظ في البنك."""
    key = str(hook_text or "").strip()
    if not key:
        return {}
    bank = load_hook_bank()
    perf = bank.get("hook_reach")
    if not isinstance(perf, dict):
        perf = {}
    rec = perf.get(key) or {"samples": 0, "avg_reach": 0.0}
    samples = int(rec.get("samples") or 0)
    prev = float(rec.get("avg_reach") or 0.0)
    avg = float(reach) if samples <= 0 else round(0.7 * prev + 0.3 * float(reach), 2)
    perf[key] = {"samples": samples + 1, "avg_reach": avg, "ts": int(time.time())}
    bank["hook_reach"] = perf
    _write_json(HOOK_BANK_FILE, bank)
    return perf[key]


def hook_reach_map() -> dict:
    bank = load_hook_bank()
    perf = bank.get("hook_reach")
    return perf if isinstance(perf, dict) else {}


def add_learned_hook(title: str, score: float):
    if not title:
        return
    bank = load_hook_bank()
    learned = bank.get("learned_top_hooks") or []
    if not any(x.get("title") == title for x in learned):
        learned.append({"title": title, "score": score, "ts": int(time.time())})
        learned.sort(key=lambda x: float(x.get("score") or 0), reverse=True)
        bank["learned_top_hooks"] = learned[:25]
        _write_json(HOOK_BANK_FILE, bank)


def save_scored_hooks_to_bank(scored_hooks: list[dict], episode_title: str = ""):
    if not scored_hooks:
        return
    bank = load_hook_bank()
    stored = bank.get("scored_candidates")
    if not isinstance(stored, list):
        stored = []
    recent_winners = bank.get("recent_winning_hooks")
    if not isinstance(recent_winners, list):
        recent_winners = []

    now = int(time.time())
    winner = scored_hooks[0]
    w_txt = str(winner.get("hook") or "").strip()
    if w_txt:
        recent_winners.append({
            "hook": w_txt,
            "score": int(winner.get("score") or 0),
            "title": (episode_title or "")[:80],
            "date": today_cairo().isoformat(),
            "ts": now,
        })
        bank["recent_winning_hooks"] = recent_winners[-5:]

    for item in scored_hooks[:3]:
        h_txt = str(item.get("hook") or "").strip()
        if not h_txt or any(x.get("hook") == h_txt for x in stored):
            continue
        stored.append({
            "hook": h_txt,
            "score": int(item.get("score") or 0),
            "breakdown": item.get("breakdown") or {},
            "title": (episode_title or "")[:80],
            "ts": now,
        })
    stored.sort(key=lambda x: (int(x.get("score") or 0), int(x.get("ts") or 0)), reverse=True)
    bank["scored_candidates"] = stored[:60]
    _write_json(HOOK_BANK_FILE, bank)


def get_recent_winning_hooks(limit: int = 5) -> list[dict]:
    bank = load_hook_bank()
    items = bank.get("recent_winning_hooks")
    return items[-limit:] if isinstance(items, list) else []


# ==================== V4.63 (بند ٣): مخزن المتجهات بإصدار 2 — فضاءات منفصلة ====================
# المشكلة القديمة: كل المتجهات في dict واحد بمفتاح pkg_id، فأي تغيير في الموديل/الأبعاد بيخلي
# المقارنة بين متجهات من فضاءين مختلفين (تشابه بلا معنى). الحل: مفتاح الفضاء = provider:model:dim،
# وكل فضاء له سجلاته وعتباته، والمقارنة بتتم جوّه فضاء الفكرة الجديدة بس.
EMBEDDING_STORE_VERSION = 2


def embedding_space_key(model: str, dim: int) -> str:
    """مفتاح الفضاء: provider:model:dim — المزوّد من اسم الموديل (gemini هو الوحيد للمتجهات حالياً)."""
    m = str(model or GEMINI_EMBEDDING_MODEL).strip() or GEMINI_EMBEDDING_MODEL
    provider = "gemini" if ("gemini" in m.lower() or m.lower().startswith("text-embedding")) else m.split("-")[0]
    return f"{provider}:{m}:{int(dim)}"


def current_embedding_space_key() -> str:
    return embedding_space_key(GEMINI_EMBEDDING_MODEL, EMBEDDING_DIM)


def _new_space(model: str, dim: int) -> dict:
    return {"model": str(model or GEMINI_EMBEDDING_MODEL), "dim": int(dim), "records": {}, "updated_at": int(time.time())}


LEXICAL_BRIDGE_MIN_RATIO = 88.0


def _lexical_bridge_ratio(title_a: str, concept_a: str, title_b: str, concept_b: str) -> float:
    """V4.63 (بند ٣): تشابه لفظي على العنوان+المفهوم — rapidfuzz token_set_ratio، وبلا rapidfuzz difflib."""
    a = f"{title_a} {concept_a}".strip()
    b = f"{title_b} {concept_b}".strip()
    if not a or not b:
        return 0.0
    try:
        from rapidfuzz import fuzz

        return float(fuzz.token_set_ratio(a, b))
    except Exception:
        from difflib import SequenceMatcher

        return float(SequenceMatcher(None, a, b).ratio() * 100.0)


def normalize_embeddings_store(raw: dict | None) -> dict:
    """يحوّل أي صيغة (قديمة مسطّحة أو v2) لمخزن v2 {version, spaces}. دالة نقية بلا كتابة."""
    if not isinstance(raw, dict) or not raw:
        return {"version": EMBEDDING_STORE_VERSION, "spaces": {}}
    if int(raw.get("version") or 0) == EMBEDDING_STORE_VERSION and isinstance(raw.get("spaces"), dict):
        spaces: dict[str, dict] = {}
        for key, sp in (raw.get("spaces") or {}).items():
            if not isinstance(sp, dict):
                continue
            recs = sp.get("records") if isinstance(sp.get("records"), dict) else {}
            model = str(sp.get("model") or "")
            try:
                dim = int(sp.get("dim") or 0)
            except Exception:
                dim = 0
            if not model or dim <= 0:
                model, dim = GEMINI_EMBEDDING_MODEL, EMBEDDING_DIM
            out_key = str(key) or embedding_space_key(model, dim)
            spaces[out_key] = {
                "model": model,
                "dim": dim,
                "records": {str(k): v for k, v in recs.items() if isinstance(v, dict)},
                "updated_at": int(sp.get("updated_at") or 0),
                "thresholds": sp.get("thresholds") if isinstance(sp.get("thresholds"), dict) else {},
            }
        return {"version": EMBEDDING_STORE_VERSION, "spaces": spaces}
    # صيغة قديمة مسطّحة: pkg_id -> {vector, model, dim, ...}
    spaces = {}
    for pid, rec in raw.items():
        if not isinstance(rec, dict) or not isinstance(rec.get("vector"), list):
            continue
        model = str(rec.get("model") or GEMINI_EMBEDDING_MODEL)
        try:
            dim = int(rec.get("dim") or len(rec.get("vector") or []) or EMBEDDING_DIM)
        except Exception:
            dim = EMBEDDING_DIM
        key = embedding_space_key(model, dim)
        sp = spaces.setdefault(key, _new_space(model, dim))
        sp["records"][str(pid)] = rec
    return {"version": EMBEDDING_STORE_VERSION, "spaces": spaces}


def get_space(store: dict, space_key: str | None = None) -> dict:
    st = normalize_embeddings_store(store)
    return (st.get("spaces") or {}).get(space_key or current_embedding_space_key()) or {}


def get_space_records(store: dict, space_key: str | None = None) -> dict:
    return dict(get_space(store, space_key).get("records") or {})


def store_get_record(store: dict, pkg_id: str, space_key: str | None = None) -> dict | None:
    rec = get_space_records(store, space_key).get(str(pkg_id))
    return rec if isinstance(rec, dict) else None


def store_put_record(store: dict, pkg_id: str, rec: dict) -> dict:
    """يحط سجل في فضاء سجله نفسه فقط — مستحيل يكتب فوق فضاء تاني."""
    st = normalize_embeddings_store(store)
    model = str(rec.get("model") or GEMINI_EMBEDDING_MODEL)
    try:
        dim = int(rec.get("dim") or len(rec.get("vector") or []) or EMBEDDING_DIM)
    except Exception:
        dim = EMBEDDING_DIM
    key = embedding_space_key(model, dim)
    sp = st["spaces"].setdefault(key, _new_space(model, dim))
    sp["records"][str(pkg_id)] = rec
    sp["updated_at"] = int(time.time())
    return st


def store_record_space_key(store: dict, pkg_id: str) -> str:
    """الفضاء اللي فيه متجه الحزمة (أي فضاء)، أو '' لو مفيش."""
    st = normalize_embeddings_store(store)
    for key, sp in (st.get("spaces") or {}).items():
        if str(pkg_id) in (sp.get("records") or {}):
            return key
    return ""


def load_embeddings_store() -> dict:
    """يقرأ المخزن ويرجّعه بصيغة v2 دائماً (ترحيل تلقائي في الذاكرة + كتابة مرة واحدة)."""
    raw = _read_json(EMBEDDINGS_STORE_FILE, {}, critical=False)
    if not isinstance(raw, dict):
        return {"version": EMBEDDING_STORE_VERSION, "spaces": {}}
    migrated = normalize_embeddings_store(raw)
    if int(raw.get("version") or 0) != EMBEDDING_STORE_VERSION:
        try:
            save_embeddings_store(migrated)
            append_audit_log({
                "action": "embeddings_store_migrated_v2",
                "spaces": list((migrated.get("spaces") or {}).keys()),
                "records": sum(len((sp or {}).get("records") or {}) for sp in (migrated.get("spaces") or {}).values()),
            })
        except Exception as exc:
            log_warning("memory", "embeddings_store_migrate_v2", exc)
    return migrated


def save_embeddings_store(store: dict):
    _write_json(EMBEDDINGS_STORE_FILE, normalize_embeddings_store(store), compact=True)


def upsert_embedding_record(pkg_id: str, vector: list[float] | None, *, model: str, dim: int, title: str = "", fmt: str = "", core_concept: str = ""):
    if not pkg_id or not isinstance(vector, list) or not vector:
        return
    norm_v = normalize_embedding(vector)
    if not norm_v:
        return
    with _state_lock(EMBEDDINGS_STORE_FILE.with_suffix(".lock")):
        store = load_embeddings_store()
        store = store_put_record(store, pkg_id, {
            "vector": norm_v,
            "model": model or GEMINI_EMBEDDING_MODEL,
            "dim": int(dim or len(norm_v)),
            "title": title[:120],
            "format": fmt,
            "core_concept": core_concept[:140],
            "ts": int(time.time()),
        })
        save_embeddings_store(store)


_IN_ISOLATED_LOCAL_TEST = False


# ==================== V4.50 (بند 3): وضع الاختبار — التنبيهات لسجل محلي بدل تليجرام حقيقي ====================
# السبب: السويت بيضرب مسارات التلف عن قصد، فكان بيبعت 5-6 إنذارات حمرا حقيقية على تليجرام كل تشغيل.
# في وضع الاختبار (HEKAYAX_ALERT_TEST_MODE=1) التنبيه بيتكتب في سجل JSONL محلي، والإرسال الحقيقي بيتوقف.
ALERT_TEST_MODE_ENV = "HEKAYAX_ALERT_TEST_MODE"
ALERT_TEST_LOG_ENV = "HEKAYAX_ALERT_TEST_LOG"


def alerts_test_mode() -> bool:
    """V4.50 (بند 3): هل إحنا في وضع اختبار (التنبيهات تتحوّل لسجل محلي)؟"""
    return str(os.environ.get(ALERT_TEST_MODE_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


def alert_test_log_path() -> Path:
    """مسار سجل التنبيهات المحلي في وضع الاختبار (قابل للتغيير بالبيئة، والافتراضي خارج الريبو)."""
    raw = str(os.environ.get(ALERT_TEST_LOG_ENV, "") or "").strip()
    if raw:
        return Path(raw)
    return Path(tempfile.gettempdir()) / "hekayax_alert_test_log.jsonl"


def log_alert_locally(text: str, *, source: str = "", silent: bool = False) -> dict:
    """V4.50 (بند 3): يسجّل التنبيه محلياً بدل إرساله — بنفس شكل رسالة تليجرام من غير أي نداء شبكة."""
    path = alert_test_log_path()
    entry = {
        "ts": int(time.time()),
        "source": str(source or ""),
        "silent": bool(silent),
        "text": redact_secrets(str(text))[:4000],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as exc:
        log_warning("memory", "alert test log write failed", exc)
        return {"ok": False, "test_mode": True, "logged_to": str(path), "error": str(exc)[:160]}
    print(f"[ALERT-TEST-MODE] {entry['source'] or 'alert'}: {entry['text'][:160]}")
    return {"ok": True, "test_mode": True, "logged_to": str(path)}


def dispatch_owner_alert(text: str, *, silent: bool = False, source: str = "") -> dict:
    """
    V4.50 (بند 3): المسار الوحيد لتنبيهات المالك من core/memory.py.

    في وضع الاختبار بيروح لسجل محلي (صفر إرسال حقيقي)، وفي الإنتاج بيروح لتليجرام زي ما هو.
    """
    if alerts_test_mode():
        return log_alert_locally(text, source=source, silent=silent)
    try:
        from core.telegram_ui import notify
        return notify(text, silent=silent)
    except Exception as exc:
        log_warning("memory", "owner alert dispatch failed", exc)
        return {"ok": False, "error": str(exc)[:160]}


def _alert_published_history_fault(msg: str):
    """تنبيه مستقل عن تقرير الحالة عند تلف أو اختفاء published.json."""
    if _IN_ISOLATED_LOCAL_TEST:
        return
    dispatch_owner_alert(
        f"🚨 تنبيه حرج — إيقاف النشر لحماية سجل المنشورات:\n{msg}",
        silent=False,
        source="published_history_fault",
    )


def _detect_prior_publications_without_history_file() -> str:
    reasons: list[str] = []
    if SERIES_STATE_FILE.exists():
        try:
            ser = json.loads(SERIES_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(ser, dict):
                tot = int(ser.get("total_published_ever") or 0)
                ep = int(ser.get("episode_number") or 0)
                if tot > 0 or ep > 0:
                    reasons.append(f"series_state.json يسجّل total_published_ever={tot}, episode_number={ep}")
        except Exception:
            pass
    if EMBEDDINGS_STORE_FILE.exists():
        try:
            emb = json.loads(EMBEDDINGS_STORE_FILE.read_text(encoding="utf-8"))
            if isinstance(emb, dict) and len(emb) > 0:
                reasons.append(f"embeddings_store.json يحتوي {len(emb)} سجل متجه لمنشورات سابقة")
        except Exception:
            pass
    if PUBLISH_INFLIGHT_FILE.exists():
        try:
            lks = json.loads(PUBLISH_INFLIGHT_FILE.read_text(encoding="utf-8"))
            if isinstance(lks, dict):
                done_cnt = sum(1 for v in lks.values() if isinstance(v, dict) and v.get("status") == "done")
                if done_cnt > 0:
                    reasons.append(f"publish_inflight.json يحتوي {done_cnt} سجل نشر مكتمل (done)")
        except Exception:
            pass
    if PUBLISHED_ARCHIVE_FILE.exists():
        try:
            arch = json.loads(PUBLISHED_ARCHIVE_FILE.read_text(encoding="utf-8"))
            if isinstance(arch, list) and len(arch) > 0:
                reasons.append(f"published_archive.json يحتوي {len(arch)} سجل منشور مؤرشف")
        except Exception:
            reasons.append("published_archive.json موجود وقد يحتوي سجلات منشورة سابقة")
    return " | ".join(reasons)


def validate_published_record(rec, index: int) -> tuple[bool, str]:
    if not isinstance(rec, dict):
        return False, f"السجل رقم {index} ليس كائناً (dict) بل {type(rec).__name__}"
    pid = rec.get("pkg_id")
    if not isinstance(pid, str) or not pid.strip():
        return False, f"السجل رقم {index} يفتقر إلى pkg_id نصّي صالح"
    raw_ts = rec.get("published_at")
    if raw_ts is not None:
        if isinstance(raw_ts, bool) or not isinstance(raw_ts, (int, float)):
            return False, f"السجل رقم {index} ({pid}) يحتوي تاريخ نشر غير صالح (published_at={raw_ts!r})"
        now_vpr = time.time()
        if not math.isfinite(float(raw_ts)) or float(raw_ts) < 0 or float(raw_ts) > (now_vpr + MAX_PUBLISHED_FUTURE_BOUND_SEC):
            return False, f"السجل رقم {index} ({pid}) يحتوي تاريخ نشر خارج النطاق (published_at={raw_ts!r})"
        if float(raw_ts) > (now_vpr + 86400):
            ahead_days = round((float(raw_ts) - now_vpr) / 86400.0, 2)
            log_warning(
                "memory",
                f"future_published_at_warning({pid})",
                f"السجل #{index} ({pid}) يحتوي published_at={int(raw_ts)} أبعد من 24 ساعة في المستقبل (+{ahead_days} يوم).",
            )
    else:
        if "published_at" in rec:
            return False, f"السجل رقم {index} ({pid}) يحتوي published_at=None غير صالح"
    if "date_cairo" in rec and rec["date_cairo"]:
        try:
            datetime.date.fromisoformat(str(rec["date_cairo"])[:10])
        except Exception:
            return False, f"السجل رقم {index} ({pid}) يحتوي date_cairo غير صالح ({rec['date_cairo']!r})"
    return True, "OK"


_PUBLISHED_FILE_CACHE: dict[str, tuple[tuple[int, int, int, int], list[dict]]] = {}


def _invalidate_published_cache(path: Path | None = None):
    if path is None:
        _PUBLISHED_FILE_CACHE.clear()
    else:
        _PUBLISHED_FILE_CACHE.pop(str(path.resolve()), None)


def _stat_cache_sig(path: Path) -> tuple[int, int, int, int]:
    st = path.stat()
    return (int(st.st_ino), int(st.st_mtime_ns), int(st.st_ctime_ns), int(st.st_size))


def load_published_history() -> list[dict]:
    if PUBLISHED_CORRUPT_LOCK_FILE.exists():
        reason = PUBLISHED_CORRUPT_LOCK_FILE.read_text(encoding="utf-8").strip()
        raise RuntimeError(
            f"توقّف قراءة published.json (قفل العزل نشط): {reason}. "
            f"استرجع النسخة الاحتياطية عبر restore_backup لإزالة القفل قبل متابعة النشر."
        )

    if not PUBLISHED_FILE.exists():
        _invalidate_published_cache(PUBLISHED_FILE)
        prior_evidence = _detect_prior_publications_without_history_file()
        if prior_evidence:
            msg = (
                f"ملف published.json مفقود رغم وجود منشورات سابقة ({prior_evidence}) — "
                f"تم إيقاف التشغيل بقفل التلف (Kill Switch) لمنع التكرار وفقدان التاريخ."
            )
            log_warning("memory", msg, "missing_published_after_publish")
            _trip_published_corrupt_lock(msg)
            _alert_published_history_fault(msg)
            raise RuntimeError(msg)
        return []

    cache_key = str(PUBLISHED_FILE.resolve())
    sig = _stat_cache_sig(PUBLISHED_FILE)
    cached = _PUBLISHED_FILE_CACHE.get(cache_key)
    if cached is not None and cached[0] == sig:
        return [dict(it) for it in cached[1]]

    data = _read_json(PUBLISHED_FILE, [], critical=True)
    if not isinstance(data, list):
        _invalidate_published_cache(PUBLISHED_FILE)
        bad_type = type(data).__name__
        msg = (
            f"بنية published.json غير صالحة (JSON سليم لكن الجذر ليس قائمة list: {bad_type}) — "
            f"تم إيقاف التشغيل بقفل التلف والحفاظ على الملف دون مسح لمنع ضياع سجل النشر."
        )
        log_warning("memory", msg, f"invalid_schema:{bad_type}")
        _trip_published_corrupt_lock(msg)
        _alert_published_history_fault(msg)
        raise RuntimeError(msg)

    for idx, item in enumerate(data):
        ok_rec, rec_err = validate_published_record(item, idx)
        if not ok_rec:
            _invalidate_published_cache(PUBLISHED_FILE)
            msg = (
                f"بنية published.json غير صالحة — سجل غير صالح ({rec_err}) — "
                f"تم إيقاف التشغيل بقفل التلف والحفاظ على الملف الأصلي دون مسح."
            )
            log_warning("memory", msg, f"invalid_record:{idx}")
            _trip_published_corrupt_lock(msg)
            _alert_published_history_fault(msg)
            raise RuntimeError(msg)

    # P2 #5: رصد رجوع ساعة النظام كحالة تشغيلية بتنبيه (وليس تلف ملف أو قفل عزل!)
    now_chk = int(time.time())
    max_rec_ts = max((int(it.get("published_at") or 0) for it in data if isinstance(it, dict)), default=0)
    if max_rec_ts > now_chk + 3600:
        skew_h = round((max_rec_ts - now_chk) / 3600.0, 1)
        rb_msg = f"تم رصد رجوع ساعة النظام بحوالي {skew_h} ساعة مقارنة بآخر نشر مسجّل ({max_rec_ts} > {now_chk}) — الملف سليم ولم يُعزل."
        log_warning("memory", "system_clock_rollback_detected", rb_msg)

    _PUBLISHED_FILE_CACHE[cache_key] = (sig, [dict(it) for it in data])
    return data


def initialize_published_history_if_empty(verify_empty_anchor) -> bool:
    """Write [] before first send, never as a repair for missing/corrupt history."""
    if PUBLISHED_FILE.exists():
        return True
    with _state_lock(PUBLISHED_FILE.with_suffix(".lock")):
        if PUBLISHED_FILE.exists():
            return True
        # Retain all existing local missing-history checks and their fail-closed path.
        load_published_history()
        empty_anchor = verify_empty_anchor() if not PUBLISHED_ARCHIVE_FILE.exists() else False
        if empty_anchor is None:
            return False
        if empty_anchor is not True:
            msg = "ملف published.json مفقود، لكن فيه أرشيف أو سجلات حجز سابقة. لازم استرجاع التاريخ، مش إنشاء سجل فارغ."
            _trip_published_corrupt_lock(msg)
            _alert_published_history_fault(msg)
            raise RuntimeError(msg)
        _write_json(PUBLISHED_FILE, [])
        _invalidate_published_cache(PUBLISHED_FILE)
        return True


def save_published_history(items: list[dict]):
    with _state_lock(PUBLISHED_FILE.with_suffix(".lock")):
        store_dirty = False
        store = None
        compact_items: list[dict] = []
        for raw_it in items:
            it = dict(raw_it)
            emb = it.pop("idea_embedding", None)
            emb_model = it.pop("embedding_model", "")
            emb_dim = it.pop("embedding_dim", 0)
            if isinstance(emb, list) and emb and it.get("pkg_id"):
                if store is None:
                    store = load_embeddings_store()
                norm_v = normalize_embedding(emb)
                if norm_v:
                    store = store_put_record(store, str(it["pkg_id"]), {
                        "vector": norm_v,
                        "model": emb_model or GEMINI_EMBEDDING_MODEL,
                        "dim": int(emb_dim or len(norm_v)),
                        "title": str(it.get("title") or "")[:120],
                        "format": str(it.get("format") or ""),
                        "core_concept": str(it.get("core_concept") or "")[:140],
                        "ts": int(it.get("published_at") or time.time()),
                    })
                    store_dirty = True
            compact_items.append(it)

        if store_dirty and store is not None:
            save_embeddings_store(store)
        _write_json(PUBLISHED_FILE, compact_items)
        _invalidate_published_cache(PUBLISHED_FILE)
        _save_persisted_clock_anchor(wall_ts=int(time.time()))


def load_published_archive() -> list[dict]:
    """
    يعيد أرشيف المنشورات الأقدم المنقولة من `published.json` (بلا متجهات) بفشل مقفول (Fail-Closed) مثل `published.json` (V4.21):
      - أي تلف JSON أو بنية غير صالحة في `published_archive.json` يفعّل قفل التلف ويرفع `RuntimeError` لمنع النشر المكرر.
      - يستخدم كاش بـ mtime/inode/size لتفادي إعادة القراءة المتكررة أثناء النشر.
    """
    if PUBLISHED_CORRUPT_LOCK_FILE.exists():
        reason = PUBLISHED_CORRUPT_LOCK_FILE.read_text(encoding="utf-8").strip()
        raise RuntimeError(
            f"توقّف قراءة published_archive.json (قفل العزل نشط): {reason}. "
            f"استرجع النسخة الاحتياطية عبر restore_backup لإزالة القفل قبل متابعة النشر."
        )

    if not PUBLISHED_ARCHIVE_FILE.exists():
        _invalidate_published_cache(PUBLISHED_ARCHIVE_FILE)
        return []

    cache_key = str(PUBLISHED_ARCHIVE_FILE.resolve())
    sig = _stat_cache_sig(PUBLISHED_ARCHIVE_FILE)
    cached = _PUBLISHED_FILE_CACHE.get(cache_key)
    if cached is not None and cached[0] == sig:
        return [dict(it) for it in cached[1]]

    try:
        data = _read_json(PUBLISHED_ARCHIVE_FILE, [], critical=True)
    except Exception as exc:
        _invalidate_published_cache(PUBLISHED_ARCHIVE_FILE)
        msg = f"تلف JSON في published_archive.json — تم إيقاف التشغيل بقفل التلف لمنع ضياع تغطية منع التكرار للمؤرشف: {exc}"
        log_warning("memory", msg, exc)
        _trip_published_corrupt_lock(msg)
        _alert_published_history_fault(msg)
        raise RuntimeError(msg) from exc

    if not isinstance(data, list):
        _invalidate_published_cache(PUBLISHED_ARCHIVE_FILE)
        bad_type = type(data).__name__
        msg = (
            f"بنية published_archive.json غير صالحة (الجذر ليس قائمة list: {bad_type}) — "
            f"تم إيقاف التشغيل بقفل التلف والحفاظ على الملف دون مسح."
        )
        log_warning("memory", msg, f"invalid_archive_schema:{bad_type}")
        _trip_published_corrupt_lock(msg)
        _alert_published_history_fault(msg)
        raise RuntimeError(msg)

    for idx, item in enumerate(data):
        if not isinstance(item, dict) or not str(item.get("pkg_id") or "").strip():
            _invalidate_published_cache(PUBLISHED_ARCHIVE_FILE)
            msg = (
                f"بنية published_archive.json غير صالحة — سجل رقم {idx} غير صالح — "
                f"تم إيقاف التشغيل بقفل التلف والحفاظ على الملف دون مسح."
            )
            log_warning("memory", msg, f"invalid_archive_record:{idx}")
            _trip_published_corrupt_lock(msg)
            _alert_published_history_fault(msg)
            raise RuntimeError(msg)

    _PUBLISHED_FILE_CACHE[cache_key] = (sig, [dict(it) for it in data])
    return data


def archive_old_published_history(keep_recent: int = PUBLISHED_ACTIVE_CAP) -> dict:
    """
    يرتّب `memory/published.json` زمنياً حسب `published_at` ثم ينقل السجلات الأقدم التي تتجاوز `keep_recent`
    إلى `memory/published_archive.json` ببنية خفيفة تحفظ معرّفات المنصات والطوابع الزمنية والعنوان،
    ويسجّل العملية في `audit_log.json` (V4.21).
    """
    cap = max(50, int(keep_recent))
    with _state_lock(PUBLISHED_FILE.with_suffix(".lock")):
        items = load_published_history()
        if len(items) <= cap:
            return {"archived": 0, "active_count": len(items), "archive_count": len(load_published_archive())}

        ordered_items = [it for _, it in sorted(enumerate(items), key=lambda pair: (int(pair[1].get("published_at") or 0), pair[0]))]
        overflow = ordered_items[:-cap]
        active = ordered_items[-cap:]

        with _state_lock(PUBLISHED_ARCHIVE_FILE.with_suffix(".lock")):
            arch = load_published_archive()
            by_id: dict[str, dict] = {}
            order: list[str] = []
            for a in arch:
                k = str(a.get("pkg_id") or "").strip()
                if k:
                    if k not in by_id:
                        order.append(k)
                    by_id[k] = dict(a)
            for it in overflow:
                k = str(it.get("pkg_id") or "").strip()
                if not k:
                    continue
                compact_rec = {
                    "pkg_id": k,
                    "format": str(it.get("format") or ""),
                    "title": str(it.get("title") or "")[:120],
                    "core_concept": str(it.get("core_concept") or "")[:140],
                    "voice_name": str(it.get("voice_name") or ""),
                    "published_at": int(it.get("published_at") or 0),
                    "ig_media_id": str(it.get("ig_media_id") or ""),
                    "fb_post_id": str(it.get("fb_post_id") or ""),
                    "tg_message_id": str(it.get("tg_message_id") or ""),
                    "tg_channel_posted": bool(it.get("tg_channel_posted", False)),
                    "ig_published_at": int(it.get("ig_published_at") or 0),
                    "fb_published_at": int(it.get("fb_published_at") or 0),
                    "tg_published_at": int(it.get("tg_published_at") or 0),
                }
                if k not in by_id:
                    order.append(k)
                    by_id[k] = compact_rec
                else:
                    m = dict(by_id[k])
                    for fk in ("ig_media_id", "fb_post_id", "tg_message_id"):
                        if compact_rec[fk] and not m.get(fk):
                            m[fk] = compact_rec[fk]
                    old_pub_t = int(m.get("published_at") or 0)
                    if compact_rec["published_at"] > 0 and (old_pub_t <= 0 or compact_rec["published_at"] > old_pub_t):
                        m["published_at"] = compact_rec["published_at"]
                    for tk in ("ig_published_at", "fb_published_at", "tg_published_at"):
                        old_t = int(m.get(tk) or 0)
                        if compact_rec[tk] > 0 and (old_t <= 0 or compact_rec[tk] < old_t):
                            m[tk] = compact_rec[tk]
                    by_id[k] = m
            merged_arch = [by_id[k] for k in order]
            _write_json(PUBLISHED_ARCHIVE_FILE, merged_arch, compact=True)
            _invalidate_published_cache(PUBLISHED_ARCHIVE_FILE)

        _write_json(PUBLISHED_FILE, active)
        _invalidate_published_cache(PUBLISHED_FILE)
        append_audit_log({
            "action": "archive_published",
            "archived": len(overflow),
            "active_count": len(active),
            "archive_count": len(merged_arch),
        })
        return {"archived": len(overflow), "active_count": len(active), "archive_count": len(merged_arch)}


_PLATFORM_ID_KEYS = ("ig_media_id", "fb_post_id", "tg_message_id")


def record_published_item(entry: dict, *, require_platform_id: bool = True) -> bool:
    pid = str(entry.get("pkg_id") or "").strip()
    # V4.78 (بند ١٥١): ممنوع حزمة تتسجل «منشورة» من غير معرّف منصة واحد على الأقل.
    # ٥ حزم النهاردة اتسجلوا published بصفر ig_media_id وصفر fb_post_id في ٢٥ ثانية.
    # `require_platform_id=False` للاختبارات اللي بتفحص ترتيب/تكرار السجل مش النشر نفسه.
    # V4.78 (بند ١٧٣): لو الدفتر المحلي عنده معرّف اتسجل قبل أي push، بنستخدمه قبل الكتابة.
    try:
        from core.publish_ids import journal_entry as _journal_entry
        _jrec = _journal_entry(pid) or {}
        for _plat, _k in (("ig", "ig_media_id"), ("fb", "fb_post_id"), ("tg", "tg_message_id")):
            _jid = str(((_jrec.get("platforms") or {}).get(_plat) or {}).get("id") or "").strip()
            if _jid and not str(entry.get(_k) or "").strip():
                entry[_k] = _jid
                print(f"PUBLISH_ID_FROM_JOURNAL: pkg={pid} platform={_plat} id={_jid}", flush=True)
    except Exception as _j_exc:  # noqa: BLE001
        log_warning("memory", "journal_entry_read", _j_exc)
    _ids = {k: str(entry.get(k) or "").strip() for k in _PLATFORM_ID_KEYS}
    if require_platform_id and not any(_ids.values()):
        print(f"PUBLISHED_RECORD_REFUSED: pkg={pid or '-'} — مفيش أي معرّف منصة "
              f"(ig/fb/tg)، السجل ما اتكتبش", flush=True)
        try:
            append_audit_log({"action": "published_record_refused", "pkg_id": pid,
                              "reason": "no_platform_id"})
        except Exception:  # noqa: BLE001
            pass
        return False
    entry = dict(entry)
    entry["publish_confirmed"] = bool(entry.get("publish_confirmed", True))
    entry["platforms_published"] = [p for p, k in (("ig", "ig_media_id"), ("fb", "fb_post_id"),
                                                   ("tg", "tg_message_id")) if _ids[k]]
    emb = entry.get("idea_embedding")
    if pid and isinstance(emb, list) and emb:
        upsert_embedding_record(
            pid,
            emb,
            model=str(entry.get("embedding_model") or GEMINI_EMBEDDING_MODEL),
            dim=int(entry.get("embedding_dim") or len(emb)),
            title=str(entry.get("title") or ""),
            fmt=str(entry.get("format") or ""),
            core_concept=str(entry.get("core_concept") or ""),
        )

    clean_entry = {k: v for k, v in entry.items() if k not in ("idea_embedding", "embedding_model", "embedding_dim")}
    is_new = True

    with _state_lock(PUBLISHED_FILE.with_suffix(".lock")):
        items = load_published_history()
        found_idx = -1
        if pid:
            for idx, existing in enumerate(items):
                if str(existing.get("pkg_id") or "") == pid:
                    found_idx = idx
                    break

        # ضبط الطوابع الزمنية المستقلة لكل منصة عند التسجيل الأول (تحويل آمن لـ published_at؛ و0 الصريح لا يختلق وقت الاسترجاع!)
        raw_pub_at = clean_entry.get("published_at")
        if raw_pub_at is None or raw_pub_at == "":
            base_ts = int(time.time())
            clean_entry["published_at"] = base_ts
        else:
            try:
                base_ts = int(raw_pub_at)
            except (ValueError, TypeError):
                base_ts = int(time.time())
                clean_entry["published_at"] = base_ts
        if base_ts > 0:
            if clean_entry.get("ig_media_id") and not int(clean_entry.get("ig_published_at") or 0):
                clean_entry["ig_published_at"] = base_ts
            if clean_entry.get("fb_post_id") and not int(clean_entry.get("fb_published_at") or 0):
                clean_entry["fb_published_at"] = base_ts
            if (clean_entry.get("tg_message_id") or clean_entry.get("tg_channel_posted")) and not int(clean_entry.get("tg_published_at") or 0):
                clean_entry["tg_published_at"] = base_ts

        if found_idx >= 0:
            merged = dict(items[found_idx])
            for k, v in clean_entry.items():
                if k in ("ig_media_id", "fb_post_id", "tg_message_id"):
                    if v:
                        merged[k] = v
                elif k == "published_at":
                    # V4.23: الأحدث يفوز لـ published_at (مطابق لـ merge/restore/archive حتى يبقى count_posts_last_24h دقيقاً بعد نشر متأخر لمنصة ثانية)
                    new_ts_val = int(v or 0)
                    old_ts_val = int(merged.get(k) or 0)
                    if new_ts_val > 0 and (old_ts_val <= 0 or new_ts_val > old_ts_val):
                        merged[k] = new_ts_val
                elif k in ("ig_published_at", "fb_published_at", "tg_published_at"):
                    # طوابع المنصات المستقلة: الأقدم/الأول يفوز (حفاظاً على وقت النشر الأصلي لكل منصة كما في V4.17)
                    new_ts_val = int(v or 0)
                    old_ts_val = int(merged.get(k) or 0)
                    if new_ts_val > 0 and (old_ts_val <= 0 or new_ts_val < old_ts_val):
                        merged[k] = new_ts_val
                elif v not in (None, "", []):
                    merged[k] = v
            items[found_idx] = merged
            is_new = False
        else:
            items.append(clean_entry)
        _write_json(PUBLISHED_FILE, items)
        _invalidate_published_cache(PUBLISHED_FILE)
        _save_persisted_clock_anchor(wall_ts=int(time.time()))

    if is_new:
        increment_total_published_and_check_archive()
        # V4.49 (بند 9): النشر بيسجّل الجزء منشور ويخلّي الجزء اللي بعده مستحق.
        try:
            mark_series_part_published(str(clean_entry.get("pkg_id") or ""), title=str(clean_entry.get("title") or ""))
        except Exception as _sp_exc:
            log_warning("memory", "mark_series_part_published", _sp_exc)
    # V4.78 (بند ١٧٣): المعرّف اتثبت في السجل الرسمي — نشيله من دفتر الطوارئ.
    try:
        from core.publish_ids import clear_publish_id as _clear_pid
        for _plat, _key in (("ig", "ig_media_id"), ("fb", "fb_post_id"), ("tg", "tg_message_id")):
            if str(clean_entry.get(_key) or "").strip():
                _clear_pid(pid, _plat)
    except Exception as _clr_exc:  # noqa: BLE001
        log_warning("memory", "clear_publish_id", _clr_exc)
    # V5.28 (بند ٣٨١): بعد ما النشر يتأكد، أصل الماستر على GitHub Releases بيتشال —
    # الريبو عام، فالملف كان بيفضل متاح باللينك بعد النشر. الحذف بيحصل هنا (مش في
    # التشغيل اللي بعده) عشان ميعتمدش على كرون.
    if pid:
        try:
            from core import storage as _storage_mod
            _storage_mod.purge_github_master_asset_for(pid, reason="published")
        except Exception as _pg_exc:  # noqa: BLE001
            log_warning("memory", "purge_github_master_asset_for(published)", _pg_exc)
    return is_new


def _normalize_ar_tokens(text: str) -> set[str]:
    clean = re.sub(r"[\u064B-\u065F\u0670]", "", (text or "").lower())
    clean = re.sub(r"[أإآ]", "ا", clean).replace("ة", "ه").replace("ى", "ي")
    clean = re.sub(r"[^\w\u0600-\u06FF\s]", " ", clean)
    stop = {
        "في", "من", "على", "عن", "الى", "مع", "هذا", "هذه", "التي", "الذي",
        "كان", "ان", "لا", "ما", "كيف", "لماذا", "كل", "بعد", "قبل", "بين",
    }
    return {w for w in clean.split() if len(w) >= 3 and w not in stop}


def normalize_embedding(vec: list[float] | None) -> list[float] | None:
    if not isinstance(vec, list) or not vec:
        return None
    floats = [float(v) for v in vec]
    norm = sum(v * v for v in floats) ** 0.5
    if norm <= 1e-12:
        return None
    return [round(v / norm, 3) for v in floats]


def compute_idea_embedding(text: str, *, model: str | None = None, dim: int | None = None) -> list[float] | None:
    clean_txt = (text or "").strip()
    # V4.53 (بند 2): وضع الأوفلاين/الاختبار المحلي = صفر نداءات شبكة (حتى لو المفتاح موجود).
    if _cfgmod.offline_mode():
        return None
    if not clean_txt or not GEMINI_API_KEY:
        return None
    eff_model = (model or GEMINI_EMBEDDING_MODEL).strip()
    eff_dim = int(dim or EMBEDDING_DIM)
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{eff_model}:embedContent"
        r = HTTP_POST.post(
            url,
            headers={"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"},
            json={
                "model": f"models/{eff_model}",
                "content": {"parts": [{"text": clean_txt[:1500]}]},
                "taskType": "SEMANTIC_SIMILARITY",
                "outputDimensionality": eff_dim,
            },
            timeout=25,
        )
        if not r.ok:
            log_warning("memory", f"Gemini embedding HTTP {r.status_code} ({eff_model})", r.text[:160])
            return None
        vals = ((r.json() or {}).get("embedding") or {}).get("values") or []
        return normalize_embedding(vals)
    except Exception as exc:
        log_warning("memory", f"compute_idea_embedding ({eff_model})", exc)
        return None


def cosine_similarity(vec_a: list[float] | None, vec_b: list[float] | None) -> float:
    if not isinstance(vec_a, list) or not isinstance(vec_b, list) or not vec_a or len(vec_a) != len(vec_b):
        return 0.0
    fa = [float(v) for v in vec_a]
    fb = [float(v) for v in vec_b]
    na = sum(v * v for v in fa) ** 0.5
    nb = sum(v * v for v in fb) ** 0.5
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    dot = sum(a * b for a, b in zip(fa, fb))
    return round(max(-1.0, min(1.0, dot / (na * nb))), 4)


def get_semantic_thresholds(space_key: str | None = None) -> tuple[float, float, bool]:
    """عتبات الفضاء المطلوب: semantic_thresholds_by_space[key] الأول، وبعده المعايرة العامة لو نفس الفضاء."""
    st = load_strategy()
    key = space_key or current_embedding_space_key()
    by_space = st.get("semantic_thresholds_by_space") or {}
    cal = by_space.get(key) if isinstance(by_space, dict) else None
    if not isinstance(cal, dict):
        global_cal = st.get("semantic_thresholds") or {}
        if (
            isinstance(global_cal, dict)
            and global_cal.get("calibrated")
            and str(global_cal.get("model") or "") == GEMINI_EMBEDDING_MODEL
            and int(global_cal.get("dim") or 0) == int(EMBEDDING_DIM)
        ):
            cal = global_cal
        else:
            cal = {}
    if cal.get("calibrated"):
        low = float(cal.get("low") or SEMANTIC_DUP_LOW)
        high = float(cal.get("high") or SEMANTIC_DUP_HIGH)
        if 0.30 <= low < high <= 0.99:
            return low, high, True
    return float(SEMANTIC_DUP_LOW), float(SEMANTIC_DUP_HIGH), False


def _is_store_entry_compatible(rec: dict | None, space_key: str | None = None) -> bool:
    """V4.63 (بند ٣): التوافق بقى مع فضاء محدّد (افتراضياً الفضاء الحالي) مش مع موديل واحد عام."""
    if not isinstance(rec, dict):
        return False
    vec = rec.get("vector")
    if not isinstance(vec, list) or not vec:
        return False
    try:
        dim = int(rec.get("dim") or len(vec))
    except Exception:
        return False
    if len(vec) != dim:
        return False
    return embedding_space_key(str(rec.get("model") or GEMINI_EMBEDDING_MODEL), dim) == (space_key or current_embedding_space_key())


def reembed_mismatched_history(max_items: int = 500) -> dict:
    history = load_published_history()
    store = load_embeddings_store()
    reembedded = failed = already_ok = 0

    for item in history[-max_items:]:
        pid = str(item.get("pkg_id") or "").strip()
        if not pid:
            continue
        if _is_store_entry_compatible(store_get_record(store, pid)):
            already_ok += 1
            continue
        sem_txt = f"{item.get('title', '')}. {item.get('core_concept', '')}. {item.get('body_excerpt', '')}".strip()
        new_emb = compute_idea_embedding(sem_txt)
        if new_emb:
            # V4.63 (بند ٣): الـreembed بيكتب في فضاء (الموديل/الأبعاد الحاليين) بس، ومستحيل يمسح فضاء تاني.
            store = store_put_record(store, pid, {
                "vector": new_emb,
                "model": GEMINI_EMBEDDING_MODEL,
                "dim": int(EMBEDDING_DIM),
                "title": str(item.get("title") or "")[:120],
                "format": str(item.get("format") or ""),
                "core_concept": str(item.get("core_concept") or "")[:140],
                "ts": int(time.time()),
            })
            reembedded += 1
        else:
            failed += 1

    if reembedded > 0:
        save_embeddings_store(store)
        append_audit_log({
            "action": "reembed_history",
            "model": GEMINI_EMBEDDING_MODEL,
            "dim": int(EMBEDDING_DIM),
            "reembedded": reembedded,
            "failed": failed,
        })
    return {"model": GEMINI_EMBEDDING_MODEL, "dim": int(EMBEDDING_DIM), "already_ok": already_ok, "reembedded": reembedded, "failed": failed}


def calibrate_semantic_thresholds_from_history(
    *,
    apply: bool = False,
    custom_low: float | None = None,
    custom_high: float | None = None,
) -> dict:
    history = load_published_history()
    store = load_embeddings_store()
    space_key = current_embedding_space_key()
    compatible: list[tuple[dict, list[float]]] = []
    for it in history:
        pid = str(it.get("pkg_id") or "")
        rec = store_get_record(store, pid, space_key)
        if _is_store_entry_compatible(rec, space_key):
            compatible.append((it, rec["vector"]))

    n = len(compatible)
    if n < 2:
        return {"ok": False, "count": n, "message": "يلزم منشوران على الأقل بمتجهات متوافقة (ويُفضّل 20 منشوراً) لإجراء المعايرة."}

    pairs: list[tuple[float, str, str]] = []
    for i in range(n):
        for j in range(i + 1, n):
            sim = cosine_similarity(compatible[i][1], compatible[j][1])
            pairs.append((sim, str(compatible[i][0].get("title") or ""), str(compatible[j][0].get("title") or "")))

    pairs.sort(key=lambda x: x[0], reverse=True)
    scores = sorted(p[0] for p in pairs)

    def _pct(p: float) -> float:
        idx = min(len(scores) - 1, max(0, int(round(p * (len(scores) - 1)))))
        return round(scores[idx], 4)

    p50, p75, p90, p95 = _pct(0.50), _pct(0.75), _pct(0.90), _pct(0.95)
    suggested_low = round(max(0.65, min(0.86, p90 + 0.03)), 3)
    suggested_high = round(max(suggested_low + 0.08, min(0.95, p95 + 0.08)), 3)

    chosen_low = round(float(custom_low), 3) if custom_low is not None else suggested_low
    chosen_high = round(float(custom_high), 3) if custom_high is not None else suggested_high

    applied = False
    if apply and 0.30 <= chosen_low < chosen_high <= 0.99:
        st = load_strategy()
        st["semantic_thresholds"] = {
            "low": chosen_low,
            "high": chosen_high,
            "calibrated": True,
            "calibrated_on_posts": n,
            "calibrated_at": today_cairo().isoformat(),
            "model": GEMINI_EMBEDDING_MODEL,
            "dim": int(EMBEDDING_DIM),
        }
        # V4.63 (بند ٣): العتبات بتتسجل للفضاء الحالي كمان، فكل فضاء بيعاير لوحده.
        by_space = st.get("semantic_thresholds_by_space")
        if not isinstance(by_space, dict):
            by_space = {}
        by_space[current_embedding_space_key()] = dict(st["semantic_thresholds"])
        st["semantic_thresholds_by_space"] = by_space
        save_strategy(st)
        applied = True

    return {
        "ok": True,
        "count": n,
        "pairs_count": len(pairs),
        "model": GEMINI_EMBEDDING_MODEL,
        "dim": int(EMBEDDING_DIM),
        "percentiles": {"min": scores[0], "p50": p50, "p75": p75, "p90": p90, "p95": p95, "max": scores[-1]},
        "top_pairs": [{"sim": s, "a": a, "b": b} for s, a, b in pairs[:10]],
        "suggested_low": suggested_low,
        "suggested_high": suggested_high,
        "chosen_low": chosen_low,
        "chosen_high": chosen_high,
        "applied": applied,
    }


def check_idea_duplicate_two_stage(
    title: str,
    core_concept: str = "",
    body_sample: str = "",
    *,
    llm_judge_fn=None,
) -> tuple[bool, str, list[float] | None, dict]:
    cand_norm_t = _normalize_ar_for_dedup(title)
    cand_norm_c = _normalize_ar_for_dedup(core_concept)
    cand_toks = set((cand_norm_t + " " + cand_norm_c).split())
    cand_fh, cand_th, cand_ch = _compute_idea_full_hashes(title, core_concept)
    cand_fh_short16 = cand_fh[:16]

    reg_items = load_idea_registry()
    arch_items = load_idea_archive_index()

    # 1) فحص التطابق الحرفي وبصمات النص الكامل قبل الاختصار أولاً في السجل النشط ثم الأرشيف الفهرسي (V4.13)
    for reg_it in reg_items:
        rt = _normalize_ar_for_dedup(reg_it.get("title", ""))
        rc = _normalize_ar_for_dedup(reg_it.get("core_concept", ""))
        rfh = str(reg_it.get("full_hash") or "")
        rth = str(reg_it.get("title_hash") or "")
        rch = str(reg_it.get("concept_hash") or "")
        if (
            (rfh and cand_fh and rfh == cand_fh)
            or (rth and cand_th and rth == cand_th)
            or (rch and cand_ch and rch == cand_ch)
            or (cand_norm_t and rt and cand_norm_t == rt)
            or (cand_norm_c and rc and len(cand_norm_c) >= 12 and cand_norm_c == rc)
        ):
            st_lbl = str(reg_it.get("status") or "registered")
            return True, f"{reg_it.get('title') or reg_it.get('core_concept')} [{st_lbl}]", None, {
                "stage": "idea_registry_exact",
                "matched_status": st_lbl,
                "matched_pkg_id": reg_it.get("pkg_id", ""),
            }
    for arch_it in arch_items:
        at = str(arch_it.get("t") or "")
        ac = str(arch_it.get("c") or "")
        ah = str(arch_it.get("h") or "")
        ath = str(arch_it.get("th") or "")
        ach = str(arch_it.get("ch") or "")
        if (
            (ah and (ah == cand_fh or ah == cand_fh_short16))
            or (ath and cand_th and ath == cand_th)
            or (ach and cand_ch and ach == cand_ch)
            or (cand_norm_t and at and cand_norm_t == at)
            or (cand_norm_c and ac and len(cand_norm_c) >= 12 and cand_norm_c == ac)
        ):
            st_lbl = str(arch_it.get("st") or "archived")
            return True, f"{at or ac} [{st_lbl}:archived]", None, {
                "stage": "idea_archive_exact",
                "matched_status": st_lbl,
                "matched_pkg_id": arch_it.get("id", ""),
            }

    # 2) فحص التشابه المعجمي (Jaccard >= 0.72) في السجل النشط ثم الأرشيف الفهرسي
    for reg_it in reg_items:
        rt = _normalize_ar_for_dedup(reg_it.get("title", ""))
        rc = _normalize_ar_for_dedup(reg_it.get("core_concept", ""))
        r_toks = set((rt + " " + rc).split())
        if len(cand_toks) >= 3 and len(r_toks) >= 3:
            jacc = len(cand_toks & r_toks) / float(len(cand_toks | r_toks))
            if jacc >= 0.72:
                st_lbl = str(reg_it.get("status") or "registered")
                return True, f"{reg_it.get('title') or reg_it.get('core_concept')} [{st_lbl}]", None, {
                    "stage": "idea_registry_lexical",
                    "jaccard": round(jacc, 3),
                    "matched_status": st_lbl,
                    "matched_pkg_id": reg_it.get("pkg_id", ""),
                }
    for arch_it in arch_items:
        a_toks = set(arch_it.get("toks") or [])
        if len(cand_toks) >= 3 and len(a_toks) >= 3:
            jacc = len(cand_toks & a_toks) / float(len(cand_toks | a_toks))
            if jacc >= 0.72:
                st_lbl = str(arch_it.get("st") or "archived")
                return True, f"{arch_it.get('t') or arch_it.get('c')} [{st_lbl}:archived]", None, {
                    "stage": "idea_archive_lexical",
                    "jaccard": round(jacc, 3),
                    "matched_status": st_lbl,
                    "matched_pkg_id": arch_it.get("id", ""),
                }

    history = load_published_history()
    archive_hist = load_published_archive()
    all_published = list(history) + list(archive_hist)
    semantic_text = f"{title}. {core_concept}. {body_sample}".strip()
    cand_emb = compute_idea_embedding(semantic_text)

    if not all_published:
        return False, "", cand_emb, {"method": "empty_history", "max_sim": 0.0, "model": GEMINI_EMBEDDING_MODEL}

    cand_t = _normalize_ar_tokens(title)
    if len(cand_t) >= 2:
        for item in all_published:
            prev_t = _normalize_ar_tokens(str(item.get("title") or ""))
            if prev_t and (len(cand_t & prev_t) / float(len(cand_t | prev_t))) >= 0.80:
                label = f"{item.get('title', '')} ({item.get('format', '')})"
                meta = {"method": "exact_title", "max_sim": 1.0, "matched_id": item.get("pkg_id", "")}
                append_audit_log({"action": "semantic_dedup_reject", "title": title[:80], **meta})
                return True, label, cand_emb, meta

    # V4.63 (بند ٣): المقارنة جوّه فضاء الفكرة الجديدة بس، والعتبات بتاعة نفس الفضاء.
    space_key = current_embedding_space_key()
    low_th, high_th, is_cal = get_semantic_thresholds(space_key)
    store = load_embeddings_store()

    compatible_items: list[tuple[dict, list[float]]] = []
    mismatched_items: list[dict] = []
    seen_sem_ids: set[str] = set()
    for it in history:
        pid = str(it.get("pkg_id") or "")
        seen_sem_ids.add(pid)
        rec = store_get_record(store, pid, space_key)
        if _is_store_entry_compatible(rec, space_key):
            compatible_items.append((it, rec["vector"]))
        else:
            mismatched_items.append(it)
    for it in archive_hist:
        pid = str(it.get("pkg_id") or "")
        if not pid or pid in seen_sem_ids:
            continue
        rec = store_get_record(store, pid, space_key)
        if _is_store_entry_compatible(rec, space_key):
            compatible_items.append((it, rec["vector"]))

    # جسر لفظي (rapidfuzz token_set_ratio>=88 على العنوان+المفهوم): لما المتجه في فضاء تاني
    # المقارنة الرقمية بتبقى بلا معنى، فالتكرار الشبه حرفي بيتلقط هنا بدل ما يعدّي.
    for it in mismatched_items:
        ratio = _lexical_bridge_ratio(title, core_concept, str(it.get("title") or ""), str(it.get("core_concept") or ""))
        if ratio >= LEXICAL_BRIDGE_MIN_RATIO:
            label = f"{it.get('title', '')} ({it.get('format', '')}) [لفظي={ratio:.0f}]"
            meta = {
                "method": "lexical_bridge",
                "max_sim": 0.0,
                "lexical_ratio": round(ratio, 1),
                "matched_id": it.get("pkg_id", ""),
                "space": space_key,
                "other_space": store_record_space_key(store, str(it.get("pkg_id") or "")),
            }
            append_audit_log({"action": "semantic_dedup_reject", "title": title[:80], **meta})
            return True, label, cand_emb, meta

    if mismatched_items and cand_emb:
        log_warning(
            "memory",
            "embedding_model_mismatch",
            f"Found {len(mismatched_items)} published items not matching ({GEMINI_EMBEDDING_MODEL}, dim={EMBEDDING_DIM}) — attempting auto-reembed.",
        )
        reembed_mismatched_history(max_items=len(history))
        store = load_embeddings_store()
        compatible_items, mismatched_items = [], []
        seen_sem_ids2: set[str] = set()
        for it in history:
            pid = str(it.get("pkg_id") or "")
            seen_sem_ids2.add(pid)
            rec = store_get_record(store, pid, space_key)
            if _is_store_entry_compatible(rec, space_key):
                compatible_items.append((it, rec["vector"]))
            else:
                mismatched_items.append(it)
        for it in archive_hist:
            pid = str(it.get("pkg_id") or "")
            if not pid or pid in seen_sem_ids2:
                continue
            rec = store_get_record(store, pid, space_key)
            if _is_store_entry_compatible(rec, space_key):
                compatible_items.append((it, rec["vector"]))

    gray_zone_candidates: list[dict] = []
    max_sim = 0.0
    if cand_emb and compatible_items:
        scored = [(cosine_similarity(cand_emb, vec), it) for it, vec in compatible_items]
        scored.sort(key=lambda x: x[0], reverse=True)
        max_sim, top_item = scored[0]

        if max_sim >= high_th:
            label = f"{top_item.get('title', '')} ({top_item.get('format', '')}) [sim={max_sim:.2f}]"
            meta = {"method": "embedding_high", "max_sim": max_sim, "matched_id": top_item.get("pkg_id", ""), "calibrated": is_cal, "model": GEMINI_EMBEDDING_MODEL}
            append_audit_log({"action": "semantic_dedup_reject", "title": title[:80], **meta})
            return True, label, cand_emb, meta

        for s, it in scored:
            if low_th <= s < high_th:
                gray_zone_candidates.append({
                    "pkg_id": it.get("pkg_id", ""),
                    "format": it.get("format", ""),
                    "title": it.get("title", ""),
                    "core_concept": it.get("core_concept", "") or it.get("body_excerpt", "")[:100],
                    "similarity": s,
                })
                if len(gray_zone_candidates) >= 3:
                    break

    if mismatched_items:
        for it in mismatched_items[-12:]:
            gray_zone_candidates.append({
                "pkg_id": it.get("pkg_id", ""),
                "format": it.get("format", ""),
                "title": it.get("title", ""),
                "core_concept": it.get("core_concept", "") or it.get("body_excerpt", "")[:100],
                "similarity": None,
            })

    if gray_zone_candidates and llm_judge_fn is not None:
        verdict = llm_judge_fn(
            {"title": title, "core_concept": core_concept, "body": body_sample},
            gray_zone_candidates,
        )
        if verdict and verdict.get("is_duplicate"):
            m_title = verdict.get("matched_title") or gray_zone_candidates[0].get("title", "")
            reason = str(verdict.get("reason") or "تطابق في الفكرة الجوهرية")
            method_name = "llm_gray_zone" if (cand_emb and compatible_items) else "llm_fallback"
            meta = {"method": method_name, "max_sim": max_sim, "matched_id": verdict.get("matched_id") or gray_zone_candidates[0].get("pkg_id", ""), "reason": reason[:180], "calibrated": is_cal}
            append_audit_log({"action": "semantic_dedup_reject", "title": title[:80], **meta})
            return True, f"{m_title} — {reason}", cand_emb, meta
        method_clear = "llm_gray_zone_clear" if (cand_emb and compatible_items) else "llm_fallback_clear"
        return False, "", cand_emb, {"method": method_clear, "max_sim": max_sim, "calibrated": is_cal}

    if cand_emb and compatible_items and not mismatched_items:
        return False, "", cand_emb, {"method": "embedding_clear", "max_sim": max_sim, "calibrated": is_cal, "model": GEMINI_EMBEDDING_MODEL}

    cand_full = _normalize_ar_tokens(f"{title} {core_concept} {body_sample}")
    for item in history:
        prev_full = _normalize_ar_tokens(f"{item.get('title', '')} {item.get('core_concept', '')} {item.get('body_excerpt', '')}")
        if len(cand_full) >= 5 and len(prev_full) >= 5:
            if (len(cand_full & prev_full) / float(len(cand_full | prev_full))) >= 0.45:
                return True, str(item.get("title") or ""), cand_emb, {"method": "offline_jaccard", "max_sim": None}
    return False, "", cand_emb, {"method": "offline_clear", "max_sim": None}


def is_topic_duplicate_within_30_days(title: str, body_sample: str = "") -> tuple[bool, str]:
    is_dup, label, _, _ = check_idea_duplicate_two_stage(title=title, core_concept="", body_sample=body_sample, llm_judge_fn=None)
    return is_dup, label


def should_include_fyp_hashtag() -> bool:
    """V4.49 (بند 14): #fyp أول هاشتاج دايماً — مفيش تبادل A/B ولا إيقاف."""
    return True


def count_posts_last_24h() -> int:
    """
    يحسب منشورات آخر 24 ساعة بحماية عابرة للعمليات ضد تقدّم أو رجوع الساعة (V4.29):
      1. مرجع العملية الحالية (`_PROCESS_CLOCK_ANCHOR_WALL` + `time.monotonic()`).
      2. إزاحة الخادم الخارجي (HTTP Date) بعد التحقق من سقف ±7 أيام وعدم قدمه عن أحدث `published_at` (-10 دقائق) — وأي قيمة مخالفة تُرفض بـ `http_date_clock_probe_rejected` (fail-open).
      3. المرجع المحفوظ على القرص بين العمليات (`.clock_anchor.json`).
      4. المرجع الدائم داخل `published.json` (`> 7 أيام` بلا شرط كثافة) فقط عندما لا يتوفّر تحقق HTTP Date يثبت صحة الساعة (وباحترام التصفير الصريح `--mode resume`).
    """
    global _LAST_DAILY_LIMIT_DETAIL
    now_wall = int(time.time())
    now_mono = float(time.monotonic())
    cur_boot_id = _get_machine_boot_id()
    expected_wall = int(_PROCESS_CLOCK_ANCHOR_WALL + max(0.0, now_mono - _PROCESS_CLOCK_ANCHOR_MONO))
    hist = load_published_history()
    max_hist_ts = _compute_safe_max_hist_ts(hist, now_wall=float(now_wall))

    ref_candidates: list[tuple[str, int]] = [("wall", now_wall)]
    if now_wall > expected_wall + CLOCK_FORWARD_JUMP_THRESHOLD_SEC:
        ref_candidates.append(("process_monotonic", expected_wall))

    server_clock_verified = False
    if _SERVER_CLOCK_OFFSET_SEC is not None:
        server_est = int(now_wall + _SERVER_CLOCK_OFFSET_SEC)
        ok_srv, rej_rsn = _validate_server_clock_ts(server_est, now_wall, max_hist_ts)
        if not ok_srv:
            log_warning(
                "memory",
                "http_date_clock_probe_rejected",
                f"تم رفض إزاحة الخادم في الذاكرة ({rej_rsn}) — سيستمر التشغيل بالساعة المحلية (fail-open).",
            )
        else:
            server_clock_verified = True
            if now_wall > server_est + HTTP_DATE_JUMP_THRESHOLD_SEC:
                ref_candidates.append(("http_date", server_est))

    persisted = _load_persisted_clock_anchor()
    if persisted:
        a_wall = int(persisted.get("wall_ts") or 0)
        a_mono = float(persisted.get("mono_ts") or 0.0)
        a_boot = str(persisted.get("boot_id") or "")
        same_boot = (not cur_boot_id and not a_boot) or (cur_boot_id == a_boot and bool(cur_boot_id))
        if a_wall > 0 and same_boot and now_mono >= a_mono:
            persisted_expected = int(a_wall + (now_mono - a_mono))
            if now_wall > persisted_expected + CLOCK_FORWARD_JUMP_THRESHOLD_SEC:
                ref_candidates.append(("persisted_anchor", persisted_expected))
        s_utc = int(persisted.get("server_utc_ts") or 0)
        s_mono = float(persisted.get("server_mono_ts") or 0.0)
        s_boot = str(persisted.get("server_boot_id") or "")
        same_s_boot = (not cur_boot_id and not s_boot) or (cur_boot_id == s_boot and bool(cur_boot_id))
        if s_utc > 0 and same_s_boot and now_mono >= s_mono:
            srv_expected = int(s_utc + (now_mono - s_mono))
            ok_psrv, psrv_rej = _validate_server_clock_ts(srv_expected, now_wall, max_hist_ts)
            if not ok_psrv:
                log_warning(
                    "memory",
                    "http_date_clock_probe_rejected",
                    f"تم رفض إزاحة الخادم المحفوظة ({psrv_rej}) — سيستمر التشغيل بالساعة المحلية (fail-open).",
                )
            else:
                server_clock_verified = True
                if now_wall > srv_expected + HTTP_DATE_JUMP_THRESHOLD_SEC:
                    ref_candidates.append(("persisted_http_date", srv_expected))

    # مرجع دائم داخل published.json نفسه (آخر published_at): يعمل فقط عند غياب تحقق HTTP Date يثبت صحة الساعة (V4.29)!
    if len(ref_candidates) == 1 and not server_clock_verified and hist:
        reset_ack_ts = 0
        try:
            reset_ack_ts = int((load_strategy() or {}).get("clock_guard_reset_hist_ts") or 0)
        except Exception:
            reset_ack_ts = 0
        if max_hist_ts > 0 and max_hist_ts > reset_ack_ts and now_wall > max_hist_ts + OFFLINE_HISTORY_JUMP_THRESHOLD_SEC:
            ref_candidates.append(("offline_history_7d", max_hist_ts))

    cnt_wall = sum(1 for it in hist if int(it.get("published_at") or 0) >= (now_wall - 86400))

    if len(ref_candidates) > 1:
        eff_src, eff_ref = min(ref_candidates[1:], key=lambda x: x[1])
        jump_h = round((now_wall - eff_ref) / 3600.0, 1)
        rsn_jump = f"رُصد تقدّم غير طبيعي في ساعة النظام (+{jump_h} ساعة عبر {eff_src}) — تم احتساب سقف الـ24 ساعة بأقرب مرجع آمن منعاً لتجاوز الحد."
        log_warning("memory", "system_clock_forward_jump_detected", rsn_jump)
        cnt_safe = sum(1 for it in hist if int(it.get("published_at") or 0) >= (eff_ref - 86400))
        eff_cnt = max(cnt_wall, cnt_safe)
        _LAST_DAILY_LIMIT_DETAIL = {
            "count": eff_cnt,
            "wall_count": cnt_wall,
            "safe_count": cnt_safe,
            "clock_guard_triggered": True,
            "blocked_by_clock_guard": bool(eff_cnt >= MAX_DAILY_POSTS and cnt_wall < MAX_DAILY_POSTS),
            "jump_hours": jump_h,
            "source": eff_src,
            "reason": rsn_jump,
        }
        return eff_cnt

    _LAST_DAILY_LIMIT_DETAIL = {
        "count": cnt_wall,
        "wall_count": cnt_wall,
        "safe_count": cnt_wall,
        "clock_guard_triggered": False,
        "blocked_by_clock_guard": False,
        "jump_hours": 0.0,
        "source": "wall",
        "reason": "",
    }
    return cnt_wall


def can_publish_within_daily_limit() -> tuple[bool, int]:
    cnt = count_posts_last_24h()
    return cnt < MAX_DAILY_POSTS, cnt










# ==================== حالة تدوير الأصوات الأربعة وسجل آخر راوٍ منشور لكل منصة (V4.17) ====================
VOICE_TRACKED_PLATFORMS = ("ig", "fb", "tg")


def _default_voice_rotation_state() -> dict:
    return {
        "next_index": 0,
        "last_prepared_voice": "",
        "last_published_by_platform": {
            "ig": {"voice": "", "pkg_id": "", "media_id": "", "ts": 0},
            "fb": {"voice": "", "pkg_id": "", "media_id": "", "ts": 0},
            "tg": {"voice": "", "pkg_id": "", "media_id": "", "ts": 0},
        },
        "updated_at": 0,
    }


def reconcile_voice_rotation_state(state: dict) -> dict:
    """
    توحيد حتمي لحالة التدوير بعد أي تحديث أو دمج أو استرجاع (V4.17):
      - يحافظ على أحدث راوٍ منشور فعلياً لكل منصة (ig/fb/tg).
      - يضمن أن `next_index` لا يشير أبداً إلى راوٍ هو آخر راوٍ منشور فعلياً على ig أو fb،
        وإذا وُجد نشر أحدث من `updated_at` يضبط الدور تلقائياً بعد آخر راوٍ منشور!
    """
    clean = _default_voice_rotation_state()
    if isinstance(state, dict):
        # V4.78 (بند ٣٢): صحة الأصوات (فشل متكرر => تخطي مؤقت) بتتحفظ مع حالة التدوير.
        raw_health = state.get("voice_health")
        if isinstance(raw_health, dict):
            clean["voice_health"] = {
                str(v): {"fails": int((e or {}).get("fails") or 0), "until": float((e or {}).get("until") or 0.0)}
                for v, e in raw_health.items() if v in VOICE_ROTATION_IDS and isinstance(e, dict)
            }
        try:
            clean["next_index"] = int(state.get("next_index") or 0) % len(VOICE_ROTATION_IDS)
        except Exception:
            clean["next_index"] = 0
        lpv = str(state.get("last_prepared_voice") or "").strip()
        clean["last_prepared_voice"] = lpv if lpv in VOICE_ROTATION_IDS else ""
        clean["updated_at"] = int(state.get("updated_at") or 0)
        raw_by_p = state.get("last_published_by_platform")
        if isinstance(raw_by_p, dict):
            for plat in VOICE_TRACKED_PLATFORMS:
                ent = raw_by_p.get(plat)
                if isinstance(ent, dict):
                    v = str(ent.get("voice") or "").strip()
                    mid = str(ent.get("media_id") or "").strip()
                    if v in VOICE_ROTATION_IDS and mid:
                        clean["last_published_by_platform"][plat] = {
                            "voice": v,
                            "pkg_id": str(ent.get("pkg_id") or "").strip(),
                            "media_id": mid,
                            "ts": int(ent.get("ts") or 0),
                        }

    # تحديد الأصوات المنشورة فعلياً عبر كل المنصات المتتبَّعة (ig/fb/tg — V4.18)
    pub_voices_primary = {
        clean["last_published_by_platform"][p]["voice"]
        for p in VOICE_TRACKED_PLATFORMS
        if clean["last_published_by_platform"][p].get("voice")
    }
    newest_pub_voice = ""
    newest_pub_ts = 0
    for plat in VOICE_TRACKED_PLATFORMS:
        ent = clean["last_published_by_platform"][plat]
        if ent.get("voice") and int(ent.get("ts") or 0) >= newest_pub_ts:
            newest_pub_ts = int(ent.get("ts") or 0)
            newest_pub_voice = ent["voice"]

    cur_idx = clean["next_index"] % len(VOICE_ROTATION_IDS)
    cur_voice = VOICE_ROTATION_IDS[cur_idx]

    # إذا كان النشر الأحدث مسجلاً بطابع أحدث من updated_at أو كان cur_voice منشوراً حالياً على ig/fb -> قدّم الدور للصوت المؤهّل التالي!
    if newest_pub_voice and (newest_pub_ts > clean["updated_at"] or cur_voice in pub_voices_primary):
        start_base = (
            (VOICE_ROTATION_IDS.index(newest_pub_voice) + 1) % len(VOICE_ROTATION_IDS)
            if newest_pub_ts > clean["updated_at"]
            else cur_idx
        )
        for step in range(len(VOICE_ROTATION_IDS)):
            cand_idx = (start_base + step) % len(VOICE_ROTATION_IDS)
            if VOICE_ROTATION_IDS[cand_idx] not in pub_voices_primary:
                clean["next_index"] = cand_idx
                break
        else:
            clean["next_index"] = (VOICE_ROTATION_IDS.index(newest_pub_voice) + 1) % len(VOICE_ROTATION_IDS)
        if newest_pub_ts > clean["updated_at"]:
            clean["last_prepared_voice"] = newest_pub_voice
            clean["updated_at"] = newest_pub_ts

    return clean


def load_voice_rotation_state() -> dict:
    raw = _read_json(VOICE_ROTATION_STATE_FILE, None, critical=False)
    if not isinstance(raw, dict):
        return _default_voice_rotation_state()
    base = _default_voice_rotation_state()
    # V4.78 (بند ٣٢): صحة الأصوات بتترجع مع الحالة (تخطي المؤقت بعد فشل متكرر)
    raw_health = raw.get("voice_health")
    if isinstance(raw_health, dict):
        base["voice_health"] = {
            str(v): {"fails": int((e or {}).get("fails") or 0), "until": float((e or {}).get("until") or 0.0)}
            for v, e in raw_health.items() if v in VOICE_ROTATION_IDS and isinstance(e, dict)
        }
    try:
        base["next_index"] = int(raw.get("next_index") or 0) % len(VOICE_ROTATION_IDS)
    except Exception:
        base["next_index"] = 0
    lpv = str(raw.get("last_prepared_voice") or "").strip()
    base["last_prepared_voice"] = lpv if lpv in VOICE_ROTATION_IDS else ""
    raw_by_p = raw.get("last_published_by_platform")
    if isinstance(raw_by_p, dict):
        for plat in VOICE_TRACKED_PLATFORMS:
            ent = raw_by_p.get(plat)
            if isinstance(ent, dict):
                v = str(ent.get("voice") or "").strip()
                mid = str(ent.get("media_id") or "").strip()
                if v in VOICE_ROTATION_IDS and mid:
                    base["last_published_by_platform"][plat] = {
                        "voice": v,
                        "pkg_id": str(ent.get("pkg_id") or "").strip(),
                        "media_id": mid,
                        "ts": int(ent.get("ts") or 0),
                    }
    base["updated_at"] = int(raw.get("updated_at") or 0)
    return base


def save_voice_rotation_state(state: dict):
    clean = reconcile_voice_rotation_state(state)
    clean["updated_at"] = max(int(clean.get("updated_at") or 0), int(time.time()))
    _write_json(VOICE_ROTATION_STATE_FILE, clean)


def get_last_published_reel_voice_for_platform(platform: str) -> dict:
    """
    يعيد آخر راوٍ نُشر به ريل فعلياً بنجاح مؤكّد على المنصة (`ig` أو `fb` أو `tg`) باستخدام
    وقت النشر المستقل لتلك المنصة (`ig_published_at` / `fb_published_at` / `tg_published_at`)!
    الفشل أو النتيجة غير المؤكدة (`uncertain`) لا تُسجَّل أبداً.
    """
    plat = (platform or "").strip().lower()
    if plat not in VOICE_TRACKED_PLATFORMS:
        return {"voice": "", "pkg_id": "", "media_id": "", "ts": 0}

    st = load_voice_rotation_state()
    best = dict((st.get("last_published_by_platform") or {}).get(plat) or {"voice": "", "pkg_id": "", "media_id": "", "ts": 0})

    id_field_map = {"ig": "ig_media_id", "fb": "fb_post_id", "tg": "tg_message_id"}
    ts_field_map = {"ig": "ig_published_at", "fb": "fb_published_at", "tg": "tg_published_at"}
    id_field = id_field_map[plat]
    ts_field = ts_field_map[plat]

    try:
        hist = load_published_history()
    except Exception:
        hist = []
    for item in hist:
        if not isinstance(item, dict) or str(item.get("format") or "") != "reel":
            continue
        mid = str(item.get(id_field) or "").strip()
        v = str(item.get("voice_name") or "").strip()
        if not mid or v not in VOICE_ROTATION_IDS:
            continue
        # استخدام وقت نشر المنصة المستقل أولاً، مع fallback لـ published_at للسجلات القديمة فقط
        ts = int(item.get(ts_field) or 0) or int(item.get("published_at") or 0)
        if ts <= 0:
            continue
        if ts > int(best.get("ts") or 0) or (not best.get("voice")):
            best = {"voice": v, "pkg_id": str(item.get("pkg_id") or ""), "media_id": mid, "ts": ts}
    return best


def get_eligible_voice_candidates(*, excluded_voices: set[str] | None = None, platforms: tuple[str, ...] = VOICE_TRACKED_PLATFORMS) -> list[str]:
    st = load_voice_rotation_state()
    start_idx = int(st.get("next_index") or 0) % len(VOICE_ROTATION_IDS)
    ordered = [VOICE_ROTATION_IDS[(start_idx + k) % len(VOICE_ROTATION_IDS)] for k in range(len(VOICE_ROTATION_IDS))]

    blocked: set[str] = set(excluded_voices or set())
    for plat in platforms:
        last_pub = get_last_published_reel_voice_for_platform(plat)
        if last_pub.get("voice"):
            blocked.add(last_pub["voice"])

    eligible = [v for v in ordered if v not in blocked]
    lpv = str(st.get("last_prepared_voice") or "").strip()
    if lpv and lpv in eligible and len(eligible) > 1:
        eligible = [v for v in eligible if v != lpv] + [lpv]
    return eligible


def record_voice_rotation_prepared(voice_name: str) -> dict:
    v = str(voice_name or "").strip()
    if v not in VOICE_ROTATION_IDS:
        return load_voice_rotation_state()
    with _state_lock(VOICE_ROTATION_STATE_FILE.with_suffix(".lock")):
        st = load_voice_rotation_state()
        st["next_index"] = (VOICE_ROTATION_IDS.index(v) + 1) % len(VOICE_ROTATION_IDS)
        st["last_prepared_voice"] = v
        st["updated_at"] = int(time.time())
        save_voice_rotation_state(st)
        return load_voice_rotation_state()


def repair_unconfirmed_published() -> dict:
    """V4.78 (بند ١٥١): تصحيح السجل — أي حزمة اتسجلت published بلا معرّف منصة بتتشال من
    `published.json` وترجع للطابور `pending` عشان تتعاد في التشغيل الجاي (المحتوى مش ضايع)."""
    items = load_published_history()
    bad = [it for it in items
           if isinstance(it, dict)
           and not any(str(it.get(k) or "").strip() for k in _PLATFORM_ID_KEYS)]
    if not bad:
        return {"repaired": 0, "ids": []}
    bad_ids = {str(it.get("pkg_id") or "") for it in bad}
    # V4.78 (بند ١٧٣): سجل backfill بلا معرّف مايتقفلش على ids_missing — يروح طابور
    # needs_id_repair عشان الـsweep يحاول يجيب المعرّف من الـGraph API.
    try:
        from core.publish_ids import enqueue_needs_id_repair as _enqueue_repair
        for _it in bad:
            if bool(_it.get("backfilled") or _it.get("ids_missing")):
                _enqueue_repair(str(_it.get("pkg_id") or ""), reason="backfilled_without_id",
                                caption=str(_it.get("title") or ""),
                                published_at=int(_it.get("published_at") or 0))
    except Exception as _rep_exc:  # noqa: BLE001
        log_warning("memory", "enqueue_needs_id_repair", _rep_exc)
    kept = [it for it in items if str((it or {}).get("pkg_id") or "") not in bad_ids]
    save_published_history(kept)
    requeued: list[str] = []
    for it in bad:
        pid = str(it.get("pkg_id") or "").strip()
        if not pid:
            continue
        try:
            enqueue_generation_retry(pid, str(it.get("format") or ""),
                                     str(it.get("title") or ""), "unconfirmed_publish")
            requeued.append(pid)
        except Exception as exc:  # noqa: BLE001
            log_warning("memory", "unconfirmed_publish_requeue_failed", exc)
    print(f"PUBLISHED_UNCONFIRMED_REPAIRED: n={len(bad_ids)} "
          f"ids={','.join(sorted(bad_ids))} requeued={len(requeued)}", flush=True)
    try:
        append_audit_log({"action": "published_unconfirmed_repaired",
                          "count": len(bad_ids), "ids": sorted(bad_ids)})
    except Exception:  # noqa: BLE001
        pass
    return {"repaired": len(bad_ids), "ids": sorted(bad_ids), "requeued": requeued}


def record_published_reel_voice(platform: str, voice_name: str, pkg_id: str, media_id: str, *, published_at: int | None = None) -> dict:
    """
    يسجّل آخر راوٍ نُشر فعلياً على المنصة (`ig` / `fb` / `tg`) بطابع `published_at` صريح
    وبحارس رتيب (Monotonic Guard): لا يسمح أبداً بتأكيد نشر قديم أن يكتب فوق نشر أحدث!
    """
    plat = (platform or "").strip().lower()
    v = str(voice_name or "").strip()
    mid = str(media_id or "").strip()
    if plat not in VOICE_TRACKED_PLATFORMS or v not in VOICE_ROTATION_IDS or not mid:
        return load_voice_rotation_state()
    ts = int(published_at if published_at is not None else time.time())
    with _state_lock(VOICE_ROTATION_STATE_FILE.with_suffix(".lock")):
        st = load_voice_rotation_state()
        cur_ent = (st.get("last_published_by_platform") or {}).get(plat) or {}
        cur_ts = int(cur_ent.get("ts") or 0) if cur_ent.get("media_id") else 0
        # حارس رتيب: إذا كان هناك نشر مؤكّد أحدث على نفس المنصة -> لا نكتب فوقه أبداً!
        if cur_ts > 0 and ts < cur_ts:
            return st
        st["last_published_by_platform"][plat] = {
            "voice": v,
            "pkg_id": str(pkg_id or "").strip(),
            "media_id": mid,
            "ts": ts,
        }
        if VOICE_ROTATION_IDS[st["next_index"] % len(VOICE_ROTATION_IDS)] == v:
            st["next_index"] = (VOICE_ROTATION_IDS.index(v) + 1) % len(VOICE_ROTATION_IDS)
        st["updated_at"] = max(int(st.get("updated_at") or 0), ts)
        save_voice_rotation_state(st)
        return load_voice_rotation_state()


def format_voice_label_ar(voice_id: str) -> str:
    vid = str(voice_id or "").strip()
    ar = VOICE_LABELS_AR.get(vid, "")
    return f"{ar} ({vid})" if ar else (vid or "غير محدد")


# ==================== طابور الريلز بانتظار صوت مؤهّل (V4.15) ====================
def load_pending_voice_reels() -> dict:
    data = _read_json(PENDING_VOICE_REELS_FILE, {}, critical=False)
    return data if isinstance(data, dict) else {}


def save_pending_voice_reel_draft(
    pkg_id: str,
    content: dict,
    *,
    theme: str = "navy",
    reserved_ep_num: int = 0,
    is_scheduled: bool = False,
    scheduled_slot_name: str = "",
    requested_auto_publish: bool = False,
    error: str = "",
    max_attempts: int | None = None,
    backoff_min: int | None = None,
    reason: str = "provider_outage",
) -> tuple[dict, bool]:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    draft_path = QUEUE_DIR / f"draft_voice_{clean}.json"
    now_ts = int(time.time())
    eff_base_min = max(1, int(backoff_min if backoff_min is not None else VOICE_RETRY_BACKOFF_MIN))
    eff_max_backoff = max(eff_base_min, int(VOICE_RETRY_BACKOFF_MAX_MIN))

    with _state_lock(PENDING_VOICE_REELS_FILE.with_suffix(".lock")):
        reg = load_pending_voice_reels()
        existing = reg.get(clean) if isinstance(reg.get(clean), dict) else {}

        if not draft_path.exists():
            _write_json(draft_path, {
                "pkg_id": clean,
                "content": content,
                "theme": theme,
                "reserved_ep_num": int(reserved_ep_num or 0),
                "is_scheduled": bool(is_scheduled),
                "scheduled_slot_name": str(scheduled_slot_name or ""),
                "requested_auto_publish": bool(requested_auto_publish),
                "created_at": now_ts,
            })

        prev_attempts = int(existing.get("attempts") or 0)
        attempts = prev_attempts + 1
        # V4.63 (بند ١): مفيش سقف محاولات. الهولد بيستمر لحد السقف الزمني (72 ساعة)،
        # والتأخير التصاعدي بيتقفل على VOICE_RETRY_BACKOFF_MAX_MIN.
        status = "waiting_voice"
        delay_min = min(eff_base_min * (2 ** max(0, attempts - 1)), eff_max_backoff)
        next_retry_ts = now_ts + int(delay_min * 60)
        created_ts = int(existing.get("created_at") or now_ts)
        hold_deadline_at = created_ts + int(VOICE_HOLD_MAX_HOURS) * 3600
        if hold_deadline_at <= now_ts:
            hold_deadline_at = now_ts + 3600  # مسودة قديمة جداً: مهلة ساعة أخيرة قبل الانتهاء

        entry = {
            "pkg_id": clean,
            "title": str(content.get("title") or existing.get("title") or "")[:140],
            "core_concept": str(content.get("core_concept") or existing.get("core_concept") or "")[:200],
            "pillar": str(content.get("pillar") or existing.get("pillar") or ""),
            "format": str(content.get("format") or existing.get("format") or "reel"),
            "voice_name": "rotation_pool_4",
            "tts_provider": "edge-tts",
            "status": status,
            "hold_reason": str(reason or "provider_outage"),
            "hold_deadline_at": int(existing.get("hold_deadline_at") or hold_deadline_at),
            "attempts": attempts,
            "max_attempts": 0,
            "next_retry_ts": next_retry_ts,
            "reserved_ep_num": int(existing.get("reserved_ep_num") or reserved_ep_num or 0),
            "requested_auto_publish": bool(existing.get("requested_auto_publish", requested_auto_publish)),
            "exhausted_notified": bool(existing.get("exhausted_notified", False)),
            "status_message_id": existing.get("status_message_id"),
            "last_error": str(error or "")[:240],
            "created_at": int(existing.get("created_at") or now_ts),
            "updated_at": now_ts,
        }
        reg[clean] = entry
        _write_json(PENDING_VOICE_REELS_FILE, reg)
        append_audit_log({
            "action": "voice_hold_started", "pkg_id": clean, "attempts": attempts,
            "reason": entry["hold_reason"], "next_retry_ts": next_retry_ts,
            "hold_deadline_at": entry["hold_deadline_at"],
        })
        # just_exhausted فضلت في التوقيع للتوافق، وبقت دايماً False (مفيش استنفاد محاولات).
        return entry, False


def save_pending_media_draft(
    pkg_id: str,
    content: dict,
    *,
    theme: str = "navy",
    reserved_ep_num: int = 0,
    is_scheduled: bool = False,
    scheduled_slot_name: str = "",
    requested_auto_publish: bool = False,
    error: str = "",
) -> dict:
    """
    V4.63 (بند ٤): هولد الميديا — نفس محرك الهولد بس reason="media" وحالة pending_media.
    بيتنادى لما كل مصادر الميديا تقع (429/سقف/بلوك/مفاتيح/شبكة).
    """
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    draft_path = QUEUE_DIR / f"draft_media_{clean}.json"
    now_ts = int(time.time())
    with _state_lock(PENDING_VOICE_REELS_FILE.with_suffix(".lock")):
        reg = load_pending_voice_reels()
        existing = reg.get(clean) if isinstance(reg.get(clean), dict) else {}
        if not draft_path.exists():
            _write_json(draft_path, {
                "pkg_id": clean, "content": content, "theme": theme,
                "reserved_ep_num": int(reserved_ep_num or 0),
                "is_scheduled": bool(is_scheduled), "scheduled_slot_name": str(scheduled_slot_name or ""),
                "requested_auto_publish": bool(requested_auto_publish), "created_at": now_ts,
            })
        attempts = int(existing.get("attempts") or 0) + 1
        delay_min = min(int(VOICE_RETRY_BACKOFF_MIN) * (2 ** max(0, attempts - 1)), int(VOICE_RETRY_BACKOFF_MAX_MIN))
        created_ts = int(existing.get("created_at") or now_ts)
        hold_deadline_at = int(existing.get("hold_deadline_at") or (created_ts + int(VOICE_HOLD_MAX_HOURS) * 3600))
        entry = {
            "pkg_id": clean,
            "title": str(content.get("title") or existing.get("title") or "")[:140],
            "core_concept": str(content.get("core_concept") or existing.get("core_concept") or "")[:200],
            "pillar": str(content.get("pillar") or existing.get("pillar") or ""),
            "format": str(content.get("format") or existing.get("format") or "reel"),
            "voice_name": "rotation_pool_4",
            "tts_provider": "edge-tts",
            "status": "pending_media",
            "hold_reason": "media",
            "hold_deadline_at": hold_deadline_at,
            "attempts": attempts,
            "max_attempts": 0,
            "next_retry_ts": now_ts + int(delay_min * 60),
            "reserved_ep_num": int(existing.get("reserved_ep_num") or reserved_ep_num or 0),
            "requested_auto_publish": bool(existing.get("requested_auto_publish", requested_auto_publish)),
            "last_error": str(error or "")[:240],
            "created_at": created_ts,
            "updated_at": now_ts,
        }
        reg[clean] = entry
        _write_json(PENDING_VOICE_REELS_FILE, reg)
    append_audit_log({"action": "media_hold_started", "pkg_id": clean, "attempts": attempts,
                      "next_retry_ts": entry["next_retry_ts"], "hold_deadline_at": hold_deadline_at,
                      "reason": str(error or "")[:160]})
    return entry


def load_pending_voice_reel_draft(pkg_id: str) -> dict:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    draft_path = QUEUE_DIR / f"draft_voice_{clean}.json"
    if not draft_path.exists():
        raise FileNotFoundError(f"لم يتم العثور على مسودة الريل المعلّق للصوت #{clean}.")
    return _read_json(draft_path, {}, critical=True)


def get_due_pending_voice_reels(now_ts: int | None = None, limit: int = 1) -> list[dict]:
    ts = int(now_ts if now_ts is not None else time.time())
    reg = load_pending_voice_reels()
    due = [
        v for v in reg.values()
        if isinstance(v, dict)
        and v.get("status") in ("waiting_voice", "pending_media")
        and int(v.get("next_retry_ts") or 0) > 0
        and int(v.get("next_retry_ts") or 0) <= ts
    ]
    due.sort(key=lambda x: (int(x.get("next_retry_ts") or 0), int(x.get("created_at") or 0)))
    return due[: max(1, int(limit))]


def mark_pending_voice_reel_notified(pkg_id: str, *, exhausted_notified: bool = False, status_message_id: int | None = None):
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    with _state_lock(PENDING_VOICE_REELS_FILE.with_suffix(".lock")):
        reg = load_pending_voice_reels()
        if clean in reg and isinstance(reg[clean], dict):
            if exhausted_notified:
                reg[clean]["exhausted_notified"] = True
            if status_message_id is not None:
                reg[clean]["status_message_id"] = int(status_message_id)
            reg[clean]["updated_at"] = int(time.time())
            _write_json(PENDING_VOICE_REELS_FILE, reg)


def mark_pending_voice_reel_completed(pkg_id: str):
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    (QUEUE_DIR / f"draft_voice_{clean}.json").unlink(missing_ok=True)
    with _state_lock(PENDING_VOICE_REELS_FILE.with_suffix(".lock")):
        reg = load_pending_voice_reels()
        if clean in reg and isinstance(reg[clean], dict):
            reg[clean]["status"] = "completed"
            reg[clean]["next_retry_ts"] = 0
            reg[clean]["updated_at"] = int(time.time())
            completed_keys = [k for k, v in reg.items() if isinstance(v, dict) and v.get("status") == "completed"]
            if len(completed_keys) > 50:
                completed_keys.sort(key=lambda k: int(reg[k].get("updated_at") or 0))
                for old_k in completed_keys[:-50]:
                    reg.pop(old_k, None)
            _write_json(PENDING_VOICE_REELS_FILE, reg)


def classify_voice_failure(exc) -> str:
    """
    V4.63 (بند ١): تصنيف فشل الصوت.
      provider_outage = انقطاع مزوّد/شبكة → هولد لحد ما يرجع (بلا سقف محاولات).
      local_error     = خطأ محلي (كود/ملف/فونت/نص) → فشل عادي برسالة واحدة.
    """
    name = type(exc).__name__
    msg = str(exc or "").lower()
    if name in ("NarratorVoiceUnavailableError", "HamedVoiceUnavailableError"):
        return "provider_outage"
    outage_markers = (
        "connection", "connect", "timeout", "timed out", "429", "500", "502", "503", "504",
        "reset", "refused", "unreachable", "dns", "ssl", "network", "temporarily", "unavailable",
        "service busy", "no audio", "empty audio", "403", "quota", "rate limit",
        "انقطاع", "شبكة", "تعذّر الاتصال", "تعذر الاتصال", "مهلة",
        # V4.72 (بند ١-الصوت): سقوط edge-tts الشهير (close code 1006) كان بيتصنّف خطأ محلي
        # فالحزمة كانت بتموت بدل ما تتحفظ كـretry. دي علامات انقطاع خدمة صوت، مش خطأ في الحزمة.
        "1006", "close code", "closed the connection", "edge-tts", "no audio returned",
        "transient", "كل الأصوات المؤهّلة",
    )
    if any(m in msg for m in outage_markers):
        return "provider_outage"
    return "local_error"


def get_due_holds(now_ts: int | None = None, limit: int = 1) -> list[dict]:
    """V4.63: مسودات الهولد المستحقة (waiting_voice + حان وقت المحاولة + لسه جوه المهلة)."""
    ts = int(now_ts if now_ts is not None else time.time())
    reg = load_pending_voice_reels()
    due = [
        v for v in reg.values()
        if isinstance(v, dict)
        and v.get("status") in ("waiting_voice", "pending_media")
        and int(v.get("next_retry_ts") or 0) > 0
        and int(v.get("next_retry_ts") or 0) <= ts
        and int(v.get("hold_deadline_at") or 0) > ts
    ]
    due.sort(key=lambda x: (int(x.get("next_retry_ts") or 0), int(x.get("created_at") or 0)))
    return due[: max(1, int(limit))]


def remove_idea_from_registry(pkg_id: str) -> bool:
    """V4.63: الفكرة تتمسح من سجل الأفكار عشان ترجع للمخزون (مش تتحسب منشورة/مرفوضة)."""
    pid = str(pkg_id or "").strip()
    if not pid:
        return False
    with _state_lock(IDEA_REGISTRY_FILE.with_suffix(".lock")):
        items = load_idea_registry()
        kept = [it for it in items if str(it.get("pkg_id") or "") != pid]
        if len(kept) == len(items):
            return False
        _write_json(IDEA_REGISTRY_FILE, kept)
    return True


def expire_hold(pkg_id: str, *, notify_fn=None, chat_id: str = "", now_ts: int | None = None) -> dict:
    """
    V4.63: انتهاء مهلة الهولد (72 ساعة):
      المسودة تتحذف، الحالة hold_expired، الفكرة ترجع للمخزون، رقم الحلقة يتحرّر، رسالة واحدة، audit.
    """
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    ts = int(now_ts if now_ts is not None else time.time())
    with _state_lock(PENDING_VOICE_REELS_FILE.with_suffix(".lock")):
        reg = load_pending_voice_reels()
        entry = reg.get(clean) if isinstance(reg.get(clean), dict) else {}
        if not entry:
            return {"ok": False, "pkg_id": clean, "status": "missing"}
        if str(entry.get("status") or "") == "hold_expired":
            # رسالة واحدة بس لكل هولد — إعادة النداء مابتبعتش تاني.
            return {"ok": True, "pkg_id": clean, "status": "hold_expired", "already": True}
        (QUEUE_DIR / f"draft_voice_{clean}.json").unlink(missing_ok=True)
        (QUEUE_DIR / f"draft_media_{clean}.json").unlink(missing_ok=True)
        entry["status"] = "hold_expired"
        entry["expired_at"] = ts
        entry["next_retry_ts"] = 0
        entry["updated_at"] = ts
        reg[clean] = entry
        _write_json(PENDING_VOICE_REELS_FILE, reg)
    idea_removed = remove_idea_from_registry(clean)
    ep_num = int(entry.get("reserved_ep_num") or 0)
    try:
        # بند ١: تحرير رقم الحلقة — release_episode_number بيجيب الرقم من reserved_packages لو مش متسجل.
        release_episode_number(ep_num, pkg_id=clean)
    except Exception as exc:  # noqa: BLE001
        log_warning("memory", f"expire_hold_release_episode({clean})", exc)
    title = str(entry.get("title") or clean)[:90]
    text = (
        f"⌛ انتهت مهلة انتظار الصوت للريل #{clean} «{title}» بعد {VOICE_HOLD_MAX_HOURS} ساعة.\n"
        "• المسودة اتشالت، والفكرة رجعت للمخزون تاني (هتتولد من جديد لاحقاً).\n"
        "• مفيش نشر حصل ولا هيحصل من المسودة دي."
    )
    sent = False
    try:
        if notify_fn is not None:
            res = notify_fn(text)
            sent = bool(res) if not isinstance(res, dict) else bool(res.get("ok"))
        else:
            from core.telegram_ui import notify as _notify
            res = _notify(text, chat_id=chat_id or CHAT_ID, silent=False)
            sent = bool(isinstance(res, dict) and res.get("ok"))
    except Exception as exc:  # noqa: BLE001
        log_warning("memory", f"expire_hold_notify({clean})", exc)
    append_audit_log({
        "action": "voice_hold_expired", "pkg_id": clean, "title": title,
        "attempts": int(entry.get("attempts") or 0), "idea_returned": bool(idea_removed),
        "episode_released": ep_num, "notified": sent,
    })
    return {"ok": True, "pkg_id": clean, "status": "hold_expired", "idea_returned": idea_removed,
            "episode_released": ep_num, "notified": sent}


def expire_due_holds(now_ts: int | None = None, *, notify_fn=None, chat_id: str = "") -> list[dict]:
    """V4.63: بيمسح كل الهولدات اللي عدّت مهلتها (بيتنادى من التشغيل المجدول)."""
    ts = int(now_ts if now_ts is not None else time.time())
    expired: list[dict] = []
    for v in list(load_pending_voice_reels().values()):
        if not isinstance(v, dict) or v.get("status") not in ("waiting_voice", "pending_media"):
            continue
        deadline = int(v.get("hold_deadline_at") or 0)
        if deadline and deadline <= ts:
            expired.append(expire_hold(str(v.get("pkg_id") or ""), notify_fn=notify_fn, chat_id=chat_id, now_ts=ts))
    return expired


def probe_tts_available(*, force: bool = False, now_ts: int | None = None) -> dict:
    """
    V4.63: فحص سريع لتوفّر edge-tts (TCP على مضيف الخدمة) بكاش 10 دقايق.
    الهدف: التشغيل المجدول يتخطى بصمت لو الصوت مش متاح بدل ما يحرق حصة الـLLM في توليد مش هينطق.
    """
    import socket
    ts = int(now_ts if now_ts is not None else time.time())
    if not force:
        try:
            cached = _read_json(TTS_PROBE_FILE, {}, critical=False)
        except Exception:
            cached = {}
        if isinstance(cached, dict) and int(cached.get("checked_at") or 0) + int(TTS_PROBE_CACHE_SEC) > ts:
            return {"available": bool(cached.get("available")), "cached": True,
                    "checked_at": int(cached.get("checked_at") or 0), "detail": str(cached.get("detail") or "")}
    ok = False
    detail = ""
    try:
        with socket.create_connection((str(TTS_PROBE_HOST), 443), timeout=float(TTS_PROBE_TIMEOUT_SEC)):
            ok = True
    except Exception as exc:  # noqa: BLE001
        detail = f"{type(exc).__name__}: {str(exc)[:120]}"
    payload = {"available": ok, "checked_at": ts, "detail": detail, "host": str(TTS_PROBE_HOST)}
    try:
        _write_json(TTS_PROBE_FILE, payload)
    except Exception as exc:  # noqa: BLE001
        log_warning("memory", "tts_probe_write", exc)
    return {"available": ok, "cached": False, "checked_at": ts, "detail": detail}


# V4.68 (بند ٣): حالات معناها إن الحزمة مقفولة نهائياً — مسودة محلية أوفلاين أو اختبار محلي
# مالها أي تحقق مصدر/اقتباس، فمستحيل تتنشر. كانت بتتعدّ ضمن «مستني الموافقة» فاللوحة تقول 17
# والواقع 15. بقت بتتعدّ في سطر لوحده.
PERMANENTLY_BLOCKED_STATUSES = ("local_fixture_skipped", "local_offline_fixture")


def pkg_permanently_blocked_reason(pkg_data: dict) -> str:
    """سبب القفل النهائي للحزمة (أو نص فاضي لو مش مقفولة نهائياً)."""
    if not isinstance(pkg_data, dict):
        return ""
    for field in ("quote_verification", "source_verification"):
        rep = pkg_data.get(field) or {}
        if isinstance(rep, dict):
            st = str(rep.get("status") or "")
            if st in PERMANENTLY_BLOCKED_STATUSES:
                return st
    st0 = str(pkg_data.get("status") or "")
    return st0 if st0 in PERMANENTLY_BLOCKED_STATUSES else ""


def get_queue_status_summary() -> dict:
    waiting_voice: list[dict] = []
    voice_exhausted: list[dict] = []
    for v in load_pending_voice_reels().values():
        if not isinstance(v, dict):
            continue
        st = str(v.get("status") or "")
        item = {
            "pkg_id": str(v.get("pkg_id") or ""),
            "title": str(v.get("title") or "")[:60],
            "attempts": int(v.get("attempts") or 0),
            "hold_deadline_at": int(v.get("hold_deadline_at") or 0),
            "hold_reason": str(v.get("hold_reason") or ""),
            "last_error": str(v.get("last_error") or "")[:90],
        }
        if st == "waiting_voice":
            waiting_voice.append(item)
        elif st in ("hold_expired", "voice_retries_exhausted"):
            voice_exhausted.append(item)

    waiting_approval: list[dict] = []
    failed_or_uncertain: list[dict] = []
    permanently_blocked: list[dict] = []
    if QUEUE_DIR.exists():
        retry_ids = _retry_queue_pkg_ids()
        inflight = get_publish_inflight_locks()
        unc_ids = {k.split(":", 1)[0] for k, v in inflight.items() if isinstance(v, dict) and v.get("status") == "uncertain"}
        for p in sorted(QUEUE_DIR.glob("pkg_*.json")):
            try:
                data = _read_json(p, {}, critical=False)
                if not isinstance(data, dict):
                    continue
                pid = str(data.get("pkg_id") or p.stem.replace("pkg_", "", 1))
                title = str(data.get("title") or pid)[:60]
                ps = data.get("platform_statuses") if isinstance(data.get("platform_statuses"), dict) else {}
                plat_states = {pl: str((ps.get(pl) or {}).get("status") or "") for pl in ("ig", "fb")}
                has_issue = (
                    pid in unc_ids
                    or pid in retry_ids
                    or any(s in ("confirmed_failed", "transient_retry_pending", "uncertain") for s in plat_states.values())
                )
                blocked_reason = pkg_permanently_blocked_reason(data)
                if has_issue:
                    failed_or_uncertain.append({"pkg_id": pid, "title": title, "platform_statuses": plat_states})
                elif blocked_reason:
                    # V4.68 (بند ٣): مقفولة نهائياً — مش «مستنية موافقة»، مفيش موافقة تنفعها.
                    permanently_blocked.append({"pkg_id": pid, "title": title, "reason": blocked_reason})
                elif is_package_pending_review(data, retry_pkg_ids=retry_ids, uncertain_pkg_ids=unc_ids):
                    waiting_approval.append({"pkg_id": pid, "title": title, "format": str(data.get("format") or "")})
            except Exception:
                continue

    return {
        "waiting_voice": waiting_voice,
        "voice_exhausted": voice_exhausted,
        "waiting_approval": waiting_approval,
        "failed_or_uncertain": failed_or_uncertain,
        "permanently_blocked": permanently_blocked,
    }


def _read_publish_inflight_locks_strict() -> dict:
    """قراءة مقفولة (Fail-Closed) لملف publish_inflight.json (V4.25): أي تلف JSON أو بنية غير dict يفعّل Kill Switch ويرفع RuntimeError."""
    if not PUBLISH_INFLIGHT_FILE.exists():
        return {}
    try:
        data = _read_json(PUBLISH_INFLIGHT_FILE, {}, critical=True)
    except Exception as exc:
        msg = f"ملف أقفال النشر publish_inflight.json تالف — تم إيقاف النشر تلقائياً (Kill Switch) لمنع النشر المكرر: {exc}"
        _trip_published_corrupt_lock(msg)
        _alert_published_history_fault(msg)
        raise RuntimeError(msg) from exc
    if not isinstance(data, dict):
        q_p = _quarantine_corrupt_file(PUBLISH_INFLIGHT_FILE)
        msg = f"بنية publish_inflight.json غير صالحة (الجذر ليس dict بل {type(data).__name__}؛ عُزل في {q_p.name if q_p else 'unknown'}) — تم إيقاف النشر لمنع التكرار."
        log_warning("memory", msg, f"invalid_inflight_schema:{type(data).__name__}")
        _trip_published_corrupt_lock(msg)
        _alert_published_history_fault(msg)
        raise RuntimeError(msg)
    return data


def _read_retry_queue_strict() -> dict:
    """قراءة مقفولة لملف retry_queue.json (V4.25): أي تلف JSON أو بنية غير dict يُعزل ويُنبه المالك ويرفع RuntimeError بدل إسقاط المحاولات بصمت."""
    if not RETRY_QUEUE_FILE.exists():
        return {}
    try:
        data = _read_json(RETRY_QUEUE_FILE, {}, critical=True)
    except Exception as exc:
        msg = f"ملف طابور إعادة المحاولة retry_queue.json تالف وتم عزله — يلزم التحقق حتى لا تضيع المحاولات المعلّقة: {exc}"
        log_warning("memory", "corrupt_retry_queue", msg)
        _alert_published_history_fault(msg)
        raise RuntimeError(msg) from exc
    if not isinstance(data, dict):
        q_p = _quarantine_corrupt_file(RETRY_QUEUE_FILE)
        msg = f"بنية retry_queue.json غير صالحة (الجذر ليس dict بل {type(data).__name__}؛ عُزل في {q_p.name if q_p else 'unknown'}) — يلزم التحقق حتى لا تضيع المحاولات المعلّقة."
        log_warning("memory", "corrupt_retry_queue", msg)
        _alert_published_history_fault(msg)
        raise RuntimeError(msg)
    return data


def get_publish_inflight_locks(*, strict: bool = False) -> dict:
    """يعيد قاموس أقفال النشر الحالية من المسار الحي PUBLISH_INFLIGHT_FILE."""
    if strict:
        return _read_publish_inflight_locks_strict()
    data = _read_json(PUBLISH_INFLIGHT_FILE, {}, critical=False)
    return data if isinstance(data, dict) else {}


def load_publish_retry_queue() -> dict:
    """كل مدخلات retry_queue.json (V4.42) — تُستخدم في الملخص اليومي وWatchdog فقط، وقراءة غير قاتلة."""
    q = _read_json(RETRY_QUEUE_FILE, {}, critical=False)
    return q if isinstance(q, dict) else {}


# ==================== V4.62: طابور إعادة توليد الحزم + المواضيع الفاشلة ====================
def _generation_retry_file() -> Path:
    """المسار بيتحسب وقت النداء من MEMORY_DIR الحالي — عشان أي عزل في الاختبارات يشتغل عليه."""
    return Path(MEMORY_DIR) / "generation_retry_queue.json"


def _failed_topics_file() -> Path:
    return Path(MEMORY_DIR) / "failed_topics.json"


def load_generation_retry_queue() -> dict:
    q = _read_json(_generation_retry_file(), {}, critical=False)
    return q if isinstance(q, dict) else {}


def generation_retry_delay(retry_no: int) -> int:
    """تأخير الإعادة رقم retry_no (يبدأ من ١): 5 دقائق → 15 → 30 (وبعد كده فشل حقيقي).

    V4.63 (إصلاح ٢): كان `idx = attempts` فكانت أول إعادة بتاخد 900 ثانية بدل 300.
    دلوقتي idx = max(0, retry_no-1) وأول إعادة = 300 ثانية بالظبط.
    """
    delays = tuple(GENERATION_RETRY_BACKOFF_SEC) or (300, 900, 1800)
    idx = max(0, min(int(retry_no or 1) - 1, len(delays) - 1))
    return int(delays[idx])


def enqueue_generation_retry(pkg_id: str, fmt: str, topic: str, reason: str) -> dict:
    with _state_lock(_generation_retry_file().with_suffix(".lock")):
        q = load_generation_retry_queue()
        # V4.77: مفيش مدخل مكرر لنفس (الصيغة + الموضوع) — نفس الحاجة بتتراكم وتقفل المزوّدين.
        for other_pid, other in list(q.items()):
            if other_pid == pkg_id or not isinstance(other, dict):
                continue
            if (str(other.get("format") or "") == str(fmt or "")
                    and str(other.get("topic") or "").strip() == str(topic or "").strip()):
                append_audit_log({"action": "generation_retry_deduplicated", "pkg_id": pkg_id,
                                  "duplicate_of": other_pid})
                return other
        entry = q.get(pkg_id) or {"pkg_id": pkg_id, "attempts": 0, "created_at": int(time.time())}
        entry.update({
            "format": str(fmt or ""),
            "topic": str(topic or "")[:200],
            "reason": str(reason or "")[:400],
            "attempts": int(entry.get("attempts") or 0),
            "next_at": int(time.time()) + generation_retry_delay(int(entry.get("attempts") or 0) + 1),
            "updated_at": int(time.time()),
        })
        q[pkg_id] = entry
        # V4.77: السقف بيتطبق وقت الإضافة كمان — الطابور مايكبرش أصلاً (154 مدخل كان بيقفل المزوّدين).
        cap = int(RETRY_QUEUE_MAX_ENTRIES)
        if len(q) > cap:
            ordered = sorted(q.items(),
                             key=lambda kv: int((kv[1] or {}).get("updated_at") or 0), reverse=True)
            q = dict(ordered[:cap])
        _write_json(_generation_retry_file(), q)
    append_audit_log({"action": "generation_retry_enqueued", "pkg_id": pkg_id, "attempts": entry["attempts"],
                      "next_at": entry["next_at"], "reason": entry["reason"][:200]})
    return entry


def due_generation_retries(now_ts: int | None = None) -> list[dict]:
    now_ts = int(now_ts or time.time())
    return [e for e in load_generation_retry_queue().values()
            if isinstance(e, dict) and int(e.get("next_at") or 0) <= now_ts]


def record_generation_retry_attempt(pkg_id: str, reason: str = "") -> dict | None:
    with _state_lock(_generation_retry_file().with_suffix(".lock")):
        q = load_generation_retry_queue()
        entry = q.get(pkg_id)
        if not isinstance(entry, dict):
            return None
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        entry["last_reason"] = str(reason or "")[:400]
        entry["next_at"] = int(time.time()) + generation_retry_delay(int(entry["attempts"]) + 1)
        entry["updated_at"] = int(time.time())
        q[pkg_id] = entry
        _write_json(_generation_retry_file(), q)
    append_audit_log({"action": "generation_retry_attempt", "pkg_id": pkg_id,
                      "attempts": entry["attempts"], "next_at": entry["next_at"]})
    return entry


def trim_generation_retry_queue(*, max_entries: int | None = None,
                                max_age_hours: float | None = None) -> dict:
    """V4.77 (بند ١٢): سقف دائم لطابور الإعادة.

    بيحتفظ بأحدث `max_entries` مدخل، ويشيل أي مدخل أقدم من `max_age_hours`، ويمنع تكرار نفس
    (الصيغة + الموضوع). التشغيل التاني على طابور منظّف مابيعملش أي حاجة (مفيش كتابة ولا أوديت).
    """
    cap = int(max_entries if max_entries is not None else RETRY_QUEUE_MAX_ENTRIES)
    age_h = float(max_age_hours if max_age_hours is not None else RETRY_QUEUE_MAX_AGE_HOURS)
    now_ts = int(time.time())
    with _state_lock(_generation_retry_file().with_suffix(".lock")):
        q = load_generation_retry_queue()
        if not isinstance(q, dict) or not q:
            return {"before": 0, "after": 0, "removed": 0, "dropped_age": 0,
                    "dropped_cap": 0, "dropped_duplicate": 0, "changed": False}
        ordered = sorted(
            ((pid, e) for pid, e in q.items() if isinstance(e, dict)),
            key=lambda kv: int(kv[1].get("updated_at") or kv[1].get("created_at") or 0),
            reverse=True,
        )
        kept: dict = {}
        seen_keys: set = set()
        dropped_age = dropped_cap = dropped_duplicate = 0
        for pid, entry in ordered:
            ts = int(entry.get("updated_at") or entry.get("created_at") or 0)
            if ts and (now_ts - ts) > age_h * 3600:
                dropped_age += 1
                continue
            key = (str(entry.get("format") or ""), str(entry.get("topic") or "").strip())
            if key in seen_keys:
                dropped_duplicate += 1
                continue
            if len(kept) >= cap:
                dropped_cap += 1
                continue
            seen_keys.add(key)
            kept[pid] = entry
        removed = dropped_age + dropped_cap + dropped_duplicate
        if removed:
            _write_json(_generation_retry_file(), kept)
            append_audit_log({
                "action": "retry_queue_trimmed",
                "before": len(q), "after": len(kept), "removed": removed,
                "dropped_age": dropped_age, "dropped_cap": dropped_cap,
                "dropped_duplicate": dropped_duplicate,
                "max_entries": cap, "max_age_hours": age_h,
            })
    return {"before": len(q), "after": len(kept), "removed": removed,
            "dropped_age": dropped_age, "dropped_cap": dropped_cap,
            "dropped_duplicate": dropped_duplicate, "changed": bool(removed)}


def restore_rejected_ideas() -> dict:
    """V4.77 (بند ١٢): الأفكار المرفوضة ترجع «متاحة» مرة واحدة (طلب صاحب المشروع).

    التشغيل التاني مابيعملش أي حاجة: بعد الأول مفيش أي حالة `rejected` فمفيش كتابة ولا أوديت.
    """
    cleared = 0
    with _state_lock(IDEA_REGISTRY_FILE.with_suffix(".lock")):
        items = load_idea_registry()
        for it in items:
            if str(it.get("status") or "") == "rejected":
                it["status"] = "available"
                it["restored_at"] = int(time.time())
                it["restore_reason"] = "owner request: rejected ideas are available again"
                cleared += 1
        if cleared:
            _write_json(IDEA_REGISTRY_FILE, items)
            append_audit_log({"action": "idea_rejections_cleared", "count": cleared})
    return {"cleared": cleared, "changed": bool(cleared)}


def drop_generation_retry(pkg_id: str, reason: str = "") -> None:
    with _state_lock(_generation_retry_file().with_suffix(".lock")):
        q = load_generation_retry_queue()
        if q.pop(pkg_id, None) is not None:
            _write_json(_generation_retry_file(), q)
    append_audit_log({"action": "generation_retry_dropped", "pkg_id": pkg_id, "reason": str(reason or "")[:200]})


def record_failed_topic(topic: str, fmt: str = "", reason: str = "") -> None:
    """V4.62: المواضيع اللي فشلت بتتسجل عشان المحاولة الجاية ماتكررهاش (قوة الهدوء فشلت 3 مرات)."""
    key = _normalize_ar_for_dedup(str(topic or ""))[:120]
    if not key:
        return
    with _state_lock(_failed_topics_file().with_suffix(".lock")):
        data = _read_json(_failed_topics_file(), {}, critical=False)
        data = data if isinstance(data, dict) else {}
        rec = data.get(key) or {"topic": str(topic or "")[:200], "count": 0}
        rec["count"] = int(rec.get("count") or 0) + 1
        rec["last_at"] = int(time.time())
        rec["format"] = str(fmt or rec.get("format") or "")
        rec["reason"] = str(reason or "")[:300]
        data[key] = rec
        _write_json(_failed_topics_file(), data)


def recently_failed_topics(days: int | None = None) -> list[str]:
    data = _read_json(_failed_topics_file(), {}, critical=False)
    if not isinstance(data, dict):
        return []
    days = int(days or FAILED_TOPIC_COOLDOWN_DAYS)
    cutoff = int(time.time()) - days * 86400
    out = []
    for key, rec in data.items():
        if isinstance(rec, dict) and int(rec.get("last_at") or 0) >= cutoff:
            out.append(_normalize_ar_for_dedup(str(rec.get("topic") or key)))
    return [t for t in out if t]


def load_audit_log_entries(limit: int = 500) -> list[dict]:
    """قراءة سجل التدقيق (V4.42) لأغراض الإشعارات فقط — تلف الملف أو بنيته غير الصالحة يرجّع قائمة فارغة بلا رمي."""
    try:
        if not AUDIT_LOG_FILE.exists():
            return []
        raw = json.loads(AUDIT_LOG_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        log_warning("memory", "load_audit_log_entries", exc)
        return []
    if not isinstance(raw, list):
        return []
    items = [it for it in raw if isinstance(it, dict)]
    return items[-max(1, int(limit)):]


def get_retry_queue_entry(pkg_id: str, platform: str, *, strict: bool = False) -> dict | None:
    """يعيد سجل إعادة المحاولة المؤقتة لمنصة معينة إن وُجد في retry_queue.json."""
    q = _read_retry_queue_strict() if strict else _read_json(RETRY_QUEUE_FILE, {}, critical=False)
    if not isinstance(q, dict):
        return None
    entry = q.get(f"{pkg_id}:{platform}")
    return entry if isinstance(entry, dict) else None


def _compute_idea_full_hashes(title: str, core_concept: str) -> tuple[str, str, str]:
    """يحسب البصمات الكاملة (SHA-256) على النص الكامل غير المختصر قبل أي قص للعرض (V4.13)."""
    nt = _normalize_ar_for_dedup(title or "")
    nc = _normalize_ar_for_dedup(core_concept or "")
    full_h = hashlib.sha256(f"{nt}|{nc}".encode("utf-8")).hexdigest()[:24] if (nt or nc) else ""
    title_h = hashlib.sha256(nt.encode("utf-8")).hexdigest()[:24] if len(nt) >= 8 else ""
    concept_h = hashlib.sha256(nc.encode("utf-8")).hexdigest()[:24] if len(nc) >= 12 else ""
    return full_h, title_h, concept_h


def _normalize_ar_for_dedup(text: str) -> str:
    s = re.sub(r"[\u064B-\u065F\u0670]", "", (text or "").strip().lower())
    s = re.sub(r"[أإآ]", "ا", s).replace("ة", "ه").replace("ى", "ي")
    s = re.sub(r"[^\w\u0600-\u06FF\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def load_idea_registry() -> list[dict]:
    """سجل خفيف للأفكار المولّدة (مستنية مراجعة / مرفوضة / منشورة) منفصل تماماً عن ملفات الميديا والطابور."""
    data = _read_json(IDEA_REGISTRY_FILE, [], critical=False)
    if not isinstance(data, list):
        return []
    return [it for it in data if isinstance(it, dict)]


def record_idea_status(
    pkg_id: str,
    *,
    title: str = "",
    core_concept: str = "",
    pillar: str = "",
    fmt: str = "",
    status: str = "pending_review",
    reason: str = "",
):
    pid = str(pkg_id or "").strip()
    raw_title = str(title or "").strip()
    raw_concept = str(core_concept or "").strip()
    clean_title = raw_title[:140]
    clean_concept = raw_concept[:240]
    if not pid and not clean_title:
        return
    if status not in ("pending_review", "rejected", "published"):
        status = "pending_review"
    # حساب بصمة الفكرة الكاملة قبل أي اختصار للعرض (V4.13)
    full_h, title_h, concept_h = _compute_idea_full_hashes(raw_title, raw_concept)
    full_toks = sorted({w for w in (_normalize_ar_for_dedup(raw_title) + " " + _normalize_ar_for_dedup(raw_concept)).split() if len(w) >= 3})[:48]
    now_ts = int(time.time())
    with _state_lock(IDEA_REGISTRY_FILE.with_suffix(".lock")):
        items = load_idea_registry()
        found = None
        if pid:
            for it in items:
                if str(it.get("pkg_id") or "") == pid:
                    found = it
                    break
        if found is not None:
            if clean_title:
                found["title"] = clean_title
            if clean_concept:
                found["core_concept"] = clean_concept
            if full_h:
                found["full_hash"] = full_h
            if title_h:
                found["title_hash"] = title_h
            if concept_h:
                found["concept_hash"] = concept_h
            if full_toks:
                found["toks"] = full_toks
            if pillar:
                found["pillar"] = str(pillar)
            if fmt:
                found["format"] = str(fmt)
            found["status"] = status
            if reason:
                found["reason"] = str(reason)[:160]
            found["updated_at"] = now_ts
        else:
            items.append({
                "pkg_id": pid,
                "title": clean_title,
                "core_concept": clean_concept,
                "full_hash": full_h,
                "title_hash": title_h,
                "concept_hash": concept_h,
                "toks": full_toks,
                "pillar": str(pillar or ""),
                "format": str(fmt or ""),
                "status": status,
                "reason": str(reason or "")[:160],
                "created_at": now_ts,
                "updated_at": now_ts,
            })
        if len(items) > 500:
            overflow = items[:-500]
            items = items[-500:]
            _archive_overflow_ideas(overflow)
        _write_json(IDEA_REGISTRY_FILE, items)



def load_idea_archive_index() -> list[dict]:
    data = _read_json(IDEA_ARCHIVE_INDEX_FILE, [], critical=False)
    if not isinstance(data, list):
        return []
    return [it for it in data if isinstance(it, dict)]


def _compact_idea_fingerprint(it: dict) -> dict:
    raw_t = str(it.get("title") or "")
    raw_c = str(it.get("core_concept") or "")
    nt = _normalize_ar_for_dedup(raw_t)
    nc = _normalize_ar_for_dedup(raw_c)
    calc_fh, calc_th, calc_ch = _compute_idea_full_hashes(raw_t, raw_c)
    fh = str(it.get("full_hash") or calc_fh)
    th = str(it.get("title_hash") or calc_th)
    ch = str(it.get("concept_hash") or calc_ch)
    saved_toks = it.get("toks")
    if isinstance(saved_toks, list) and saved_toks:
        toks = [str(w) for w in saved_toks][:48]
    else:
        toks = sorted({w for w in (nt + " " + nc).split() if len(w) >= 3})[:48]
    return {
        "id": str(it.get("pkg_id") or ""),
        "t": nt[:90],
        "c": nc[:140],
        "h": fh,
        "th": th,
        "ch": ch,
        "toks": toks,
        "st": str(it.get("status") or "archived"),
    }


def _archive_overflow_ideas(overflow_items: list[dict]):
    if not overflow_items:
        return
    with _state_lock(IDEA_ARCHIVE_INDEX_FILE.with_suffix(".lock")):
        arch = load_idea_archive_index()
        by_key: dict[str, dict] = {}
        order: list[str] = []
        for a in arch:
            k = str(a.get("id") or a.get("h") or "")
            if k:
                if k not in by_key:
                    order.append(k)
                by_key[k] = a
        for it in overflow_items:
            fp = _compact_idea_fingerprint(it)
            k = fp["id"] or fp["h"]
            if k:
                if k not in by_key:
                    order.append(k)
                by_key[k] = fp
        _write_json(IDEA_ARCHIVE_INDEX_FILE, [by_key[k] for k in order])


def update_package_publish_state_atomic(
    pkg_id: str,
    *,
    ig_media_id: str = "",
    fb_post_id: str = "",
    ig_published_at: int = 0,
    fb_published_at: int = 0,
    tg_channel_posted: bool | None = None,
    tg_message_id: str = "",
    tg_published_at: int = 0,
    tg_crosspost_status: str | None = None,
    tg_crosspost_deferred_reason: str | None = None,
    caption: str = "",
    selected_target: str = "",
    required_platforms: list[str] | None = None,
    attempted_outcomes: dict[str, dict] | None = None,
    compute_statuses_fn=None,
    fallback_pkg: dict | None = None,
) -> dict:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    path = QUEUE_DIR / f"pkg_{clean}.json"
    with _state_lock(QUEUE_DIR / f".pkg_{clean}.lock"):
        if not path.exists():
            if isinstance(fallback_pkg, dict) and str(fallback_pkg.get("format") or "").strip():
                latest = dict(fallback_pkg)
                log_warning("memory", f"update_package_publish_state_atomic({clean})", "package file missing mid-publish — reconstructed full package from memory")
            else:
                raise FileNotFoundError(
                    f"ملف الحزمة #{clean} غير موجود على القرص أثناء التحديث الذرّي (تم منع كتابة ملف جثة بلا format)."
                )
        else:
            latest = _read_json(path, {}, critical=True)
            if not isinstance(latest, dict) or not str(latest.get("format") or "").strip():
                if isinstance(fallback_pkg, dict) and str(fallback_pkg.get("format") or "").strip():
                    rebuilt = dict(fallback_pkg)
                    if isinstance(latest, dict):
                        for k_ex, v_ex in latest.items():
                            if v_ex not in (None, "", []):
                                rebuilt[k_ex] = v_ex
                    latest = rebuilt
                    log_warning("memory", f"update_package_publish_state_atomic({clean})", "package file lacked format — merged with in-memory fallback_pkg")
                else:
                    raise RuntimeError(f"ملف الحزمة #{clean} تالف أو يفتقر لحقل format — تم رفض الكتابة عليه.")
        fmt = str(latest.get("format") or "")
        eff_ig = str(latest.get("ig_media_id") or "").strip() or str(ig_media_id or "").strip()
        eff_fb = str(latest.get("fb_post_id") or "").strip() or str(fb_post_id or "").strip()
        if str(ig_media_id or "").strip():
            eff_ig = str(ig_media_id).strip()
        if str(fb_post_id or "").strip():
            eff_fb = str(fb_post_id).strip()

        locks = get_publish_inflight_locks()
        ig_lk = locks.get(f"{clean}:ig") if isinstance(locks.get(f"{clean}:ig"), dict) else {}
        fb_lk = locks.get(f"{clean}:fb") if isinstance(locks.get(f"{clean}:fb"), dict) else {}
        if not eff_ig and ig_lk.get("status") == "done" and ig_lk.get("media_id"):
            eff_ig = str(ig_lk["media_id"])
        if not eff_fb and fb_lk.get("status") == "done" and fb_lk.get("media_id"):
            eff_fb = str(fb_lk["media_id"])

        latest["ig_media_id"] = eff_ig
        latest["fb_post_id"] = eff_fb
        if int(ig_published_at or 0) > 0 and not int(latest.get("ig_published_at") or 0):
            latest["ig_published_at"] = int(ig_published_at)
        if int(fb_published_at or 0) > 0 and not int(latest.get("fb_published_at") or 0):
            latest["fb_published_at"] = int(fb_published_at)
        if tg_channel_posted is True:
            latest["tg_channel_posted"] = True
        elif tg_channel_posted is False:
            latest["tg_channel_posted"] = False
        if str(tg_message_id or "").strip() and not str(latest.get("tg_message_id") or "").strip():
            latest["tg_message_id"] = str(tg_message_id).strip()
        if int(tg_published_at or 0) > 0 and not int(latest.get("tg_published_at") or 0):
            latest["tg_published_at"] = int(tg_published_at)
        if tg_crosspost_status is not None:
            if str(tg_crosspost_status).strip():
                latest["tg_crosspost_status"] = str(tg_crosspost_status).strip()
            else:
                latest.pop("tg_crosspost_status", None)
        if tg_crosspost_deferred_reason is not None:
            if str(tg_crosspost_deferred_reason).strip():
                latest["tg_crosspost_deferred_reason"] = str(tg_crosspost_deferred_reason).strip()
            else:
                latest.pop("tg_crosspost_deferred_reason", None)
        if caption:
            latest["caption"] = caption
        done_ig = bool(eff_ig)
        done_fb = bool(eff_fb)
        prev_req_raw = latest.get("required_platforms")
        prev_req = [str(x).strip().lower() for x in prev_req_raw] if isinstance(prev_req_raw, list) and prev_req_raw else []
        prev_sel = str(latest.get("selected_target") or "").strip().lower()
        prev_ps = latest.get("platform_statuses") if isinstance(latest.get("platform_statuses"), dict) else {}

        def _other_platform_was_active(other_plat: str) -> bool:
            st_o = str((prev_ps.get(other_plat) or {}).get("status") or "").strip().lower()
            if st_o in ("published", "confirmed_failed", "transient_retry_pending", "uncertain", "in_progress"):
                return True
            if other_plat == "ig" and done_ig:
                return True
            if other_plat == "fb" and done_fb:
                return True
            if prev_sel == "both":
                return True
            return False

        if required_platforms:
            latest["required_platforms"] = list(required_platforms)
        elif selected_target in ("ig", "fb", "both"):
            if selected_target == "ig":
                # حافظ على المنصات المطلوبة الأصلية إذا كانت الحزمة أصلاً للثنتين أو أعيدت المحاولة لمنصة واحدة!
                if _other_platform_was_active("fb") or (prev_sel == "both" and "fb" in prev_req):
                    latest["required_platforms"] = ["ig", "fb"]
                else:
                    latest["required_platforms"] = ["ig"]
            elif selected_target == "fb":
                if fmt == "text_post":
                    latest["required_platforms"] = ["fb"]
                elif _other_platform_was_active("ig") or (prev_sel == "both" and "ig" in prev_req):
                    latest["required_platforms"] = ["ig", "fb"]
                else:
                    latest["required_platforms"] = ["fb"]
            else:
                latest["required_platforms"] = ["fb"] if fmt == "text_post" else ["ig", "fb"]

        # لا تمسح selected_target="both" إلى منصة واحدة عند إعادة محاولة منصة واحدة!
        if selected_target == "both":
            latest["selected_target"] = "both"
        elif selected_target in ("ig", "fb") and prev_sel != "both":
            latest["selected_target"] = selected_target
        if fmt == "text_post":
            latest["published_state"] = "fb" if done_fb else ""
        elif done_ig and done_fb:
            latest["published_state"] = "both"
        elif done_ig:
            latest["published_state"] = "ig"
        elif done_fb:
            latest["published_state"] = "fb"
        else:
            latest["published_state"] = str(latest.get("published_state") or "")

        if compute_statuses_fn is not None:
            latest["platform_statuses"] = compute_statuses_fn(
                latest,
                attempted_outcomes=attempted_outcomes,
                selected_target=selected_target if selected_target in ("ig", "fb", "both") else "",
            )

        ps = latest.get("platform_statuses") or {}
        req_set = set(latest.get("required_platforms") or (["fb"] if fmt == "text_post" else ["ig", "fb"]))
        done_set = {p for p in ("ig", "fb") if (ps.get(p) or {}).get("status") == "published"}
        tg_lk = locks.get(f"{clean}:tg") if isinstance(locks.get(f"{clean}:tg"), dict) else {}
        tg_is_uncertain = (tg_lk.get("status") == "uncertain") or (str(latest.get("tg_crosspost_status") or "").strip().lower() == "uncertain")
        has_uncertain = any((ps.get(p) or {}).get("status") == "uncertain" for p in ("ig", "fb")) or tg_is_uncertain
        has_failed = any((ps.get(p) or {}).get("status") == "confirmed_failed" for p in ("ig", "fb"))
        if req_set.issubset(done_set) and not has_uncertain and not has_failed:
            latest["review_status"] = "completed"
        elif has_uncertain:
            latest["review_status"] = "uncertain_hold"
        elif done_set:
            latest["review_status"] = "partial_retry"
        else:
            latest["review_status"] = "pending_review"

        _write_json(path, latest)
        _prime_queue_meta_cache(path, latest, is_pkg=True)
        return latest


def recent_titles_and_topics(limit: int = 80) -> list[str]:
    """يجمع الأفكار السابقة من السجل الخفيف (مستنية مراجعة / مرفوضة / منشورة) ومن published.json قبل توليد أي فكرة جديدة."""
    titles: list[str] = []
    seen_norm: set[str] = set()
    st_ar = {"pending_review": "قيد المراجعة", "rejected": "مرفوضة", "published": "منشورة"}

    def _add(t: str, c: str = "", st: str = ""):
        nt = _normalize_ar_for_dedup(t or c)
        if not nt or nt in seen_norm:
            return
        seen_norm.add(nt)
        lbl = f" [{st_ar[st]}]" if st in st_ar else ""
        titles.append((f"{t} ({c[:55]}){lbl}" if c else f"{t}{lbl}") if t else f"{c[:80]}{lbl}")

    for reg_it in reversed(load_idea_registry()[-limit:]):
        _add(str(reg_it.get("title") or "").strip(), str(reg_it.get("core_concept") or "").strip(), str(reg_it.get("status") or ""))
    for item in reversed(load_published_history()[-limit:]):
        _add(str(item.get("title") or "").strip(), str(item.get("core_concept") or "").strip())
    if QUEUE_DIR.exists():
        for p in sorted(QUEUE_DIR.glob("pkg_*.json"))[-15:]:
            data = _read_json(p, {}, critical=False)
            _add(str(data.get("title") or "").strip(), str(data.get("core_concept") or "").strip(), "pending_review")
    return titles[:limit]


def get_upcoming_occasion_hint() -> str:
    """V4.65: رادار المناسبات بقى من محرك المناسبات (ديني/وطني + تواريخ دار الإفتاء)."""
    try:
        from core import occasions as _occ

        return _occ.upcoming_hint(today_cairo())
    except Exception as exc:
        log_warning("memory", "occasions hint", exc)
        return ""


def get_active_seasonal_tone() -> str:
    """V4.65: نبرة الموسم من محرك المناسبات. رأس السنة اتشال خالص — بيرجع normal."""
    try:
        from core import occasions as _occ

        return _occ.seasonal_tone(today_cairo())
    except Exception as exc:
        log_warning("memory", "seasonal tone", exc)
        return "normal"


def pick_reel_duration_variant() -> str:
    """V4.49 (بند 4): مدة الريل ثابتة 45–60 ثانية. اتشال ab_test والمدد 25–35 و60–85."""
    return "standard"


# V4.49 (بند 7): اتشال pick_evergreen_fallback_card — ممنوع إعادة تدوير كروت قديمة.
# لو الأفكار خلصت، المولّد بيعمل خطوة بحث عن موضوع جديد (brain._research_fresh_topic) بدل الاستعارة من كارت قديم.


def _all_published_items() -> list[dict]:
    return list(load_published_history()) + list(load_published_archive())


def multiplier_source_gap(source_pkg: str) -> tuple[bool, str, int]:
    """V4.49 (بند 1): فجوة 40 ريل على الأقل من نشر الأصل قبل إعادة استخدام الفكرة الناجحة."""
    src = None
    for item in _all_published_items():
        if str(item.get("pkg_id") or "") == str(source_pkg or ""):
            src = item
            break
    if src is None:
        return False, "الأصل مش منشور (مفيش سجل نشر ليه) — ممنوع تحويله", 0
    src_ts = int(src.get("published_at") or 0)
    reels_after = 0
    for item in _all_published_items():
        if str(item.get("format") or "") != "reel":
            continue
        if str(item.get("pkg_id") or "") == str(source_pkg or ""):
            continue
        if int(item.get("published_at") or 0) > src_ts:
            reels_after += 1
    ok = reels_after >= MULTIPLIER_MIN_REEL_GAP
    reason = "الفجوة كافية" if ok else f"الفجوة لسه {reels_after}/{MULTIPLIER_MIN_REEL_GAP} ريل"
    return ok, reason, reels_after


def find_published_item(pkg_id: str) -> dict | None:
    for item in _all_published_items():
        if str(item.get("pkg_id") or "") == str(pkg_id or ""):
            return item
    return None


def build_monthly_harvest_summary(now_ts: int | None = None) -> dict:
    """V4.49 (بند 2): ملخص «حصاد الشهر» — أرقام + اسم أكتر فيديو جاب مشاهدات (الاسم بس)."""
    now_ts = int(now_ts or time.time())
    cutoff = now_ts - MONTHLY_HARVEST_DAYS * 86400
    totals = {"posts": 0, "views": 0, "reach": 0, "likes": 0, "comments": 0, "shares": 0, "saved": 0}
    reels: list[tuple[int, str]] = []
    for it in _all_published_items():
        ts = int(it.get("published_at") or 0)
        if ts < cutoff or ts > now_ts:
            continue
        totals["posts"] += 1
        m = it.get("metrics") or {}
        ig = m.get("ig") or {}
        fb = m.get("fb") or {}
        ig_views = int(ig.get("views", 0) or 0)
        fb_views = int(fb.get("views", 0) or 0)
        totals["views"] += ig_views + fb_views
        totals["reach"] += int(ig.get("reach", 0) or 0)
        totals["likes"] += int(ig.get("likes", 0) or 0) + int(fb.get("reactions", 0) or 0)
        totals["comments"] += int(ig.get("comments", 0) or 0) + int(fb.get("comments", 0) or 0)
        totals["shares"] += int(ig.get("shares", 0) or 0) + int(fb.get("shares", 0) or 0)
        totals["saved"] += int(ig.get("saved", 0) or 0)
        if str(it.get("format") or "") == "reel":
            reels.append((ig_views + fb_views, str(it.get("title") or it.get("pkg_id") or "")))
    top_title, top_views = "", 0
    if reels:
        top_views, top_title = max(reels, key=lambda x: x[0])
    interactions = totals["likes"] + totals["comments"] + totals["shares"] + totals["saved"]
    lines = [
        f"📊 حصاد الشهر ({MONTHLY_HARVEST_DAYS} يوماً): {totals['posts']} منشوراً",
        f"👀 المشاهدات: {totals['views']:,} | الوصول: {totals['reach']:,}",
        f"❤️ اللايكات: {totals['likes']:,} | 💬 التعليقات: {totals['comments']:,} | 🔁 المشاركات: {totals['shares']:,} | 🔖 الحفظ: {totals['saved']:,}",
        f"⚡ إجمالي التفاعلات: {interactions:,}",
    ]
    if top_title:
        lines.append(f"🏆 أكتر فيديو جاب مشاهدات: «{top_title}» ({top_views:,} مشاهدة)")
    else:
        lines.append("🏆 أكتر فيديو جاب مشاهدات: لا توجد بيانات مشاهدات بعد")
    # V5.28 (بند ٣٦٦): متوسط نسبة المحتوى الأصلي في الشهر — تتبّع سياسة «التعديل الأدنى».
    orig = {"packages": 0, "avg_ratio": 0.0, "library_packages": 0}
    try:
        from core import originality as _orig
        _entries = []
        for it in _all_published_items():
            ts = int(it.get("published_at") or 0)
            if ts < cutoff or ts > now_ts:
                continue
            rep = it.get("originality")
            if isinstance(rep, dict):
                _entries.append(rep)
        orig = _orig.monthly_harvest(_entries)
        if orig["packages"]:
            lines.append(f"✍️ المحتوى الأصلي: متوسط {round(orig['avg_ratio'] * 100)}% "
                         f"({orig['packages']} حزمة، منها {orig['library_packages']} من المكتبة)")
        else:
            lines.append("✍️ المحتوى الأصلي: لا توجد قياسات بعد")
    except Exception as _orig_exc:  # noqa: BLE001
        log_warning("memory", "monthly_originality", _orig_exc)
    return {
        "ok": True,
        "window_days": MONTHLY_HARVEST_DAYS,
        "totals": totals,
        "interactions": interactions,
        "top_video_title": top_title,
        "top_video_views": top_views,
        "originality": orig,
        "text": "\n".join(lines),
    }


# ==================== V4.49 (بند 9): سلسلة/أجزاء محفوظة ====================
def _series_entry(st: dict, series_id: str) -> dict:
    parts_map = st.get("series_parts")
    if not isinstance(parts_map, dict):
        parts_map = {}
        st["series_parts"] = parts_map
    ent = parts_map.get(series_id)
    if not isinstance(ent, dict):
        ent = {"name": "", "pillar": "", "created_at": int(time.time()), "parts": {}, "due_part": None, "due_since": 0}
        parts_map[series_id] = ent
    if not isinstance(ent.get("parts"), dict):
        ent["parts"] = {}
    return ent


def register_series_part(series_id: str, part_number: int, pkg_id: str, title: str = "", series_name: str = "", pillar: str = "") -> dict:
    """يسجل جزء سلسلة (reserved) عشان يفضل مربوط بالحزمة وميتنسيش."""
    sid = str(series_id or "").strip()
    pn = int(part_number or 0)
    if not sid or pn <= 0:
        return {}
    with _state_lock(SERIES_STATE_FILE.with_suffix(".lock")):
        st = load_series_state()
        ent = _series_entry(st, sid)
        if series_name:
            ent["name"] = series_name
        if pillar:
            ent["pillar"] = pillar
        ent["parts"][str(pn)] = {
            "pkg_id": str(pkg_id or ""),
            "title": str(title or ""),
            "status": "reserved",
            "reserved_at": int(time.time()),
            "published_at": 0,
        }
        if int(ent.get("due_part") or 0) == pn:
            ent["due_since"] = int(ent.get("due_since") or time.time())
        _write_json(SERIES_STATE_FILE, st)
        return dict(ent["parts"][str(pn)])


def mark_series_part_published(pkg_id: str, title: str = "") -> dict:
    """بعد النشر: يسجل الجزء منشور ويخلّي الجزء اللي بعده مستحق (due) فوراً."""
    pid = str(pkg_id or "").strip()
    if not pid:
        return {}
    with _state_lock(SERIES_STATE_FILE.with_suffix(".lock")):
        st = load_series_state()
        parts_map = st.get("series_parts") or {}
        found = {}
        for sid, ent in parts_map.items():
            for pn, part in (ent.get("parts") or {}).items():
                if str(part.get("pkg_id") or "") == pid:
                    part["status"] = "published"
                    part["published_at"] = int(time.time())
                    if title:
                        part["title"] = str(title)
                    nxt = int(pn) + 1
                    ent["due_part"] = nxt
                    ent["due_since"] = int(time.time())
                    found = {"series_id": sid, "part": int(pn), "next_part": nxt, "name": ent.get("name", "")}
            if found:
                break
        log = st.get("series_parts_log") or []
        if found:
            log.append({"ts": int(time.time()), **found})
            st["series_parts_log"] = log[-200:]
        _write_json(SERIES_STATE_FILE, st)
        return found


def get_due_series_part() -> dict | None:
    """يرجّع أقدم جزء سلسلة مستحق ولسه ماتولّدش (مش reserved ولا published)."""
    st = load_series_state()
    due: list[tuple[int, str, dict, int]] = []
    for sid, ent in (st.get("series_parts") or {}).items():
        dp = int(ent.get("due_part") or 0)
        if dp <= 0:
            continue
        part = (ent.get("parts") or {}).get(str(dp)) or {}
        if str(part.get("status") or "") in ("reserved", "published"):
            continue
        due.append((int(ent.get("due_since") or 0), sid, ent, dp))
    if not due:
        return None
    due.sort(key=lambda x: x[0])
    _, sid, ent, dp = due[0]
    return {"series_id": sid, "part": dp, "name": ent.get("name", ""), "pillar": ent.get("pillar", ""), "due_since": int(ent.get("due_since") or 0)}


def series_parts_overdue(now_ts: int | None = None) -> list[dict]:
    """أجزاء سلسلة مستحقة من أكتر من SERIES_PART_OVERDUE_DAYS يوم — للتنبيه على تليجرام."""
    now_ts = int(now_ts or time.time())
    out: list[dict] = []
    for item in [get_due_series_part()]:
        if not item:
            continue
        age_days = (now_ts - int(item.get("due_since") or now_ts)) / 86400.0
        if age_days >= SERIES_PART_OVERDUE_DAYS:
            out.append({**item, "age_days": round(age_days, 1)})
    st = load_series_state()
    # كل السلاسل المتأخرة مش أول واحدة بس
    out_ids = {x["series_id"] for x in out}
    for sid, ent in (st.get("series_parts") or {}).items():
        dp = int(ent.get("due_part") or 0)
        if dp <= 0 or sid in out_ids:
            continue
        part = (ent.get("parts") or {}).get(str(dp)) or {}
        if str(part.get("status") or "") in ("reserved", "published"):
            continue
        age_days = (now_ts - int(ent.get("due_since") or now_ts)) / 86400.0
        if age_days >= SERIES_PART_OVERDUE_DAYS:
            out.append({"series_id": sid, "part": dp, "name": ent.get("name", ""), "pillar": ent.get("pillar", ""), "due_since": int(ent.get("due_since") or 0), "age_days": round(age_days, 1)})
    return out


def is_cairo_slot_window_now(slot_name: str, now_dt: datetime.datetime | None = None, grace_min: int | None = None,
                             same_slot_retry: bool = False) -> tuple[bool, str]:
    """V4.49 (بند 11): هل إحنا فعلاً جوه نافذة السلوت بتوقيت القاهرة؟

    V4.67 (بند ١٠): إعادة محاولة نفس الحزمة/نفس السلوت بتتقبل برّه النافذة كمان.
    """
    if same_slot_retry:
        return True, f"same_slot_retry:{slot_name}"
    dt = now_dt or now_cairo()
    grace = CAIRO_SLOT_GRACE_MIN if grace_min is None else int(grace_min)
    for cfg in DAILY_SLOTS_SCHEDULE:
        if cfg["slot"] == str(slot_name or ""):
            minutes = dt.hour * 60 + dt.minute
            start = int(cfg["cairo_start"]) * 60
            # V4.63 (عيب و): النافذة ساعة واحدة بس + السماحية — [start, start+60+grace).
            # قبل كده كانت بتاخد من بداية السلوت لآخر ساعة نهايته + سماحية، فسلوت 10 و11
            # كانوا بيتراكبوا والنبض كل ساعة بيلاقي أكتر من سلوت مفتوح.
            end = start + 60 + grace
            ok = start <= minutes < end
            return ok, f"cairo={dt.strftime('%H:%M')} slot={cfg['cairo_start']}:00-{cfg['cairo_start']}:59+{grace}m"
    return True, "unknown_slot"


def load_tagged_clip_bank() -> dict:
    data = _read_json(USED_CLIPS_FILE, {}, critical=False)
    if isinstance(data, dict) and "recent_ids" in data:
        return data
    return {"clips": [], "recent_ids": data if isinstance(data, list) else [], "by_topic": {}}


def load_used_clips() -> list[str]:
    return load_tagged_clip_bank().get("recent_ids") or []


_PLATFORM_ALIAS_MAP = {
    "ig": "ig",
    "instagram": "ig",
    "fb": "fb",
    "facebook": "fb",
    "tg": "tg",
    "telegram": "tg",
}


def is_already_published_on_platform(pkg_id: str, platform: str) -> tuple[bool, str]:
    raw_plat = (platform or "").strip().lower()
    plat = _PLATFORM_ALIAS_MAP.get(raw_plat, "")
    field_map = {"ig": "ig_media_id", "fb": "fb_post_id", "tg": "tg_message_id"}
    if plat not in field_map:
        log_warning("memory", f"is_already_published_on_platform({pkg_id})", f"unknown platform={platform!r} (expected ig/fb/tg)")
        return False, ""
    field = field_map[plat]
    _fake_tg_ids = {"", "0", "none", "null", "tg_sent", "tg_channel_posted", "telegram channel album"}
    _tg_pos_int_re = re.compile(r"^[1-9][0-9]{0,29}$")

    def _valid_stored_id(val) -> str:
        s = str(val or "").strip()
        if not s:
            return ""
        if plat == "tg":
            if s.lower() in _fake_tg_ids or not _tg_pos_int_re.fullmatch(s):
                return ""
        return s

    for src_items in (load_published_history(), load_published_archive()):
        for item in src_items:
            if item.get("pkg_id") == pkg_id:
                vid = _valid_stored_id(item.get(field))
                if vid:
                    return True, vid
    try:
        pkg = load_package(pkg_id)
        vid_pkg = _valid_stored_id(pkg.get(field))
        if vid_pkg:
            return True, vid_pkg
    except FileNotFoundError:
        pass
    locks = _read_publish_inflight_locks_strict()
    lk = locks.get(f"{pkg_id}:{plat}")
    if isinstance(lk, dict) and lk.get("status") == "done":
        vid_lk = _valid_stored_id(lk.get("media_id"))
        if vid_lk:
            return True, vid_lk
        if plat != "tg":
            return True, f"{plat}_done"
    return False, ""


def acquire_publish_lock(pkg_id: str, platform: str, stale_seconds: int = 600, owner_id: str = "") -> tuple[bool, str, bool]:
    key = f"{pkg_id}:{platform}"
    now = int(time.time())
    eff_owner = owner_id or uuid.uuid4().hex[:10]
    with _state_lock(PUBLISH_INFLIGHT_FILE.with_suffix(".lock")):
        locks = _read_publish_inflight_locks_strict()

        locks = {
            k: v for k, v in locks.items()
            if k == key or (isinstance(v, dict) and (v.get("status") in ("uncertain", "done") or int(v.get("ts") or 0) <= 0 or (now - int(v.get("ts", 0)) < 14 * 86400)))
        }
        existing = locks.get(key)
        was_prior_crash = False
        prior_ts = 0

        if existing:
            if existing.get("status") == "done":
                return False, f"تم نشر {pkg_id} مسبقاً على {platform} (ID: {existing.get('media_id', '')})", False
            if existing.get("status") == "uncertain":
                return (
                    False,
                    f"النتيجة غير مؤكدة على {platform.upper()} (انقطع رد المنصة أو تعذر التحقق) — تم منع إعادة النشر تلقائياً ويدوياً حتى التحقق.",
                    False,
                )
            if existing.get("status") == "in_progress":
                ex_ts = int(existing.get("ts") or 0)
                # P2 #3: طابع مستقبلي أكبر من التسامح (5 دقائق) = قفل غير صالح -> رفض صريح مع تنبيه (لا تجميد صامت كـ in_progress!)
                if ex_ts > now + LOCK_FUTURE_SKEW_TOLERANCE_SEC:
                    future_msg = (
                        f"قفل نشر غير صالح بطابع مستقبلي لـ {pkg_id} على {platform.upper()} "
                        f"(future_ts={ex_ts} > now={now} بفارق {ex_ts - now}ث) — تم رفض النشر للتدخل اليدوي."
                    )
                    log_warning("memory", f"future_publish_lock({key})", future_msg)
                    return False, future_msg, False
                if ex_ts > 0 and (now - ex_ts) < stale_seconds:
                    return False, f"توجد محاولة نشر جارية حالياً لـ {pkg_id} على {platform} (حماية Idempotency)", False
                was_prior_crash = True
                prior_ts = int(existing.get("prior_ts") or ex_ts or 0)

        new_lock = {"status": "in_progress", "ts": now, "media_id": "", "owner_id": eff_owner}
        if was_prior_crash:
            new_lock["prior_ts"] = prior_ts
            if prior_ts <= 0:
                new_lock["prior_ts_unknown"] = True
        locks[key] = new_lock
        _write_json(PUBLISH_INFLIGHT_FILE, locks)
        return True, eff_owner, was_prior_crash


def complete_publish_lock(
    pkg_id: str,
    platform: str,
    success: bool,
    media_id: str = "",
    owner_id: str = "",
    *,
    uncertain: bool = False,
    reason: str = "",
    reason_code: str = "",
    ts: int | None = None,
    recovery_caption: str | None = None,
    retry_not_before: int = 0,
):
    key = f"{pkg_id}:{platform}"
    with _state_lock(PUBLISH_INFLIGHT_FILE.with_suffix(".lock")):
        locks = _read_publish_inflight_locks_strict()
        cur = locks.get(key) or {}
        cur_owner = str(cur.get("owner_id") or "")
        if owner_id and cur_owner and cur_owner != owner_id:
            mismatch_msg = (
                f"تعارض مالك قفل النشر للحزمة {key}: المالك الحالي={cur_owner!r} != المالك الطالب={owner_id!r} "
                f"(status={cur.get('status')!r}) — تم رفض تعديل القفل وتسجيل التحذير."
            )
            append_audit_log({
                "action": "warning",
                "severity": "HIGH",
                "component": "memory",
                "context": "publish_lock_owner_mismatch",
                "pkg_id": pkg_id,
                "platform": platform,
                "current_owner_id": cur_owner,
                "attempted_owner_id": owner_id,
                "lock_status": str(cur.get("status") or ""),
                "error": mismatch_msg,
            })
            log_warning("memory", f"complete_publish_lock({key})", mismatch_msg)
            return {
                "ok": False,
                "reason": "owner_mismatch",
                "pkg_id": pkg_id,
                "platform": platform,
                "current_owner_id": cur_owner,
                "attempted_owner_id": owner_id,
            }
        cur_prior_ts = int(cur.get("prior_ts") or 0)
        cur_unknown = bool(cur.get("prior_ts_unknown") or cur.get("ts_unknown"))
        final_lock_status = "cleared"
        if success:
            # V4.78 (بند ١٧٣): المعرّف بيتكتب في الدفتر المحلي **قبل** أي تعديل حالة أو push،
            # فلو الـpush فشل بعد النشر المعرّف مايضيعش (حصل مع ٦ حزم ٩:٢٥ الصبح).
            try:
                from core.publish_ids import note_publish_id as _note_pid
                _note_pid(pkg_id, platform, str(media_id or ""),
                          ts=(int(ts) if ts is not None else None))
            except Exception as _pid_exc:  # noqa: BLE001
                log_warning("memory", "note_publish_id", _pid_exc)
            eff_ts = int(ts) if ts is not None else int(time.time())
            done_rec = {"status": "done", "ts": eff_ts, "media_id": media_id, "owner_id": owner_id or cur_owner}
            # P3 #13: عند ts صريح (استرجاع prior_crash) نحفظ prior_ts=eff_ts؛ أما عند نشر حقيقي جديد (ts is None) فلا نحمل prior_ts قديم!
            if ts is not None:
                done_rec["prior_ts"] = eff_ts
                if eff_ts <= 0:
                    done_rec["ts_unknown"] = True
            locks[key] = done_rec
            final_lock_status = "done"
        elif uncertain:
            if cur.get("status") == "done":
                return {"ok": True, "pkg_id": pkg_id, "platform": platform, "status": "done", "preserved_done": True}
            if ts is not None:
                eff_ts = int(ts)
            elif cur_unknown:
                eff_ts = 0
            elif cur_prior_ts > 0:
                eff_ts = cur_prior_ts
            else:
                eff_ts = int(time.time())
            unc_rec = {
                "status": "uncertain",
                "ts": eff_ts,
                "media_id": "",
                "owner_id": owner_id or cur_owner,
                "reason": str(reason or "انقطاع رد المنصة أو تعذر التحقق")[:200],
                "reason_code": str(reason_code or "unspecified_uncertain").strip(),
            }
            if eff_ts > 0 and (cur_prior_ts > 0 or ts is not None):
                unc_rec["prior_ts"] = eff_ts
            elif eff_ts <= 0:
                unc_rec["prior_ts"] = 0
                unc_rec["ts_unknown"] = True
            if recovery_caption is not None:
                unc_rec["recovery_caption"] = recovery_caption
            if retry_not_before > 0:
                unc_rec["retry_not_before"] = int(retry_not_before)
            locks[key] = unc_rec
            final_lock_status = "uncertain"
        else:
            if cur.get("status") == "done":
                return {"ok": True, "pkg_id": pkg_id, "platform": platform, "status": "done", "preserved_done": True}
            locks.pop(key, None)
            final_lock_status = "cleared"
        _write_json(PUBLISH_INFLIGHT_FILE, locks)
        return {"ok": True, "pkg_id": pkg_id, "platform": platform, "status": final_lock_status}


def collect_local_known_pkg_ids(extra_ids: list[str] | None = None) -> list[str]:
    seen: list[str] = []
    seen_set: set[str] = set()

    def _add(raw_id):
        s = str(raw_id or "").strip()
        if s and s not in seen_set:
            seen_set.add(s)
            seen.append(s)

    for x in extra_ids or []:
        _add(x)

    for loader in (load_published_history, load_published_archive):
        try:
            for item in loader():
                if isinstance(item, dict):
                    _add(item.get("pkg_id"))
        except Exception:
            pass

    for json_path in (PUBLISH_INFLIGHT_FILE, RETRY_QUEUE_FILE):
        try:
            if json_path.exists():
                raw = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if isinstance(v, dict) and v.get("pkg_id"):
                            _add(v.get("pkg_id"))
                        if ":" in str(k):
                            _add(str(k).split(":", 1)[0])
        except Exception:
            pass

    try:
        if IDEA_REGISTRY_FILE.exists():
            ir = json.loads(IDEA_REGISTRY_FILE.read_text(encoding="utf-8"))
            items = ir.get("ideas") if isinstance(ir, dict) else ir
            if isinstance(items, list):
                for row in items:
                    if isinstance(row, dict):
                        _add(row.get("pkg_id"))
    except Exception:
        pass

    try:
        if QUEUE_DIR.exists():
            for qf in sorted(QUEUE_DIR.glob("*.json")):
                st_name = qf.stem
                if st_name.startswith("pkg_"):
                    _add(st_name[4:])
                elif st_name.startswith("report_"):
                    _add(st_name[7:])
                elif st_name.startswith("draft_voice_"):
                    _add(st_name[12:])
                else:
                    _add(st_name)
    except Exception:
        pass

    return seen


def resolve_uncertain_publish_lock(
    pkg_id: str,
    platform: str,
    *,
    verified_published: bool,
    media_id: str = "",
    verified_by: str = "owner",
    ts: int | None = None,
) -> dict:
    key = f"{pkg_id}:{platform}"
    with _state_lock(PUBLISH_INFLIGHT_FILE.with_suffix(".lock")):
        locks = _read_publish_inflight_locks_strict()
        cur = locks.get(key) if isinstance(locks.get(key), dict) else {}
        if verified_published:
            if ts is not None:
                eff_ts = int(ts)
            elif cur.get("ts_unknown") or cur.get("prior_ts_unknown") or (cur and int(cur.get("ts") or 0) <= 0 and int(cur.get("prior_ts") or 0) <= 0):
                eff_ts = 0
            else:
                eff_ts = int(cur.get("prior_ts") or cur.get("ts") or int(time.time()))
            done_rec = {"status": "done", "ts": eff_ts, "media_id": str(media_id or ""), "owner_id": f"verified:{verified_by}"}
            if eff_ts <= 0:
                done_rec["ts_unknown"] = True
            locks[key] = done_rec
        else:
            locks.pop(key, None)
        _write_json(PUBLISH_INFLIGHT_FILE, locks)
    return {"pkg_id": pkg_id, "platform": platform, "resolved_as": "published" if verified_published else "confirmed_not_published", "media_id": media_id}


def enqueue_publish_retry(pkg_id: str, platform: str, reason: str, delay_sec: int = 300) -> tuple[bool, int]:
    key = f"{pkg_id}:{platform}"
    now = int(time.time())
    with _state_lock(RETRY_QUEUE_FILE.with_suffix(".lock")):
        q = _read_retry_queue_strict()
        cur = q.get(key) or {"pkg_id": pkg_id, "platform": platform, "attempts": 0}
        attempts = int(cur.get("attempts") or 0) + 1
        if attempts > MAX_PUBLISH_RETRY_CYCLES:
            q.pop(key, None)
            _write_json(RETRY_QUEUE_FILE, q)
            return False, attempts
        # V4.63 (بند ٥د): تأخير تصاعدي حقيقي 3600 → 43200 ثانية (بحد أدنى delay_sec اللي طلبه المتصل).
        exp_delay = min(int(PUBLISH_RETRY_BASE_SEC) * (2 ** max(0, attempts - 1)), int(PUBLISH_RETRY_MAX_SEC))
        q[key] = {
            "pkg_id": pkg_id,
            "platform": platform,
            "attempts": attempts,
            "defer_count": int(cur.get("defer_count") or 0),
            "next_retry_ts": now + max(30, int(delay_sec), exp_delay),
            "reason": str(reason)[:200],
            "updated_at": now,
        }
        _write_json(RETRY_QUEUE_FILE, q)
        return True, attempts


def defer_publish_retry(
    pkg_id: str,
    platform: str,
    *,
    delay_sec: int = 1800,
    reason: str = "",
    max_defers: int | None = None,
) -> tuple[bool, int]:
    """
    يؤجّل موعد المحاولة التالية في retry_queue.json بسقف 8 تأجيلات فعلية (`MAX_PUBLISH_DEFER_CYCLES` = 8) (V4.21):
      - يحفظ `attempts` كما هو (لا يرفع عدّاد الأعطال)، ويزيد `defer_count` (من 1 حتى 8 تبقى مؤجلة).
      - عند تجاوز السقف (`defer_count > cap`، أي في المحاولة التاسعة) يحذف المدخل نهائياً ويعيد `(False, defer_count)`.
      - إذا كان المدخل غير موجود في الطابور يعيد `(False, 0)` دون إشعار استنفاد.
    """
    key = f"{pkg_id}:{platform}"
    now = int(time.time())
    cap = max(1, int(max_defers if max_defers is not None else MAX_PUBLISH_DEFER_CYCLES))
    with _state_lock(RETRY_QUEUE_FILE.with_suffix(".lock")):
        q = _read_retry_queue_strict()
        if key not in q or not isinstance(q[key], dict):
            return False, 0
        defer_count = int(q[key].get("defer_count") or 0) + 1
        if defer_count > cap:
            q.pop(key, None)
            _write_json(RETRY_QUEUE_FILE, q)
            return False, defer_count
        q[key]["defer_count"] = defer_count
        q[key]["next_retry_ts"] = now + max(60, int(delay_sec))
        if reason:
            q[key]["reason"] = str(reason)[:200]
        q[key]["updated_at"] = now
        _write_json(RETRY_QUEUE_FILE, q)
        return True, defer_count


PUBLISH_RETRY_MAX_AGE_SEC = 6 * 3600          # V4.63 (إصلاح ٦): أقدم من كده = مدخل ميت
PUBLISH_RETRY_MAX_OVERDUE_SEC = 2 * 3600      # متأخر أكتر من كده = مينفعش يعلّق السلوتات


def _publish_retry_entry_is_stale(entry: dict, now_ts: int) -> bool:
    """V4.63 (إصلاح ٦): مدخل طابور قديم/متأخر جداً بيتشال بدل ما يعلّق كل السلوتات."""
    if not isinstance(entry, dict):
        return True
    try:
        updated = int(entry.get("updated_at") or entry.get("ts") or 0)
        next_ts = int(entry.get("next_retry_ts") or 0)
    except Exception:
        return True
    if updated > 0 and (now_ts - updated) > PUBLISH_RETRY_MAX_AGE_SEC:
        return True
    if next_ts > 0 and (now_ts - next_ts) > PUBLISH_RETRY_MAX_OVERDUE_SEC:
        return True
    return False


def get_due_publish_retries() -> list[dict]:
    now = int(time.time())
    q = _read_retry_queue_strict()
    due: list[dict] = []
    stale_keys: list[str] = []
    for k, v in q.items():
        if not isinstance(v, dict):
            stale_keys.append(str(k))
            continue
        if int(v.get("next_retry_ts") or 0) > now:
            continue
        if _publish_retry_entry_is_stale(v, now):
            stale_keys.append(str(k))
            continue
        due.append(dict(v))
    if stale_keys:
        with _state_lock(RETRY_QUEUE_FILE.with_suffix(".lock")):
            q2 = _read_retry_queue_strict()
            for k in stale_keys:
                q2.pop(k, None)
            _write_json(RETRY_QUEUE_FILE, q2)
        append_audit_log({"action": "publish_retry_entries_dropped_stale", "keys": stale_keys[:20], "count": len(stale_keys)})
    return due


def clear_publish_retry(pkg_id: str, platform: str):
    key = f"{pkg_id}:{platform}"
    with _state_lock(RETRY_QUEUE_FILE.with_suffix(".lock")):
        q = _read_retry_queue_strict()
        if key in q:
            q.pop(key, None)
            _write_json(RETRY_QUEUE_FILE, q)


def new_pkg_id() -> str:
    return uuid.uuid4().hex[:8]


def required_platforms_for_package(pkg_data: dict) -> set[str]:
    if not isinstance(pkg_data, dict):
        return {"ig", "fb"}
    explicit = pkg_data.get("required_platforms")
    if isinstance(explicit, list) and explicit:
        valid = {str(x).strip().lower() for x in explicit if str(x).strip().lower() in ("ig", "fb", "tg")}
        if valid:
            return valid
    fmt = str(pkg_data.get("format") or "").strip().lower()
    if fmt == "text_post":
        return {"fb"}
    return {"ig", "fb"}


def _retry_queue_pkg_ids() -> set[str]:
    q = _read_json(RETRY_QUEUE_FILE, {}, critical=False)
    if not isinstance(q, dict):
        return set()
    return {str(v.get("pkg_id") or "") for v in q.values() if isinstance(v, dict) and v.get("pkg_id")}


# كاش خفيف متحقق بـ (mtime_ns, st_size) لبيانات فحص الطابور (V4.10):
# يبقي توقيت cleanup_old_packages وسلوكه كما هو 100% لكنه يمنع إعادة فتح/تحليل مئات الملفات غير المتغيرة كل دورة!
_QUEUE_META_CACHE: dict[str, tuple[int, int, dict]] = {}


def _read_queue_meta_cached(path: Path, is_pkg: bool) -> dict:
    st = path.stat()
    key = str(path)
    hit = _QUEUE_META_CACHE.get(key)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return hit[2]
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected dict in {path.name}, got {type(raw).__name__}")
    if is_pkg:
        meta = {
            "pkg_id": str(raw.get("pkg_id") or path.stem.replace("pkg_", "", 1)),
            "format": str(raw.get("format") or ""),
            "required_platforms": raw.get("required_platforms"),
            "selected_target": raw.get("selected_target"),
            "published_state": str(raw.get("published_state") or ""),
            "ig_media_id": str(raw.get("ig_media_id") or ""),
            "fb_post_id": str(raw.get("fb_post_id") or ""),
            "tg_message_id": str(raw.get("tg_message_id") or ""),
            "legacy_platform_status": str(raw.get("legacy_platform_status") or ""),
            "review_status": str(raw.get("review_status") or ""),
            "platform_statuses": raw.get("platform_statuses") if isinstance(raw.get("platform_statuses"), dict) else {},
            "created_at": int(raw.get("created_at") or 0),
        }
    else:
        meta = {
            "pkg_id": str(raw.get("pkg_id") or path.stem.replace("report_", "", 1)),
            "generated_at": int(raw.get("generated_at") or 0),
        }
    if len(_QUEUE_META_CACHE) > 2000:
        _QUEUE_META_CACHE.clear()
    _QUEUE_META_CACHE[key] = (st.st_mtime_ns, st.st_size, meta)
    return meta


def _prime_queue_meta_cache(path: Path, raw: dict, is_pkg: bool):
    try:
        st = path.stat()
        if is_pkg:
            meta = {
                "pkg_id": str(raw.get("pkg_id") or path.stem.replace("pkg_", "", 1)),
                "format": str(raw.get("format") or ""),
                "required_platforms": raw.get("required_platforms"),
                "selected_target": raw.get("selected_target"),
                "published_state": str(raw.get("published_state") or ""),
                "ig_media_id": str(raw.get("ig_media_id") or ""),
                "fb_post_id": str(raw.get("fb_post_id") or ""),
                "tg_message_id": str(raw.get("tg_message_id") or ""),
                "legacy_platform_status": str(raw.get("legacy_platform_status") or ""),
                "review_status": str(raw.get("review_status") or ""),
                "platform_statuses": raw.get("platform_statuses") if isinstance(raw.get("platform_statuses"), dict) else {},
                "created_at": int(raw.get("created_at") or 0),
            }
        else:
            meta = {
                "pkg_id": str(raw.get("pkg_id") or path.stem.replace("report_", "", 1)),
                "generated_at": int(raw.get("generated_at") or 0),
            }
        _QUEUE_META_CACHE[str(path)] = (st.st_mtime_ns, st.st_size, meta)
    except Exception:
        _QUEUE_META_CACHE.pop(str(path), None)


def is_package_pending_review(pkg_data: dict, retry_pkg_ids: set[str] | None = None, uncertain_pkg_ids: set[str] | None = None) -> bool:
    if not isinstance(pkg_data, dict):
        return False
    pid = str(pkg_data.get("pkg_id") or "").strip()
    r_ids = retry_pkg_ids if retry_pkg_ids is not None else _retry_queue_pkg_ids()
    if pid and pid in r_ids:
        return True
    # أي حزمة قديمة موسومة كملتبسة في الترحيل تبقى معلّقة ومحمية دائماً!
    if str(pkg_data.get("legacy_platform_status") or "") == "ambiguous_left_for_review":
        return True
    if str(pkg_data.get("review_status") or "") in ("uncertain_hold", "deferred_same_voice"):
        return True
    ps_map = pkg_data.get("platform_statuses")
    if isinstance(ps_map, dict) and any(isinstance(v, dict) and v.get("status") == "uncertain" for v in ps_map.values()):
        return True
    if pid:
        if uncertain_pkg_ids is not None:
            if pid in uncertain_pkg_ids:
                return True
        else:
            cur_locks = get_publish_inflight_locks()
            for plat in ("ig", "fb"):
                lk_entry = cur_locks.get(f"{pid}:{plat}")
                if isinstance(lk_entry, dict) and lk_entry.get("status") == "uncertain":
                    return True

    req = required_platforms_for_package(pkg_data)
    pub_state = str(pkg_data.get("published_state") or "").strip().lower()
    done_plats: set[str] = set()
    if pub_state == "both":
        done_plats.update({"ig", "fb"})
    elif pub_state in ("ig", "fb", "tg"):
        done_plats.add(pub_state)
    if pkg_data.get("ig_media_id"):
        done_plats.add("ig")
    if pkg_data.get("fb_post_id"):
        done_plats.add("fb")
    if pkg_data.get("tg_message_id"):
        done_plats.add("tg")
    return not req.issubset(done_plats)


def cleanup_old_packages(max_age_days: int = 7, max_keep: int = 40):
    cleanup_orphan_tmp_files(min_age_sec=300)
    if not QUEUE_DIR.exists():
        return
    now = int(time.time())
    cutoff = now - max_age_days * 86400
    retry_ids = _retry_queue_pkg_ids()
    inflight_locks = get_publish_inflight_locks()
    uncertain_ids = {
        str(k).split(":", 1)[0]
        for k, v in inflight_locks.items()
        if isinstance(v, dict) and v.get("status") == "uncertain"
    }
    protected_pkg_ids: set[str] = set(retry_ids) | uncertain_ids
    # V4.63 (بند ٥و): مفاتيح الهولد (صوت/ميديا) محمية من التنضيف — الحزمة المستنية مش «قديمة».
    try:
        for _hv in load_pending_voice_reels().values():
            if isinstance(_hv, dict) and str(_hv.get("status") or "") in ("waiting_voice", "pending_media"):
                _hp = str(_hv.get("pkg_id") or "")
                if _hp:
                    protected_pkg_ids.add(_hp)
    except Exception:
        pass

    prunable_pkgs: list[tuple[int, Path]] = []
    for p in QUEUE_DIR.glob("pkg_*.json"):
        try:
            meta = _read_queue_meta_cached(p, is_pkg=True)
            pid = meta["pkg_id"]
            if is_package_pending_review(meta, retry_pkg_ids=retry_ids, uncertain_pkg_ids=uncertain_ids):
                protected_pkg_ids.add(pid)
                continue
            ts = int(meta.get("created_at") or 0)
            if ts > 0 and ts < cutoff:
                p.unlink(missing_ok=True)
                _QUEUE_META_CACHE.pop(str(p), None)
                continue
            prunable_pkgs.append((ts, p))
        except Exception as exc:
            _QUEUE_META_CACHE.pop(str(p), None)
            q_p = _quarantine_corrupt_file(p)
            q_name = q_p.name if q_p else "err"
            log_warning("memory", f"cleanup_old_packages corrupt {p.name} -> {q_name}", exc)
            _notify_corrupt_queue_package(p.name, q_name)
    if len(prunable_pkgs) > max_keep:
        prunable_pkgs.sort(key=lambda x: x[0])
        for _, old_p in prunable_pkgs[: len(prunable_pkgs) - max_keep]:
            old_p.unlink(missing_ok=True)
            _QUEUE_META_CACHE.pop(str(old_p), None)

    prunable_reports: list[tuple[int, Path]] = []
    for rp in QUEUE_DIR.glob("report_*.json"):
        try:
            meta = _read_queue_meta_cached(rp, is_pkg=False)
            r_pid = meta["pkg_id"]
            if r_pid in protected_pkg_ids:
                continue
            ts = int(meta.get("generated_at") or 0)
            if ts > 0 and ts < cutoff:
                rp.unlink(missing_ok=True)
                _QUEUE_META_CACHE.pop(str(rp), None)
                continue
            prunable_reports.append((ts, rp))
        except Exception as exc:
            _QUEUE_META_CACHE.pop(str(rp), None)
            q_p = _quarantine_corrupt_file(rp)
            q_name = q_p.name if q_p else "err"
            log_warning("memory", f"cleanup_old_packages corrupt {rp.name} -> {q_name}", exc)
    if len(prunable_reports) > max_keep:
        prunable_reports.sort(key=lambda x: x[0])
        for _, old_rp in prunable_reports[: len(prunable_reports) - max_keep]:
            old_rp.unlink(missing_ok=True)
            _QUEUE_META_CACHE.pop(str(old_rp), None)


# ==================== V4.71 (بند ١): ممنوع تسريب حزمة اختبار محلي للطابور الحقيقي ====================
LOCAL_FIXTURE_EVO_TAGS = ("local_test_fixture",)
LOCAL_FIXTURE_STATUSES = ("local_fixture_skipped", "local_offline_fixture")


# V4.71 (بند ١): الحارس مفعّل دايماً في الإنتاج. السويت المعزول بيفتحه صراحةً (patch) في اختبارات
# ميكانيكا النشر اللي بتبني حزمة fixture عن قصد — ومفيش أي مسار إنتاجي بيقفل الحارس ده.
LOCAL_FIXTURE_QUEUE_GUARD = True


class LocalFixtureQueueError(ValueError):
    """محاولة كتابة/تعديل حزمة اختبار محلي في الطابور الحقيقي — ممنوع من الأساس."""


def is_local_fixture_package(pkg: dict) -> bool:
    """حزمة اختبار محلي / مسودة أوفلاين: معناها مفيش تحقق شبكة عليها، فممنوع تدخل الطابور الإنتاجي."""
    if not isinstance(pkg, dict):
        return False
    if pkg.get("local_test") is True:
        return True
    if str(pkg.get("evo_tag") or "").strip() in LOCAL_FIXTURE_EVO_TAGS:
        return True
    for field in ("quote_verification", "source_verification", "source_grounding"):
        rep = pkg.get(field) or {}
        if isinstance(rep, dict) and str(rep.get("status") or "").strip() in LOCAL_FIXTURE_STATUSES:
            return True
    return False


def purge_local_fixture_packages(dry_run: bool = False) -> dict:
    """V4.71 (بند ١): ترميج — بيمسح أي حزمة اختبار محلي اتسرّبت للطابور الحقيقي (زي pkg_35b78539 وpkg_cd386d46)."""
    removed: list[str] = []
    scanned = 0
    if not QUEUE_DIR.exists():
        return {"scanned": 0, "removed": [], "reason": "queue_dir_missing"}
    for p_path in sorted(QUEUE_DIR.glob("pkg_*.json")):
        scanned += 1
        try:
            data = _read_json(p_path, {}, critical=False)
        except Exception:
            continue
        if not is_local_fixture_package(data if isinstance(data, dict) else {}):
            continue
        clean = p_path.stem.replace("pkg_", "", 1)
        removed.append(clean)
        if dry_run:
            continue
        try:
            p_path.unlink(missing_ok=True)
            (QUEUE_DIR / f"report_{clean}.json").unlink(missing_ok=True)
            (QUEUE_DIR / f".pkg_{clean}.lock").unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            log_warning("memory", f"purge_local_fixture({clean})", exc)
    if removed and not dry_run:
        try:
            append_audit_log({"action": "local_fixture_packages_purged", "count": len(removed), "pkg_ids": removed[:20]})
        except Exception:
            pass
    return {"scanned": scanned, "removed": removed, "reason": "ok"}


def save_package(pkg: dict) -> Path:
    # V4.71 (بند ١): الحزمة المحلية المعزولة بتتحفظ في مجلد التشغيل المعزول (main.py)، مش هنا.
    if LOCAL_FIXTURE_QUEUE_GUARD and is_local_fixture_package(pkg):
        raise LocalFixtureQueueError(
            f"ممنوع حفظ حزمة اختبار محلي في الطابور الحقيقي (pkg_id={pkg.get('pkg_id')!r}) — "
            "الحزم دي بلا تحقق شبكة وممنوع تتنشر."
        )
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    pkg.setdefault("created_at", int(time.time()))
    cleanup_old_packages(max_age_days=7, max_keep=40)
    path = QUEUE_DIR / f"pkg_{pkg['pkg_id']}.json"
    _write_json(path, pkg)
    _prime_queue_meta_cache(path, pkg, is_pkg=True)
    return path


def save_build_report(pkg_id: str, report: dict) -> Path:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    report["pkg_id"] = pkg_id
    report["generated_at"] = int(time.time())
    report_path = QUEUE_DIR / f"report_{pkg_id}.json"
    _write_json(report_path, report)
    _prime_queue_meta_cache(report_path, report, is_pkg=False)
    _write_json(LAST_BUILD_REPORT_FILE, report)
    cleanup_old_packages(max_age_days=7, max_keep=40)
    return report_path


def record_batch_pkg_ids(pkg_ids: list[str]):
    _write_json(LAST_BATCH_MARKER, pkg_ids)


def load_batch_pkg_ids() -> list[str]:
    data = _read_json(LAST_BATCH_MARKER, [], critical=False)
    return [str(x) for x in data] if isinstance(data, list) else []


def load_package(pkg_id: str = "") -> dict:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    if not clean:
        ids = load_batch_pkg_ids()
        clean = re.sub(r"[^a-zA-Z0-9_-]", "", ids[-1]) if ids else ""
    path = QUEUE_DIR / f"pkg_{clean}.json"
    if not path.exists():
        raise FileNotFoundError(f"لم يتم العثور على حزمة المنشور #{clean}.")
    return _read_json(path, {}, critical=True)


def reject_and_delete_package(pkg_id: str) -> dict:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    path = QUEUE_DIR / f"pkg_{clean}.json"

    if not path.exists():
        ser = load_series_state()
        ep_from_state = int((ser.get("reserved_packages") or {}).get(clean) or 0)
        already_in_hist = any(it.get("pkg_id") == clean for it in load_published_history()) or any(it.get("pkg_id") == clean for it in load_published_archive())
        if already_in_hist:
            return {"found": True, "already_published": True, "rolled_back_episode": 0, "title": ""}
        if ep_from_state > 0 and release_episode_number(ep_from_state, pkg_id=clean):
            append_audit_log({"action": "reject_after_expiry", "pkg_id": clean, "rolled_back_episode": ep_from_state})
            return {"found": True, "already_published": False, "rolled_back_episode": ep_from_state, "title": ""}
        return {"found": False, "already_published": False, "rolled_back_episode": 0, "title": ""}

    pkg = _read_json(path, {}, critical=False)
    if pkg.get("published_state") or pkg.get("ig_media_id") or pkg.get("fb_post_id") or pkg.get("tg_message_id") or pkg.get("tg_channel_posted"):
        return {"found": True, "already_published": True, "rolled_back_episode": 0, "title": pkg.get("title", "")}

    ep = int(pkg.get("episode_number") or 0)
    rolled = 0
    if pkg.get("format") == "reel" and ep > 0:
        if release_episode_number(ep, pkg_id=clean):
            rolled = ep

    record_idea_status(
        clean,
        title=pkg.get("title", ""),
        core_concept=pkg.get("core_concept", ""),
        pillar=pkg.get("pillar", ""),
        fmt=pkg.get("format", ""),
        status="rejected",
        reason="رفض المالك من المعاينة",
    )
    path.unlink(missing_ok=True)
    append_audit_log({"action": "reject", "pkg_id": clean, "title": pkg.get("title", ""), "rolled_back_episode": rolled})
    return {"found": True, "already_published": False, "title": pkg.get("title", ""), "rolled_back_episode": rolled}


def format_slot_ar(slot_name: str) -> str:
    s = (slot_name or "").strip().lower()
    for cfg in DAILY_SLOTS_SCHEDULE:
        if cfg["slot"] == s:
            return cfg["label_ar"]
    mapping = {
        "morning": "صباحي", "morning_auto": "صباحي",
        "evening": "مسائي", "evening_auto": "مسائي",
        "daily_auto": "الجدول اليومي (13 موعد)",
        "reel": "ريلز", "carousel": "كاروسيل", "card": "بطاقة",
        "story_photo": "حكاية في صورة", "text_post": "بوست نصي",
    }
    return mapping.get(s, slot_name or "مجدول")


def load_schedule_state() -> dict:
    st = _read_json(SCHEDULE_STATE_FILE, None, critical=False)
    if not isinstance(st, dict):
        st = {
            "last_morning_date": "",
            "last_evening_date": "",
            "daily_slots_done": {},
            "last_paused_alert_date": "",
            "last_skipped_slot": "",
            "last_skipped_reason": "",
            "last_skipped_at": "",
            "skipped_slots_log": [],
            "last_slot_run_ts": 0,
        }
    st.setdefault("last_paused_alert_date", "")
    st.setdefault("last_skipped_slot", "")
    st.setdefault("last_skipped_reason", "")
    st.setdefault("last_skipped_at", "")
    if not isinstance(st.get("daily_slots_done"), dict):
        st["daily_slots_done"] = {}
    if not isinstance(st.get("skipped_slots_log"), list):
        st["skipped_slots_log"] = []
    # V4.71 (بند ٤): نفس التخطي كان بيتسجل مرتين (ts متطابق) — القراءة بترجّع قايمة نضيفة بلا تكرار.
    st["skipped_slots_log"] = _dedupe_skipped_log(st.get("skipped_slots_log") or [])
    return st


SKIPPED_SLOT_DEDUPE_SEC = 120


def _dedupe_skipped_log(rows: list) -> list:
    """V4.71 (بند ٤): يشيل أي مدخل مكرر (نفس السلوت + نفس السبب خلال نافذة قصيرة، أو نفس ts بالظبط)."""
    out: list = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            ts_v = int(row.get("ts") or 0)
        except Exception:
            ts_v = 0
        slot_v = str(row.get("slot") or "")
        reason_v = str(row.get("reason") or "")
        dup = False
        for prev in reversed(out[-5:]):
            try:
                prev_ts = int(prev.get("ts") or 0)
            except Exception:
                prev_ts = 0
            if str(prev.get("slot") or "") != slot_v or str(prev.get("reason") or "") != reason_v:
                continue
            if prev_ts == ts_v or abs(ts_v - prev_ts) <= SKIPPED_SLOT_DEDUPE_SEC:
                dup = True
                break
        if not dup:
            out.append(row)
    return out[-50:]


def resolve_active_daily_slot(cairo_dt: datetime.datetime) -> tuple[dict | None, str]:
    st = load_schedule_state()
    today_str = cairo_dt.date().isoformat()
    done_today = set(st.get("daily_slots_done", {}).get(today_str) or [])
    hour = cairo_dt.hour

    # V4.63 (عيب هـ): ترقية «ساعة الذروة» اتشالت. كانت بتحوّل سلوت كارت/كاروسيل لريل
    # فتكسر توزيع الـ13 موعد (والريل ليه مواعيده الثابتة: 12 و16 و18 و20 و22).
    # V4.63 (بند ٦): تطابق الساعة بالظبط (13 موعد، كل موعد ساعة واحدة) — مفيش نوافذ متراكبة.
    for raw_cfg in DAILY_SLOTS_SCHEDULE:
        if int(raw_cfg["cairo_start"]) == hour:
            if raw_cfg["slot"] in done_today:
                break
            return dict(raw_cfg), "in_window"
    # V5.28 (بند ٣٤٣): كرون GitHub بيتأخر عادي؛ قبل كده أي تأخير يعدّي الدقيقة ٥٩ معناه
    # السلوت يضيع خالص. دلوقتي بنقبل السلوت جوه [start, start+60+CAIRO_SLOT_GRACE_MIN)
    # — الأحدث أولاً، وبس لو مش متعمول، عشان مانرجعش سلوت الساعة اللي فاتت بالغلط.
    minutes = int(cairo_dt.hour) * 60 + int(cairo_dt.minute)
    grace = int(CAIRO_SLOT_GRACE_MIN)
    best = None
    for raw_cfg in DAILY_SLOTS_SCHEDULE:
        start = int(raw_cfg["cairo_start"]) * 60
        if not (start <= minutes < start + 60 + grace):
            continue
        if raw_cfg["slot"] in done_today:
            continue
        if best is None or int(raw_cfg["cairo_start"]) > int(best["cairo_start"]):
            best = raw_cfg
    if best is not None:
        return dict(best), f"in_window_grace+{grace}m"
    return None, f"outside_13_slot_window_h{hour}"


def missed_slots_today(cairo_dt: datetime.datetime) -> list:
    """V5.28 (بند ٣٤٣): فتحات النهاردة اللي نافذتها عدّت ولسه مااتعملتش — طابور التعويض."""
    st = load_schedule_state()
    today_str = cairo_dt.date().isoformat()
    done_today = set(st.get("daily_slots_done", {}).get(today_str) or [])
    minutes = int(cairo_dt.hour) * 60 + int(cairo_dt.minute)
    grace = int(CAIRO_SLOT_GRACE_MIN)
    out = []
    for cfg in DAILY_SLOTS_SCHEDULE:
        if cfg["slot"] in done_today:
            continue
        end = int(cfg["cairo_start"]) * 60 + 60 + grace
        if minutes >= end:
            out.append(dict(cfg))
    return out


def should_run_scheduled_slot(slot_name: str, cairo_dt: datetime.datetime) -> tuple[bool, str]:
    st = load_schedule_state()
    today_str = cairo_dt.date().isoformat()
    hour = cairo_dt.hour

    if slot_name == "daily_auto":
        cfg, reason = resolve_active_daily_slot(cairo_dt)
        return (cfg is not None), (cfg["slot"] if cfg else reason)

    if slot_name == "morning":
        if st.get("last_morning_date") == today_str:
            return False, "already_ran_today"
        if 8 <= hour <= 11:
            return True, "in_window"
        return False, f"outside_window_h{hour}"

    if slot_name == "evening":
        if st.get("last_evening_date") == today_str:
            return False, "already_ran_today"
        if 20 <= hour <= 23:
            return True, "in_window"
        return False, f"outside_window_h{hour}"

    done_today = set(st.get("daily_slots_done", {}).get(today_str) or [])
    for cfg in DAILY_SLOTS_SCHEDULE:
        if cfg["slot"] == slot_name:
            if slot_name in done_today:
                return False, "already_ran_today"
            # V4.63 (بند ٦): نفس قاعدة التطابق بالظبط في المسار اليدوي.
            if int(cfg["cairo_start"]) == hour:
                return True, "in_window"
            return False, f"outside_window_h{hour}"

    return False, "unknown_slot"


def mark_scheduled_slot_done(slot_name: str, cairo_date_str: str):
    st = load_schedule_state()
    if slot_name == "morning":
        st["last_morning_date"] = cairo_date_str
    elif slot_name == "evening":
        st["last_evening_date"] = cairo_date_str
    else:
        done_map = st.get("daily_slots_done") or {}
        for old_d in sorted(done_map.keys())[:-7]:
            if old_d != cairo_date_str:
                done_map.pop(old_d, None)
        lst = list(done_map.get(cairo_date_str) or [])
        if slot_name not in lst:
            lst.append(slot_name)
        done_map[cairo_date_str] = lst
        st["daily_slots_done"] = done_map
        if slot_name.startswith("slot_01"):
            st["last_morning_date"] = cairo_date_str
        elif slot_name.startswith("slot_07") or slot_name.startswith("slot_08"):
            st["last_evening_date"] = cairo_date_str
    st["last_slot_run_ts"] = int(time.time())
    _write_json(SCHEDULE_STATE_FILE, st)


def should_send_paused_alert_today(cairo_date_str: str) -> bool:
    st = load_schedule_state()
    return st.get("last_paused_alert_date") != cairo_date_str


def mark_paused_alert_sent_today(cairo_date_str: str):
    st = load_schedule_state()
    st["last_paused_alert_date"] = cairo_date_str
    _write_json(SCHEDULE_STATE_FILE, st)


def record_skipped_slot(slot_name: str, reason: str, cairo_dt_str: str):
    st = load_schedule_state()
    ar_label = format_slot_ar(slot_name)
    st["last_skipped_slot"] = ar_label
    st["last_skipped_reason"] = reason[:160]
    st["last_skipped_at"] = cairo_dt_str
    log_list = st.get("skipped_slots_log") or []
    # V4.71 (بند ٤): record_skipped_slot بيتنادى مرتين لنفس التخطي (مسار خارج النافذة + مسار حارس
    # التكرار) — كان بيكتب مدخلين متطابقين. ممنوع تكرار لنفس (السلوت + السبب) خلال SKIPPED_SLOT_DEDUPE_SEC.
    entry = {"ts": int(time.time()), "slot": ar_label, "reason": reason[:160], "at": cairo_dt_str}
    duplicate = False
    for prev in reversed(log_list[-5:]):
        if not isinstance(prev, dict):
            continue
        if str(prev.get("slot") or "") != ar_label or str(prev.get("reason") or "") != entry["reason"]:
            continue
        try:
            prev_ts = int(prev.get("ts") or 0)
        except Exception:
            prev_ts = 0
        if prev_ts == entry["ts"] or abs(entry["ts"] - prev_ts) <= SKIPPED_SLOT_DEDUPE_SEC:
            duplicate = True
            break
    if not duplicate:
        log_list.append(entry)
    st["skipped_slots_log"] = _dedupe_skipped_log(log_list)
    _write_json(SCHEDULE_STATE_FILE, st)


def count_skipped_slots_last_7_days() -> int:
    st = load_schedule_state()
    cutoff = int(time.time()) - 7 * 86400
    return sum(1 for item in (st.get("skipped_slots_log") or []) if int(item.get("ts") or 0) >= cutoff)


def has_recent_activity_within_hours(hours: float = 1.5, slot_name: str = "") -> tuple[bool, str]:
    cutoff = int(time.time()) - int(hours * 3600)
    for item in reversed(load_published_history()):
        ts = int(item.get("published_at") or 0)
        if ts >= cutoff:
            if not slot_name or item.get("scheduled_slot") == slot_name:
                return True, f"published:{item.get('title', item.get('pkg_id', ''))}"
    if QUEUE_DIR.exists():
        for p in QUEUE_DIR.glob("pkg_*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                ts = int(data.get("created_at") or 0)
                if ts >= cutoff and data.get("is_scheduled"):
                    if not slot_name or data.get("scheduled_slot") == slot_name:
                        return True, f"queued:{data.get('title', p.stem)}"
            except Exception as exc:
                q_p = _quarantine_corrupt_file(p)
                q_name = q_p.name if q_p else "err"
                log_warning("memory", f"corrupt queue package quarantined ({p.name} -> {q_name})", exc)
                _notify_corrupt_queue_package(p.name, q_name)
    return False, ""


def load_analytics_history() -> dict:
    data = _read_json(ANALYTICS_HISTORY_FILE, None, critical=False)
    if not isinstance(data, dict):
        data = {"snapshots": [], "viral_alerted_ids": []}
    if not isinstance(data.get("snapshots"), list):
        data["snapshots"] = []
    if not isinstance(data.get("viral_alerted_ids"), list):
        data["viral_alerted_ids"] = []
    return data


def save_analytics_history(data: dict):
    data["snapshots"] = (data.get("snapshots") or [])[-120:]
    data["viral_alerted_ids"] = (data.get("viral_alerted_ids") or [])[-200:]
    _write_json(ANALYTICS_HISTORY_FILE, data)


def append_analytics_snapshot(snapshot: dict):
    hist = load_analytics_history()
    hist["snapshots"].append(snapshot)
    save_analytics_history(hist)


def load_real_revenue_summary(days: int = 30) -> tuple[bool, str]:
    data = _read_json(REVENUE_FILE, None, critical=False)
    entries = data.get("entries", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not entries:
        return False, "غير متاح"

    cutoff_date = (today_cairo() - datetime.timedelta(days=days)).isoformat()
    totals_by_currency: dict[str, float] = {}
    sources: set[str] = set()
    for e in entries:
        try:
            amount = float(e.get("amount") or 0)
            if amount <= 0:
                continue
            dt_str = str(e.get("date") or "")
            if dt_str and dt_str < cutoff_date:
                continue
            cur = str(e.get("currency") or "USD").upper()
            totals_by_currency[cur] = totals_by_currency.get(cur, 0.0) + amount
            src = str(e.get("source") or "").strip()
            if src:
                sources.add(src)
        except Exception:
            continue

    if not totals_by_currency:
        return False, "غير متاح"

    parts = [f"{amt:,.2f} {cur}" for cur, amt in sorted(totals_by_currency.items())]
    src_note = f" ({'، '.join(sorted(sources))})" if sources else ""
    return True, " + ".join(parts) + src_note


def record_reel_attempt(title: str, status: str, elapsed_s: float, error: str = ""):
    append_audit_log({
        "action": "reel_attempt",
        "title": (title or "ريلز")[:80],
        "status": status,
        "elapsed_s": round(float(elapsed_s), 1),
        "error": (error or "")[:140],
    })


def get_recent_reel_attempts(limit: int = 3) -> list[dict]:
    """
    آخر محاولات الريلز (V4.47 بند 2): من السجل الحالي، ولو مش كفاية (بعد التدوير) بيكمّل من
    الأرشيف المضغوط قبل ما يرجع فاضي/ناقص — عشان قرارات إعادة المحاولة ماتضيعش بعد التدوير.
    """
    limit = max(1, int(limit))
    audits = _read_json(AUDIT_LOG_FILE, [], critical=False)
    attempts = [a for a in audits if isinstance(a, dict) and a.get("action") == "reel_attempt"] if isinstance(audits, list) else []
    if len(attempts) < limit:
        archived = [
            a for a in _read_audit_archive_entries()
            if isinstance(a, dict) and a.get("action") == "reel_attempt"
        ]
        if archived:
            seen = {(a.get("ts"), a.get("title"), a.get("status")) for a in attempts}
            older = [a for a in archived if (a.get("ts"), a.get("title"), a.get("status")) not in seen]
            attempts = older + attempts
    return attempts[-limit:]


def compute_content_version_hash(obj: dict, *, override_caption: str = "") -> str:
    cap = (override_caption or obj.get("caption") or "").strip()
    scenes_nar = [str(s.get("narration") or "").strip() for s in (obj.get("scenes") or []) if isinstance(s, dict)]
    slides_norm = [
        {"title": str(sl.get("title") or "").strip(), "body": str(sl.get("body") or sl.get("text") or "").strip()}
        if isinstance(sl, dict) else str(sl).strip()
        for sl in (obj.get("slides") or [])
    ]
    sv = obj.get("source_verification") if isinstance(obj.get("source_verification"), dict) else {}
    ev_url = str(obj.get("evidence_url") or sv.get("evidence_url") or "").strip()
    ev_exc = str(obj.get("evidence_excerpt") or sv.get("evidence_excerpt") or "").strip()

    payload = {
        "format": str(obj.get("format") or ""),
        "title": str(obj.get("title") or "").strip(),
        "core_concept": str(obj.get("core_concept") or "").strip(),
        "source_reference": str(obj.get("source_reference") or "").strip(),
        "caption": cap,
        "quote": str(obj.get("quote") or "").strip(),
        "reflection": str(obj.get("reflection") or "").strip(),
        "post_body": str(obj.get("post_body") or "").strip(),
        "body_excerpt": str(obj.get("body_excerpt") or "").strip(),
        "scenes": scenes_nar,
        "slides": slides_norm,
        "file_ids": [str(x) for x in (obj.get("file_ids") or [])],
        "audio_file_id": str(obj.get("audio_file_id") or ""),
        "voice_name": str(obj.get("voice_name") or ""),
        "cover_file_id": str(obj.get("cover_file_id") or ""),
        "cover_release_url": str(obj.get("cover_release_url") or ""),
        "master_gdrive_id": str(obj.get("master_gdrive_id") or ""),
        "media_sha256": str(obj.get("media_sha256") or ""),
        "clip_ids": [str(x) for x in (obj.get("clip_ids") or [])],
        "evidence_url": ev_url,
        "evidence_excerpt": ev_exc,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def evaluate_publish_verification_gate(pkg: dict, *, effective_caption: str = "") -> tuple[bool, str, bool]:
    sv = pkg.get("source_verification")
    safety_flags = pkg.get("safety_flags") or []
    has_ambiguous_flag = any(str(f).startswith("review_required:") for f in safety_flags)

    current_hash = compute_content_version_hash(pkg, override_caption=effective_caption)
    reviewed_hash = str(pkg.get("reviewed_content_hash") or pkg.get("content_version_hash") or current_hash)

    is_verified_ok = False
    fail_reasons: list[str] = []

    if not isinstance(sv, dict) or not sv:
        fail_reasons.append("حالة التحقق من المصدر والادعاء غائبة (حزمة قديمة أو غير مفحوصة — مغلقة افتراضياً)")
    elif sv.get("status") in ("editorial_internal", "advice_only_no_claim"):
        is_verified_ok = True
    else:
        src_exists = bool(sv.get("source_exists"))
        claim_sup = bool(sv.get("claim_supported"))
        has_url = bool(str(sv.get("evidence_url") or "").strip())
        has_excerpt = bool(str(sv.get("evidence_excerpt") or "").strip())
        if pkg.get("source_verified") is True and src_exists and claim_sup and has_url and has_excerpt:
            is_verified_ok = True
        else:
            if not src_exists:
                fail_reasons.append("المرجع غير مثبت وجوده أو تعطلت خدمة التحقق")
            elif not claim_sup:
                fail_reasons.append(str(sv.get("reason") or "المرجع موجود لكنه لا يُسند الادعاء"))
            else:
                fail_reasons.append("ينقص رابط الدليل أو المقطع المرجعي الداعم للادعاء")

    if has_ambiguous_flag:
        # V4.70: مش كل review_required: «صيغة عربية ملتبسة» — التسمية بقت حسب نوع الفلاج نفسه.
        _flag_labels = {
            "review_required:unsupported_factual_claim": "ادعاء واقعي بلا مصدر متحقق",
            "review_required:ambiguous_arabic": "صيغة عربية ملتبسة تحتاج مراجعة بشرية",
        }
        _flags = [str(f) for f in safety_flags if str(f).startswith("review_required:")]
        _labels: list[str] = []
        for _f in _flags:
            _label = _flag_labels.get(_f)
            if not _label:
                _label = "صيغة عربية ملتبسة" if "ambiguous" in _f or "arabic" in _f else "ملاحظة تحريرية تحتاج مراجعة"
            if _label not in _labels:
                _labels.append(_label)
        fail_reasons.append("يحتوي النص على " + "، ".join(_labels) + " (" + ", ".join(_flags) + ")")

    ev_bound_hash = str(pkg.get("evidence_bound_hash") or "")
    if is_verified_ok and ev_bound_hash and ev_bound_hash != current_hash:
        is_verified_ok = False
        fail_reasons.append("تم تعديل المحتوى أو الوسائط أو الصوت بعد التحقق من الدليل — يلزم موافقة جديدة قبل النشر.")
    if is_verified_ok and pkg.get("voice_changed_requires_reapproval") is True:
        is_verified_ok = False
        fail_reasons.append("تم تغيير صوت المعاينة بعد التجهيز — يلزم موافقة يدوية جديدة على النسخة الحالية قبل النشر.")

    if is_verified_ok and not has_ambiguous_flag:
        return True, "VERIFIED", False

    ma = pkg.get("manual_approval")
    if isinstance(ma, dict) and ma.get("approved") is True:
        if ma.get("warning_shown") is not True:
            return False, "الموافقة اليدوية غير صالحة لأن التحذير لم يُعرض قبلها.", False
        ma_hash = str(ma.get("reviewed_content_hash") or ma.get("content_version_hash") or "")
        if ma_hash and ma_hash == current_hash and ma_hash == reviewed_hash:
            return True, "MANUAL_APPROVED_EXACT_VERSION", True
        return False, "الموافقة اليدوية المسجّلة لا تطابق نسخة المحتوى الحالية (تم تعديل النص بعد الموافقة — يلزم مراجعة جديدة).", False

    return False, " | ".join(fail_reasons) or "المحتوى غير متحقق منه ويتطلب مراجعة يدوية صريحة.", False


def approve_current_version(pkg_id: str, *, approved_by: str = "owner", note: str = "") -> dict:
    """V4.70: موافقة بضغطة واحدة على النسخة الحالية من الحزمة.

    المشكلة: أي تعديل بعد التحقق (تعديل كابشن/نص) بيخلّي `evidence_bound_hash` مختلف، فبوابة النشر
    بترفض برسالة «اتعدل المحتوى بعد التحقق» — ومفيش أي زر يخلي المالك يوافق على النسخة المعدلة.
    الدالة دي بتسجّل الموافقة على الهاش الحالي وتفتح الطريق للنشر، مع تسجيل واضح في الـaudit.
    """
    pkg = load_package(pkg_id)
    current_hash = compute_content_version_hash(pkg)
    gen_hash = str(pkg.get("generated_content_hash") or pkg.get("content_version_hash") or current_hash)
    pkg["generated_content_hash"] = gen_hash
    pkg["reviewed_content_hash"] = current_hash
    pkg["content_version_hash"] = current_hash
    pkg["content_modified_since_generation"] = (current_hash != gen_hash)
    pkg["evidence_bound_hash"] = current_hash
    pkg["review_warning_shown"] = True
    pkg["manual_approval"] = {
        "approved": True,
        "warning_shown": True,
        "generated_content_hash": gen_hash,
        "reviewed_content_hash": current_hash,
        "content_version_hash": current_hash,
        "approved_by": str(approved_by or "owner"),
        "approved_at": int(time.time()),
        "approved_current_version": True,
        "note": str(note or "موافقة على النسخة المعدلة بعد التحقق")[:200],
    }
    save_package(pkg)
    append_audit_log({
        "action": "explicit_manual_approval_current_version",
        "pkg_id": pkg_id,
        "generated_content_hash": gen_hash,
        "reviewed_content_hash": current_hash,
        "approved_by": pkg["manual_approval"]["approved_by"],
    })
    return pkg


def record_explicit_manual_approval(pkg_id: str, *, approved_by: str = "owner", note: str = "") -> dict:
    pkg = load_package(pkg_id)
    if pkg.get("review_warning_shown") is not True:
        raise RuntimeError(
            f"لا يمكن تسجيل موافقة يدوية للحزمة #{pkg_id} قبل عرض التحذير الصريح للمراجع."
        )
    reviewed_hash = compute_content_version_hash(pkg)
    # الحفاظ على generated_content_hash الأصلي دون مسح أبداً!
    gen_hash = str(pkg.get("generated_content_hash") or pkg.get("content_version_hash") or reviewed_hash)
    pkg["generated_content_hash"] = gen_hash
    pkg["reviewed_content_hash"] = reviewed_hash
    pkg["content_version_hash"] = reviewed_hash
    pkg["content_modified_since_generation"] = (reviewed_hash != gen_hash)
    approval = {
        "approved": True,
        "warning_shown": True,
        "generated_content_hash": gen_hash,
        "reviewed_content_hash": reviewed_hash,
        "content_version_hash": reviewed_hash,
        "approved_by": str(approved_by or "owner"),
        "approved_at": int(time.time()),
        "note": str(note or "")[:200],
    }
    pkg["manual_approval"] = approval
    save_package(pkg)
    append_audit_log({
        "action": "explicit_manual_approval",
        "pkg_id": pkg_id,
        "generated_content_hash": gen_hash,
        "reviewed_content_hash": reviewed_hash,
        "content_version_hash": reviewed_hash,
        "approved_by": approval["approved_by"],
    })
    return pkg


@contextlib.contextmanager
def isolated_local_state(local_mem_dir: Path, local_queue_dir: Path):
    global _IN_ISOLATED_LOCAL_TEST
    global MEMORY_DIR, QUEUE_DIR, STRATEGY_FILE, PUBLISHED_FILE, PUBLISHED_ARCHIVE_FILE, PUBLISHED_CORRUPT_LOCK_FILE
    global EMBEDDINGS_STORE_FILE, USED_CLIPS_FILE, SERIES_STATE_FILE, SCHEDULE_STATE_FILE
    global HOOK_BANK_FILE, IDEA_REGISTRY_FILE, IDEA_ARCHIVE_INDEX_FILE, AUDIT_LOG_FILE, ANALYTICS_HISTORY_FILE, REVENUE_FILE
    global PUBLISH_INFLIGHT_FILE, RETRY_QUEUE_FILE, PENDING_VOICE_REELS_FILE, VOICE_ROTATION_STATE_FILE, STATE_LOCK_FILE, EVERGREEN_FILE
    global OCCASIONS_FILE, PAUSED_FLAG_FILE, LAST_BUILD_REPORT_FILE, LAST_BATCH_MARKER

    import core.media_studio as _ms
    import core.safety as _sf

    local_mem_dir.mkdir(parents=True, exist_ok=True)
    local_queue_dir.mkdir(parents=True, exist_ok=True)

    if MEMORY_DIR.exists():
        for jf in MEMORY_DIR.glob("*.json"):
            dst = local_mem_dir / jf.name
            if not dst.exists():
                try:
                    shutil.copyfile(jf, dst)
                except Exception:
                    pass

    saved_mem = {
        "_IN_ISOLATED_LOCAL_TEST": _IN_ISOLATED_LOCAL_TEST,
        "MEMORY_DIR": MEMORY_DIR,
        "QUEUE_DIR": QUEUE_DIR,
        "STRATEGY_FILE": STRATEGY_FILE,
        "PUBLISHED_FILE": PUBLISHED_FILE,
        "PUBLISHED_ARCHIVE_FILE": PUBLISHED_ARCHIVE_FILE,
        "PUBLISHED_CORRUPT_LOCK_FILE": PUBLISHED_CORRUPT_LOCK_FILE,
        "EMBEDDINGS_STORE_FILE": EMBEDDINGS_STORE_FILE,
        "USED_CLIPS_FILE": USED_CLIPS_FILE,
        "SERIES_STATE_FILE": SERIES_STATE_FILE,
        "SCHEDULE_STATE_FILE": SCHEDULE_STATE_FILE,
        "HOOK_BANK_FILE": HOOK_BANK_FILE,
        "IDEA_REGISTRY_FILE": IDEA_REGISTRY_FILE,
        "IDEA_ARCHIVE_INDEX_FILE": IDEA_ARCHIVE_INDEX_FILE,
        "AUDIT_LOG_FILE": AUDIT_LOG_FILE,
        "ANALYTICS_HISTORY_FILE": ANALYTICS_HISTORY_FILE,
        "REVENUE_FILE": REVENUE_FILE,
        "PUBLISH_INFLIGHT_FILE": PUBLISH_INFLIGHT_FILE,
        "RETRY_QUEUE_FILE": RETRY_QUEUE_FILE,
        "PENDING_VOICE_REELS_FILE": PENDING_VOICE_REELS_FILE,
        "VOICE_ROTATION_STATE_FILE": VOICE_ROTATION_STATE_FILE,
        "STATE_LOCK_FILE": STATE_LOCK_FILE,
        "EVERGREEN_FILE": EVERGREEN_FILE,
        "OCCASIONS_FILE": OCCASIONS_FILE,
        "PAUSED_FLAG_FILE": PAUSED_FLAG_FILE,
        "LAST_BUILD_REPORT_FILE": LAST_BUILD_REPORT_FILE,
        "LAST_BATCH_MARKER": LAST_BATCH_MARKER,
    }
    saved_sf = _sf.SAFETY_LOG_FILE
    saved_ms_mc = _ms.MEDIA_CACHE_FILE
    saved_ms_mq = _ms.MEDIA_QUOTA_FILE
    saved_ms_uc = _ms.USED_CLIPS_FILE

    try:
        _IN_ISOLATED_LOCAL_TEST = True
        MEMORY_DIR = local_mem_dir
        QUEUE_DIR = local_queue_dir
        STRATEGY_FILE = local_mem_dir / "strategy.json"
        PUBLISHED_FILE = local_mem_dir / "published.json"
        PUBLISHED_ARCHIVE_FILE = local_mem_dir / "published_archive.json"
        PUBLISHED_CORRUPT_LOCK_FILE = local_mem_dir / "published_corrupt.lock"
        EMBEDDINGS_STORE_FILE = local_mem_dir / "embeddings_store.json"
        USED_CLIPS_FILE = local_mem_dir / "used_clips.json"
        SERIES_STATE_FILE = local_mem_dir / "series_state.json"
        SCHEDULE_STATE_FILE = local_mem_dir / "schedule_state.json"
        HOOK_BANK_FILE = local_mem_dir / "hook_bank.json"
        IDEA_REGISTRY_FILE = local_mem_dir / "idea_registry.json"
        IDEA_ARCHIVE_INDEX_FILE = local_mem_dir / "idea_archive_index.json"
        AUDIT_LOG_FILE = local_mem_dir / "audit_log.json"
        AUDIT_LOG_ARCHIVE_FILE = local_mem_dir / "audit_log_archive.jsonl.gz"
        IG_QUOTA_CACHE_FILE = local_mem_dir / "ig_quota_cache.json"
        ANALYTICS_HISTORY_FILE = local_mem_dir / "analytics_history.json"
        REVENUE_FILE = local_mem_dir / "revenue.json"
        PUBLISH_INFLIGHT_FILE = local_mem_dir / "publish_inflight.json"
        RETRY_QUEUE_FILE = local_mem_dir / "retry_queue.json"
        PENDING_VOICE_REELS_FILE = local_mem_dir / "pending_voice_reels.json"
        VOICE_ROTATION_STATE_FILE = local_mem_dir / "voice_rotation_state.json"
        STATE_LOCK_FILE = local_mem_dir / ".state.lock"
        EVERGREEN_FILE = local_mem_dir / "evergreen_fallback.json"
        OCCASIONS_FILE = local_mem_dir / "occasions.json"
        PAUSED_FLAG_FILE = local_mem_dir / "paused.flag"
        LAST_BUILD_REPORT_FILE = local_mem_dir / "last_build_report.json"
        LAST_BATCH_MARKER = local_queue_dir / ".last_batch_pkg_ids.json"

        _sf.SAFETY_LOG_FILE = local_mem_dir / "safety_log.json"
        _ms.MEDIA_CACHE_FILE = local_mem_dir / "media_cache.json"
        _ms.MEDIA_QUOTA_FILE = local_mem_dir / "media_quota.json"
        _ms.USED_CLIPS_FILE = local_mem_dir / "used_clips.json"
        yield
    finally:
        for k, v in saved_mem.items():
            globals()[k] = v
        _sf.SAFETY_LOG_FILE = saved_sf
        _ms.MEDIA_CACHE_FILE = saved_ms_mc
        _ms.MEDIA_QUOTA_FILE = saved_ms_mq
        _ms.USED_CLIPS_FILE = saved_ms_uc
