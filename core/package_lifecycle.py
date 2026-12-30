"""
V4.55 (بند 4): ضمانة إن **أي حزمة تبدأ لازم تنتهي برسالة**.

العيب المرصود (تشغيل حي، 20 ديسمبر 2026، 5:19 م): البوت قال «جاري تجهيز» وبعدها سكت خالص.
السبب: الـjob كله فشل على GitHub Actions (بوابة المدة) فالحزم اللي كانت شغالة ماتت بصمت —
مفيش رسالة نجاح ومفيش رسالة فشل، والمستخدم فضل معلّق.

الحل: سجل دورة حياة لكل حزمة (`memory/package_lifecycle.json`):
  - `mark_package_started` لما الحزمة تبدأ فعلاً (بعد تخطي السلوتات المقفولة، قبل التوليد).
  - `finish_package` مع كل نهاية: معاينة/نشر/انتظار صوت/فشل بسبب واضح.
  - `sweep_dead_packages` بيدور على أي حزمة بدأت وما خلصتش (الـjob مات/اتقطع) وبتبعت تنبيه
    واحد واضح لكل حزمة، وبتتعلّم `died_alerted` عشان ما يتكررش.

بيتنادى من `main.py` جوه دورة الحزمة، ومن خطوة `if: always()` في الوركفلو عبر
`python main.py --mode sweep_dead_packages`.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from core import config

LIFECYCLE_FILENAME = "package_lifecycle.json"
MAX_ENTRIES = 200
FINAL_STATUSES = ("preview_sent", "published", "pending_voice", "pending_media", "failed", "skipped", "died_alerted")


def lifecycle_path() -> Path:
    """مسار السجل — بيتبع `memory.MEMORY_DIR` الحالية (عشان الاختبارات تعزله بمجلد مؤقت)."""
    base = None
    try:
        from core import memory as _mem
        base = getattr(_mem, "MEMORY_DIR", None)
    except Exception:
        base = None
    return Path(base or config.MEMORY_DIR) / LIFECYCLE_FILENAME


def _read() -> list[dict]:
    path = lifecycle_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(data, dict):
        data = data.get("entries")
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)]


def _write(entries: list[dict]) -> None:
    path = lifecycle_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "updated_at": int(time.time()), "entries": entries[-MAX_ENTRIES:]}
    try:
        from core.memory import atomic_write_text
        atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=1) + "\n")
    except Exception:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        tmp.replace(path)


def _now_cairo_str() -> str:
    try:
        return config.now_cairo().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def _upsert(pkg_id: str, **fields) -> dict:
    pid = str(pkg_id or "").strip()
    entries = _read()
    entry = next((e for e in entries if str(e.get("pkg_id") or "") == pid), None)
    if entry is None:
        entry = {"pkg_id": pid, "started_at": int(time.time()), "started_at_cairo": _now_cairo_str()}
        entries.append(entry)
    entry.update(fields)
    _write(entries)
    return entry


STALE_BACKLOG_HOURS = 24
ARCHIVED_STATUSES = ("abandoned", "archived")


def _published_ids() -> set:
    try:
        from core.memory import load_published_history
        return {str(r.get("pkg_id") or "").strip() for r in (load_published_history() or [])
                if isinstance(r, dict)}
    except Exception:
        return set()


def _delete_package_files(pkg_id: str) -> list:
    """V4.72 (بند ٢-التنظيف): مسح ملفات حزمة مهجورة من الطابور (الحزمة + تقريرها + قفلها)."""
    removed = []
    try:
        from core import memory as _mem
        q_dir = Path(getattr(_mem, "QUEUE_DIR", None) or config.QUEUE_DIR)
    except Exception:
        return removed
    clean = "".join(ch for ch in str(pkg_id or "") if ch.isalnum() or ch in "-_")
    if not clean or not q_dir.exists():
        return removed
    for name in (f"pkg_{clean}.json", f"report_{clean}.json", f".pkg_{clean}.lock"):
        p = q_dir / name
        try:
            if p.exists():
                p.unlink()
                removed.append(name)
        except Exception:
            pass
    return removed


def cleanup_stale_backlog(hours: int = STALE_BACKLOG_HOURS) -> dict:
    """V4.72 (بند ٢-التنظيف): يقفل الـbacklog المعلّق بدل ما يفضل يعايد كل تشغيل.

    - `preview_sent` أقدم من `hours` ومش موجودة في سجل النشر → `abandoned` + مسح ملفاتها.
    - `failed` / `died_alerted` / `quarantined` أقدم من `hours` → `archived` (تبطل تطلع في تنبيهات).
    - الحزمة اللي اتنشرت فعلاً (موجودة في السجل) → `published` (تصحيح حالة معلّقة غلط).
    كل تغيير بيتسجل في تقرير واحد؛ مفيش أي تنبيه بيتبعت من هنا.
    """
    now_ts = int(time.time())
    cutoff = now_ts - max(1, int(hours)) * 3600
    entries = _read()
    published = _published_ids()
    report = {"ok": True, "scanned": len(entries), "abandoned": [], "archived": [],
              "marked_published": [], "files_removed": 0, "reason": "ok"}
    if not entries:
        return report
    changed = False
    for e in entries:
        pid = str(e.get("pkg_id") or "").strip()
        st = str(e.get("status") or "")
        if not pid or st in ARCHIVED_STATUSES or st == "published":
            continue
        ref_ts = int(e.get("finished_at") or e.get("started_at") or 0)
        if ref_ts <= 0 or ref_ts > cutoff:
            continue
        if pid in published:
            # اتpublished فعلاً ومسجلة معلّقة — تصحيح مش تنبيه.
            e["status"] = "published"
            e["reason"] = "تصحيح تلقائي: الحزمة موجودة في سجل النشر"
            report["marked_published"].append(pid)
            changed = True
            continue
        if st == "preview_sent":
            e["status"] = "abandoned"
            e["reason"] = f"معاينة قديمة أكتر من {hours} ساعة ومالهاش سجل نشر — اتقفلت"
            e["abandoned_at"] = now_ts
            removed = _delete_package_files(pid)
            report["files_removed"] += len(removed)
            report["abandoned"].append(pid)
            changed = True
        elif st in ("failed", "died_alerted", "quarantined", "skipped"):
            e["status"] = "archived"
            e["reason"] = f"حالة قديمة أكتر من {hours} ساعة — أرشفة صامتة"
            report["archived"].append(pid)
            changed = True
    if changed:
        _write(entries)
        try:
            from core.memory import append_audit_log
            append_audit_log({
                "action": "stale_backlog_cleaned",
                "abandoned": report["abandoned"][:20],
                "archived": report["archived"][:20],
                "marked_published": report["marked_published"][:20],
                "files_removed": report["files_removed"],
            })
        except Exception:
            pass
    return report


def alert_once(pkg_id: str, reason_key: str) -> bool:
    """V4.72 (بند ٢-التنظيف): سقف تنبيه واحد لكل (حزمة + سبب). True = اتبعت دلوقتي، False = اتبعت قبل كده."""
    pid = str(pkg_id or "").strip()
    key = str(reason_key or "").strip()[:80]
    if not pid or not key:
        return True
    entries = _read()
    entry = next((e for e in entries if str(e.get("pkg_id") or "") == pid), None)
    if entry is None:
        return True
    sent = entry.get("alerted_reasons")
    sent = list(sent) if isinstance(sent, list) else []
    if key in sent:
        return False
    sent.append(key)
    entry["alerted_reasons"] = sent[-20:]
    _write(entries)
    return True


def mark_package_started(pkg_id: str, *, fmt: str = "", topic: str = "", title: str = "",
                         mode: str = "production", slot: str = "") -> dict:
    """تسجيل بداية حزمة — من اللحظة دي فيه ضمانة إنها هتنتهي برسالة."""
    return _upsert(
        pkg_id, status="started", fmt=str(fmt or ""), topic=str(topic or "")[:160],
        title=str(title or "")[:140], mode=str(mode or "production"), slot=str(slot or ""),
        started_at=int(time.time()), started_at_cairo=_now_cairo_str(),
        finished_at=0, reason="", alerted_at=0,
    )


def finish_package(pkg_id: str, status: str, *, reason: str = "", notify_failure: bool = False,
                   chat_id: str = "", fmt: str = "", title: str = "") -> dict:
    """
    تسجيل نهاية الحزمة. لو `notify_failure=True` بيتبعت **رسالة فشل واحدة** واضحة
    (إلا لو الحزمة نفسها اتنبّه عليها قبل كده) — وده اللي يضمن «كل حزمة تنتهي برسالة».
    """
    st = str(status or "finished")
    entry = _upsert(
        pkg_id, status=st, reason=str(reason or "")[:600], finished_at=int(time.time()),
        finished_at_cairo=_now_cairo_str(),
    )
    if fmt:
        entry["fmt"] = str(fmt)
    if title:
        entry["title"] = str(title)[:140]
    if notify_failure and not entry.get("alerted_at"):
        text = (
            f"❌ فشل تجهيز الحزمة #{pkg_id or '؟'}"
            + (f" («{entry.get('title')}»)" if entry.get("title") else "")
            + f"\n• النوع: {entry.get('fmt') or 'غير محدد'}"
            + f"\n• السبب: {str(reason or 'سبب غير معروف')[:400]}"
            + "\n• الحزمة اتقفلت ومسجّلة في سجل التدقيق. مفيش نشر تلقائي منها، وباقي الحزم في نفس التشغيل بتكمّل."
        )
        sent = False
        try:
            from core.telegram_ui import notify
            res = notify(text, chat_id=chat_id or config.CHAT_ID, silent=False)
            sent = bool(isinstance(res, dict) and res.get("ok"))
        except Exception:
            sent = False
        entry["alerted_at"] = int(time.time())
        entry["alert_sent"] = sent
        _write(_replace_entry(pkg_id, entry))
    return entry


def _replace_entry(pkg_id: str, entry: dict) -> list[dict]:
    entries = _read()
    out = []
    replaced = False
    for e in entries:
        if str(e.get("pkg_id") or "") == str(pkg_id or ""):
            out.append(entry)
            replaced = True
        else:
            out.append(e)
    if not replaced:
        out.append(entry)
    return out


def open_entries(*, older_than_sec: int = 0) -> list[dict]:
    """حزم بدأت وما خلصتش (لسه `started`) — الأقدم الأول."""
    now = int(time.time())
    out = []
    for e in _read():
        if str(e.get("status") or "") != "started":
            continue
        started = int(e.get("started_at") or 0)
        if older_than_sec and (now - started) < int(older_than_sec):
            continue
        out.append(e)
    return sorted(out, key=lambda e: int(e.get("started_at") or 0))


def sweep_dead_packages(*, chat_id: str = "", min_age_sec: int = 0, notify_fn=None) -> dict:
    """
    بيدور على الحزم اللي بدأت ومانتهتش (الـjob مات/اتقطع/اتلغى) وبيبلّغ عنها مرة واحدة.
    بيرجع {"alerted": [...], "count": n, "message": str}.
    """
    dead = open_entries(older_than_sec=min_age_sec)
    if not dead:
        # V4.78 (بند ٦٦): مفيش حزم مفتوحة — لو فيه حزم اتنبه عنها النهاردة، بنسجّل التكرار صريح
        # عشان اللوج يقول ليه مفيش رسالة (كان بيمر بهدوء).
        from core import alerts as _alerts_dd
        _today_dd = _alerts_dd.today_key()
        _already = [e for e in _read()
                    if e.get("status") == "died_alerted" and str(e.get("alerted_day") or "") == _today_dd]
        for _e in _already[:3]:
            _k = _alerts_dd.alert_key(str(_e.get("pkg_id") or "unknown"), "dead", _today_dd)
            print(f"ALERT_DEDUPED: key={_k} (already died_alerted today)", flush=True)
        return {"alerted": [], "count": 0, "message": "", "sent": False,
                "deduped": bool(_already)}
    # V4.78 (بند ٦٦): كل حزمة ميتة بتتنبه **مرة واحدة في اليوم** (pkg_id + dead + التاريخ)،
    # ومفيش تنبيه لحزمة اتسجلت died_alerted النهاردة — كانت بتتنبه ٤ مرات لنفس الحزمة.
    from core import alerts as _alerts_lc
    _today = _alerts_lc.today_key()
    _fresh: list = []
    for _e in dead:
        _pid = str(_e.get("pkg_id") or "").strip() or "unknown"
        _key = _alerts_lc.alert_key(_pid, "dead", _today)
        if _e.get("status") == "died_alerted" and str(_e.get("alerted_day") or "") == _today:
            print(f"ALERT_DEDUPED: key={_key} (already died_alerted today)", flush=True)
            continue
        if not _alerts_lc.should_send_alert(_key, 24 * 3600):
            continue
        _fresh.append(_e)
    if not _fresh:
        return {"alerted": [], "count": 0, "message": "", "sent": False, "deduped": True}
    dead = _fresh
    lines = ["🚨 حزم بدأت وماخلصتش (التشغيل اتقطع/فشل قبل ما يبعت نتيجتها):"]
    for e in dead[:10]:
        lines.append(
            f"• #{e.get('pkg_id') or '؟'} — {e.get('fmt') or 'غير محدد'} — بدأت {e.get('started_at_cairo') or ''}"
            + (f" — «{e.get('title')}»" if e.get("title") else "")
        )
    lines.append("اتقفلت تلقائياً في السجل، ومفيش نشر حصل منها. لو محتاجها تاني اطلبها من جديد.")
    message = "\n".join(lines)
    sent = False
    try:
        if notify_fn is not None:
            res = notify_fn(message)
        else:
            from core.telegram_ui import notify
            res = notify(message, chat_id=chat_id or config.CHAT_ID, silent=False)
        sent = bool(isinstance(res, dict) and res.get("ok")) if notify_fn is None else bool(res)
    except Exception:
        sent = False
    now = int(time.time())
    for e in dead:
        e["status"] = "died_alerted"
        e["alerted_at"] = now
        e["alerted_day"] = _today
        e["alert_sent"] = sent
        e["reason"] = e.get("reason") or "الحزمة بدأت وماخلصتش (التشغيل اتقطع) — تنبيه تلقائي"
        _write(_replace_entry(e.get("pkg_id"), e))
    return {"alerted": dead, "count": len(dead), "message": message, "sent": sent}


def describe() -> dict:
    entries = _read()
    started = [e for e in entries if e.get("status") == "started"]
    return {"entries": len(entries), "open": len(started), "path": str(lifecycle_path())}
