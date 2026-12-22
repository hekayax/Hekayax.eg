"""طبقة تخزين الماستر الكامل (Google Drive المجاني): تفصل جودة الماستر الكامل عن ضغط معاينة تليجرام."""
import json
import time
from pathlib import Path

import requests

from core.config import (
    GDRIVE_CLIENT_ID,
    GDRIVE_CLIENT_SECRET,
    GDRIVE_FOLDER_ID,
    GDRIVE_REFRESH_TOKEN,
    HTTP_DELETE,
    HTTP_GET,
    HTTP_POST,
    MASTER_ARCHIVE_DAYS,
    redact_secrets,
)
from core.memory import (
    append_audit_log,
    get_publish_inflight_locks,
    get_retry_queue_entry,
    load_package,
    load_published_history,
    log_warning,
    save_package,
    save_published_history,
)
from core.telegram_ui import notify


GDRIVE_RETRY_ATTEMPTS = 2
GDRIVE_RETRY_BACKOFF_SEC = 1.0
GDRIVE_TRANSIENT_STATUS = frozenset({500, 502, 503, 504})


def _gdrive_transient_exception(exc: Exception) -> bool:
    """الأخطاء العابرة فقط: انقطاع اتصال أو timeout. الأخطاء الدائمة (400/401/403/404) مش بتتكرر."""
    return isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.Timeout))


def _gdrive_call(label: str, fn, *, before_retry=None):
    """
    V4.43 (بند 5): محاولتين + backoff على نداءات Google Drive (refresh token / resumable init / الرفع نفسه).
    بيرجع آخر رد، ويرفع آخر استثناء لو كل المحاولات فشلت (نفس سلوك ما قبل التعديل للفشل النهائي).
    """
    last_exc: Exception | None = None
    for attempt in range(GDRIVE_RETRY_ATTEMPTS):
        is_last = attempt >= GDRIVE_RETRY_ATTEMPTS - 1
        try:
            res = fn()
            status = int(getattr(res, "status_code", 200) or 200)
            if status in GDRIVE_TRANSIENT_STATUS and not is_last:
                log_warning(
                    "storage",
                    f"{label}: HTTP {status} — إعادة محاولة عابرة {attempt + 2}/{GDRIVE_RETRY_ATTEMPTS}",
                    f"status_code={status}",
                )
                if before_retry is not None:
                    before_retry()
                time.sleep(GDRIVE_RETRY_BACKOFF_SEC * (attempt + 1))
                continue
            return res
        except Exception as exc:
            last_exc = exc
            if not is_last and _gdrive_transient_exception(exc):
                log_warning("storage", f"{label}: خطأ شبكة عابر — إعادة محاولة {attempt + 2}/{GDRIVE_RETRY_ATTEMPTS}", exc)
                if before_retry is not None:
                    before_retry()
                time.sleep(GDRIVE_RETRY_BACKOFF_SEC * (attempt + 1))
                continue
            raise
    if last_exc is not None:
        raise last_exc
    return None


def is_gdrive_configured() -> bool:
    return bool(GDRIVE_CLIENT_ID and GDRIVE_CLIENT_SECRET and GDRIVE_REFRESH_TOKEN)


def _get_gdrive_access_token() -> str:
    r = _gdrive_call(
        "GDrive token refresh",
        lambda: HTTP_POST.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": GDRIVE_CLIENT_ID,
                "client_secret": GDRIVE_CLIENT_SECRET,
                "refresh_token": GDRIVE_REFRESH_TOKEN,
                "grant_type": "refresh_token",
            },
            timeout=25,
        ),
    )
    if not r.ok:
        body = redact_secrets(r.text[:200])
        if r.status_code in (400, 401) and ("invalid_grant" in body.lower() or "expired" in body.lower()):
            notify(
                "🚨 تنبيه Google Drive: انتهت صلاحية Refresh Token (غالباً لأن التطبيق في وضع Testing ويموت بعد 7 أيام)!\n"
                "حوّل تطبيق Google Cloud إلى Production وجدّد GDRIVE_REFRESH_TOKEN — سيوقف النظام نشر أي ريل يتجاوز 18.5MB حتى تجديد التوكن حمايةً للجودة (لن تُنشر نسخة مضغوطة).",
                silent=False,
            )
        raise RuntimeError(f"فشل تجديد توكن Google Drive ({r.status_code}): {body}")
    tok = r.json().get("access_token")
    if not tok:
        raise RuntimeError("لم يُرجع Google Drive توكن دخول صالح.")
    return tok


def upload_master_to_gdrive(local_path: Path, mime_type: str = "video/mp4") -> str:
    if not is_gdrive_configured():
        return ""
    try:
        token = _get_gdrive_access_token()
        meta: dict = {"name": local_path.name}
        if GDRIVE_FOLDER_ID:
            meta["parents"] = [GDRIVE_FOLDER_ID]

        init = _gdrive_call(
            "GDrive resumable init",
            lambda: HTTP_POST.post(
                "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Type": mime_type,
                    "X-Upload-Content-Length": str(local_path.stat().st_size),
                },
                data=json.dumps(meta).encode("utf-8"),
                timeout=30,
            ),
        )
        upload_uri = init.headers.get("Location")
        if not init.ok or not upload_uri:
            raise RuntimeError(f"GDrive resumable init failed ({init.status_code})")

        with open(local_path, "rb") as fh:
            def _do_upload():
                # V4.43 (بند 5): إعادة المؤشر لأول الملف قبل أي محاولة تانية (الملف بيتقرأ بالكامل)
                fh.seek(0)
                return HTTP_POST.put(upload_uri, headers={"Content-Type": mime_type}, data=fh, timeout=240)

            up = _gdrive_call("GDrive upload", _do_upload)
        if not up.ok:
            raise RuntimeError(f"GDrive upload failed ({up.status_code}): {up.text[:200]}")
        file_id = (up.json() or {}).get("id", "")
        print(f"Uploaded full-quality master to Google Drive: {file_id}")
        return file_id
    except Exception as exc:
        log_warning("storage", f"upload_master_to_gdrive({local_path.name})", exc)
        return ""


def download_master_from_gdrive(file_id: str, out_path: Path) -> Path:
    token = _get_gdrive_access_token()
    r = HTTP_GET.get(
        f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media",
        headers={"Authorization": f"Bearer {token}"},
        timeout=240,
        stream=True,
    )
    r.raise_for_status()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as wf:
        for chunk in r.iter_content(chunk_size=131072):
            if chunk:
                wf.write(chunk)
    return out_path


def delete_gdrive_file(file_id: str) -> bool:
    """
    V4.44 (بند 4): حذف ملف من Google Drive.
    بيرجع True لو اتحذف أو كان مش موجود خلاص (404 = الملف مش هناك، فالهدف اتحقق).
    أي فشل تاني بيرجع False مع تحذير — الحذف عمره ما بيرمي استثناء لباقي التشغيل.
    """
    clean = str(file_id or "").strip()
    if not clean:
        return False
    if not is_gdrive_configured():
        return False
    try:
        token = _get_gdrive_access_token()
        r = _gdrive_call(
            "GDrive delete",
            lambda: HTTP_DELETE.delete(
                f"https://www.googleapis.com/drive/v3/files/{clean}",
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            ),
        )
        status = int(getattr(r, "status_code", 0) or 0)
        if status in (200, 204, 404):
            return True
        log_warning("storage", f"delete_gdrive_file({clean}) فشل", f"HTTP {status}: {redact_secrets(getattr(r, 'text', '')[:160])}")
        return False
    except Exception as exc:
        log_warning("storage", f"delete_gdrive_file({clean})", exc)
        return False


def get_gdrive_storage_quota() -> dict:
    """
    V4.44 (بند 7): قراءة حصة التخزين من Drive about.get(storageQuota).
    بيرجع {"limit": bytes, "usage": bytes, "percent": float} أو {} لو غير مضبوط/فشل — بلا أي استثناء.
    """
    if not is_gdrive_configured():
        return {}
    try:
        token = _get_gdrive_access_token()
        r = _gdrive_call(
            "GDrive storageQuota",
            lambda: HTTP_GET.get(
                "https://www.googleapis.com/drive/v3/about",
                params={"fields": "storageQuota"},
                headers={"Authorization": f"Bearer {token}"},
                timeout=20,
            ),
        )
        if not r.ok:
            log_warning("storage", "get_gdrive_storage_quota", f"HTTP {getattr(r, 'status_code', 0)}")
            return {}
        quota = (r.json() or {}).get("storageQuota") or {}
        limit = int(quota.get("limit") or 0)
        usage = int(quota.get("usage") or 0)
        if limit <= 0:
            return {}
        return {"limit": limit, "usage": usage, "percent": round(usage * 100.0 / limit, 1)}
    except Exception as exc:
        log_warning("storage", "get_gdrive_storage_quota", exc)
        return {}


PURGE_SAFE_PLATFORMS = ("ig", "fb", "tg")


def _published_proof(rec: dict) -> bool:
    """دليل نشر حقيقي في السجل: معرّف منصة أو علامة قناة تليجرام."""
    return bool(
        str(rec.get("ig_media_id") or "").strip()
        or str(rec.get("fb_post_id") or "").strip()
        or str(rec.get("tg_message_id") or "").strip()
        or rec.get("tg_channel_posted") is True
    )


def purge_masters(older_than_days: int | None = None) -> dict:
    """
    V4.44 (بند 4): سياسة الاحتفاظ بماستر الريل على Google Drive.

    بتمسح ملف الماستر بعد النشر الناجح، وبتسيبه في الدرايف `older_than_days` يوم (أرشيف، افتراضي 7)
    عشان أي مراجعة أو إعادة رندر قريبة. الأمان مقصود بالتصميم:
      * مفيش حذف لحزمة عندها قفل نشر مفتوح (inflight/uncertain) على أي منصة.
      * مفيش حذف لحزمة لسه في طابور إعادة المحاولة (retry_queue).
      * مفيش حذف من غير دليل نشر حقيقي في السجل.
      * فشل حذف واحد = تحذير + الملف يفضل في السجل لمحاولة تانية، وباقي الدورة تكمل.
    كل ده بلا استثناء خارجي: أي عطل بيرجع في التقرير كـ ok=False/errors.
    """
    days = int(older_than_days if older_than_days is not None else MASTER_ARCHIVE_DAYS)
    days = max(1, days)
    now_ts = int(time.time())
    cutoff_ts = now_ts - days * 86400
    report: dict = {
        "ok": True,
        "days": days,
        "gdrive_configured": is_gdrive_configured(),
        "candidates": 0,
        "deleted": 0,
        "failed": 0,
        "kept": 0,
        "kept_reasons": {},
        "purged": [],
        "errors": [],
    }
    if not report["gdrive_configured"]:
        report["skipped"] = "gdrive_not_configured"
        return report
    try:
        items = load_published_history()
    except Exception as exc:
        report["ok"] = False
        report["errors"].append(f"تعذر قراءة سجل النشر: {redact_secrets(str(exc))[:160]}")
        log_warning("storage", "purge_masters(load_published_history)", exc)
        return report

    def keep(reason: str):
        report["kept"] += 1
        report["kept_reasons"][reason] = int(report["kept_reasons"].get(reason) or 0) + 1

    try:
        locks = get_publish_inflight_locks()
    except Exception as exc:
        log_warning("storage", "purge_masters(locks)", exc)
        locks = {}
    lock_keys = [str(k) for k in (locks or {}).keys()]

    changed = False
    for rec in items:
        if not isinstance(rec, dict):
            continue
        file_id = str(rec.get("master_gdrive_id") or "").strip()
        if not file_id:
            continue
        report["candidates"] += 1
        pkg_id = str(rec.get("pkg_id") or "").strip()
        pub_ts = int(rec.get("published_at") or 0)
        if pub_ts <= 0 or pub_ts > cutoff_ts:
            keep("within_archive_window")
            continue
        if pkg_id and any(key.startswith(f"{pkg_id}:") for key in lock_keys):
            keep("publish_lock_open")
            continue
        retry_open = False
        for plat in PURGE_SAFE_PLATFORMS:
            try:
                if pkg_id and get_retry_queue_entry(pkg_id, plat):
                    retry_open = True
                    break
            except Exception as exc:
                log_warning("storage", f"purge_masters(retry {pkg_id}:{plat})", exc)
                retry_open = True
                break
        if retry_open:
            keep("retry_queue_pending")
            continue
        if not _published_proof(rec):
            keep("no_published_proof")
            continue

        if not delete_gdrive_file(file_id):
            report["failed"] += 1
            report["errors"].append(f"فشل حذف ماستر #{pkg_id or '?'} ({file_id})")
            continue

        rec["master_gdrive_id"] = ""
        rec["master_purged_at"] = now_ts
        changed = True
        report["deleted"] += 1
        report["purged"].append({"pkg_id": pkg_id, "file_id": file_id})
        if pkg_id:
            try:
                pkg = load_package(pkg_id)
                if str(pkg.get("master_gdrive_id") or "").strip() == file_id:
                    pkg["master_gdrive_id"] = ""
                    pkg["master_purged_at"] = now_ts
                    save_package(pkg)
            except FileNotFoundError:
                pass
            except Exception as exc:
                log_warning("storage", f"purge_masters(pkg {pkg_id})", exc)

    if changed:
        try:
            save_published_history(items)
        except Exception as exc:
            report["ok"] = False
            report["errors"].append(f"تعذر حفظ سجل النشر بعد الحذف: {redact_secrets(str(exc))[:160]}")
            log_warning("storage", "purge_masters(save_published_history)", exc)

    if report["deleted"] or report["failed"]:
        try:
            append_audit_log({
                "action": "purge_masters",
                "days": days,
                "deleted": report["deleted"],
                "failed": report["failed"],
                "kept": report["kept"],
            })
        except Exception as exc:
            log_warning("storage", "purge_masters audit", exc)
    return report
