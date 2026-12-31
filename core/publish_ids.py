"""V4.78 (بند ١٧٣): معرّفات النشر ما تضيعش لو push الحالة فشل.

حصل النهاردة: ٦ حزم اتنشروا الساعة ٩:٢٥ الصبح، وpush الحالة فشل بعد النشر، فـ`ig_media_id`
و`fb_post_id` ضاعوا. السجل اتكتب بعدها backfill بـ`ids_missing` وتواريخ صفر، ومعناه إن
`sync_analytics` عمره ما هيقدر يجيب أرقامهم — البوستات تبان صفر مشاهدات وهي مش صفر.

الحل هنا:
1. **دفتر معرّفات محلي** (`memory/pending_publish_ids.json`) بيتكتب **فوراً** بعد نجاح النشر
   وقبل أي تعديل حالة أو push — فأي فشل بعد كده المعرّف لسه موجود.
2. **طابور `needs_id_repair`** للسجلات اللي اتكتبت من غير معرّف، بدل ما تتقفل على `ids_missing`.
3. **إصلاح من الـGraph API**: آخر بوستات الصفحة/الحساب ومطابقتها بالكابشن أو الوقت.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from core import config as _cfg
from core.memory import (
    PUBLISHED_FILE,
    append_audit_log,
    load_published_history,
    log_warning,
    save_published_history,
)

PENDING_IDS_FILE = PUBLISHED_FILE.parent / "pending_publish_ids.json"
NEEDS_ID_REPAIR_FILE = PUBLISHED_FILE.parent / "needs_id_repair.json"

_PLATFORM_ID_KEYS = {"ig": "ig_media_id", "fb": "fb_post_id", "tg": "tg_message_id"}
_TS_KEYS = {"ig": "ig_published_at", "fb": "fb_published_at", "tg": "tg_published_at"}


def _read_json(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log_warning("publish_ids", "read_failed", exc)
    return default


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ==================== دفتر المعرّفات ====================
def note_publish_id(pkg_id: str, platform: str, media_id: str, *, ts: int | None = None,
                    caption: str = "", title: str = "") -> bool:
    """يسجّل المعرّف محلياً **قبل** أي push للحالة. بيرجع True لو اتكتب."""
    pid = str(pkg_id or "").strip()
    mid = str(media_id or "").strip()
    plat = str(platform or "").strip()
    if not pid or not mid or plat not in _PLATFORM_ID_KEYS:
        return False
    data = _read_json(PENDING_IDS_FILE, {})
    rec = dict(data.get(pid) or {})
    rec.setdefault("pkg_id", pid)
    rec["platforms"] = dict(rec.get("platforms") or {})
    rec["platforms"][plat] = {"id": mid, "ts": int(ts or time.time())}
    if caption:
        rec["caption"] = str(caption)[:1200]
    if title:
        rec["title"] = str(title)[:300]
    data[pid] = rec
    try:
        _write_json(PENDING_IDS_FILE, data)
    except Exception as exc:  # noqa: BLE001
        log_warning("publish_ids", "journal_write_failed", exc)
        return False
    print(f"PUBLISH_ID_JOURNALED: pkg={pid} platform={plat} id={mid}", flush=True)
    return True


def journal_entry(pkg_id: str) -> dict:
    return dict((_read_json(PENDING_IDS_FILE, {}) or {}).get(str(pkg_id or "").strip()) or {})


def clear_publish_id(pkg_id: str, platform: str | None = None) -> None:
    """بعد ما المعرّف يتثبت في السجل الرسمي بنمسحه من الدفتر (أو منصة واحدة بس)."""
    pid = str(pkg_id or "").strip()
    data = _read_json(PENDING_IDS_FILE, {})
    rec = data.get(pid)
    if not rec:
        return
    if platform:
        rec.get("platforms", {}).pop(str(platform), None)
        if not rec.get("platforms"):
            data.pop(pid, None)
        else:
            data[pid] = rec
    else:
        data.pop(pid, None)
    try:
        _write_json(PENDING_IDS_FILE, data)
    except Exception as exc:  # noqa: BLE001
        log_warning("publish_ids", "journal_clear_failed", exc)


def recover_from_journal() -> dict:
    """أي سجل منشور ناقص معرّف وموجود في الدفتر → يتكتب فيه فوراً (بلا أي شبكة)."""
    items = load_published_history()
    fixed: list[str] = []
    changed = False
    for it in items:
        pid = str((it or {}).get("pkg_id") or "").strip()
        if not pid:
            continue
        rec = journal_entry(pid)
        plats = (rec or {}).get("platforms") or {}
        if not plats:
            continue
        for plat, info in plats.items():
            key = _PLATFORM_ID_KEYS.get(plat)
            if not key or str(it.get(key) or "").strip():
                continue
            it[key] = str(info.get("id") or "")
            if not int(it.get(_TS_KEYS[plat]) or 0):
                it[_TS_KEYS[plat]] = int(info.get("ts") or 0)
            fixed.append(f"{pid}:{plat}")
            changed = True
    if changed:
        save_published_history(items)
        print(f"PUBLISH_ID_RECOVERED_FROM_JOURNAL: n={len(fixed)} items={','.join(fixed[:8])}", flush=True)
        try:
            append_audit_log({"action": "publish_ids_recovered_from_journal", "items": fixed})
        except Exception:  # noqa: BLE001
            pass
    return {"recovered": len(fixed), "items": fixed}


# ==================== طابور needs_id_repair ====================
def enqueue_needs_id_repair(pkg_id: str, *, platform: str = "", reason: str = "ids_missing",
                            caption: str = "", published_at: int = 0) -> bool:
    pid = str(pkg_id or "").strip()
    if not pid:
        return False
    data = _read_json(NEEDS_ID_REPAIR_FILE, {})
    rec = dict(data.get(pid) or {})
    # V4.84 (بند ٢١٢): منع الحلقة المفرغة — الحزمة اللي بتفشل في المطابقة ٥ مرات بتتساب
    # نهائيًا مع سطر `NEEDS_ID_REPAIR_GAVE_UP`، بدل ما ترجع للطابور كل تشغيل للأبد.
    _gave_up = list(data.get("_gave_up") or [])
    if pid in _gave_up:
        print(f"NEEDS_ID_REPAIR_GAVE_UP: pkg={pid} — متسابة خلاص، مش هتترجع تاني", flush=True)
        return False
    _prev_attempts = int((data.get(pid) or {}).get("attempts") or 0)
    if _prev_attempts >= NEEDS_ID_REPAIR_MAX_ATTEMPTS:
        _gave_up.append(pid)
        data.pop(pid, None)
        data["_gave_up"] = _gave_up[-200:]
        try:
            _write_json(NEEDS_ID_REPAIR_FILE, data)
        except Exception as exc:  # noqa: BLE001
            log_warning("publish_ids", "needs_repair_giveup_write_failed", exc)
        print(f"NEEDS_ID_REPAIR_GAVE_UP: pkg={pid} attempts={_prev_attempts} — "
              f"المطابقة رجعت صفر كل مرة، اتشالت من الطابور", flush=True)
        return False
    rec.update({"pkg_id": pid, "reason": reason, "attempts": _prev_attempts + 1,
                "first_seen_at": int(rec.get("first_seen_at") or time.time()),
                "last_try_at": int(rec.get("last_try_at") or 0)})
    if platform:
        rec["platform"] = platform
    if caption:
        rec["caption"] = str(caption)[:1200]
    if published_at:
        rec["published_at"] = int(published_at)
    data[pid] = rec
    try:
        _write_json(NEEDS_ID_REPAIR_FILE, data)
    except Exception as exc:  # noqa: BLE001
        log_warning("publish_ids", "needs_repair_write_failed", exc)
        return False
    print(f"NEEDS_ID_REPAIR_QUEUED: pkg={pid} reason={reason}", flush=True)
    return True


def needs_id_repair_queue() -> dict:
    return dict(_read_json(NEEDS_ID_REPAIR_FILE, {}) or {})


def _norm(text: str) -> str:
    clean = re.sub(r"[\u064B-\u065F\u0670]", "", str(text or "").lower())
    clean = re.sub(r"[أإآ]", "ا", clean).replace("ة", "ه").replace("ى", "ي")
    clean = re.sub(r"[^\w\s]", " ", clean)
    return re.sub(r"\s+", " ", clean).strip()


def _similarity(a: str, b: str) -> float:
    ta, tb = set(_norm(a).split()), set(_norm(b).split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / float(max(1, min(len(ta), len(tb))))


# V4.84 (بند ٢١٢): بعد كام محاولة فاشلة نسيب الحزمة — الحلقة كانت بتاكل وقت كل تشغيل.
NEEDS_ID_REPAIR_MAX_ATTEMPTS = 5


def recent_posts(platform: str, *, limit: int = 25, http_get=None, timeout: int = 15) -> list[dict]:
    """آخر بوستات الحساب/الصفحة من الـGraph API — للمطابقة لما المعرّف يضيع."""
    if http_get is None:
        from core.evolver import HTTP_GET as _src  # type: ignore
    else:
        _src = http_get
    # V4.84 (بند ٢١١): `core.evolver.HTTP_GET` هو **كائن requests.Session** مش دالة، فالسطر
    # القديم كان بيحط الـSession في `get` وبعدها `get(url, ...)` يرمي
    # `'Session' object is not callable` — يعني ولا طلب واحد راح لميتا وإصلاح المعرّفات
    # كان بيفشل ١٠ مرات كل تشغيل. الفحص بقى على المصدر نفسه، وبيغطي الاتنين.
    get = _src.get if hasattr(_src, "get") else _src
    base = f"https://graph.facebook.com/{_cfg.GRAPH_API_VERSION}"
    try:
        if platform == "ig":
            uid, tok = _cfg.IG_USER_ID, _cfg.IG_ACCESS_TOKEN
            if not uid or not tok:
                return []
            r = get(f"{base}/{uid}/media",
                    params={"fields": "id,caption,timestamp", "limit": limit, "access_token": tok},
                    timeout=timeout)
        else:
            pid_, tok = _cfg.FB_PAGE_ID, getattr(_cfg, "FB_PAGE_TOKEN", "")
            if not pid_ or not tok:
                return []
            r = get(f"{base}/{pid_}/posts",
                    params={"fields": "id,message,created_time", "limit": limit, "access_token": tok},
                    timeout=timeout)
        if not getattr(r, "ok", False):
            return []
        rows = (r.json() or {}).get("data") or []
    except Exception as exc:  # noqa: BLE001
        log_warning("publish_ids", "recent_posts_failed", exc)
        return []
    out = []
    for row in rows:
        out.append({
            "id": str(row.get("id") or ""),
            "caption": str(row.get("caption") or row.get("message") or ""),
            "ts": str(row.get("timestamp") or row.get("created_time") or ""),
        })
    return out


def match_post(platform: str, *, caption: str = "", published_at: int = 0, threshold: float = 0.6,
               http_get=None) -> dict:
    """يطابق آخر بوست بالكابشن (أو الوقت لو الكابشن مش متاح). بيرجع {} لو مفيش مطابقة واثقة."""
    posts = recent_posts(platform, http_get=http_get)
    best, best_score = {}, 0.0
    for p in posts:
        score = _similarity(caption, p.get("caption", "")) if caption else 0.0
        if score > best_score:
            best, best_score = p, score
    if best and best_score >= threshold:
        return dict(best, score=round(best_score, 3), matched_by="caption")
    # بديل: أقرب بوست في الوقت (لو الكابشن مش موجود أو مش مطابق)
    if published_at and posts:
        target = int(published_at)
        def _delta(p):
            ts = p.get("ts") or ""
            try:
                from datetime import datetime, timezone
                dt = datetime.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
                return abs(int(dt.timestamp()) - target)
            except Exception:  # noqa: BLE001
                return 10 ** 9
        nearest = min(posts, key=_delta)
        if _delta(nearest) <= 6 * 3600:
            return dict(nearest, score=0.0, matched_by="time")
    return {}


def repair_missing_ids(*, http_get=None, max_items: int = 20) -> dict:
    """بيحاول يجيب المعرّفات الناقصة: الدفتر الأول، وبعده الـGraph API (كابشن/وقت)."""
    journal = recover_from_journal()
    queue = needs_id_repair_queue()
    items = load_published_history()
    by_id = {str(it.get("pkg_id") or ""): it for it in items}
    fixed, failed = [], []
    for pid, rec in list(queue.items())[:max_items]:
        item = by_id.get(pid)
        if item is None:
            # V4.80 (بند ١٧٨): الحزمة اللي اترجعت للطابور اتشالت من published.json، فكانت
            # بتتخطى هنا ومحدش بيصلحها. بنعمل سجل استرجاع بسيط ونكمّل المطابقة.
            item = {"pkg_id": pid, "title": str(rec.get("caption") or ""),
                    "published_at": int(rec.get("published_at") or 0),
                    "backfilled": True, "ids_missing": True}
            items.append(item)
            by_id[pid] = item
        plat = str(rec.get("platform") or "")
        targets = [plat] if plat in ("ig", "fb") else ["ig", "fb"]
        for p in targets:
            key = _PLATFORM_ID_KEYS[p]
            if str(item.get(key) or "").strip():
                continue
            hit = match_post(p, caption=str(rec.get("caption") or item.get("title") or ""),
                             published_at=int(rec.get("published_at") or item.get("published_at") or 0),
                             http_get=http_get)
            if hit.get("id"):
                item[key] = hit["id"]
                if not int(item.get(_TS_KEYS[p]) or 0):
                    item[_TS_KEYS[p]] = int(rec.get("published_at") or item.get("published_at") or 0)
                item.setdefault("id_repair", {})[p] = {"matched_by": hit.get("matched_by"),
                                                       "score": hit.get("score")}
                fixed.append(f"{pid}:{p}")
        rec["attempts"] = int(rec.get("attempts") or 0) + 1
        rec["last_try_at"] = int(time.time())
        queue[pid] = rec
        if any(str(item.get(k) or "").strip() for k in _PLATFORM_ID_KEYS.values()):
            queue.pop(pid, None)
        else:
            failed.append(pid)
    save_published_history(items)
    _write_json(NEEDS_ID_REPAIR_FILE, queue)
    if fixed:
        print(f"NEEDS_ID_REPAIR_FIXED: n={len(fixed)} items={','.join(fixed[:8])}", flush=True)
    if queue:
        print(f"NEEDS_ID_REPAIR_OPEN: n={len(queue)}", flush=True)
    try:
        append_audit_log({"action": "needs_id_repair_run", "fixed": fixed,
                          "open": len(queue), "recovered_from_journal": journal.get("recovered", 0)})
    except Exception:  # noqa: BLE001
        pass
    return {"recovered_from_journal": journal.get("recovered", 0), "fixed": fixed,
            "open": len(queue)}
