import requests
import os
import subprocess
import math
import threading
import unicodedata
import datetime
import hashlib
import re
from email.utils import parsedate_to_datetime
import json
import shutil
import time
import uuid
from pathlib import Path

from core.config import (
    ALLOW_PREVIEW_AS_MASTER,
    FPS,
    MASTER_VIDEO_CRF,
    PREVIEW_VIDEO_CRF,
    VIDEO_GOP_FRAMES,
    MAX_PUBLISH_RETRY_CYCLES,
    STORY_FORMATS,
    DAILY_MIN_POSTS,
    APP_VERSION,
    AUDIT_LOG_FILE,
    AUTO_CROSSPOST_TG,
    FB_PAGE_ID,
    FB_PAGE_TOKEN,
    GEMINI_API_KEY,
    GEMINI_TEXT_MODELS,
    GDRIVE_QUOTA_ALERT_PERCENT,
    GRAPH_API_VERSION,
    GROQ_API_KEY,
    GROQ_MODELS,
    EMBEDDING_DIM,
    GEMINI_EMBEDDING_MODEL,
    PREFERRED_GEMINI_MODEL,
    REEL_COVER_MODE,
    REEL_THUMB_OFFSET_MS,
    HTTP_GET,
    HTTP_POST,
    IG_ACCESS_TOKEN,
    IG_USER_ID,
    IG_QUOTA_DEFER_PERCENT,
    IG_QUOTA_DEFER_DELAY_SEC,
    IG_QUOTA_DEFER_DELAY_MAX_SEC,
    IG_QUOTA_DEFER_DELAY_MIN_SEC,
    IG_QUOTA_CACHE_TTL_SEC,
    IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC,
    IG_QUOTA_GUARD_ENABLED,
    MAX_CONSECUTIVE_TRANSIENT_FAILS,
    MAX_DAILY_POSTS,
    MAX_PUBLISH_DEFER_CYCLES,
    MEMORY_BACKUP_STATE_FILE,
    MEMORY_BACKUP_TAR_FILE,
    MEMORY_BACKUP_TAR_WARN_MB,
    MEMORY_DIR,
    MEMORY_DIR_WARN_MB,
    META_APP_ID,
    CLOUDFLARE_KV_URL,
    IDEM_TOKEN,
    IDEM_ALLOW_UNCONFIGURED,
    IDEM_URL,
    META_APP_SECRET,
    META_RATE_LIMIT_CODES,
    META_TRANSIENT_CODES,
    PEXELS_API_KEY,
    PIXABAY_API_KEY,
    TELEGRAM_CHANNEL_ID,
    VOICE_ROTATION_IDS,
    TTS_PROVIDER,
    WORKER_URL,
    CAIRO_TZ,
    now_utc,
    now_cairo,
    redact_secrets,
)
from core.qa_gate import validate_cover_before_publish, validate_media_before_publish
from core.quote_guard import unverified_source_reason
from core.caption_guard import guard_caption, starts_with_meta
from core.memory import (
    is_cairo_slot_window_now,
    mark_series_part_published,
    acquire_publish_lock,
    advance_series_state,
    append_audit_log,
    can_publish_within_daily_limit,
    clear_publish_retry,
    complete_publish_lock,
    compute_content_version_hash,
    evaluate_publish_verification_gate,
    defer_publish_retry,
    enqueue_publish_retry,
    get_due_publish_retries,
    get_publish_inflight_locks,
    format_voice_label_ar,
    get_last_daily_limit_detail,
    get_last_published_reel_voice_for_platform,
    get_eligible_voice_candidates,
    get_queue_status_summary,
    load_voice_rotation_state,
    record_published_reel_voice,
    get_retry_queue_entry,
    count_skipped_slots_last_7_days,
    get_recent_reel_attempts,
    get_audit_archive_stats,
    get_recent_winning_hooks,
    get_semantic_thresholds,
    load_analytics_history,
    initialize_published_history_if_empty,
    is_already_published_on_platform,
    is_system_paused,
    _read_json,
    load_package,
    load_audit_log_entries,
    load_ig_quota_cache,
    save_ig_quota_cache,
    load_publish_retry_queue,
    load_published_archive,
    load_published_history,
    load_schedule_state,
    load_series_state,
    load_strategy,
    log_warning,
    record_idea_status,
    record_published_item,
    resolve_uncertain_publish_lock,
    save_package,
    save_strategy,
    set_system_paused,
    update_package_publish_state_atomic,
    probe_server_clock_once,
    should_probe_server_clock_for_gap,
    update_server_clock_hint,
)
from core.storage import (download_master_from_gdrive, download_master_from_github_release,
                           get_gdrive_storage_quota, is_gdrive_configured)
from core.telegram_ui import activate_package_buttons, build_publish_keyboard, build_uncertain_resolution_keyboard, download_telegram_file_local, notify, safe_edit_reply_markup, tg_call

META_PERMANENT_AUTH_CODES = {10, 102, 190, 200, 2500}


def classify_meta_error(status_code: int, response_data: dict | str | None = None) -> str:
    code = None
    subcode = None
    if isinstance(response_data, dict):
        err_obj = response_data.get("error")
        if isinstance(err_obj, dict):
            code = err_obj.get("code")
            subcode = err_obj.get("error_subcode")
    if status_code in (401, 403) or (code in META_PERMANENT_AUTH_CODES):
        return "auth_permanent"
    if status_code in (0, 408):
        return "uncertain"
    if (
        status_code in (429, 500, 502, 503, 504)
        or (code in META_TRANSIENT_CODES)
        or (subcode in META_TRANSIENT_CODES)
    ):
        return "transient"
    return "payload_invalid"


def _is_meta_throttle_resp(resp) -> bool:
    if resp is None:
        return False
    if resp.status_code == 429:
        return True
    try:
        err = (resp.json() or {}).get("error") or {}
        if err.get("code") in META_RATE_LIMIT_CODES or err.get("error_subcode") in META_RATE_LIMIT_CODES:
            return True
    except Exception:
        pass
    return False


_META_MEDIA_ID_RE = re.compile(r"^[0-9]{1,30}(?:_[0-9]{1,30})?$")


def _extract_valid_meta_media_id(raw_id) -> str:
    """
    يتحقق بصرامة من صلاحية معرّف النشر العائد من Meta قبل تسجيله كـ «اتنشر» (V4.25):
      - يقبل نصاً رقمياً (أو int غير bool) بصيغة رقم أو `رقم_رقم` (حتى 30 خانة لكل مقطع).
      - يرفض `"0"` و`0` و`dict`/`list`/`bool` والأرقام الضخمة (> 30 خانة) أو النصوص غير الرقمية.
    """
    if raw_id is None or isinstance(raw_id, (bool, dict, list, tuple, set, float)):
        return ""
    s = str(raw_id).strip()
    if not s or len(s) > 64 or not _META_MEDIA_ID_RE.fullmatch(s):
        return ""
    parts = s.split("_")
    if any(int(seg) <= 0 for seg in parts):
        return ""
    return s


_TG_PLACEHOLDER_IDS = frozenset({
    "",
    "0",
    "none",
    "null",
    "tg_sent",
    "tg_channel_posted",
    "telegram channel album",
})


_TG_POSITIVE_INT_ID_RE = re.compile(r"^[1-9][0-9]{0,29}$")


def _extract_valid_tg_media_id(raw_id) -> str:
    """
    يتحقق من صلاحية معرّف رسالة تليجرام (V4.36 — بند 4):
      - يقبل عدداً صحيحاً موجباً فقط (`^[1-9][0-9]{0,29}$`).
      - يرفض أي نص مثل `"album-ok"` أو `"tg_sent"` أو `"0"` أو تمثيل `{...}`.
    """
    if raw_id is None or isinstance(raw_id, (bool, dict, list, tuple, set, float)):
        return ""
    s = str(raw_id).strip()
    if not s or s.lower() in _TG_PLACEHOLDER_IDS:
        return ""
    if not _TG_POSITIVE_INT_ID_RE.fullmatch(s):
        return ""
    return s


def _extract_tg_msg_id_from_api_resp(resp) -> str:
    """يستخرج message_id الفعلي من رد Telegram Bot API (dict لرسالة مفردة أو أول عنصر في list لـ sendMediaGroup)."""
    if not isinstance(resp, dict) or not resp.get("ok"):
        return ""
    res_obj = resp.get("result")
    if isinstance(res_obj, dict):
        return _extract_valid_meta_media_id(res_obj.get("message_id"))
    if isinstance(res_obj, list):
        for item in res_obj:
            if isinstance(item, dict):
                mid = _extract_valid_meta_media_id(item.get("message_id"))
                if mid:
                    return mid
    return ""


def _capture_http_date_clock(resp):
    """يلتقط ترويسة Date من ردود HTTP الحقيقية لتحديث إزاحة ساعة الخادم دون أي طلب إضافي."""
    try:
        hdrs = getattr(resp, "headers", None)
        if hdrs and hasattr(hdrs, "get"):
            date_hdr = hdrs.get("Date") or hdrs.get("date")
            if date_hdr:
                dt = parsedate_to_datetime(str(date_hdr))
                if dt is not None:
                    update_server_clock_hint(dt.timestamp())
    except Exception:
        pass


def _post_with_transient_retry(url: str, *, data=None, headers=None, files=None, timeout: int = 60, attempts: int = 3):
    last_resp = None
    for i in range(attempts):
        try:
            resp = HTTP_POST.post(url, data=data, headers=headers, files=files, timeout=timeout)
            _capture_http_date_clock(resp)
            last_resp = resp
            if _is_meta_throttle_resp(resp):
                return resp
            if resp.status_code not in (500, 502, 503, 504):
                return resp
        except Exception as exc:
            if i == attempts - 1:
                raise exc
            log_warning("publisher", f"transient POST retry {i + 1}", exc)
        time.sleep(2.5 * (i + 1))
    return last_resp


IG_ALT_TEXT_MAX = 1000
IG_JPEG_QUALITY = 92


def build_alt_text(pkg: dict, max_chars: int = IG_ALT_TEXT_MAX) -> str:
    """
    V4.43 (بند 2): نص بديل عربي (alt text) من عنوان الحزمة وملخصها/فكرتها الجوهرية.
    يُقصّ عند حد الـAPI (1000 حرف لإنستجرام و`alt_text_custom` لفيسبوك) مع علامة قطع واحدة.
    """
    def _clean(raw) -> str:
        s = re.sub(r"#[\w\u0600-\u06FF]+", " ", str(raw or ""))
        s = re.sub(r"\s+", " ", s).strip(" -—\t")
        return s

    title = _clean(pkg.get("title"))
    summary = _clean(pkg.get("core_concept")) or _clean(pkg.get("closing_question"))
    if not summary:
        first_line = str(pkg.get("caption") or "").split("\n")[0]
        summary = _clean(first_line)
    parts = [p for p in (title, summary) if p]
    text = " — ".join(parts) if parts else _clean(pkg.get("caption"))
    limit = max(1, int(max_chars))
    if len(text) > limit:
        text = (text[: limit - 1].rstrip() + "…") if limit > 1 else text[:limit]
    return text


def prepare_ig_jpeg(src: Path, out_dir: Path | None = None) -> tuple[Path | None, str]:
    """
    V4.43 (بند 1): إنستجرام (صور وكاروسيل) بيطلب JPEG في الـAPI، وإحنا كنا بنرفع PNG بـimage/png.
    نحوّل لملف JPEG مؤقت بجودة عالية (quality=92، subsampling=0 = 4:4:4 بلا فقد لون) مع:
      - الحفاظ على نفس الأبعاد بالبايت (مفيش resize ولا crop).
      - الشفافية: JPEG ملهاش alpha، فبنسطّح الشفافية على خلفية بيضاء (زي ما إنستجرام بيعرضها)
        بدل ما تتحول لمربعات سوداء.
      - baseline (مش progressive) لأن بعض مسارات ميتا بترفض progressive/trucated.
    """
    src = Path(src)
    if not src.exists():
        return None, f"ملف الصورة غير موجود: {src.name}"
    try:
        from PIL import Image
    except Exception as exc:
        return None, f"تعذر تحميل Pillow لتحويل الصورة إلى JPEG: {redact_secrets(str(exc))[:120]}"
    out_dir = Path(out_dir) if out_dir is not None else src.parent
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        out_dir = src.parent
    out_path = out_dir / f"{src.stem}_ig_{uuid.uuid4().hex[:6]}.jpg"
    try:
        with Image.open(src) as im:
            width, height = im.size
            has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            if has_alpha:
                rgba = im.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.split()[-1])
            else:
                flat = im.convert("RGB")
            flat.save(
                out_path,
                format="JPEG",
                quality=IG_JPEG_QUALITY,
                subsampling=0,
                optimize=True,
                progressive=False,
            )
        with Image.open(out_path) as chk:
            if chk.size != (width, height):
                return None, f"أبعاد JPEG الناتج {chk.size} اختلفت عن الأصل {(width, height)} — تم إلغاء التحويل."
        if out_path.stat().st_size < 1024:
            return None, "ملف JPEG الناتج صغير جداً (تحويل فاشل)."
        return out_path, ""
    except Exception as exc:
        return None, f"فشل تحويل الصورة إلى JPEG: {redact_secrets(str(exc))[:160]}"


# ==================== V4.57 (بند 1): توكن الصفحة من توكن المستخدم ====================
# أمان: توكن الصفحة سر — **ذاكرة العملية فقط**. ممنوع أي حفظ على القرص (لا ملف حالة ولا كاش)،
# لأن الـworkflow بيعمل `tar -czf memory_latest.tar.gz memory/` وبيكوميت الأرشيف على فرع memory-backup،
# فالملف كان هيبقى مقروء للكل. الكاش بيتفضّى مع نهاية التشغيل.


class PageTokenUnavailableError(RuntimeError):
    """توكن الصفحة ما اتجابش — ميتا بتطلب إن عمليات الصفحة تتنفّذ «باسم الصفحة نفسها» (#200)."""


_PAGE_TOKEN_CACHE: dict[str, str] = {}


def _page_token_hint() -> str:
    return (
        f"ده معناه غالباً إن حساب الصفحة ({FB_PAGE_ID or '؟'}) مش متعيّن للـSystem User في ميتا: "
        "Business Settings → Users → System Users → (السيستم يوزر) → Add Assets → Pages → اختار الصفحة → Manage. "
        "مش نقص صلاحية عام ومش محتاج تغيير أي secret: التوكن الحالي توكن مستخدم، وميتا بترفض بيه العمليات اللي لازم "
        "تكون باسم الصفحة نفسها (#200 Unpublished posts must be posted to a page as the page itself)."
    )


def invalidate_page_token_cache() -> None:
    """V4.57: يمسح توكن الصفحة من ذاكرة العملية عشان النداء الجاي يجيب توكن جديد بعد 401/403 (مفيش أي ملف على القرص)."""
    _PAGE_TOKEN_CACHE.clear()


def get_page_access_token(force_refresh: bool = False) -> str:
    """
    V4.57 (بند 1): توكن الصفحة بيتجاب من توكن المستخدم **مرة واحدة** لكل تشغيل ويُخزَّن في **ذاكرة العملية فقط**
    (`_PAGE_TOKEN_CACHE`) — مفيش أي ملف على القرص، لأن مجلد `memory/` بيتعمله `tar` وبيتكوميت على فرع النسخ الاحتياطي.

    بيرمي `PageTokenUnavailableError` برسالة عربية واضحة لو الاستبدال فشل بشكل قاطع
    (خطأ من ميتا / 401 / 403 / كائن صفحة بلا `access_token`) — ومش بيرجع لتوكن المستخدم في العمليات دي.

    V4.58 (بند 1): **مفيش أي حالة بيرجع فيها None**. أي فشل (شبكة، 5xx، رد مش كائن صفحة، 401/403،
    أو كائن صفحة بلا `access_token`) بيرفع `PageTokenUnavailableError` برسالة فيها اللي ميتا رجّعته بالظبط،
    وممنوع تماماً الرجوع لتوكن المستخدم في عمليات الصفحة.
    """
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        raise PageTokenUnavailableError("FB_PAGE_ID أو FB_PAGE_TOKEN غير مضبوط — مش ممكن نجيب توكن الصفحة.")
    if not force_refresh:
        cached = _PAGE_TOKEN_CACHE.get(FB_PAGE_ID)
        if cached:
            return cached

    sc = 0
    payload: dict = {}
    try:
        r = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}",
            params={"fields": "access_token", "access_token": FB_PAGE_TOKEN},
            timeout=20,
        )
        sc = int(getattr(r, "status_code", 0) or 0)
        try:
            payload = r.json() if (r is not None and getattr(r, "text", "")) else {}
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
    except Exception as exc:
        log_warning("publisher", "page_token_lookup_failed", exc)
        raise PageTokenUnavailableError(
            f"تعذر الوصول لميتا لجلب توكن الصفحة ({type(exc).__name__}: {redact_secrets(str(exc))[:160]}) — " + _page_token_hint()
        )

    tok = str(payload.get("access_token") or "")
    if 200 <= sc < 300 and tok:
        # توكن الصفحة في الذاكرة فقط — ممنوع أي كتابة على القرص (شوف تعليق القسم فوق)
        _PAGE_TOKEN_CACHE[FB_PAGE_ID] = tok
        append_audit_log({"action": "page_token_acquired", "page_id": FB_PAGE_ID})
        return tok

    if sc in (401, 403) or sc == 400 or payload.get("error") or payload.get("id"):
        detail = redact_secrets(str(payload)[:180])
        msg = (
            f"تعذر الحصول على توكن الصفحة من توكن المستخدم (HTTP {sc}): {detail} — "
            + _page_token_hint()
        )
        log_warning("publisher", "page_token_unavailable", f"HTTP {sc}: {detail}")
        raise PageTokenUnavailableError(msg)

    if sc >= 500 or sc == 0:
        log_warning("publisher", "page_token_lookup_transient", f"HTTP {sc}")
        raise PageTokenUnavailableError(
            f"ميتا رجّعت خطأ مؤقت ({sc}) أثناء جلب توكن الصفحة — أعد المحاولة بعد قليل. " + _page_token_hint()
        )

    # V4.58 (بند 1): أي رد مش كائن صفحة = فشل استبدال واضح. **ممنوع** الرجوع لتوكن المستخدم في عمليات الصفحة.
    log_warning("publisher", "page_token_lookup_inconclusive", f"HTTP {sc}: {redact_secrets(str(payload)[:140])}")
    raise PageTokenUnavailableError(
        f"رد ميتا على جلب توكن الصفحة مش رد صفحة معروف (HTTP {sc}): {redact_secrets(str(payload)[:180])} — " + _page_token_hint()
    )


def _fb_read_token() -> str:
    """للقراءات (مثل /posts): توكن الصفحة لو اتجاب قبل كده في نفس التشغيل، وإلا توكن المستخدم (بلا أي نداء شبكة)."""
    return _PAGE_TOKEN_CACHE.get(FB_PAGE_ID) or FB_PAGE_TOKEN


def is_page_identity_error(resp) -> bool:
    """V4.57: هل الرد هو رفض ميتا الشهير «لازم تكون باسم الصفحة نفسها» (#200)؟"""
    if resp is None or int(getattr(resp, "status_code", 0) or 0) != 403:
        return False
    try:
        body = resp.json() if getattr(resp, "text", "") else {}
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return False
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    msg = str(err.get("message") or "")
    return (int(err.get("code") or 0) == 200) or ("as the page itself" in msg) or ("Unpublished posts" in msg)


_FB_PAGE_IDENTITY_MARKERS = (
    "#200",
    "as the page itself",
    "Unpublished posts",
    "توكن الصفحة",
    "page token",
)


def is_fb_page_identity_failure(platform: str, err_kind: str, message: str) -> bool:
    """V4.71 (بند ٦): هل الفشل هو رفض ميتا الشهير «باسم الصفحة نفسها» (#200) أو تعذّر استبدال توكن الصفحة؟

    الحالة دي مش خطأ دائم في المحتوى: بتزول بتعيين الصفحة للسيستم يوزر أو بتجديد التوكن،
    ومفيش أي حاجة اتنشرت على فيسبوك وقتها — فإعادة المحاولة التلقائية آمنة (بلا خطر تكرار).
    """
    if platform != "fb" or err_kind != "auth_permanent":
        return False
    txt = str(message or "")
    return any(m in txt for m in _FB_PAGE_IDENTITY_MARKERS)


def _fb_with_page_token(call, *, retry_auth: bool = True):
    """
    V4.58 (بند 1): كل نداء على endpoint صفحة (صور غير منشورة، /video_reels، /photo_stories، /videos، /feed)
    بينفّذ بتوكن الصفحة **من أول مرة**:
      - `get_page_access_token()` بيتنادى قبل النداء (من الكاش لو اتجاب قبل كده في نفس التشغيل).
      - لو الاستبدال فشل → `PageTokenUnavailableError` بترمي قبل أي نداء، والرسالة بتقول اللي ميتا رجّعته بالظبط.
      - **ممنوع** الرجوع لتوكن المستخدم على أي endpoint صفحة (ده كان سبب فشل 403 #200 الصامت في V4.57).
      - 401/403 على توكن صفحة مخزّن → الكاش يتبطّل، توكن جديد، إعادة محاولة واحدة.
    """
    tok = get_page_access_token()  # بيرفع PageTokenUnavailableError لو فشل — مفيش fallback
    resp = call(tok)
    if retry_auth and int(getattr(resp, "status_code", 0) or 0) in (401, 403):
        invalidate_page_token_cache()
        tok2 = get_page_access_token()
        if tok2 and tok2 != tok:
            log_warning("publisher", "page_token_refreshed_after_auth_error", "إعادة المحاولة بتوكن صفحة جديد")
            resp = call(tok2)
    return resp


def _upload_fb_unpublished_photo(img_path: Path, *, mime_type: str = "image/png", alt_text_custom: str = "") -> tuple[str | None, str | None, str]:
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        return None, None, "FB_PAGE_ID أو FB_PAGE_TOKEN غير مضبوط"
    try:
        ok_img_qa, img_qa_issues, _ = validate_media_before_publish(img_path, "image")
        if not ok_img_qa:
            return None, None, f"فشل فحص جودة الصورة قبل الرفع: {' | '.join(img_qa_issues)}"
        img_bytes = img_path.read_bytes()
        alt_up = str(alt_text_custom or "").strip()[:IG_ALT_TEXT_MAX]

        def _up_photo(tok_page: str):
            up_data = {"published": "false", "access_token": tok_page}
            if alt_up:
                up_data["alt_text_custom"] = alt_up
            return _post_with_transient_retry(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/photos",
                data=up_data,
                files={"source": (img_path.name, img_bytes, mime_type)},
                timeout=90,
                attempts=2,
            )

        r = _fb_with_page_token(_up_photo)
        d = r.json() if r and r.text else {}
        raw_photo_id = d.get("id") if isinstance(d, dict) else None
        photo_id = _extract_valid_meta_media_id(raw_photo_id)
        if not r or not r.ok or not photo_id:
            sc = getattr(r, "status_code", 0)
            return None, None, f"فشل رفع الصورة المؤقتة لفيسبوك أو معرّف غير صالح (HTTP {sc}): {redact_secrets(str(d)[:180])}"
        r2 = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{photo_id}",
            params={"fields": "images", "access_token": _fb_read_token()},
            timeout=20,
        )
        d2 = r2.json() if r2.text else {}
        imgs = d2.get("images") or []
        if not r2.ok or not imgs or not imgs[0].get("source"):
            return photo_id, None, f"تعذر جلب رابط Meta CDN للصورة ({photo_id}, HTTP {r2.status_code}): {redact_secrets(str(d2)[:160])}"
        return photo_id, imgs[0]["source"], ""
    except PageTokenUnavailableError as pt_exc:
        # V4.57: توكن الصفحة مش اتجاب — الرسالة واضحة وممنوع نكمل بتوكن المستخدم
        log_warning("publisher", "upload_fb_unpublished_photo_page_token", str(pt_exc)[:180])
        return None, None, str(pt_exc)
    except Exception as exc:
        err_str = redact_secrets(str(exc))
        log_warning("publisher", "upload_fb_unpublished_photo", err_str)
        return None, None, f"خطأ شبكة أثناء رفع الصورة إلى Meta CDN: {err_str}"


IDEM_STALE_SECONDS = 1800  # 30 دقيقة
_ARABIC_TASHKEEL_RE = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\uFE0F]")
_WHITESPACE_COLLAPSE_RE = re.compile(r"\s+")


def normalize_caption_for_hash(text: str) -> str:
    """
    تطبيع الكابشن قبل حساب هاش SHA-256 (V4.31 — بند 5):
      1. تطبيع NFKC.
      2. إزالة التشكيل العربي وعلامة VS16 (`\uFE0F`).
      3. توحيد كل المسافات المتتالية لمسافة واحدة ثم trim.
    """
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    s = _ARABIC_TASHKEEL_RE.sub("", s)
    s = _WHITESPACE_COLLAPSE_RE.sub(" ", s).strip()
    return s


def _caption_dedup_hash(text: str) -> str:
    clean = normalize_caption_for_hash(text)
    if not clean:
        return ""
    return hashlib.sha256(clean.encode("utf-8")).hexdigest()


def _get_idem_store_config() -> tuple[str, str]:
    base_url = (
        str(IDEM_URL or "")
        or str(CLOUDFLARE_KV_URL or "")
        or os.environ.get("IDEM_URL", "")
        or os.environ.get("CLOUDFLARE_KV_URL", "")
    ).strip().rstrip("/")
    token = (str(IDEM_TOKEN or "") or os.environ.get("IDEM_TOKEN", "")).strip()
    return base_url, token


IDEM_REQUEST_TIMEOUT_SEC = 3.0  # مهلة مخزن Idempotency: 3 ثوانٍ (V4.33 — D5)


def _validate_idem_response_schema(endpoint: str, data: dict) -> tuple[bool, str]:
    """
    يتحقق من الحقول الإلزامية في رد مخزن Idempotency (V4.33 — D2 & D3):
      - أي رد فيه `status == "published"` بدون `media_id` رقمي صالح = `bad_response` (ممنوع قبوله كـ"منشور مسبقاً").
      - أي رد `claim` بحالة `claimed=False` و`status == "inflight"` يتطلب `age_sec` عدداً غير سالب من ساعة المخزن.
    """
    st_any = str(data.get("status") or "").strip().lower()
    if st_any == "published":
        plat_any = str(data.get("platform") or "").strip().lower()
        if plat_any == "tg":
            clean_mid = _extract_valid_tg_media_id(data.get("media_id"))
        else:
            clean_mid = _extract_valid_meta_media_id(data.get("media_id"))
        if not clean_mid:
            return False, f"حقل media_id الصالح مفقود أو غير صالح لحالة published ({data.get('media_id')!r}, platform={plat_any or 'unknown'})"

    if endpoint == "claim":
        if not isinstance(data.get("claimed"), bool):
            return False, "حقل claimed (bool) مفقود أو غير صالح"
        if st_any not in ("inflight", "published", "uncertain"):
            return False, f"حقل status مفقود أو غير صالح ({data.get('status')!r})"
        if not data["claimed"] and st_any == "inflight":
            age_v = data.get("age_sec")
            if not isinstance(age_v, (int, float)) or isinstance(age_v, bool) or int(age_v) < 0:
                return False, f"حقل age_sec مفقود أو غير صالح لحالة inflight ({age_v!r})"
        return True, "OK"
    if endpoint == "commit":
        if data.get("ok") is not True and data.get("committed") is not True:
            return False, "حقل ok/committed مفقود أو غير صحيح"
        return True, "OK"
    if endpoint == "get":
        if not isinstance(data.get("found"), bool) or not str(data.get("status") or "").strip():
            return False, "حقول found/status مفقودة في رد /idem/get"
        return True, "OK"
    if endpoint == "clear":
        if data.get("ok") is not True or not isinstance(data.get("cleared"), bool):
            return False, "حقول ok/cleared مفقودة في رد /idem/clear"
        return True, "OK"
    if endpoint == "audit":
        if data.get("ok") is not True or not isinstance(data.get("invalid_entries"), list):
            return False, "حقول ok/invalid_entries مفقودة في رد /idem/audit"
        return True, "OK"
    if endpoint == "migrate":
        if data.get("ok") is not True or not isinstance(data.get("migrated_entries"), list):
            return False, "حقول ok/migrated_entries مفقودة في رد /idem/migrate"
        return True, "OK"
    return True, "OK"


def _idem_request(endpoint: str, payload: dict, *, timeout: float = IDEM_REQUEST_TIMEOUT_SEC) -> dict:
    base_url, token = _get_idem_store_config()
    if not base_url:
        return {"ok": False, "reason": "not_configured", "detail": "IDEM_URL غير مضبوط"}
    if not token:
        return {"ok": False, "reason": "missing_token", "detail": "IDEM_TOKEN غير مضبوط"}
    url = f"{base_url}/idem/{endpoint}"
    try:
        resp = HTTP_POST.post(
            url,
            json=payload,
            headers={"X-Idem-Token": token, "Content-Type": "application/json"},
            timeout=timeout,
        )
        sc = int(getattr(resp, "status_code", 0) or 0)
        if sc == 401 or sc == 403:
            return {"ok": False, "reason": "unauthorized", "status_code": sc, "detail": f"HTTP {sc} من مخزن idempotency"}
        if sc < 200 or sc >= 300:
            body_snip = redact_secrets(str(getattr(resp, "text", "") or ""))[:140]
            return {"ok": False, "reason": "http_error", "status_code": sc, "detail": f"HTTP {sc}: {body_snip}"}
        raw_txt = str(getattr(resp, "text", "") or "").strip()
        if not raw_txt:
            return {
                "ok": False,
                "reason": "bad_response",
                "status_code": sc,
                "detail": f"HTTP {sc} بجسم فارغ من مخزن idempotency ({endpoint})",
            }
        try:
            data = resp.json()
        except Exception as j_exc:
            return {
                "ok": False,
                "reason": "bad_response",
                "status_code": sc,
                "detail": f"تعذر تحليل JSON من مخزن idempotency ({endpoint}): {str(j_exc)[:100]}",
            }
        if not isinstance(data, dict):
            return {
                "ok": False,
                "reason": "bad_response",
                "status_code": sc,
                "detail": f"رد غير dict ({type(data).__name__}) من مخزن idempotency ({endpoint})",
            }
        valid_schema, schema_err = _validate_idem_response_schema(endpoint, data)
        if not valid_schema:
            return {
                "ok": False,
                "reason": "bad_response",
                "status_code": sc,
                "detail": f"رد ناقص الحقول المطلوبة من مخزن idempotency ({endpoint}): {schema_err}",
            }
        return {"ok": True, "status_code": sc, **data}
    except Exception as exc:
        exc_cls = type(exc).__name__.lower()
        exc_msg = str(exc).lower()
        is_to = isinstance(exc, (TimeoutError, requests.exceptions.Timeout)) or ("timeout" in exc_cls) or ("timed out" in exc_msg)
        return {
            "ok": False,
            "reason": "timeout" if is_to else "network_error",
            "status_code": 0,
            "detail": f"{type(exc).__name__}: {redact_secrets(str(exc))[:140]}",
        }


def idem_claim(
    pkg_id: str,
    kind: str = "",
    *,
    platform: str = "",
    ts: int | None = None,
    force_reclaim: bool = False,
) -> dict:
    payload = {
        "pkg_id": str(pkg_id or "").strip(),
        "kind": str(kind or "").strip(),
        "ts": int(ts) if ts is not None else int(time.time()),
    }
    if platform:
        payload["platform"] = str(platform).strip().lower()
    if force_reclaim:
        payload["force_reclaim"] = True
    return _idem_request("claim", payload)


def idem_commit(pkg_id: str, media_id: str, platform: str, *, ts: int | None = None) -> dict:
    payload = {
        "pkg_id": str(pkg_id or "").strip(),
        "media_id": str(media_id or "").strip(),
        "platform": str(platform or "").strip().lower(),
        "ts": int(ts) if ts is not None else int(time.time()),
    }
    return _idem_request("commit", payload)


def idem_get(pkg_id: str, *, platform: str = "") -> dict:
    payload = {"pkg_id": str(pkg_id or "").strip()}
    if platform:
        payload["platform"] = str(platform).strip().lower()
    return _idem_request("get", payload)


def idem_clear(pkg_id: str, *, platform: str = "", expected: dict | None = None) -> dict:
    payload = {"pkg_id": str(pkg_id or "").strip()}
    if expected is not None:
        payload["expected_slot"] = {"status": expected.get("status") or "none", "ts": int(expected.get("ts") or 0)}
    if platform:
        payload["platform"] = str(platform).strip().lower()
    return _idem_request("clear", payload)


def idem_audit(pkg_ids: list[str] | None = None) -> dict:
    payload = {"pkg_ids": [str(x).strip() for x in (pkg_ids or []) if str(x).strip()]}
    return _idem_request("audit", payload)


def idem_migrate(pkg_ids: list[str] | None = None) -> dict:
    payload = {"pkg_ids": [str(x).strip() for x in (pkg_ids or []) if str(x).strip()]}
    return _idem_request("migrate", payload)


def _verify_empty_idem_for_first_publish() -> bool | None:
    """True only with an empty external package index (or explicit local opt-in)."""
    if not _get_idem_store_config()[0]:
        return True if _is_idem_unconfigured_allowed() else None
    response = idem_audit()
    count = response.get("total_scanned")
    if not response.get("ok") or type(count) is not int or count < 0:
        return None
    return count == 0


def _is_idem_unconfigured_allowed() -> bool:
    """V4.37 (بند 2): السماح بالتشغيل المحلي بلا IDEM_URL فقط عند تفعيل IDEM_ALLOW_UNCONFIGURED=1 صراحةً."""
    env_v = str(os.environ.get("IDEM_ALLOW_UNCONFIGURED") or "").strip().lower()
    if env_v in ("1", "true", "yes", "on"):
        return True
    if env_v in ("0", "false", "no", "off"):
        return False
    return bool(IDEM_ALLOW_UNCONFIGURED)


def tg_ledger_recent(chat_id: str = "", limit: int = 100, *, timeout: float = IDEM_REQUEST_TIMEOUT_SEC) -> dict:
    """يستعلم عن آخر N رسائل مسجّلة في سجل قناة تليجرام من الـwebhook (`POST /tg/recent` — V4.36 بند 1)."""
    base_url, token = _get_idem_store_config()
    if not base_url:
        return {"ok": False, "reason": "not_configured", "detail": "IDEM_URL غير مضبوط"}
    if not token:
        return {"ok": False, "reason": "missing_token", "detail": "IDEM_TOKEN غير مضبوط"}
    url = f"{base_url}/tg/recent"
    payload = {
        "chat_id": str(chat_id or TELEGRAM_CHANNEL_ID or "").strip(),
        "limit": max(1, min(100, int(limit))),
    }
    try:
        resp = HTTP_POST.post(
            url,
            json=payload,
            headers={"X-Idem-Token": token, "Content-Type": "application/json"},
            timeout=timeout,
        )
        sc = int(getattr(resp, "status_code", 0) or 0)
        if sc in (401, 403):
            return {"ok": False, "reason": "unauthorized", "status_code": sc, "detail": f"HTTP {sc} من سجل قناة تليجرام (/tg/recent)"}
        if sc < 200 or sc >= 300:
            body_snip = redact_secrets(str(getattr(resp, "text", "") or ""))[:140]
            return {"ok": False, "reason": "http_error", "status_code": sc, "detail": f"HTTP {sc} من /tg/recent: {body_snip}"}
        raw_txt = str(getattr(resp, "text", "") or "").strip()
        if not raw_txt:
            return {"ok": False, "reason": "bad_response", "status_code": sc, "detail": f"HTTP {sc} بجسم فارغ من /tg/recent"}
        try:
            data = resp.json()
        except Exception as j_exc:
            return {"ok": False, "reason": "bad_response", "status_code": sc, "detail": f"تعذر تحليل JSON من /tg/recent: {str(j_exc)[:100]}"}
        if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("records"), list):
            return {"ok": False, "reason": "bad_response", "status_code": sc, "detail": "حقول ok/records غير صالحة في رد /tg/recent"}
        return {"ok": True, "status_code": sc, **data}
    except Exception as exc:
        exc_cls = type(exc).__name__.lower()
        exc_msg = str(exc).lower()
        is_to = isinstance(exc, (TimeoutError, requests.exceptions.Timeout)) or ("timeout" in exc_cls) or ("timed out" in exc_msg)
        return {
            "ok": False,
            "reason": "timeout" if is_to else "network_error",
            "status_code": 0,
            "detail": f"{type(exc).__name__}: {redact_secrets(str(exc))[:140]}",
        }


def _record_idem_store_issue(res: dict, pkg_id: str, platform: str, idem_notes: list[str] | None):
    """يسجّل تحذير عدم توفر/عدم ضبط/سوء رد مخزن idempotency في audit_log ويضيف سطراً واحداً فقط لملخص تليجرام (بلا notify إضافي — V4.32)."""
    rsn = str(res.get("reason") or "unavailable")
    det = str(res.get("detail") or rsn)
    if rsn == "not_configured":
        log_warning("publisher", "idempotency_store_not_configured", f"مخزن idempotency غير مضبوط ({det}) للحزمة #{pkg_id} ({platform}) — الاستمرار بالفحوص الثانوية.")
        note_line = "⚠️ تنبيه Idempotency: المخزن الخارجي غير مضبوط (IDEM_URL) — اعتمد النشر على الفحوص الثانوية."
    elif rsn == "bad_response":
        log_warning("publisher", "idempotency_store_bad_response", f"رد غير صالح من مخزن idempotency ({det}) للحزمة #{pkg_id} ({platform}) — الاستمرار بالفحوص الثانوية.")
        note_line = f"⚠️ تنبيه Idempotency (idempotency_store_bad_response): رد غير صالح من المخزن الخارجي ({det}) — اعتمد النشر على الفحوص الثانوية."
    elif rsn == "timeout":
        log_warning("publisher", "idempotency_store_timeout", f"انتهت مهلة مخزن idempotency ({det}) للحزمة #{pkg_id} ({platform}) — الاستمرار بالفحوص الثانوية.")
        note_line = f"⚠️ تنبيه Idempotency (idempotency_store_timeout): انتهت مهلة المخزن الخارجي ({det}) — اعتمد النشر على الفحوص الثانوية."
    else:
        log_warning("publisher", "idempotency_store_unavailable", f"تعذر الوصول لمخزن idempotency ({rsn}: {det}) للحزمة #{pkg_id} ({platform}) — الاستمرار بالفحوص الثانوية.")
        note_line = f"⚠️ تنبيه Idempotency (idempotency_store_unavailable): تعذر الوصول للمخزن الخارجي ({det}) — اعتمد النشر على الفحوص الثانوية."
    if idem_notes is not None and note_line not in idem_notes:
        idem_notes.append(note_line)


def _record_idem_commit_failure_high(cm_res: dict, pkg_id: str, platform: str, media_id: str, idem_notes: list[str] | None) -> str:
    """يسجّل تحذير severity=HIGH عند فشل idem_commit بعد نشر ناجح ويضيف سطراً للملخص مع تحويل الحالة المحلية إلى uncertain (V4.33 — D4)."""
    rsn = str(cm_res.get("reason") or "unavailable")
    det = str(cm_res.get("detail") or rsn)
    cm_err_txt = (
        f"فشل تثبيت النشر في مخزن Idempotency (idem_commit) بعد نجاح النشر على {platform.upper()} "
        f"(media_id={media_id}, reason={rsn}): {det}"
    )
    append_audit_log({
        "action": "warning",
        "severity": "HIGH",
        "component": "publisher",
        "context": "idem_commit_failed_after_publish",
        "pkg_id": pkg_id,
        "platform": platform,
        "media_id": str(media_id or ""),
        "error": cm_err_txt,
    })
    high_cm_note = f"🚨 تحذير عالٍ (idem_commit_failed_after_publish): {cm_err_txt}"
    if idem_notes is not None and high_cm_note not in idem_notes:
        idem_notes.append(high_cm_note)
    return cm_err_txt


def _expected_caption_dedup_hashes(caption: str, media_format: str = "", *, platform: str = "") -> set[str]:
    clean = (caption or "").strip()
    if not clean:
        return set()
    hashes = {_caption_dedup_hash(clean)}
    fmt = (media_format or "").strip().lower()
    if platform == "tg":
        lim = 4000 if fmt == "text_post" else 1000
    else:
        lim = 4000 if fmt == "text_post" else 2200
    if len(clean) > lim:
        hashes.add(_caption_dedup_hash(clean[:lim]))
    return hashes


def _normalize_dedup_media_group(media_format: str) -> str:
    f = (media_format or "").strip().lower()
    if not f:
        return ""
    if f in ("reel", "video", "reels"):
        return "reel"
    if f in ("card", "story_photo", "photo", "image"):
        return "photo"
    if f in ("carousel", "album", "carousel_album"):
        return "carousel"
    if f in ("text_post", "status", "text"):
        return "text_post"
    return f


def _parse_remote_ts(raw_val) -> int:
    if raw_val is None or raw_val == "":
        return 0
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        return int(raw_val)
    s = str(raw_val).strip()
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        if len(iso) >= 5 and iso[-5] in ("+", "-") and iso[-4:].isdigit() and ":" not in iso[-5:]:
            iso = iso[:-2] + ":" + iso[-2:]
        dt = datetime.datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp())
    except Exception:
        return 0


def _is_within_dedup_window(item_ts: int, now_ts: int, window_hours: int = 6) -> bool:
    if item_ts <= 0:
        return True
    return abs(int(now_ts) - int(item_ts)) <= int(window_hours) * 3600


def _classify_ig_item_media_group(item: dict) -> str:
    mpt = str(item.get("media_product_type") or "").strip().upper()
    mt = str(item.get("media_type") or "").strip().upper()
    if mpt == "REELS" or mt == "VIDEO":
        return "reel"
    if mt == "CAROUSEL_ALBUM":
        return "carousel"
    if mt == "IMAGE":
        return "photo"
    return ""


def _classify_fb_post_media_group(item: dict) -> str:
    att = item.get("attachments")
    att_list = (att.get("data") if isinstance(att, dict) else None) or []
    if att_list and isinstance(att_list[0], dict):
        first_att = att_list[0]
        mt = str(first_att.get("media_type") or "").strip().lower()
        sub = first_att.get("subattachments")
        has_sub = isinstance(sub, dict) and isinstance(sub.get("data"), list) and len(sub["data"]) > 1
        if mt in ("video", "reel"):
            return "reel"
        if mt == "album" or has_sub:
            return "carousel"
        if mt == "photo":
            return "photo"
    st_type = str(item.get("status_type") or "").strip().lower()
    if st_type == "added_video":
        return "reel"
    if st_type == "added_photos":
        return "photo"
    if st_type in ("mobile_status_update", "wall_post", "status"):
        return "text_post"
    if "attachments" in item and not att_list:
        return "text_post"
    return ""


def _media_group_compare(expected_group: str, item_group: str) -> str:
    """
    يقارن نوع الميديا في الفحص الثانوي (V4.36 — بند 1 & 4):
      - نوع ميديا مجهول (`item_group == ""`) لا يطابق أي نوع -> يعيد `"unknown"` (يُعامل كـ `"unverified"` لا `"found"`).
      - الألبوم (`carousel`) يطابق `carousel` أو `photo` (توافق استرجاع الألبومات مع شرائح الصور).
    """
    if not item_group:
        return "unknown"
    if not expected_group:
        return "match"
    if expected_group == "carousel" and item_group in ("carousel", "photo"):
        return "match"
    return "match" if expected_group == item_group else "mismatch"


def _find_pkg_owning_platform_media_id(platform: str, media_id: str) -> str:
    """يرجع pkg_id المالك لمعرّف منشور IG/FB محلياً لمنع سرقة معرّف حزمة قديمة بنفس الكابشن (V4.37 — بند 4)."""
    clean_mid = str(media_id or "").strip()
    if not clean_mid or platform not in ("ig", "fb"):
        return ""
    id_field = "ig_media_id" if platform == "ig" else "fb_post_id"
    for loader in (load_published_history, load_published_archive):
        try:
            for item in loader():
                if isinstance(item, dict) and str(item.get(id_field) or "").strip() == clean_mid:
                    return str(item.get("pkg_id") or "").strip()
        except Exception:
            pass
    try:
        locks = get_publish_inflight_locks()
        for k, v in locks.items():
            if str(k).endswith(f":{platform}") and isinstance(v, dict) and str(v.get("media_id") or "").strip() == clean_mid:
                return str(k).split(":", 1)[0].strip()
    except Exception:
        pass
    try:
        if QUEUE_DIR.exists():
            for qf in QUEUE_DIR.glob("*.json"):
                try:
                    qd = json.loads(qf.read_text(encoding="utf-8"))
                    if isinstance(qd, dict) and str(qd.get(id_field) or "").strip() == clean_mid:
                        return str(qd.get("pkg_id") or qf.stem).strip()
                except Exception:
                    pass
    except Exception:
        pass
    return ""


# ==================== قاعدة منع التكرار (V4.39 — ملزمة) ====================
# ممنوع تصنيع الوقت الحالي كمرجع لمنع التكرار (no `attempt_ts or int(time.time())`).
# `attempt_ts = 0` معناها حرفياً «وقت المحاولة مش معروف»، والنافذة ساعتها 24 ساعة؛
# القيمة 0 هي إشارة مقصودة ولا يجوز استبدالها بـ now (كان بيحوّل النافذة لـ6 ساعات ويسمح بنشر مكرر).
# المرجع الوحيد المسموح للوقت: `attempt_ts` الممرَّر، أو وقت الحزمة المخزّن، أو `now` للقراءة فقط داخل النافذة.
# ============================================================================
def _verify_recent_duplicate_on_platform(
    platform: str,
    caption: str,
    media_format: str = "",
    window_hours: int | None = None,
    *,
    attempt_ts: int = 0,
    pkg_id: str = "",
) -> tuple[str, str]:
    """
    تحقق ثانوي ثلاثي الحالات لمنع النشر المكرر (V4.31):
      - يطابق SHA-256 على الكابشن المطبَّع (NFKC + إزالة التشكيل وVS16 + توحيد المسافات + trim) + نفس نوع الميديا + نافذة 24 ساعة + limit=50.
      - نوع ميديا مجهول لا يطابق أي نوع ويعيد `("unverified", ...)`.
      - V4.56 (بند 1): فيسبوك بيتحقق من `/{page}/posts` مع attachments بس (الريلز بتظهر فيه) + IdemDO — **ممنوع**
        أي قراءة من `/video_reels` لأن ميتا مش بتدعم القراءة منه (400 دايماً) وكانت بتتحسب «صلاحية ناقصة» وتقفل النشر.
      - V4.39: `attempt_ts = 0` = «وقت المحاولة مش معروف» (نافذة 24 ساعة) — ممنوع تصنيع `now` بدلاً منه عند النداء.
    """
    expected_hashes = _expected_caption_dedup_hashes(caption, media_format=media_format, platform=platform)
    if not expected_hashes:
        return "unverified", "الكابشن فارغ — تعذر التحقق من عدم تكرار النشر"
    expected_group = _normalize_dedup_media_group(media_format)
    eff_attempt_ts = int(attempt_ts or 0)
    eff_window_hours = int(window_hours) if window_hours is not None else (6 if eff_attempt_ts > 0 else 24)
    now_ts = eff_attempt_ts if eff_attempt_ts > 0 else int(time.time())
    clean_pid = str(pkg_id or "").strip()

    try:
        if platform == "ig":
            if not IG_USER_ID or not IG_ACCESS_TOKEN:
                return "unverified", "بيانات اتصال إنستجرام غير مضبوطة للتحقق"
            r = HTTP_GET.get(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/media",
                params={"fields": "id,caption,media_type,media_product_type,timestamp", "limit": 50, "access_token": IG_ACCESS_TOKEN},
                timeout=15,
            )
            if not r or not r.ok:
                sc = getattr(r, "status_code", 0)
                err_ig = f"تعذر التحقق من منشورات إنستجرام (HTTP {sc})"
                if sc in (401, 403):
                    log_warning("publisher", "duplicate_check_unverified", err_ig)
                return "unverified", err_ig
            payload = r.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                return "unverified", "استجابة تحقق إنستجرام غير مكتملة (لا توجد قائمة data)"
            saw_unknown_media = False
            for item in payload["data"]:
                if not isinstance(item, dict):
                    continue
                item_hash = _caption_dedup_hash(item.get("caption") or "")
                if not item_hash or item_hash not in expected_hashes:
                    continue
                item_ts = _parse_remote_ts(item.get("timestamp"))
                if not _is_within_dedup_window(item_ts, now_ts, window_hours=eff_window_hours):
                    continue
                item_group = _classify_ig_item_media_group(item)
                cmp_res = _media_group_compare(expected_group, item_group)
                if cmp_res == "unknown":
                    saw_unknown_media = True
                    continue
                if cmp_res != "match":
                    continue
                mid = str(item.get("id") or "").strip()
                if mid:
                    owner_pid = _find_pkg_owning_platform_media_id("ig", mid)
                    if owner_pid and clean_pid and owner_pid != clean_pid:
                        continue
                    return "found", mid
            if saw_unknown_media:
                msg_u = "تطابق نص الكابشن على إنستجرام لكن نوع الميديا مجهول — النتيجة غير مؤكدة"
                log_warning("publisher", "duplicate_check_unverified", msg_u)
                return "unverified", msg_u
            return "not_found", ""

        if platform == "fb":
            if not FB_PAGE_ID or not FB_PAGE_TOKEN:
                return "unverified", "بيانات اتصال فيسبوك غير مضبوطة للتحقق"

            # V4.56 (بند 1): **ممنوع الاعتماد على قراءة `/video_reels`**.
            # ميتا مش بتدعم القراءة من الرابط ده أصلاً (Graph API Reference — Page Video Reels:
            # «Reading — You can't perform this operation on this endpoint»)، فكان بيرجع 400 دايماً،
            # والكود كان بيفسّره «صلاحية ناقصة أو مرفوضة» → «unverified» → قفل النشر كـ uncertain
            # ومنشور فيسبوك مايتحاولش خالص. الريلز بتظهر في `/{page}/posts` مع attachments،
            # وده المصدر الوحيد للتحقق + مخزن IdemDO اللي بيتحقق قبل كده.
            any_endpoint_ok = False
            last_err = ""
            saw_unknown_media = False

            r = HTTP_GET.get(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/posts",
                params={"fields": "id,message,created_time,status_type,attachments{media_type,subattachments}", "limit": 50, "access_token": _fb_read_token()},
                timeout=15,
            )
            if r and r.ok:
                payload = r.json()
                if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                    any_endpoint_ok = True
                    for item in payload["data"]:
                        if not isinstance(item, dict):
                            continue
                        item_hash = _caption_dedup_hash(item.get("message") or "")
                        if not item_hash or item_hash not in expected_hashes:
                            continue
                        item_ts = _parse_remote_ts(item.get("created_time"))
                        if not _is_within_dedup_window(item_ts, now_ts, window_hours=eff_window_hours):
                            continue
                        item_group = _classify_fb_post_media_group(item)
                        cmp_res = _media_group_compare(expected_group, item_group)
                        if cmp_res == "unknown":
                            saw_unknown_media = True
                            continue
                        if cmp_res != "match":
                            continue
                        mid = str(item.get("id") or "").strip()
                        if mid:
                            owner_pid = _find_pkg_owning_platform_media_id("fb", mid)
                            if owner_pid and clean_pid and owner_pid != clean_pid:
                                continue
                            return "found", mid
                else:
                    last_err = "استجابة تحقق فيسبوك غير مكتملة (لا توجد قائمة data)"
            else:
                sc = getattr(r, "status_code", 0)
                last_err = f"تعذر التحقق من منشورات فيسبوك (HTTP {sc})"
                if sc in (401, 403):
                    # فشل صلاحيات حقيقي على رابط مدعوم للقراءة = النتيجة غير مؤكدة
                    log_warning("publisher", "duplicate_check_unverified", last_err)
                elif sc == 400:
                    # طلب مرفوض (مش فشل صلاحيات) — بيتسجل كتحقق غير مكتمل بلا أي اتهام للصلاحيات
                    log_warning("publisher", "duplicate_check_bad_request", last_err)

            if saw_unknown_media:
                msg_u = "تطابق نص الكابشن على فيسبوك لكن نوع الميديا مجهول — النتيجة غير مؤكدة"
                log_warning("publisher", "duplicate_check_unverified", msg_u)
                return "unverified", msg_u
            if any_endpoint_ok:
                return "not_found", ""
            return "unverified", (last_err or "تعذر إكمال التحقق من منشورات فيسبوك")

        return "unverified", f"منصة غير معروفة للتحقق: {platform}"
    except Exception as exc:
        log_warning("publisher", f"platform idempotency check ({platform})", exc)
        return "unverified", f"تعذر إكمال التحقق على {platform.upper()}: {redact_secrets(str(exc))[:140]}"


def _check_recent_duplicate_on_platform(platform: str, caption: str) -> str:
    st, val = _verify_recent_duplicate_on_platform(platform, caption)
    return val if st == "found" else ""


_DEFAULT_CHECK_DUP_FN = _check_recent_duplicate_on_platform


def _verify_duplicate_dispatch(
    platform: str,
    caption: str,
    media_format: str = "",
    window_hours: int | None = None,
    *,
    attempt_ts: int = 0,
    pkg_id: str = "",
) -> tuple[str, str]:
    if _check_recent_duplicate_on_platform is not _DEFAULT_CHECK_DUP_FN:
        val = _check_recent_duplicate_on_platform(platform, caption)
        return ("found", str(val)) if val else ("not_found", "")
    return _verify_recent_duplicate_on_platform(
        platform,
        caption,
        media_format=media_format,
        window_hours=window_hours,
        attempt_ts=attempt_ts,
        pkg_id=pkg_id,
    )


def _classify_tg_message_media_group(msg_obj: dict) -> str:
    if not isinstance(msg_obj, dict):
        return ""
    if msg_obj.get("video"):
        return "reel"
    if msg_obj.get("photo"):
        return "photo"
    if msg_obj.get("text") and not msg_obj.get("caption"):
        return "text_post"
    return ""


def _compute_tg_album_fingerprint(file_ids: list | None, caption: str) -> str:
    fids = [str(f).strip() for f in (file_ids or []) if str(f).strip()]
    if not fids:
        return ""
    norm_cap = normalize_caption_for_hash(caption)
    raw = "|".join(fids) + "::" + norm_cap
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _find_pkg_owning_tg_message_id(tg_mid: str) -> str:
    clean_mid = _extract_valid_tg_media_id(tg_mid)
    if not clean_mid:
        return ""
    for loader in (load_published_history, load_published_archive):
        try:
            for item in loader():
                if isinstance(item, dict) and str(item.get("tg_message_id") or "").strip() == clean_mid:
                    return str(item.get("pkg_id") or "").strip()
        except Exception:
            pass
    try:
        locks = get_publish_inflight_locks()
        for k, v in locks.items():
            if str(k).endswith(":tg") and isinstance(v, dict) and str(v.get("media_id") or "").strip() == clean_mid:
                return str(k).split(":", 1)[0].strip()
    except Exception:
        pass
    try:
        if QUEUE_DIR.exists():
            for qf in QUEUE_DIR.glob("*.json"):
                try:
                    qd = json.loads(qf.read_text(encoding="utf-8"))
                    if isinstance(qd, dict) and str(qd.get("tg_message_id") or "").strip() == clean_mid:
                        return str(qd.get("pkg_id") or qf.stem).strip()
                except Exception:
                    pass
    except Exception:
        pass
    return ""


def _classify_ledger_kind_to_media_group(kind_raw: str, msg_obj: dict | None = None) -> str:
    k = str(kind_raw or "").strip().lower()
    if k in ("album", "carousel"):
        return "carousel"
    if k == "photo":
        return "photo"
    if k in ("video", "reel"):
        return "reel"
    if k in ("text", "text_post"):
        return "text_post"
    if isinstance(msg_obj, dict):
        if msg_obj.get("media_group_id"):
            return "carousel"
        return _classify_tg_message_media_group(msg_obj)
    return ""


def _verify_recent_tg_channel_duplicate(
    pkg_id: str,
    caption: str,
    media_format: str = "",
    window_hours: int | None = None,
    album_fingerprint: str = "",
    file_ids: list | None = None,
    attempt_ts: int = 0,
    confirmed_rejection: bool = False,
) -> tuple[str, str]:
    """
    تحقق ثانوي لقناة تليجرام عبر قراءة سجل الـwebhook من `POST /tg/recent` فقط (V4.37 — بنود 2 و3 و4):
      - لا يستدعي getChat أو getUpdates إطلاقاً (البوت يعمل بـ webhook).
      - عند `not_configured` يرجع `("unverified", ...)` افتراضياً إلا مع `IDEM_ALLOW_UNCONFIGURED=1`.
      - يقرأ آخر 100 سجل من `IdemDO` (السقف 1000)، وإذا كان وقت الحزمة أقدم من أقدم سجل محفوظ يرجع `("unverified", ...)`.
      - يطابق النافذة الزمنية (±6 ساعات) + الكابشن الحرفي/المطبّع + معرّفات الميديا ونوعها بدون أي ماركر في الكابشن.
      - V4.39: `attempt_ts = 0` = «وقت المحاولة مش معروف» (نافذة 24 ساعة) — ممنوع تصنيع `now` بدلاً منه عند النداء.
    """
    if not TELEGRAM_CHANNEL_ID:
        return "not_found", ""
    expected_hashes = _expected_caption_dedup_hashes(caption, media_format=media_format, platform="tg")
    expected_group = _normalize_dedup_media_group(media_format)
    eff_attempt_ts = int(attempt_ts or 0)
    eff_window_hours = int(window_hours) if window_hours is not None else (6 if eff_attempt_ts > 0 else 24)
    ref_ts = eff_attempt_ts if eff_attempt_ts > 0 else int(time.time())
    cur_fids = {str(f).strip() for f in (file_ids or []) if str(f).strip()}
    try:
        res = tg_ledger_recent(chat_id=TELEGRAM_CHANNEL_ID, limit=100)
        if not isinstance(res, dict) or not res.get("ok"):
            if isinstance(res, dict) and res.get("reason") == "not_configured":
                if _is_idem_unconfigured_allowed() and not confirmed_rejection:
                    return "not_found", ""
                err_nc = str(res.get("detail") or "مخزن Idempotency غير مضبوط (IDEM_URL)")
                log_warning("publisher", "tg_channel_ledger_unverified", err_nc)
                return "unverified", err_nc
            err_msg = str((res or {}).get("detail") or "تعذر الوصول لسجل قناة تليجرام (/tg/recent)")
            log_warning("publisher", "tg_channel_ledger_unverified", err_msg)
            return "unverified", err_msg
        candidates = res.get("records") if isinstance(res.get("records"), list) else []
        if not candidates:
            return "not_found", ""

        clean_pid = str(pkg_id or "").strip()
        clean_fp = str(album_fingerprint or "").strip()
        for cm in candidates:
            if not isinstance(cm, dict):
                continue
            cm_mid = _extract_valid_tg_media_id(cm.get("message_id"))
            if not cm_mid:
                continue
            cm_ts = _parse_remote_ts(cm.get("date"))
            if not _is_within_dedup_window(cm_ts, ref_ts, window_hours=eff_window_hours):
                continue
            if clean_pid and str(cm.get("pkg_id") or "").strip() == clean_pid:
                return "found", cm_mid
            if clean_fp and str(cm.get("tg_album_fingerprint") or "").strip() == clean_fp:
                return "found", cm_mid
            cm_text = str(cm.get("normalized_caption") or cm.get("caption") or cm.get("text") or "").strip()
            if clean_pid and (f"[pkg:{clean_pid}]" in cm_text or f"pkg_id={clean_pid}" in cm_text):
                return "found", cm_mid
            cm_hash = _caption_dedup_hash(cm_text)
            if cm_hash and cm_hash in expected_hashes:
                owner_pid = _find_pkg_owning_tg_message_id(cm_mid)
                if owner_pid and clean_pid and owner_pid != clean_pid:
                    continue
                rec_fids_raw = cm.get("media_file_ids")
                if isinstance(rec_fids_raw, list) and rec_fids_raw and cur_fids:
                    rec_fids = {str(x).strip() for x in rec_fids_raw if str(x).strip()}
                    if rec_fids and cur_fids.isdisjoint(rec_fids):
                        continue
                cm_group = _classify_ledger_kind_to_media_group(cm.get("kind") or "", cm)
                if _media_group_compare(expected_group, cm_group) == "match":
                    return "found", cm_mid
        # V4.37 (بند 3): إذا كان وقت الحزمة أقدم من أقدم سجل في نافذة السجل -> unverified وليس not_found
        # If Telegram definitely rejected the send, a healthy read needn't span
        # the original attempt in order to respect the retry_after response.
        if int(attempt_ts or 0) > 0 and not confirmed_rejection:
            rec_dates = [_parse_remote_ts(c.get("date")) for c in candidates if isinstance(c, dict)]
            rec_dates = [d for d in rec_dates if d > 0]
            oldest_rec_ts = int(res.get("oldest_ts") or 0)
            if rec_dates:
                min_d = min(rec_dates)
                oldest_rec_ts = min(oldest_rec_ts, min_d) if oldest_rec_ts > 0 else min_d
            if oldest_rec_ts > 0 and int(attempt_ts) < oldest_rec_ts:
                err_old = f"وقت الحزمة ({int(attempt_ts)}) أقدم من أقدم سجل محفوظ في سجل القناة ({oldest_rec_ts}) — لا يمكن تأكيد عدم النشر."
                log_warning("publisher", "tg_channel_ledger_unverified", err_old)
                return "unverified", err_old
        return "not_found", ""
    except Exception as exc:
        log_warning("publisher", "tg_channel_ledger_unverified", exc)
        return "unverified", f"تعذر فحص سجل قناة تليجرام: {redact_secrets(str(exc))[:120]}"


def _ig_poll_delays(attempts: int, base_sleep_s: float, min_total_s: float = 0.0) -> list[float]:
    """
    V4.44 (بند 8): backoff تدريجي لفحص حاوية إنستجرام — يبدأ من 2× الأساس ويزيد لحد 6× الأساس.
    المجموع = (attempts-1) × الأساس، ومش أقل من `min_total_s` لو اتحدد (عشان مسار الريل
    بفضل بنفس إجمالي الانتظار القديم 145 ث بالظبط حتى مع محاولات أقل).
    """
    gaps = max(0, int(attempts) - 1)
    if gaps <= 0:
        return []
    target = max(gaps * float(base_sleep_s), float(min_total_s or 0.0))
    weights = [min(2.0 + 0.5 * i, 6.0) for i in range(gaps)]
    total_w = sum(weights) or 1.0
    # تقريب لأسفل ثم ضم الباقي لآخر فاصل: المجموع = الهدف بالظبط، والبداك يفضل غير تنازلي.
    delays = [math.floor(target * w / total_w * 100) / 100 for w in weights]
    deficit = round(target - sum(delays), 2)
    if deficit > 0:
        delays[-1] = round(delays[-1] + deficit, 2)
    return delays


# V4.44 (بند 8): 8 محاولات بدل 30 مع backoff تدريجي وإجمالي انتظار 145 ث (نفس 29×5 القديم).
IG_POLL_DEFAULT_CHECKS = 8
IG_POLL_DEFAULT_BASE_SLEEP_S = 5
IG_POLL_LEGACY_TOTAL_SEC = 145.0


def _poll_ig_container(container_id: str, max_checks: int = IG_POLL_DEFAULT_CHECKS, sleep_s: int = IG_POLL_DEFAULT_BASE_SLEEP_S) -> tuple[bool, str, str]:
    # مسار الريل الافتراضي (30×5 = 145 ث قبل V4.44) لازم يفضل بنفس إجمالي الانتظار:
    # أقل عدد محاولات لكن مدة إجمالية مش أقل من القديم، فمفيش نشر بيفشل بدري.
    min_total = IG_POLL_LEGACY_TOTAL_SEC if (int(max_checks), int(sleep_s)) == (IG_POLL_DEFAULT_CHECKS, IG_POLL_DEFAULT_BASE_SLEEP_S) else 0.0
    delays = _ig_poll_delays(max_checks, sleep_s, min_total_s=min_total)
    last = {}
    for attempt in range(max_checks):
        if attempt > 0:
            time.sleep(delays[attempt - 1] if attempt - 1 < len(delays) else sleep_s)
        r = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{container_id}",
            params={"fields": "status_code,status", "access_token": IG_ACCESS_TOKEN},
            timeout=20,
        )
        last = r.json() if r.text else {}
        code = str(last.get("status_code") or "").upper()
        if code == "FINISHED":
            return True, "FINISHED", "none"
        if code in ("ERROR", "EXPIRED"):
            return False, f"خطأ معالجة إنستجرام ({code}): {last}", "payload_invalid"
    return False, f"انتهت مهلة معالجة إنستجرام: {last}", "transient"


def _publish_ig_container(container_id: str) -> tuple[bool, str, str]:
    r = HTTP_POST.post(
        f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/media_publish",
        data={"creation_id": container_id, "access_token": IG_ACCESS_TOKEN},
        timeout=45,
    )
    _capture_http_date_clock(r)
    d = r.json() if r.text else {}
    if r.ok:
        valid_id = _extract_valid_meta_media_id(d.get("id") if isinstance(d, dict) else None)
        if valid_id:
            return True, valid_id, "none"
        return (
            False,
            f"رد إنستجرام بـ HTTP {r.status_code} لكن بدون معرّف نشر رقمي صالح ({d}) — النتيجة غير مؤكدة.",
            "uncertain",
        )
    return False, f"فشل نشر حاوية إنستجرام ({r.status_code}): {d}", classify_meta_error(r.status_code, d)



# ==================== V4.56 (بند 2): توافق فيديو إنستجرام قبل الرفع ====================
IG_VIDEO_MAX_MB = 1000.0
IG_VIDEO_MIN_SEC = 3.0
IG_VIDEO_MAX_SEC = 90.0   # حد ميتا للريل الواحد (Facebook/Instagram Reels specs: 3–90 ثانية)
_IG_OK_PIX_FMTS = ("yuv420p", "yuvj420p")
_IG_OK_PROFILES = ("main", "baseline", "constrained baseline", "high")


def probe_video_for_ig(path: Path) -> dict:
    """
    يقرأ خصائص الفيديو بـffprobe قبل أي رفع لإنستجرام. بيرجع {} لو ffprobe مش متاح/الملف مش مقروء.
    [تشغيل فعلي] على أي ملف متاح، [استنتاج] إن ميتا بترفض بـProcessingFailed بعض الترميزات غير المتوافقة.
    """
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        if res.returncode != 0:
            return {}
        info = json.loads(res.stdout or "{}")
    except Exception:
        return {}
    streams = info.get("streams") or []
    v = next((x for x in streams if x.get("codec_type") == "video"), {})
    a = next((x for x in streams if x.get("codec_type") == "audio"), None)
    if not v:
        return {}

    def _fps(raw: str) -> float:
        try:
            num, den = str(raw or "0/1").split("/")
            return round(float(num) / float(den or 1), 3) if float(den or 0) else 0.0
        except Exception:
            return 0.0

    fmt = info.get("format") or {}
    return {
        "video_codec": str(v.get("codec_name") or ""),
        "profile": str(v.get("profile") or "").lower(),
        "pix_fmt": str(v.get("pix_fmt") or ""),
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
        "fps": _fps(v.get("avg_frame_rate") or v.get("r_frame_rate")),
        "duration_s": round(float(fmt.get("duration") or v.get("duration") or 0.0), 3),
        "size_mb": round(float(fmt.get("size") or 0) / (1024 * 1024), 3),
        "audio_codec": str((a or {}).get("codec_name") or ""),
        "has_audio": bool(a),
        "format_name": str(fmt.get("format_name") or ""),
    }


def ig_video_fatal_issues(info: dict) -> list[str]:
    """مشاكل مينفعش الترميز يحلها (مدة/حجم): لازم توقف قبل إنشاء أي حاوية بدل ما تتحول لـ400 مبهم."""
    if not isinstance(info, dict) or not info:
        return []
    out: list[str] = []
    dur = float(info.get("duration_s") or 0)
    if dur and not (IG_VIDEO_MIN_SEC <= dur <= IG_VIDEO_MAX_SEC):
        out.append(f"مدة الريل {dur}ث خارج حدود ميتا ({IG_VIDEO_MIN_SEC}–{IG_VIDEO_MAX_SEC}ث)")
    if float(info.get("size_mb") or 0) > IG_VIDEO_MAX_MB:
        out.append(f"حجم الفيديو {info['size_mb']}MB أكبر من حد ميتا")
    return out


def ig_video_compat_issues(info: dict) -> list[str]:
    """قايمة أسباب عدم التوافق مع رفع ريلز إنستجرام (فاضية = متوافق)."""
    if not isinstance(info, dict) or not info:
        return []
    issues: list[str] = []
    if info.get("video_codec") != "h264":
        issues.append(f"ترميز الفيديو {info.get('video_codec') or '؟'} مش H.264")
    if info.get("profile") and info["profile"] not in _IG_OK_PROFILES:
        issues.append(f"بروفايل {info['profile']} غير مدعوم")
    if info.get("pix_fmt") and info["pix_fmt"] not in _IG_OK_PIX_FMTS:
        issues.append(f"صيغة ألوان {info['pix_fmt']} مش yuv420p")
    if not info.get("has_audio") or info.get("audio_codec") != "aac":
        issues.append(f"الصوت {(info.get('audio_codec') or 'مفيش')} مش AAC")
    if float(info.get("duration_s") or 0) and not (IG_VIDEO_MIN_SEC <= float(info["duration_s"]) <= IG_VIDEO_MAX_SEC):
        issues.append(f"المدة {info['duration_s']}ث خارج حدود إنستجرام ({IG_VIDEO_MIN_SEC}–{IG_VIDEO_MAX_SEC})")
    if float(info.get("size_mb") or 0) > IG_VIDEO_MAX_MB:
        issues.append(f"الحجم {info['size_mb']}MB أكبر من حد إنستجرام")
    return issues


def ensure_ig_compatible_video(path: Path, work_dir: Path) -> tuple[Path, dict]:
    """
    V4.56 (بند 2): لو الملف اللي رايح لإنستجرام مش بمواصفات آمنة (مثلاً نسخة تليجرام المضغوطة)،
    بيتعمل ترميز محلي مطابق لمواصفات الماستر (H.264 Main + yuv420p + AAC 48k + faststart) قبل الرفع.
    لو الملف متوافق أو ffprobe مش متاح: بيرجع نفس الملف بلا أي تغيير (fail-open، مفيش تعطيل للنشر).
    """
    src = Path(path)
    meta: dict = {"source": str(src), "normalized": False, "probe_available": False}
    info = probe_video_for_ig(src)
    if not info:
        meta["reason"] = "ffprobe غير متاح أو الملف غير مقروء — الرفع بالملف الأصلي"
        return src, meta
    meta["probe_available"] = True
    meta["before"] = info
    fatal = ig_video_fatal_issues(info)
    if fatal:
        meta["fatal"] = fatal
        meta["reason"] = "مشكلة مش قابلة للإصلاح بالترميز: " + " | ".join(fatal)
        return src, meta
    issues = ig_video_compat_issues(info)
    meta["issues"] = issues
    if not issues:
        meta["reason"] = "الملف متوافق مع إنستجرام زي ما هو"
        return src, meta

    out = Path(work_dir) / f"ig_compat_{src.stem}.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
    if not info.get("has_audio"):
        # إنستجرام بيرفض الريل بلا مسار صوت في حالات كتير — بنضيف صمت AAC نضيف بدل ما الفيديو يتفشل
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
    cmd += [
        "-c:v", "libx264", "-profile:v", "main", "-level", "4.0", "-pix_fmt", "yuv420p",
        # V4.67 (بند ٩): ممنوع أرقام مكتوبة بالإيد — من الإعداد المركزي.
        "-crf", str(MASTER_VIDEO_CRF), "-preset", "medium", "-r", str(FPS),
        "-g", str(VIDEO_GOP_FRAMES), "-keyint_min", str(VIDEO_GOP_FRAMES), "-sc_threshold", "0",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
    ]
    if not info.get("has_audio"):
        cmd += ["-shortest"]
    cmd += [str(out)]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except Exception as exc:
        meta["reason"] = f"تعذر ترميز نسخة متوافقة ({redact_secrets(str(exc))[:120]}) — الرفع بالملف الأصلي"
        return src, meta
    if res.returncode != 0 or not out.exists() or out.stat().st_size < 1024:
        meta["reason"] = f"فشل ترميز نسخة متوافقة (rc={res.returncode}) — الرفع بالملف الأصلي"
        meta["ffmpeg_error"] = (res.stderr or "")[-300:]
        return src, meta
    meta["normalized"] = True
    meta["output"] = str(out)
    meta["after"] = probe_video_for_ig(out)
    meta["reason"] = "اتعمل ترميز محلي متوافق مع إنستجرام قبل الرفع"
    try:
        append_audit_log({"action": "ig_upload_normalized", "issues": issues, "before": info, "after": meta["after"]})
    except Exception:
        pass
    return out, meta


def _ig_error_details(resp) -> dict:
    """يستخرج تفاصيل خطأ ميتا الحقيقية (error/debug_info/fbtrace_id) من رد الرفع."""
    out = {"http": getattr(resp, "status_code", 0)}
    try:
        body = json.loads(getattr(resp, "text", "") or "{}")
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    dbg = body.get("debug_info") if isinstance(body.get("debug_info"), dict) else {}
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    out.update({
        "type": str(dbg.get("type") or err.get("type") or ""),
        "message": str(dbg.get("message") or err.get("message") or ""),
        "retriable": dbg.get("retriable"),
        "code": err.get("code"),
        "subcode": err.get("error_subcode"),
        "user_msg": str(err.get("error_user_msg") or ""),
        "fbtrace_id": str(err.get("fbtrace_id") or ""),
        "raw": redact_secrets(str(getattr(resp, "text", "") or "")[:300]),
    })
    return out


def _ig_upload_binary(uri: str, token: str, payload: bytes) -> tuple[object, dict]:
    """رفع ثنائي واحد لحاوية إنستجرام (بلا أي إعادة تلقائية على نفس الحاوية — offset واحد)."""
    up = _post_with_transient_retry(
        uri,
        headers={
            "Authorization": f"OAuth {token}",
            "Content-Type": "application/octet-stream",
            "offset": "0",
            "file_size": str(len(payload)),
        },
        data=payload,
        timeout=240,
        attempts=1,
    )
    return up, _ig_error_details(up)


def publish_ig_reel(video_path: Path, caption: str, cover_url: str = "", thumb_offset_ms: int = REEL_THUMB_OFFSET_MS, master_source: str = "") -> tuple[bool, str, str]:
    if not IG_USER_ID or not IG_ACCESS_TOKEN:
        return False, "IG_USER_ID أو IG_ACCESS_TOKEN غير مضبوط", "auth_permanent"
    ok_vqa, vqa_issues, _ = validate_media_before_publish(video_path, "video")
    if not ok_vqa:
        return False, f"فشل فحص جودة الفيديو قبل النشر: {' | '.join(vqa_issues)}", "payload_invalid"

    # V4.56 (بند 2): توافق الفيديو قبل الرفع (نسخة تليجرام المضغوطة ممكن تكون مش بمواصفات إنستجرام)
    upload_path, norm_meta = ensure_ig_compatible_video(Path(video_path), Path(video_path).parent)
    if norm_meta.get("fatal"):
        return False, f"الريل مرفوض قبل الرفع: {' | '.join(norm_meta['fatal'])}", "payload_invalid"
    file_size = upload_path.stat().st_size
    try:
        payload = upload_path.read_bytes()
        attempts_meta: list[dict] = []
        cid = ""
        last_err_txt = ""
        for attempt in (1, 2):
            init_data = {
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": caption[:2200],
                "share_to_feed": "true",
                "access_token": IG_ACCESS_TOKEN,
            }
            if attempt == 1:
                # المحاولة الأولى: زي ما هي (غلاف أو ثمبنيل حسب الإعداد)
                if cover_url and "api.telegram.org" not in cover_url:
                    init_data["cover_url"] = cover_url
                else:
                    init_data["thumb_offset"] = str(max(0, int(thumb_offset_ms)))
            # المحاولة التانية (لو الأولى فشلت بمعالجة): حاوية جديدة من غير غلاف/ثمبنيل لعزل المتغيّر

            init = _post_with_transient_retry(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/media",
                data=init_data,
                timeout=45,
            )
            idata = init.json() if init and init.text else {}
            cid, up_uri = idata.get("id"), idata.get("uri")
            if not init or not init.ok or not cid or not up_uri:
                sc = getattr(init, "status_code", 0)
                det = _ig_error_details(init)
                attempts_meta.append({"attempt": attempt, "stage": "create_container", "error": det})
                return (
                    False,
                    f"فشل بدء الرفع الثنائي لإنستجرام ({sc}): {idata}"
                    + (f" | type={det['type']} msg={det['message']} fbtrace={det['fbtrace_id']}" if det.get("type") else "")
                    + (f" | مصدر الماستر: {master_source}" if master_source else ""),
                    classify_meta_error(sc, idata),
                )

            up, det = _ig_upload_binary(str(up_uri), IG_ACCESS_TOKEN, payload)
            if up and getattr(up, "ok", False):
                attempts_meta.append({"attempt": attempt, "stage": "upload", "ok": True})
                break
            attempts_meta.append({"attempt": attempt, "stage": "upload", "error": det})
            last_err_txt = (
                f"فشل رفع ملف الفيديو لإنستجرام (HTTP {det.get('http')}): "
                f"type={det.get('type') or '؟'} msg={det.get('message') or det.get('raw')}"
                + (f" user_msg={det['user_msg']}" if det.get("user_msg") else "")
                + (f" fbtrace={det['fbtrace_id']}" if det.get("fbtrace_id") else "")
                + f" | حجم المرفوع={file_size} بايت | توافق: {norm_meta.get('reason', '')}"
                + (f" | مصدر الماستر: {master_source}" if master_source else "")
            )
            # إعادة واحدة بحاوية جديدة بس لو الرفض «معالجة» (مش صلاحيات/توكن/حجم)
            if attempt == 1 and str(det.get("type") or "") == "ProcessingFailedError":
                try:
                    append_audit_log({"action": "ig_upload_processing_failed_retry", "error": det, "compat": norm_meta})
                except Exception:
                    pass
                continue
            return False, last_err_txt, classify_meta_error(int(det.get("http") or 0), {})
        else:
            return False, last_err_txt or "فشل رفع ملف الفيديو لإنستجرام (محاولتين)", "payload_invalid"

        try:
            append_audit_log({"action": "ig_upload_attempts", "attempts": attempts_meta, "compat": norm_meta, "container": str(cid)})
        except Exception:
            pass

        ok_poll, err_poll, err_kind = _poll_ig_container(cid)
        if not ok_poll:
            return False, err_poll, err_kind
        return _publish_ig_container(cid)
    except Exception as exc:
        log_warning("publisher", "publish_ig_reel", exc)
        return False, f"انقطع رد إنستجرام أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def _is_fb_reel_confirmed_published(status_payload: dict) -> bool:
    """
    يتحقق من دليل نشر مؤكّد فعلياً لريل فيسبوك (V4.14):
      - `video_status == "ready"` أو `"processing"` وحدهما يعنيان جاهزية/معالجة الفيديو فقط وليس نشره!
      - لا يُعدّ المنشور منشوراً إلا بدليل نشر صريح (`video_status == "published"` أو `publishing_phase.publish_status == "published"`
        أو `publishing_phase.status == "complete"` مع عدم وجود خطأ، أو `published is True`).
    """
    if not isinstance(status_payload, dict):
        return False
    if status_payload.get("published") is True:
        return True
    st_obj = status_payload.get("status")
    if not isinstance(st_obj, dict):
        return False
    v_stat = str(st_obj.get("video_status") or "").strip().lower()
    pub_phase = st_obj.get("publishing_phase") if isinstance(st_obj.get("publishing_phase"), dict) else {}
    pub_status = str(pub_phase.get("status") or "").strip().lower()
    pub_state = str(pub_phase.get("publish_status") or "").strip().lower()
    if v_stat == "published" or pub_state == "published":
        return True
    if pub_status == "complete" and v_stat not in ("error", "expired", "unpublished"):
        return True
    return False


def publish_fb_reel(video_path: Path, title: str, caption: str) -> tuple[bool, str, str]:
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        return False, "FB_PAGE_ID أو FB_PAGE_TOKEN غير مضبوط", "auth_permanent"
    ok_vqa, vqa_issues, _ = validate_media_before_publish(video_path, "video")
    if not ok_vqa:
        return False, f"فشل فحص جودة الفيديو قبل النشر: {' | '.join(vqa_issues)}", "payload_invalid"
    file_size = video_path.stat().st_size
    try:
        st = _fb_with_page_token(lambda tok_page: _post_with_transient_retry(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/video_reels",
            data={"upload_phase": "start", "access_token": tok_page},
            timeout=30,
        ))
        sd = st.json() if st and st.text else {}
        raw_vid = sd.get("video_id") if isinstance(sd, dict) else None
        vid = _extract_valid_meta_media_id(raw_vid)
        up_url = sd.get("upload_url") if isinstance(sd, dict) else None

        if st and st.ok and raw_vid is not None and not vid:
            return False, f"أعاد فيسبوك video_id غير صالح ({raw_vid!r}) — النتيجة غير مؤكدة وممنوع السقوط لـ /videos.", "uncertain"

        # إذا أُنشئت جلسة رفع ريلز (`vid` + `up_url`) فممنوع السقوط التلقائي لـ `/videos` لتجنب النشر المزدوج!
        if st and st.ok and vid and up_url:
            _video_bytes = video_path.read_bytes()
            up = _fb_with_page_token(lambda tok_page: _post_with_transient_retry(
                up_url,
                headers={"Authorization": f"OAuth {tok_page}", "Content-Type": "application/octet-stream", "offset": "0", "file_size": str(file_size)},
                data=_video_bytes,
                timeout=240,
                attempts=2,
            ))
            if not up or not up.ok:
                up_sc = getattr(up, "status_code", 0)
                up_ek = classify_meta_error(up_sc, up.json() if (up and up.text and up.text.strip().startswith("{")) else {})
                if up is None or up_sc in (0, 408):
                    return False, f"انقطع رد رفع ريلز فيسبوك (video_id={vid}) — تم منع السقوط لـ /videos وإيقاف الإعادة لحين التحقق.", "uncertain"
                return False, f"فشل رفع ملف ريلز فيسبوك ({up_sc}) للجلسة {vid} (تم منع السقوط لـ /videos لتجنب النشر المزدوج).", up_ek

            fin = _fb_with_page_token(lambda tok_page: HTTP_POST.post(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/video_reels",
                # V4.67 (بند ٤): توثيق Reels Publishing API بيدعم `title` في خطوة النشر — بنمرّره.
                # مفيش باراميتر غلاف للريل على فيسبوك في الـAPI، فالغلاف لإنستجرام بس.
                data={"upload_phase": "finish", "video_id": vid, "video_state": "PUBLISHED",
                      "description": caption[:2200], "title": str(title or "")[:255],
                      "access_token": tok_page},
                timeout=60,
            ))
            fd = fin.json() if fin.text else {}
            if fin.ok and fd.get("success") is True:
                return True, vid, "none"

            # فحص دليل النشر المؤكّد فقط (ready/processing وحدهما لا يكفيان لإعلان «اتنشر»!)
            v_stat_seen = ""
            chk_ok = False
            try:
                chk = HTTP_GET.get(
                    f"https://graph.facebook.com/{GRAPH_API_VERSION}/{vid}",
                    params={"fields": "id,status,published", "access_token": _fb_read_token()},
                    timeout=15,
                )
                cd = chk.json() if chk and chk.text else {}
                chk_ok = bool(chk and chk.ok)
                if chk_ok and _is_fb_reel_confirmed_published(cd):
                    return True, vid, "none"
                v_stat_seen = str(((cd.get("status") or {}).get("video_status")) or "").strip().lower() if isinstance(cd, dict) else ""
            except Exception as chk_exc:
                log_warning("publisher", f"FB reel finish status check ({vid})", chk_exc)

            # إذا كانت نتيجة finish ملتبسة أو الفيديو في حالة ready/processing فقط أو تعذر التحقق -> «غير مؤكدة»!
            fin_ek = classify_meta_error(fin.status_code, fd)
            if v_stat_seen in ("ready", "processing") or (not chk_ok) or fin.status_code in (0, 408, 500, 502, 503, 504) or fin.ok:
                return (
                    False,
                    f"نتيجة نشر ريل فيسبوك غير مؤكدة (video_id={vid}, finish_http={fin.status_code}, video_status={v_stat_seen or 'unverified'}) — "
                    f"لن يُسجَّل «اتنشر» بدون دليل نشر مؤكد وممنوع السقوط لـ /videos.",
                    "uncertain",
                )
            return False, f"رفض صريح لإنهاء نشر ريلز فيسبوك ({fin.status_code}) للجلسة {vid}: {fd}", fin_ek

        # سياسة محافظة لاختيار طريقة الرفع البديلة `/videos`:
        # لا ننتقل لـ `/videos` إلا إذا رفض `video_reels?upload_phase=start` صراحةً قبل إنشاء أي جلسة (`st is not None` وبرد 400/404 وبلا `vid`)!
        st_sc = getattr(st, "status_code", 0)
        if st is None or st_sc in (0, 408):
            return False, "انقطع الاتصال أثناء بدء جلسة ريلز فيسبوك — تم إيقاف التحويل لـ /videos حتى التحقق.", "uncertain"
        if vid:
            return False, f"أعاد فيسبوك video_id={vid} دون upload_url مكتمل — النتيجة غير مؤكدة وممنوع السقوط لـ /videos.", "uncertain"
        if st_sc not in (400, 404):
            return False, f"فشل بدء جلسة ريلز فيسبوك ({st_sc}): {sd} — تم منع السقوط التلقائي لـ /videos.", classify_meta_error(st_sc, sd)

        with open(video_path, "rb") as vf:
            _vbytes = vf.read()
            vr = _fb_with_page_token(lambda tok_page: HTTP_POST.post(
                f"https://graph-video.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/videos",
                data={"title": title[:250], "description": caption[:2200], "access_token": tok_page},
                files={"source": (video_path.name, _vbytes, "video/mp4")},
                timeout=240,
            ))
        _capture_http_date_clock(vr)
        vd = vr.json() if vr.text else {}
        if vr.ok:
            valid_vid = _extract_valid_meta_media_id(vd.get("id") if isinstance(vd, dict) else None)
            if valid_vid:
                return True, valid_vid, "none"
            return False, f"رد فيسبوك (/videos) بـ HTTP {vr.status_code} لكن بدون معرّف رقمي صالح ({vd}) — النتيجة غير مؤكدة.", "uncertain"
        return False, f"فشل نشر فيسبوك ({vr.status_code}): {vd}", classify_meta_error(vr.status_code, vd)
    except PageTokenUnavailableError as pt_exc:
        return False, str(pt_exc), "auth_permanent"
    except Exception as exc:
        log_warning("publisher", "publish_fb_reel", exc)
        return False, f"انقطع رد فيسبوك أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def _ig_create_container(data: dict, *, timeout: int = 45) -> tuple[object, dict, str]:
    """
    V4.43 (بند 2): إنشاء حاوية إنستجرام، ولو الـAPI رفض حقل `alt_text` نعيد مرة واحدة بدونه
    (alt_text مايبقاش سبب فشل نشر أبداً). يرجّع (resp, dict, note).
    """
    r = _post_with_transient_retry(
        f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/media",
        data=data,
        timeout=timeout,
    )
    d = r.json() if r and r.text else {}
    cid = d.get("id") if isinstance(d, dict) else None
    if (not r or not r.ok or not cid) and "alt_text" in data:
        sc = getattr(r, "status_code", 0)
        log_warning(
            "publisher",
            "ig_container_alt_text_rejected_retry_without",
            f"HTTP {sc}: {redact_secrets(str(d)[:140])}",
        )
        retry_data = {k: v for k, v in data.items() if k != "alt_text"}
        r2 = _post_with_transient_retry(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/media",
            data=retry_data,
            timeout=timeout,
        )
        d2 = r2.json() if r2 and r2.text else {}
        return r2, d2, f"تم تجاهل alt_text بعد رفض الـAPI له (HTTP {sc}) والنشر كمّل من غيره."
    return r, d, ""


def publish_ig_photo(image_url: str, caption: str, alt_text: str = "") -> tuple[bool, str, str]:
    if not image_url or "api.telegram.org" in image_url:
        return False, "تم منع إرسال رابط غير آمن لإنستجرام (تأكد من صلاحية FB_PAGE_TOKEN لرفع صورة Meta CDN).", "payload_invalid"
    if not IG_USER_ID or not IG_ACCESS_TOKEN:
        return False, "IG_USER_ID أو IG_ACCESS_TOKEN غير مضبوط", "auth_permanent"
    try:
        data = {"image_url": image_url, "caption": caption[:2200], "access_token": IG_ACCESS_TOKEN}
        alt_val = str(alt_text or "").strip()[:IG_ALT_TEXT_MAX]
        if alt_val:
            data["alt_text"] = alt_val
        r, d, _alt_note = _ig_create_container(data, timeout=45)
        cid = d.get("id") if isinstance(d, dict) else None
        if not r or not r.ok or not cid:
            sc = getattr(r, "status_code", 0)
            return False, f"فشل إنشاء صورة إنستجرام ({sc}): {d}", classify_meta_error(sc, d)
        ok_p, err_p, err_kind = _poll_ig_container(cid, max_checks=15, sleep_s=3)
        if not ok_p:
            return False, err_p, err_kind
        return _publish_ig_container(cid)
    except Exception as exc:
        log_warning("publisher", "publish_ig_photo", exc)
        return False, f"انقطع رد إنستجرام أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def publish_fb_photo(image_path: Path, caption: str, alt_text_custom: str = "") -> tuple[bool, str, str]:
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        return False, "FB_PAGE_ID أو FB_PAGE_TOKEN غير مضبوط", "auth_permanent"
    ok_iqa, iqa_issues, _ = validate_media_before_publish(image_path, "image")
    if not ok_iqa:
        return False, f"فشل فحص جودة الصورة قبل النشر: {' | '.join(iqa_issues)}", "payload_invalid"
    try:
        alt_fb = str(alt_text_custom or "").strip()[:IG_ALT_TEXT_MAX]
        _pbytes = image_path.read_bytes()

        def _post_photo(tok_page: str):
            data = {"message": caption[:2200], "published": "true", "access_token": tok_page}
            if alt_fb:
                data["alt_text_custom"] = alt_fb
            return HTTP_POST.post(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/photos",
                data=data,
                files={"source": (image_path.name, _pbytes, "image/png")},
                timeout=90,
            )

        r = _fb_with_page_token(_post_photo)
        _capture_http_date_clock(r)
        d = r.json() if r.text else {}
        if r.ok:
            raw_pid = (d.get("post_id") if isinstance(d, dict) else None) or (d.get("id") if isinstance(d, dict) else None)
            valid_pid = _extract_valid_meta_media_id(raw_pid)
            if valid_pid:
                return True, valid_pid, "none"
            return False, f"رد فيسبوك (/photos) بـ HTTP {r.status_code} لكن بدون معرّف رقمي صالح ({d}) — النتيجة غير مؤكدة.", "uncertain"
        return False, f"فشل نشر الصورة على فيسبوك ({r.status_code}): {d}", classify_meta_error(r.status_code, d)
    except PageTokenUnavailableError as pt_exc:
        return False, str(pt_exc), "auth_permanent"
    except Exception as exc:
        log_warning("publisher", "publish_fb_photo", exc)
        return False, f"انقطع رد فيسبوك أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def publish_ig_story(image_url: str) -> tuple[bool, str, str]:
    """V4.49 (بند 3): ستوري إنستجرام حقيقي عبر Graph API (media_type=STORIES).

    مرجع Meta (اتقرأ 2026-12-19): POST /<IG_ID>/media مع media_type=STORIES وimage_url (JPEG)،
    ثم media_publish — الستوري مالوش كابشن.
    """
    if not image_url or "api.telegram.org" in image_url:
        return False, "تم منع إرسال رابط غير آمن لإنستجرام (تأكد من صلاحية FB_PAGE_TOKEN لرفع صورة Meta CDN).", "payload_invalid"
    if not IG_USER_ID or not IG_ACCESS_TOKEN:
        return False, "IG_USER_ID أو IG_ACCESS_TOKEN غير مضبوط", "auth_permanent"
    try:
        data = {"image_url": image_url, "media_type": "STORIES", "access_token": IG_ACCESS_TOKEN}
        r, d, _note = _ig_create_container(data, timeout=45)
        cid = d.get("id") if isinstance(d, dict) else None
        if not r or not r.ok or not cid:
            sc = getattr(r, "status_code", 0)
            return False, f"فشل إنشاء ستوري إنستجرام ({sc}): {d}", classify_meta_error(sc, d)
        ok_p, err_p, err_kind = _poll_ig_container(cid, max_checks=15, sleep_s=3)
        if not ok_p:
            return False, err_p, err_kind
        return _publish_ig_container(cid)
    except Exception as exc:
        log_warning("publisher", "publish_ig_story", exc)
        return False, f"انقطع رد إنستجرام أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def publish_fb_story(image_path: Path) -> tuple[bool, str, str]:
    """V4.49 (بند 3): ستوري صفحة فيسبوك — رفع الصورة published=false ثم POST /<PAGE_ID>/photo_stories.

    مرجع Meta (اتقرأ 2026-12-19): Page Stories API — photo_stories بترجّع success + post_id.
    """
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        return False, "FB_PAGE_ID أو FB_PAGE_TOKEN غير مضبوط", "auth_permanent"
    ok_iqa, iqa_issues, _ = validate_media_before_publish(image_path, "image")
    if not ok_iqa:
        return False, f"فشل فحص جودة الصورة قبل النشر: {' | '.join(iqa_issues)}", "payload_invalid"
    try:
        _sbytes = image_path.read_bytes()
        up = _fb_with_page_token(lambda tok_page: HTTP_POST.post(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/photos",
            data={"published": "false", "access_token": tok_page},
            files={"source": (image_path.name, _sbytes, "image/png")},
            timeout=90,
        ))
        _capture_http_date_clock(up)
        ud = up.json() if up.text else {}
        photo_id = _extract_valid_meta_media_id((ud.get("id") if isinstance(ud, dict) else "") or "")
        if not up.ok or not photo_id:
            sc = getattr(up, "status_code", 0)
            return False, f"فشل رفع صورة ستوري فيسبوك ({sc}): {ud}", classify_meta_error(sc, ud)
        pub = _fb_with_page_token(lambda tok_page: HTTP_POST.post(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/photo_stories",
            data={"photo_id": photo_id, "access_token": tok_page},
            timeout=60,
        ))
        _capture_http_date_clock(pub)
        pd = pub.json() if pub.text else {}
        post_id = str((pd.get("post_id") if isinstance(pd, dict) else "") or "")
        if pub.ok and pd.get("success") is True and post_id:
            return True, post_id, "none"
        sc = getattr(pub, "status_code", 0)
        return False, f"فشل نشر ستوري فيسبوك ({sc}): {pd}", classify_meta_error(sc, pd)
    except PageTokenUnavailableError as pt_exc:
        return False, str(pt_exc), "auth_permanent"
    except Exception as exc:
        log_warning("publisher", "publish_fb_story", exc)
        return False, f"انقطع رد فيسبوك أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def publish_ig_carousel(image_urls: list[str], caption: str, alt_text: str = "") -> tuple[bool, str, str]:
    if not image_urls or any((not u or "api.telegram.org" in u) for u in image_urls):
        return False, "تعذر تجهيز روابط Meta CDN الآمنة لشرائح الكاروسيل (تم حجب رابط تليجرام أمنياً).", "payload_invalid"
    if not IG_USER_ID or not IG_ACCESS_TOKEN:
        return False, "IG_USER_ID أو IG_ACCESS_TOKEN غير مضبوط", "auth_permanent"
    try:
        children: list[str] = []
        for url in image_urls:
            r = _post_with_transient_retry(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/media",
                data={"image_url": url, "is_carousel_item": "true", "access_token": IG_ACCESS_TOKEN},
                timeout=45,
            )
            d = r.json() if r and r.text else {}
            if not r or not r.ok or not d.get("id"):
                sc = getattr(r, "status_code", 0)
                return False, f"فشل تجهيز شريحة كاروسيل إنستجرام ({sc}): {d}", classify_meta_error(sc, d)
            child_id = d["id"]
            ok_ch, err_ch, ek_ch = _poll_ig_container(child_id, max_checks=10, sleep_s=2)
            if not ok_ch:
                return False, f"شريحة كاروسيل غير جاهزة ({child_id}): {err_ch}", ek_ch
            children.append(child_id)

        parent_data = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption[:2200], "access_token": IG_ACCESS_TOKEN}
        alt_val = str(alt_text or "").strip()[:IG_ALT_TEXT_MAX]
        if alt_val:
            parent_data["alt_text"] = alt_val
        parent, pd, _alt_note = _ig_create_container(parent_data, timeout=45)
        pid = pd.get("id") if isinstance(pd, dict) else None
        if not parent or not parent.ok or not pid:
            sc = getattr(parent, "status_code", 0)
            return False, f"فشل تجميع كاروسيل إنستجرام ({sc}): {pd}", classify_meta_error(sc, pd)
        ok_p, err_p, err_kind = _poll_ig_container(pid, max_checks=20, sleep_s=3)
        if not ok_p:
            return False, err_p, err_kind
        return _publish_ig_container(pid)
    except Exception as exc:
        log_warning("publisher", "publish_ig_carousel", exc)
        return False, f"انقطع رد إنستجرام أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def publish_fb_multi_photo(fb_photo_ids: list[str], caption: str) -> tuple[bool, str, str]:
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        return False, "FB_PAGE_ID أو FB_PAGE_TOKEN غير مضبوط", "auth_permanent"
    try:
        def _post_album(tok_page: str):
            data = {"message": caption[:2200], "access_token": tok_page}
            for i, pid in enumerate(fb_photo_ids):
                data[f"attached_media[{i}]"] = json.dumps({"media_fbid": pid})
            return HTTP_POST.post(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/feed", data=data, timeout=60)

        r = _fb_with_page_token(_post_album)
        _capture_http_date_clock(r)
        d = r.json() if r.text else {}
        if r.ok:
            valid_pid = _extract_valid_meta_media_id(d.get("id") if isinstance(d, dict) else None)
            if valid_pid:
                return True, valid_pid, "none"
            return False, f"رد فيسبوك (/feed ألبوم) بـ HTTP {r.status_code} لكن بدون معرّف رقمي صالح ({d}) — النتيجة غير مؤكدة.", "uncertain"
        return False, f"فشل نشر ألبوم فيسبوك ({r.status_code}): {d}", classify_meta_error(r.status_code, d)
    except PageTokenUnavailableError as pt_exc:
        return False, str(pt_exc), "auth_permanent"
    except Exception as exc:
        log_warning("publisher", "publish_fb_multi_photo", exc)
        return False, f"انقطع رد فيسبوك أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


def publish_fb_text_post(message: str) -> tuple[bool, str, str]:
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        return False, "FB_PAGE_ID أو FB_PAGE_TOKEN غير مضبوط", "auth_permanent"
    try:
        r = _fb_with_page_token(lambda tok_page: HTTP_POST.post(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/feed",
            data={"message": message[:4000], "access_token": tok_page},
            timeout=45,
        ))
        _capture_http_date_clock(r)
        d = r.json() if r.text else {}
        if r.ok:
            valid_pid = _extract_valid_meta_media_id(d.get("id") if isinstance(d, dict) else None)
            if valid_pid:
                return True, valid_pid, "none"
            return False, f"رد فيسبوك (/feed نصي) بـ HTTP {r.status_code} لكن بدون معرّف رقمي صالح ({d}) — النتيجة غير مؤكدة.", "uncertain"
        return False, f"فشل نشر البوست النصي على فيسبوك ({r.status_code}): {d}", classify_meta_error(r.status_code, d)
    except PageTokenUnavailableError as pt_exc:
        return False, str(pt_exc), "auth_permanent"
    except Exception as exc:
        log_warning("publisher", "publish_fb_text_post", exc)
        return False, f"انقطع رد فيسبوك أو تعذر التحقق: {redact_secrets(str(exc))}", "uncertain"


class TelegramChannelPublishException(RuntimeError):
    """An unexpected send exception, raised only after the uncertain state is saved."""

    platform = "tg"


class _TelegramRejected(str):
    def __new__(cls, response: dict):
        obj = super().__new__(cls, str(response))
        params = response.get("parameters")
        retry_after = params.get("retry_after") if isinstance(params, dict) else None
        obj.retry_after = max(180, retry_after) if type(retry_after) is int else 180
        if response.get("error_code") != 429:
            obj.retry_after = 0
        return obj


class _TelegramUnknownResponse(str):
    pass


def _telegram_send_failure(response) -> str:
    if isinstance(response, dict) and response.get("ok") is False:
        code = response.get("error_code")
        if type(code) is int and 400 <= code < 500:
            return _TelegramRejected(response)
    # tg_call returns {} on timeouts, transport and JSON exceptions.
    # An empty/malformed response or a Telegram/proxy 5xx does not prove rejection.
    return _TelegramUnknownResponse(str(response))


def publish_to_telegram_channel(pkg: dict, caption: str) -> tuple[bool, str]:
    if not TELEGRAM_CHANNEL_ID:
        return False, "TELEGRAM_CHANNEL_ID غير مضبوط"
    fmt = pkg["format"]
    file_ids = pkg.get("file_ids") or []
    if fmt == "reel" and file_ids:
        r = tg_call("sendVideo", {"chat_id": TELEGRAM_CHANNEL_ID, "video": file_ids[0], "caption": caption[:1000]})
        if not isinstance(r, dict) or not r.get("ok"):
            return False, _telegram_send_failure(r)
        if pkg.get("audio_file_id"):
            # The primary message already has a receipt. A supplemental audio failure
            # must never make the reel itself eligible to be sent again.
            try:
                tg_call("sendAudio", {"chat_id": TELEGRAM_CHANNEL_ID, "audio": pkg["audio_file_id"], "caption": "🎧 نسخة حكاية تُسمع (بدون موسيقى)"})
            except Exception as audio_exc:
                log_warning("publisher", "tg_supplemental_audio", audio_exc)
        return True, _extract_tg_msg_id_from_api_resp(r)
    if fmt in ("card", "story_photo") and file_ids:
        r = tg_call("sendPhoto", {"chat_id": TELEGRAM_CHANNEL_ID, "photo": file_ids[0], "caption": caption[:1000]})
        if not isinstance(r, dict) or not r.get("ok"):
            return False, _telegram_send_failure(r)
        return True, _extract_tg_msg_id_from_api_resp(r)
    if fmt == "carousel" and file_ids:
        media = [{"type": "photo", "media": fid, **({"caption": caption[:1000]} if i == 0 else {})} for i, fid in enumerate(file_ids)]
        r = tg_call("sendMediaGroup", {"chat_id": TELEGRAM_CHANNEL_ID, "media": media})
        if not isinstance(r, dict) or not r.get("ok"):
            return False, _telegram_send_failure(r)
        return True, _extract_tg_msg_id_from_api_resp(r)
    if fmt == "text_post":
        r = tg_call("sendMessage", {"chat_id": TELEGRAM_CHANNEL_ID, "text": caption[:4000]})
        if not isinstance(r, dict) or not r.get("ok"):
            return False, _telegram_send_failure(r)
        return True, _extract_tg_msg_id_from_api_resp(r)
    return False, "لا يوجد ملف جاهز للإرسال لقناة تليجرام"


def record_publish_state_desync(pkg_id: str, platform: str, media_id: str, *, pkg: dict | None = None) -> bool:
    """V4.78 (بند ٧٣): المنصة/مخزن idempotency بيقول «منشور» والحزمة مش في published.json.

    بنطبع PUBLISH_STATE_DESYNC، بنسجّل أوديت، وبنكمّل سجل النشر — ومفيش إعادة نشر.
    """
    try:
        _hist_ids = {str(r.get("pkg_id") or "") for r in (load_published_history() or [])
                     if isinstance(r, dict)}
        if str(pkg_id) in _hist_ids:
            return False
        print(f"PUBLISH_STATE_DESYNC: pkg={pkg_id} platform={platform} media_id={media_id} "
              "— منشور على المنصة ومش في published.json (بنكمّل السجل، مفيش إعادة نشر)", flush=True)
        try:
            append_audit_log({"action": "publish_state_desync", "pkg_id": pkg_id,
                              "platform": platform, "media_id": media_id, "source": "idem_store"})
        except Exception:  # noqa: BLE001
            pass
        from core.memory import record_published_item as _rec_pub
        _rec_pub({
            "pkg_id": pkg_id,
            "platform": platform,
            "format": str((pkg or {}).get("format") or ""),
            "title": str((pkg or {}).get("title") or ""),
            "media_id": media_id,
            "published_at": int(time.time()),
            "recovered_from": "publish_state_desync",
        })
        return True
    except Exception as _ds_exc:  # noqa: BLE001
        log_warning("publisher", "publish_state_desync", _ds_exc)
        return False


def _attempt_platform_publish(
    pkg_id: str,
    platform: str,
    caption: str,
    fn,
    media_format: str = "",
    idem_notes: list[str] | None = None,
    *,
    attempt_ts: int = 0,
    cb_err_out: dict | None = None,
    allow_reacquire: bool = True,
) -> tuple[bool, str, str, bool]:
    already, prev_id = is_already_published_on_platform(pkg_id, platform)
    if already:
        clear_publish_retry(pkg_id, platform)
        return True, prev_id, "none", True

    locked, lock_token_or_msg, was_prior_crash = acquire_publish_lock(pkg_id, platform)
    if not locked:
        if "غير مؤكدة" in lock_token_or_msg:
            # V4.35 (بند 1): قرار الاستعادة يعتمد على الحقل الصريح reason_code وليس نص الرسالة!
            # V4.39 (بند 4): إضافة `publish_exception_unverified` بنفس منطق تليجرام — استثناء أثناء النشر قد يكون نشر فعلاً، فالتحقق الثانوي قبل قفلها للأبد.
            lk_u = get_publish_inflight_locks().get(f"{pkg_id}:{platform}") or {}
            lk_u_rc = str(lk_u.get("reason_code") or "").strip()
            # V4.40 (بند 1): `provider_response_uncertain` بقى في قائمة الاسترجاع بنفس منطق `publish_exception_unverified`.
            if lk_u.get("status") == "uncertain" and lk_u_rc in ("idem_commit_failed", "publish_exception_unverified", "provider_response_uncertain"):
                u_prior_ts = int(lk_u.get("prior_ts") or lk_u.get("ts") or 0)
                if _get_idem_store_config()[0]:
                    try:
                        g_u = idem_get(pkg_id, platform=platform)
                    except Exception:
                        g_u = {"ok": False}
                    if g_u.get("ok") and str(g_u.get("status") or "").strip().lower() == "published":
                        g_u_mid = _extract_valid_meta_media_id(g_u.get("media_id"))
                        if g_u_mid:
                            resolve_uncertain_publish_lock(pkg_id, platform, verified_published=True, media_id=g_u_mid, verified_by="idem_get_recovery", ts=u_prior_ts)
                            clear_publish_retry(pkg_id, platform)
                            append_audit_log({"action": "duplicate_recovered_after_commit_failure", "pkg_id": pkg_id, "platform": platform, "media_id": g_u_mid, "via": "idem_get"})
                            return True, g_u_mid, "none", True
                recovery_caption = lk_u.get("recovery_caption", caption)
                ver_u_st, ver_u_val = _verify_duplicate_dispatch(platform, recovery_caption, media_format=media_format, attempt_ts=(u_prior_ts or attempt_ts), pkg_id=pkg_id)
                if ver_u_st == "found" and ver_u_val:
                    if _get_idem_store_config()[0]:
                        try:
                            idem_commit(pkg_id, ver_u_val, platform)
                        except Exception:
                            pass
                    resolve_uncertain_publish_lock(pkg_id, platform, verified_published=True, media_id=ver_u_val, verified_by="secondary_dedup_recovery", ts=u_prior_ts)
                    clear_publish_retry(pkg_id, platform)
                    append_audit_log({"action": "duplicate_recovered_after_commit_failure", "pkg_id": pkg_id, "platform": platform, "media_id": ver_u_val, "via": "secondary_check"})
                    return True, ver_u_val, "none", True
                if ver_u_st == "not_found" and lk_u_rc == "provider_response_uncertain" and allow_reacquire and recovery_caption == caption:
                    # V4.40 (بند 1): الفحص الثانوي أثبت إن مفيش منشور على المنصة -> تحرير القفل وإعادة محاولة نظيفة في نفس الدورة بدل قفل دائم.
                    rel_u = complete_publish_lock(pkg_id, platform, success=False)
                    if _get_idem_store_config()[0]:
                        try:
                            idem_clear(pkg_id, platform=platform)
                        except Exception as clr_u_exc:
                            log_warning("publisher", f"idem_clear_after_uncertain_release({pkg_id}:{platform})", clr_u_exc)
                    clear_publish_retry(pkg_id, platform)
                    append_audit_log({
                        "action": "uncertain_response_confirmed_not_published",
                        "pkg_id": pkg_id,
                        "platform": platform,
                        "verify_status": ver_u_st,
                        "released_lock_status": str((rel_u or {}).get("status") or ""),
                        "via": "gate_reacquire",
                    })
                    return _attempt_platform_publish(
                        pkg_id,
                        platform,
                        caption,
                        fn,
                        media_format,
                        idem_notes,
                        attempt_ts=attempt_ts,
                        cb_err_out=cb_err_out,
                        allow_reacquire=False,
                    )
            clear_publish_retry(pkg_id, platform)
            return False, lock_token_or_msg, "uncertain", False
        if "طابع مستقبلي" in lock_token_or_msg:
            return False, lock_token_or_msg, "lock_clock_invalid", False
        if "جارية حالياً" in lock_token_or_msg:
            ver_st, ver_val = _verify_duplicate_dispatch(platform, caption, media_format=media_format, attempt_ts=(int((get_publish_inflight_locks().get(f"{pkg_id}:{platform}") or {}).get("ts") or 0) or attempt_ts), pkg_id=pkg_id)
            if ver_st == "found" and ver_val:
                clear_publish_retry(pkg_id, platform)
                return True, ver_val, "none", True
            return False, lock_token_or_msg, "in_progress", False
        return False, lock_token_or_msg, "payload_invalid", False

    my_owner_id = lock_token_or_msg

    # V4.34: المرساة الخارجية بـ pkg_id (IdemDO) قبل أي نداء مزوّد!
    idem_active = False
    idem_stale_inflight = False
    try:
        idem_res = idem_claim(pkg_id, media_format or platform, platform=platform)
    except Exception as clm_exc:
        idem_res = {
            "ok": False,
            "reason": "network_error",
            "detail": f"{type(clm_exc).__name__}: {redact_secrets(str(clm_exc))[:140]}",
        }
    if idem_res.get("ok"):
        idem_active = True
        clm_claimed = bool(idem_res.get("claimed"))
        clm_status = str(idem_res.get("status") or "").strip().lower()
        clm_mid = _extract_valid_meta_media_id(idem_res.get("media_id"))
        clm_ts = int(idem_res.get("ts") or 0)
        clm_stale_reclaimed = bool(idem_res.get("stale_reclaimed"))

        if not clm_claimed and clm_status == "published" and clm_mid:
            complete_publish_lock(pkg_id, platform, success=True, media_id=clm_mid, owner_id=my_owner_id)
            clear_publish_retry(pkg_id, platform)
            append_audit_log({
                "action": "duplicate_prevented_by_idem_store",
                "pkg_id": pkg_id,
                "platform": platform,
                "media_id": clm_mid,
            })
            # V4.78 (بند ٧٣): المنصة بتقول «منشور» وسجلنا المحلي مش عارف الحزمة — ده عدم تزامن
            # (حصل ٤ مرات النهاردة بسبب فشل دفع الحالة). بنسجّله ونكمّل سجل النشر بدل ما ننشر تاني.
            record_publish_state_desync(pkg_id, platform, clm_mid)
            return True, clm_mid, "none", True

        if not clm_claimed and clm_status == "inflight":
            # V4.34 (D4): على runner جديد (بلا قفل محلي) نتحقق ثانوياً قبل قفل 30 دقيقة لاحتمال أن المحاولة السابقة نشرت وفشل idem_commit!
            has_plat_creds_inf = (
                (platform == "ig" and bool(IG_USER_ID and IG_ACCESS_TOKEN))
                or (platform == "fb" and bool(FB_PAGE_ID and FB_PAGE_TOKEN))
            )
            if has_plat_creds_inf:
                inf_ver_st, inf_ver_val = _verify_duplicate_dispatch(platform, caption, media_format=media_format, attempt_ts=(clm_ts or attempt_ts), pkg_id=pkg_id)
                if inf_ver_st == "found" and inf_ver_val:
                    try:
                        idem_commit(pkg_id, inf_ver_val, platform)
                    except Exception:
                        pass
                    complete_publish_lock(pkg_id, platform, success=True, media_id=inf_ver_val, owner_id=my_owner_id)
                    clear_publish_retry(pkg_id, platform)
                    append_audit_log({"action": "duplicate_recovered_after_commit_failure", "pkg_id": pkg_id, "platform": platform, "media_id": inf_ver_val, "via": "secondary_check"})
                    return True, inf_ver_val, "none", True

            # V4.33 (D3): نعتمد age_sec الراجع من المخزن فقط (لا نحسبه بساعة العملية!)
            age_sec = max(0, int(idem_res.get("age_sec") or 0))
            complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id)
            append_audit_log({
                "action": "inflight_elsewhere",
                "pkg_id": pkg_id,
                "platform": platform,
                "inflight_ts": clm_ts,
                "age_sec": age_sec,
            })
            return False, f"قيد النشر حالياً على مشغّل آخر (inflight_elsewhere, age={age_sec}s)", "inflight_elsewhere", False
        if not clm_claimed and clm_status == "uncertain":
            # V4.35 (بند 6): سجل مُرحَّل إلى uncertain عبر --idem-migrate -> يتحقق ثانوياً بدل التخطي الأعمى!
            idem_stale_inflight = True
        elif clm_claimed and clm_stale_reclaimed:
            # V4.33 (D3): استرداد الحجز القديم يحدث فقط عندما يرجّع المخزن نفسه stale_reclaimed=True
            idem_stale_inflight = True
    else:
        _record_idem_store_issue(idem_res, pkg_id, platform, idem_notes)

    if was_prior_crash or idem_stale_inflight:
        lk_prior = get_publish_inflight_locks().get(f"{pkg_id}:{platform}") or {}
        prior_ts_val = int(lk_prior.get("prior_ts") or 0)
        ver_st, ver_val = _verify_duplicate_dispatch(platform, caption, media_format=media_format, attempt_ts=(prior_ts_val or int(idem_res.get("prior_ts") or 0) or attempt_ts), pkg_id=pkg_id)
        if ver_st == "found" and ver_val:
            if idem_active:
                try:
                    cm_st_res = idem_commit(pkg_id, ver_val, platform)
                except Exception as cm_st_exc:
                    cm_st_res = {"ok": False, "reason": "network_error", "detail": str(cm_st_exc)[:140]}
                if not cm_st_res.get("ok"):
                    cm_err_u = _record_idem_commit_failure_high(cm_st_res, pkg_id, platform, ver_val, idem_notes)
                    complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=cm_err_u, reason_code="idem_commit_failed", ts=prior_ts_val)
                    return False, cm_err_u, "uncertain", False
            complete_publish_lock(pkg_id, platform, success=True, media_id=ver_val, owner_id=my_owner_id, ts=prior_ts_val)
            clear_publish_retry(pkg_id, platform)
            return True, ver_val, "none", True
        if ver_st != "not_found":
            reason_u = f"تعذر إكمال التحقق الثانوي لحالة انقطاع/inflight قديمة ({ver_val}) — تم إيقاف إعادة النشر ومنع التكرار لحين التحقق اليدوي."
            complete_publish_lock(
                pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=reason_u, reason_code="stale_inflight_unverified", ts=prior_ts_val,
            )
            clear_publish_retry(pkg_id, platform)
            return False, reason_u, "uncertain", False
    elif not idem_active:
        if idem_res.get("reason") == "not_configured" and not _is_idem_unconfigured_allowed():
            rsn_nc = (
                f"مخزن Idempotency غير مضبوط (IDEM_URL) على {platform.upper()} "
                f"— تم إيقاف النشر منعاً للتكرار (فعّل IDEM_ALLOW_UNCONFIGURED=1 للتشغيل المحلي فقط)."
            )
            complete_publish_lock(
                pkg_id,
                platform,
                success=False,
                owner_id=my_owner_id,
                uncertain=True,
                reason=rsn_nc,
                reason_code="store_unavailable_unverified",
            )
            clear_publish_retry(pkg_id, platform)
            return False, rsn_nc, "uncertain", False
        has_plat_creds = (
            (platform == "ig" and bool(IG_USER_ID and IG_ACCESS_TOKEN))
            or (platform == "fb" and bool(FB_PAGE_ID and FB_PAGE_TOKEN))
        )
        if has_plat_creds:
            pre_st, pre_val = _verify_duplicate_dispatch(platform, caption, media_format=media_format, attempt_ts=attempt_ts, pkg_id=pkg_id)
            if pre_st == "found" and pre_val:
                complete_publish_lock(pkg_id, platform, success=True, media_id=pre_val, owner_id=my_owner_id)
                clear_publish_retry(pkg_id, platform)
                append_audit_log({
                    "action": "duplicate_prevented_after_push_failure",
                    "pkg_id": pkg_id,
                    "platform": platform,
                    "media_id": pre_val,
                })
                return True, pre_val, "none", True
            if pre_st != "not_found" and not (idem_res.get("reason") == "not_configured" and _is_idem_unconfigured_allowed()):
                # V4.37 (بند 2): قفل فرع unverified على IG/FB عند تعطل المخزن وفشل التحقق الثانوي (ممنوع النشر!)
                rsn_plat_unver = (
                    f"مخزن Idempotency غير متاح وتعذّر التحقق الثانوي على {platform.upper()} ({pre_val}) "
                    f"— تم إيقاف النشر منعاً للتكرار."
                )
                complete_publish_lock(
                    pkg_id,
                    platform,
                    success=False,
                    owner_id=my_owner_id,
                    uncertain=True,
                    reason=rsn_plat_unver,
                    reason_code="store_unavailable_unverified",
                )
                clear_publish_retry(pkg_id, platform)
                return False, rsn_plat_unver, "uncertain", False

    _fire_start_notice(platform)
    try:
        ok, res, err_kind = fn()
    except Exception as pub_exc:
        # V4.33 (D1): تحقق تكرار قبل idem_clear في مسار الاستثناء!
        try:
            exc_ver_st, exc_ver_val = _verify_duplicate_dispatch(platform, caption, media_format=media_format, attempt_ts=attempt_ts, pkg_id=pkg_id)
        except Exception as ver_exc:
            exc_ver_st = "unverified"
            exc_ver_val = f"{type(ver_exc).__name__}: {redact_secrets(str(ver_exc))[:140]}"

        if exc_ver_st == "found" and exc_ver_val:
            if idem_active:
                try:
                    cm_exc_res = idem_commit(pkg_id, exc_ver_val, platform)
                except Exception as cm_e2:
                    cm_exc_res = {"ok": False, "reason": "network_error", "detail": str(cm_e2)[:140]}
                if not cm_exc_res.get("ok"):
                    cm_err_e = _record_idem_commit_failure_high(cm_exc_res, pkg_id, platform, exc_ver_val, idem_notes)
                    complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=cm_err_e, reason_code="idem_commit_failed")
                    return False, cm_err_e, "uncertain", False
            complete_publish_lock(pkg_id, platform, success=True, media_id=exc_ver_val, owner_id=my_owner_id)
            clear_publish_retry(pkg_id, platform)
            append_audit_log({
                "action": "duplicate_recovered_after_exception",
                "pkg_id": pkg_id,
                "platform": platform,
                "media_id": exc_ver_val,
                "exception": f"{type(pub_exc).__name__}: {redact_secrets(str(pub_exc))[:160]}",
            })
            return True, exc_ver_val, "none", True

        if exc_ver_st == "not_found":
            complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id)
            if idem_active:
                try:
                    clr_exc_res = idem_clear(pkg_id, platform=platform)
                except Exception as clr_e2:
                    clr_exc_res = {"ok": False, "reason": "network_error", "detail": f"{type(clr_e2).__name__}: {redact_secrets(str(clr_e2))[:140]}"}
                if clr_exc_res.get("ok"):
                    append_audit_log({
                        "action": "idem_claim_released_after_exception",
                        "pkg_id": pkg_id,
                        "platform": platform,
                        "exception": f"{type(pub_exc).__name__}: {redact_secrets(str(pub_exc))[:160]}",
                    })
                else:
                    clr_err_txt = (
                        f"فشل تحرير حجز Idempotency بعد استثناء النشر ({type(pub_exc).__name__}: "
                        f"{redact_secrets(str(pub_exc))[:100]}): {clr_exc_res.get('detail') or clr_exc_res.get('reason') or 'unknown'}"
                    )
                    append_audit_log({
                        "action": "warning",
                        "severity": "HIGH",
                        "component": "publisher",
                        "context": "idem_claim_release_failed_after_exception",
                        "pkg_id": pkg_id,
                        "platform": platform,
                        "error": clr_err_txt,
                    })
                    high_note = f"🚨 تحذير عالٍ (idem_claim_release_failed_after_exception): {clr_err_txt}"
                    if idem_notes is not None and high_note not in idem_notes:
                        idem_notes.append(high_note)
            raise

        # exc_ver_st != "not_found" (unverified أو فشل التحقق نفسه): ممنوع idem_clear — نقفل الحالة uncertain!
        rsn_exc_u = f"انقطع الاتصال أثناء النشر على {platform.upper()} وتعذر التحقق ({exc_ver_val}): {redact_secrets(str(pub_exc))[:140]}"
        complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=rsn_exc_u, reason_code="publish_exception_unverified", recovery_caption=caption)
        clear_publish_retry(pkg_id, platform)
        append_audit_log({
            "action": "publish_exception_locked_uncertain",
            "pkg_id": pkg_id,
            "platform": platform,
            "verify_status": exc_ver_st,
            "reason": rsn_exc_u,
        })
        return False, rsn_exc_u, "uncertain", False

    if ok:
        if idem_active:
            try:
                cm_res = idem_commit(pkg_id, str(res or ""), platform)
            except Exception as cm_exc:
                cm_res = {"ok": False, "reason": "network_error", "detail": f"{type(cm_exc).__name__}: {redact_secrets(str(cm_exc))[:140]}"}
            if not cm_res.get("ok"):
                # V4.33 (D4): commit فاشل بعد نشر ناجح -> تحذير severity=HIGH + الحالة المحلية uncertain (مش published)!
                cm_err_txt = _record_idem_commit_failure_high(cm_res, pkg_id, platform, str(res or ""), idem_notes)
                complete_publish_lock(
                    pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=cm_err_txt, reason_code="idem_commit_failed",
                )
                clear_publish_retry(pkg_id, platform)
                return False, cm_err_txt, "uncertain", False
        complete_publish_lock(pkg_id, platform, success=True, media_id=res, owner_id=my_owner_id)
        clear_publish_retry(pkg_id, platform)
    elif err_kind == "uncertain":
        # V4.40 (بند 1): رد غير مؤكد من المزوّد (timeout/انقطاع جوه دالة النشر) لا يعني فشلاً —
        # تحقق ثانوي (idem_get ثم الفحص الثانوي) قبل قفل الحزمة: لو اتنشر -> skipped_idempotent،
        # ولو أثبت التحقق إنه ما اتنشرش -> تحرير المرساتين وإعادة محاولة نظيفة بدل قفل دائم.
        has_plat_creds_unc = (
            (platform == "ig" and bool(IG_USER_ID and IG_ACCESS_TOKEN))
            or (platform == "fb" and bool(FB_PAGE_ID and FB_PAGE_TOKEN))
        )
        if has_plat_creds_unc:
            if _get_idem_store_config()[0]:
                try:
                    g_unc = idem_get(pkg_id, platform=platform)
                except Exception:
                    g_unc = {"ok": False}
                if g_unc.get("ok") and str(g_unc.get("status") or "").strip().lower() == "published":
                    g_unc_mid = _extract_valid_meta_media_id(g_unc.get("media_id"))
                    if g_unc_mid:
                        complete_publish_lock(pkg_id, platform, success=True, media_id=g_unc_mid, owner_id=my_owner_id)
                        clear_publish_retry(pkg_id, platform)
                        append_audit_log({
                            "action": "duplicate_recovered_after_uncertain_response",
                            "pkg_id": pkg_id,
                            "platform": platform,
                            "media_id": g_unc_mid,
                            "via": "idem_get",
                        })
                        return True, g_unc_mid, "none", True
            try:
                unc_st, unc_val = _verify_duplicate_dispatch(platform, caption, media_format=media_format, attempt_ts=attempt_ts, pkg_id=pkg_id)
            except Exception as unc_ver_exc:
                unc_st = "unverified"
                unc_val = f"{type(unc_ver_exc).__name__}: {redact_secrets(str(unc_ver_exc))[:140]}"
            if unc_st == "found" and unc_val:
                if idem_active:
                    try:
                        cm_unc = idem_commit(pkg_id, unc_val, platform)
                    except Exception as cm_unc_exc:
                        cm_unc = {"ok": False, "reason": "network_error", "detail": str(cm_unc_exc)[:140]}
                    if not cm_unc.get("ok"):
                        cm_unc_err = _record_idem_commit_failure_high(cm_unc, pkg_id, platform, unc_val, idem_notes)
                        complete_publish_lock(
                            pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=cm_unc_err, reason_code="idem_commit_failed",
                        )
                        clear_publish_retry(pkg_id, platform)
                        return False, cm_unc_err, "uncertain", False
                complete_publish_lock(pkg_id, platform, success=True, media_id=unc_val, owner_id=my_owner_id)
                clear_publish_retry(pkg_id, platform)
                append_audit_log({
                    "action": "duplicate_recovered_after_uncertain_response",
                    "pkg_id": pkg_id,
                    "platform": platform,
                    "media_id": unc_val,
                    "via": "secondary_check",
                    "reason": str(res)[:160],
                })
                return True, unc_val, "none", True
            if unc_st == "not_found":
                # V4.40 (بند 1): لا يوجد منشور على المنصة -> تحرير القفل والحجز وإعادة محاولة نظيفة (مش قفل دائم).
                complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id)
                if idem_active:
                    try:
                        clr_unc = idem_clear(pkg_id, platform=platform)
                    except Exception as clr_unc_exc:
                        clr_unc = {"ok": False, "reason": "network_error", "detail": f"{type(clr_unc_exc).__name__}: {redact_secrets(str(clr_unc_exc))[:140]}"}
                    if not clr_unc.get("ok"):
                        log_warning(
                            "publisher",
                            f"idem_claim_release_failed_after_uncertain({pkg_id}:{platform})",
                            f"{clr_unc.get('detail') or clr_unc.get('reason') or 'unknown'}",
                        )
                queued_u, att_u = enqueue_publish_retry(pkg_id, platform, str(res), delay_sec=180)
                res_u = (
                    f"{res} [تم التحقق الثانوي: لا يوجد منشور على {platform.upper()} — "
                    + (f"مجدول لإعادة المحاولة — محاولة {att_u}/{MAX_PUBLISH_RETRY_CYCLES}]" if queued_u else f"تجاوز سقف إعادة المحاولات {MAX_PUBLISH_RETRY_CYCLES}/{MAX_PUBLISH_RETRY_CYCLES}]")
                )
                append_audit_log({
                    "action": "uncertain_response_confirmed_not_published",
                    "pkg_id": pkg_id,
                    "platform": platform,
                    "verify_status": unc_st,
                    "retry_attempts": int(att_u or 0),
                    "reason": str(res)[:160],
                })
                return False, res_u, "transient", False
        complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=res, reason_code="provider_response_uncertain", recovery_caption=caption)
    else:
        # V4.36 (بند 5): تحقق ثانوي قبل مسح المرساتين عند رد خطأ لاحتمال أن المنشور أُنشئ فعلياً قبل رجوع الخطأ!
        has_plat_creds_err = (
            (platform == "ig" and bool(IG_USER_ID and IG_ACCESS_TOKEN))
            or (platform == "fb" and bool(FB_PAGE_ID and FB_PAGE_TOKEN))
        )
        if has_plat_creds_err:
            try:
                post_err_st, post_err_val = _verify_duplicate_dispatch(platform, caption, media_format=media_format, attempt_ts=attempt_ts, pkg_id=pkg_id)
            except Exception as pe_exc:
                post_err_st = "unverified"
                post_err_val = f"{type(pe_exc).__name__}: {redact_secrets(str(pe_exc))[:140]}"
            if post_err_st == "found" and post_err_val:
                if idem_active:
                    try:
                        cm_pe = idem_commit(pkg_id, post_err_val, platform)
                    except Exception as cm_pe_exc:
                        cm_pe = {"ok": False, "reason": "network_error", "detail": str(cm_pe_exc)[:140]}
                    if not cm_pe.get("ok"):
                        cm_pe_err = _record_idem_commit_failure_high(cm_pe, pkg_id, platform, post_err_val, idem_notes)
                        complete_publish_lock(
                            pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=cm_pe_err, reason_code="idem_commit_failed",
                        )
                        clear_publish_retry(pkg_id, platform)
                        return False, cm_pe_err, "uncertain", False
                complete_publish_lock(pkg_id, platform, success=True, media_id=post_err_val, owner_id=my_owner_id)
                clear_publish_retry(pkg_id, platform)
                append_audit_log({
                    "action": "duplicate_recovered_after_error_response",
                    "pkg_id": pkg_id,
                    "platform": platform,
                    "media_id": post_err_val,
                    "error": str(res)[:160],
                })
                return True, post_err_val, "none", True
            if post_err_st != "not_found":
                rsn_pe_u = f"تعذر التحقق الثانوي بعد رد خطأ من {platform.upper()} ({post_err_val}) — تم الإبقاء على القفل كـ uncertain منعاً للتكرار."
                complete_publish_lock(
                    pkg_id, platform, success=False, owner_id=my_owner_id, uncertain=True, reason=rsn_pe_u, reason_code="post_error_unverified", recovery_caption=caption,
                )
                clear_publish_retry(pkg_id, platform)
                # V4.38 (بند 2): إبقاء التصنيف المعروض uncertain (منع confirmed_failed) وتمرير err_kind الأصلي لقاطع الدائرة عبر قناة منفصلة
                if cb_err_out is not None:
                    cb_err_out["err_kind"] = err_kind or "uncertain"
                return False, rsn_pe_u, "uncertain", False

        if idem_active:
            idem_clear(pkg_id, platform=platform)
        complete_publish_lock(pkg_id, platform, success=False, owner_id=my_owner_id)
        if err_kind == "transient":
            queued, att = enqueue_publish_retry(pkg_id, platform, res, delay_sec=180)
            if queued:
                res = f"{res} [مجدول لإعادة المحاولة — محاولة {att}/{MAX_PUBLISH_RETRY_CYCLES}]"
            else:
                res = f"{res} [تجاوز سقف إعادة المحاولات {MAX_PUBLISH_RETRY_CYCLES}/{MAX_PUBLISH_RETRY_CYCLES}]"
        elif is_fb_page_identity_failure(platform, err_kind, res):
            # V4.71 (بند ٦): فشل «باسم الصفحة نفسها» (#200) أو تعذّر استبدال توكن الصفحة مش نهائي —
            # بيزول بمجرد ما الصفحة تتعيّن للسيستم يوزر أو التوكن يتجدّد. قبل كده كان auth_permanent
            # بيتقفل نهائياً: إنستجرام بينشر وفيسبوك يفضل ناقص مستني تدخّل يدوي. دلوقتي إعادة المحاولة
            # تلقائية بفاصل أطول (تصاعدي بسقف MAX_PUBLISH_RETRY_CYCLES) ولسه مفيش خطر تكرار لأن مفيش
            # حاجة اتنشرت على فيسبوك وقت الفشل.
            queued_pi, att_pi = enqueue_publish_retry(pkg_id, platform, f"page_identity: {res}", delay_sec=1800)
            append_audit_log({
                "action": "fb_page_identity_retry_scheduled" if queued_pi else "fb_page_identity_retry_exhausted",
                "pkg_id": pkg_id,
                "platform": platform,
                "attempts": int(att_pi or 0),
                "reason": str(res)[:200],
            })
            if queued_pi:
                res = f"{res} [مجدول لإعادة محاولة تلقائية بعد تصحيح توكن الصفحة — محاولة {att_pi}/{MAX_PUBLISH_RETRY_CYCLES}]"
            else:
                res = f"{res} [تجاوز سقف إعادة المحاولات {MAX_PUBLISH_RETRY_CYCLES}/{MAX_PUBLISH_RETRY_CYCLES} — توكن الصفحة محتاج تصحيح يدوي]"
    return ok, res, err_kind, False


_RECOVERABLE_SEND_LOCKS = {
    "ig": {"post_error_unverified", "provider_response_uncertain", "publish_exception_unverified"},
    "fb": {"post_error_unverified", "provider_response_uncertain", "publish_exception_unverified"},
    "tg": {"post_error_unverified", "provider_response_uncertain", "publish_exception_unverified", "tg_missing_message_id",
           "idem_commit_failed", "tg_prior_crash_unverified", "tg_stale_inflight_unverified"},
}
_META_RECOVERY_GRACE_SEC = 180


def recover_post_error_unverified_locks(
    platform: str,
    chat_id: str = "",
    *,
    max_items: int | None = None,
    summary_notes: list[str] | None = None,
) -> dict:
    """Recheck durable send outcomes independently of a new successful publish.

    Telegram's webhook ledger can prove presence, never absence after an ambiguous
    send. Only a recorded rate-limit rejection can authorize a Telegram retry.
    """
    plat = str(platform or "").strip().lower()
    out: dict = {"platform": plat, "candidates": 0, "published": [], "not_published": [],
                 "retry_queued": [], "still_uncertain": [], "skipped": [], "errors": [], "remaining": 0}
    has_creds = {"ig": bool(IG_USER_ID and IG_ACCESS_TOKEN), "fb": bool(FB_PAGE_ID and FB_PAGE_TOKEN),
                 "tg": bool(TELEGRAM_CHANNEL_ID)}
    if not has_creds.get(plat):
        return out
    locks = get_publish_inflight_locks(strict=True)
    cands = [(key.rsplit(":", 1)[0], lk) for key, lk in locks.items()
             if key.endswith(f":{plat}") and isinstance(lk, dict) and lk.get("status") == "uncertain"
             and lk.get("reason_code") in _RECOVERABLE_SEND_LOCKS[plat]]
    cands.sort(key=lambda item: int(item[1].get("ts") or 0))
    out["candidates"] = len(cands)
    if not cands:
        return out
    if max_items is not None:
        out["remaining"] = max(0, len(cands) - max(1, int(max_items)))
        cands = cands[:max(1, int(max_items))]

    for pkg_id, lk in cands:
        try:
            pkg = load_package(pkg_id)
            saved_caption = str(pkg.get("caption") or "").strip()
            caption = lk.get("recovery_caption", saved_caption)
            fmt = str(pkg.get("format") or "")
            att_ts = int(lk.get("prior_ts") or lk.get("ts") or 0)
            retry_at = int(lk.get("retry_not_before") or 0)
            configured = bool(_get_idem_store_config()[0])
            anchor = idem_get(pkg_id, platform=plat) if configured else {"ok": _is_idem_unconfigured_allowed(), "status": "none"}
            valid_id = _extract_valid_tg_media_id if plat == "tg" else _extract_valid_meta_media_id
            anchor_published = anchor.get("ok") and anchor.get("status") == "published"
            val = valid_id(anchor.get("media_id")) if anchor_published else ""
            if val:
                st = "found"
            elif plat == "tg":
                fids = list(pkg.get("file_ids") or [])
                st, val = _verify_recent_tg_channel_duplicate(
                    pkg_id, caption, media_format=fmt, attempt_ts=att_ts, file_ids=fids,
                    album_fingerprint=_compute_tg_album_fingerprint(fids, caption) if fmt == "carousel" else "",
                    confirmed_rejection=retry_at > 0,
                )
            else:
                st, val = _verify_duplicate_dispatch(plat, caption, media_format=fmt, attempt_ts=att_ts, pkg_id=pkg_id)

            if st == "found" and valid_id(val):
                resolve_uncertain_platform_outcome(pkg_id, plat, verified_published=True, media_id=val,
                                                   verified_by="post_error_auto_recovery", chat_id=chat_id, notify_owner=False)
                out["published"].append(pkg_id)
                continue

            now = int(time.time())
            reason = lk.get("reason_code")
            tg_rejected = plat == "tg" and st == "not_found" and 0 < retry_at <= now
            meta_retry = (plat != "tg" and reason == "provider_response_uncertain"
                          and 0 < att_ts <= now - _META_RECOVERY_GRACE_SEC)
            meta_unlock = plat != "tg" and reason == "post_error_unverified"
            can_release = (st == "not_found" and not anchor_published and anchor.get("ok")
                           and (tg_rejected or meta_retry or meta_unlock) and caption == saved_caption)
            # A configured but unavailable anchor may already contain the receipt.
            if can_release:
                resolution = resolve_uncertain_platform_outcome(
                    pkg_id, plat, verified_published=False, verified_by="post_error_auto_recovery", chat_id=chat_id,
                    retry_confirmed=tg_rejected or meta_retry, notify_owner=False,
                    expected_anchor=anchor if configured else None,
                )
                out["not_published"].append(pkg_id)
                if resolution.get("retry_queued"):
                    out["retry_queued"].append(pkg_id)
            else:
                out["still_uncertain"].append(pkg_id)
        except FileNotFoundError:
            out["skipped"].append(pkg_id)
        except Exception as exc:
            out["errors"].append(f"{pkg_id}: {type(exc).__name__}")
            log_warning("publisher", f"post_error_auto_recovery({pkg_id}:{plat})", exc)

    append_audit_log({"action": "post_error_auto_recovery_sweep", **out})
    if out["published"] or out["not_published"]:
        note = (f"🔎 حسم تلقائي لأقفال النشر على {plat.upper()}: "
                f"اتنشر={len(out['published'])} | مش اتنشر={len(out['not_published'])} | "
                f"إعادة مجدولة={len(out['retry_queued'])} | لسه غير محسوم={len(out['still_uncertain'])}")
        if summary_notes is not None:
            summary_notes.append(note)
        else:
            notify(note, chat_id=chat_id, silent=False)
    return out


def _update_platform_circuit_breaker(
    platform: str,
    succeeded: bool,
    err_kind: str,
    err_detail: str,
    chat_id: str,
    summary_notes: list[str] | None = None,
):
    strategy = load_strategy()
    fails_map = strategy.get("consecutive_transient_failures")
    if not isinstance(fails_map, dict):
        fails_map = {"ig": 0, "fb": 0}

    if err_kind == "auth_permanent":
        fails_map[platform] = int(fails_map.get(platform, 0)) + 1
        strategy["consecutive_transient_failures"] = fails_map
        save_strategy(strategy)
        set_system_paused(True, f"خطأ مصادقة/صلاحية دائمة على {platform.upper()}: {err_detail[:180]}")
        alert_line = f"🚨 إيقاف طارئ فوري (خطأ توكن/صلاحية على {platform.upper()}): {err_detail}"
        if summary_notes is not None:
            if alert_line not in summary_notes:
                summary_notes.append(alert_line)
        else:
            notify(alert_line, chat_id=chat_id)
        return

    if succeeded:
        fails_map[platform] = 0
        strategy["consecutive_transient_failures"] = fails_map
        save_strategy(strategy)
        # V4.40 (بند 2): أول محاولة ناجحة بعد إيقاف القاطع = المنصة رجعت تشتغل -> حسم أقفال post_error_unverified القديمة تلقائياً.
        try:
            recover_post_error_unverified_locks(platform, chat_id=chat_id, summary_notes=summary_notes)
        except Exception as sweep_exc:
            log_warning("publisher", f"post_error_recovery_sweep({platform})", sweep_exc)
        return

    if err_kind == "transient":
        fails_map[platform] = int(fails_map.get(platform, 0)) + 1
        strategy["consecutive_transient_failures"] = fails_map
        save_strategy(strategy)
        if fails_map[platform] >= MAX_CONSECUTIVE_TRANSIENT_FAILS:
            set_system_paused(True, f"توقف تلقائي بعد {fails_map[platform]} أخطاء مؤقتة متتالية على {platform.upper()}.")
            alert_line = f"🛑 تنبيه: فشل النشر {fails_map[platform]} مرات متتالية على {platform.upper()} — تم تفعيل Kill Switch لحماية الحساب."
            if summary_notes is not None:
                if alert_line not in summary_notes:
                    summary_notes.append(alert_line)
            else:
                notify(alert_line, chat_id=chat_id)




PLATFORM_STATUS_LABELS_AR = {
    "published": "✅ اتنشر",
    "confirmed_failed": "❌ فشل نهائي مؤكد",
    "transient_retry_pending": "🔄 خطأ مؤقت — مستني إعادة",
    "in_progress": "⏳ جاري",
    "uncertain": "⚠️ النتيجة غير مؤكدة",
    "not_attempted": "⚪ لم يُحاول",
    "not_required": "➖ غير مطلوبة",
}


def _platform_post_url(platform: str, media_id: str) -> str:
    mid = _extract_valid_meta_media_id(media_id)
    if not mid:
        return ""
    if platform == "fb":
        return f"https://www.facebook.com/{mid}"
    return ""


def get_uncertain_evidence_summary(pkg_id: str, platform: str) -> dict:
    """يجمع آخر دليل محفوظ لحالة «النتيجة غير مؤكدة» من القفل والحزمة وسجل التدقيق ليعرضه للمالك قبل القرار."""
    locks = get_publish_inflight_locks()
    lk = locks.get(f"{pkg_id}:{platform}") if isinstance(locks.get(f"{pkg_id}:{platform}"), dict) else {}
    audits = _read_json(AUDIT_LOG_FILE, [], critical=False)
    last_aud = None
    if isinstance(audits, list):
        for a in reversed(audits):
            if isinstance(a, dict) and str(a.get("pkg_id") or "") == pkg_id and a.get("action") == "publish":
                last_aud = a
                break
    return {
        "pkg_id": pkg_id,
        "platform": platform,
        "lock_status": str(lk.get("status") or ""),
        "lock_ts": int(lk.get("ts") or 0),
        "lock_owner": str(lk.get("owner_id") or ""),
        "lock_reason": str(lk.get("reason") or ""),
        "last_audit_ts": str((last_aud or {}).get("ts") or ""),
        "last_audit_status": str((last_aud or {}).get("status") or ""),
        "last_audit_error_kind": str(((last_aud or {}).get("error_kinds") or {}).get(platform) or ""),
        "last_audit_errors": (last_aud or {}).get("errors") or [],
    }


def compute_package_platform_statuses(
    pkg: dict,
    *,
    attempted_outcomes: dict[str, dict] | None = None,
    selected_target: str = "",
) -> dict[str, dict]:
    """
    يحسب الحالة الدقيقة لكل منصة مع التفريق الصريح بين:
      - `published` (اتنشر)
      - `confirmed_failed` (فشل نهائي مؤكد)
      - `transient_retry_pending` (خطأ مؤقت مستني إعادة في retry_queue.json)
      - `in_progress` (جاري)
      - `uncertain` (النتيجة غير مؤكدة — الإعادة موقوفة حتى التحقق)
      - `not_attempted` (لم يُحاول)
      - `not_required` (غير مطلوبة)
    """
    fmt = str(pkg.get("format") or "")
    prev_map = pkg.get("platform_statuses") if isinstance(pkg.get("platform_statuses"), dict) else {}
    locks = get_publish_inflight_locks()
    pid = str(pkg.get("pkg_id") or "")
    req_list = pkg.get("required_platforms")
    req_set = set(req_list) if isinstance(req_list, list) and req_list else ({"fb"} if fmt == "text_post" else {"ig", "fb"})
    prev_sel_p = str(pkg.get("selected_target") or "").strip().lower()
    if selected_target == "ig":
        fb_prev_st = str((prev_map.get("fb") or {}).get("status") or "")
        keep_both = bool(pkg.get("fb_post_id") or prev_sel_p == "both" or fb_prev_st in ("published", "confirmed_failed", "transient_retry_pending", "uncertain", "in_progress") or ("fb" in req_set and "ig" in req_set and prev_sel_p == "both"))
        req_set = {"ig", "fb"} if keep_both else {"ig"}
    elif selected_target == "fb":
        ig_prev_st = str((prev_map.get("ig") or {}).get("status") or "")
        keep_both = (fmt != "text_post") and bool(pkg.get("ig_media_id") or prev_sel_p == "both" or ig_prev_st in ("published", "confirmed_failed", "transient_retry_pending", "uncertain", "in_progress"))
        req_set = {"ig", "fb"} if keep_both else {"fb"}
    elif selected_target == "both":
        req_set = {"fb"} if fmt == "text_post" else {"ig", "fb"}

    now_ts = int(time.time())
    out: dict[str, dict] = {}
    for plat in ("ig", "fb"):
        id_key = "ig_media_id" if plat == "ig" else "fb_post_id"
        existing_id = str(pkg.get(id_key) or "").strip()
        lk = locks.get(f"{pid}:{plat}") if isinstance(locks.get(f"{pid}:{plat}"), dict) else {}
        retry_corrupt_err = ""
        retry_entry = None
        if pid:
            try:
                retry_entry = get_retry_queue_entry(pid, plat, strict=True)
            except RuntimeError as rq_exc:
                retry_corrupt_err = str(rq_exc)[:180]
        prev_st = prev_map.get(plat) if isinstance(prev_map.get(plat), dict) else {}
        att = (attempted_outcomes or {}).get(plat)

        if fmt == "text_post" and plat == "ig":
            out[plat] = {"status": "not_required", "id": "", "url": "", "reason": "البوست النصي لفيسبوك فقط", "updated_at": now_ts}
            continue

        already_proven_id = existing_id or (str(lk.get("media_id") or "").strip() if lk.get("status") == "done" else "")
        if already_proven_id or lk.get("status") == "done":
            mid = (str(att.get("id") or "").strip() if (att and att.get("ok")) else "") or already_proven_id
            out[plat] = {"status": "published", "id": mid, "url": _platform_post_url(plat, mid), "reason": "", "updated_at": now_ts}
            continue

        if att is not None:
            if att["ok"]:
                mid = str(att.get("id") or existing_id).strip()
                out[plat] = {"status": "published", "id": mid, "url": _platform_post_url(plat, mid), "reason": "", "updated_at": now_ts}
            elif att.get("err_kind") == "uncertain":
                out[plat] = {"status": "uncertain", "id": "", "url": "", "reason": str(att.get("reason") or "انقطع رد المنصة أو تعذر التحقق")[:220], "updated_at": now_ts}
            elif att.get("err_kind") == "in_progress":
                out[plat] = {"status": "in_progress", "id": "", "url": "", "reason": str(att.get("reason") or "محاولة نشر جارية")[:220], "updated_at": now_ts}
            elif att.get("err_kind") == "transient" and retry_entry is not None:
                out[plat] = {
                    "status": "transient_retry_pending",
                    "id": "",
                    "url": "",
                    "reason": str(att.get("reason") or retry_entry.get("reason") or "خطأ مؤقت")[:220],
                    "retry_attempts": int(retry_entry.get("attempts") or 1),
                    "next_retry_ts": int(retry_entry.get("next_retry_ts") or 0),
                    "updated_at": now_ts,
                }
            else:
                out[plat] = {"status": "confirmed_failed", "id": "", "url": "", "reason": str(att.get("reason") or "رفض صريح/نهائي من المنصة")[:220], "updated_at": now_ts}
            continue

        if lk.get("status") == "uncertain" or prev_st.get("status") == "uncertain":
            out[plat] = {"status": "uncertain", "id": "", "url": "", "reason": str(lk.get("reason") or prev_st.get("reason") or "انقطع رد المنصة أو تعذر التحقق")[:220], "updated_at": now_ts}
        elif lk.get("status") == "in_progress":
            out[plat] = {"status": "in_progress", "id": "", "url": "", "reason": "محاولة نشر جارية حالياً", "updated_at": now_ts}
        elif retry_entry is not None:
            out[plat] = {
                "status": "transient_retry_pending",
                "id": "",
                "url": "",
                "reason": str(retry_entry.get("reason") or prev_st.get("reason") or "خطأ مؤقت مستني إعادة")[:220],
                "retry_attempts": int(retry_entry.get("attempts") or 1),
                "next_retry_ts": int(retry_entry.get("next_retry_ts") or 0),
                "updated_at": now_ts,
            }
        elif plat not in req_set:
            out[plat] = {"status": "not_required", "id": "", "url": "", "reason": "", "updated_at": now_ts}
        elif retry_corrupt_err and prev_st.get("status") == "transient_retry_pending":
            preserved_tr = dict(prev_st)
            preserved_tr["reason"] = f"طابور الإعادة تالف — {retry_corrupt_err}"[:220]
            out[plat] = preserved_tr
        elif prev_st.get("status") in ("confirmed_failed", "transient_retry_pending"):
            out[plat] = dict(prev_st)
        else:
            out[plat] = {"status": "not_attempted", "id": "", "url": "", "reason": "", "updated_at": now_ts}
    return out


def format_package_publish_status_message(pkg: dict, platform_statuses: dict[str, dict] | None = None) -> str:
    """يبني تنبيهاً واحداً واضحاً يعرض حالة كل منصة منفصلة، وآخر دليل وخطوات التحقق لأي منصة غير مؤكدة."""
    sts = platform_statuses or compute_package_platform_statuses(pkg)
    title = str(pkg.get("title") or pkg.get("pkg_id") or "")[:90]
    pid = str(pkg.get("pkg_id") or "")
    lines = [f"📊 حالة النشر — الحزمة #{pid}", f"📌 {title}"]
    uncertain_plats: list[str] = []

    for plat, icon, ar_name in (("ig", "📸", "إنستجرام"), ("fb", "📘", "فيسبوك")):
        info = sts.get(plat) or {"status": "not_attempted"}
        st = str(info.get("status") or "not_attempted")
        lbl = PLATFORM_STATUS_LABELS_AR.get(st, st)
        detail = ""
        if st == "published":
            url = str(info.get("url") or "").strip()
            mid = str(info.get("id") or "").strip()
            if url:
                detail = f" — {url} (ID: {mid})"
            elif mid:
                detail = f" — ID: {mid}"
        elif st == "transient_retry_pending":
            att_n = int(info.get("retry_attempts") or 1)
            rsn = str(info.get("reason") or "")[:130]
            detail = f" (محاولة {att_n}/3) — {rsn}" if rsn else f" (محاولة {att_n}/3)"
        elif st in ("confirmed_failed", "uncertain") and info.get("reason"):
            detail = f" — {str(info['reason'])[:160]}"
        if st == "uncertain":
            uncertain_plats.append(plat)
        lines.append(f"{icon} {ar_name}: {lbl}{detail}")

    # عرض حالة قناة تليجرام عند النشر أو الفشل أو التأجيل أو عدم التأكد (V4.23)
    tg_lk = get_publish_inflight_locks().get(f"{pid}:tg") if pid else None
    tg_st = str(pkg.get("tg_crosspost_status") or "").strip().lower()
    tg_is_uncertain = (
        not (pkg.get("tg_channel_posted") or pkg.get("tg_message_id"))
        and ((isinstance(tg_lk, dict) and tg_lk.get("status") == "uncertain") or tg_st == "uncertain")
    )
    if pkg.get("tg_channel_posted") or pkg.get("tg_message_id"):
        tg_mid = str(pkg.get("tg_message_id") or "")
        lines.append("📣 قناة تليجرام: ✅ اتنشر" + (f" — ID: {tg_mid}" if tg_mid else ""))
    elif tg_is_uncertain:
        unc_tg_rsn = str((tg_lk or {}).get("reason") or pkg.get("tg_crosspost_deferred_reason") or "انقطع الرد")[:140]
        lines.append(f"📣 قناة تليجرام: ⚠️ النتيجة غير مؤكدة — {unc_tg_rsn}")
        uncertain_plats.append("tg")
    elif pkg.get("tg_crosspost_deferred_reason"):
        tg_rsn = str(pkg.get("tg_crosspost_deferred_reason") or "")[:160]
        if tg_st == "failed" or tg_rsn.startswith("فشل إرسال القناة"):
            lines.append(f"📣 قناة تليجرام: ❌ {tg_rsn}")
        elif tg_st in ("in_progress", "transient_retry_pending"):
            lines.append(f"📣 قناة تليجرام: ⏳ {tg_rsn}")
        else:
            lines.append(f"📣 قناة تليجرام: ⏸️ مؤجّلة — {tg_rsn}")

    if uncertain_plats:
        ar_unc_names = {"ig": "إنستجرام", "fb": "فيسبوك", "tg": "قناة تليجرام"}
        lines.append("\n🔎 آخر دليل للنتيجة غير المؤكدة (ممنوع الإعادة قبل التحقق):")
        for plat in uncertain_plats:
            ar_name = ar_unc_names.get(plat, plat)
            ev = get_uncertain_evidence_summary(pid, plat)
            plat_fallback_rsn = pkg.get("tg_crosspost_deferred_reason") if plat == "tg" else (sts.get(plat) or {}).get("reason")
            rsn = ev["lock_reason"] or str(plat_fallback_rsn or "انقطع الرد")
            lines.append(f"• {ar_name}: السبب=«{rsn[:130]}» | قفل={ev['lock_status'] or 'pkg'} | وقت={ev['lock_ts'] or ev['last_audit_ts']}")
            lines.append(f"  - لو اتأكدت إنه اتنشر: /verify_pub {pid} {plat} <POST_ID>")
            lines.append(f"  - لو اتأكدت إنه ما اتنشرش: اضغط زر «🔍 تأكيد عدم النشر ({ar_name})» لإتاحة الإعادة اليدوية لهذه المنصة فقط.")

    return "\n".join(lines)


def send_package_publish_status(pkg_id: str, chat_id: str = "") -> dict:
    """أمر قراءة فقط لزر «📊 حالة النشر» — لا يغيّر حالة النشر ولا يعيد المحاولة أبداً؛ ويعرض أزرار التحقق فقط عند حالة غير مؤكدة (IG/FB/TG)."""
    pkg = load_package(pkg_id)
    sts = compute_package_platform_statuses(pkg)
    msg = format_package_publish_status_message(pkg, sts)
    cid = chat_id or pkg.get("chat_id", "")
    unc_plats = [p for p in ("ig", "fb") if (sts.get(p) or {}).get("status") == "uncertain"]
    tg_lk = get_publish_inflight_locks().get(f"{pkg_id}:tg")
    tg_is_unc = (
        not (pkg.get("tg_channel_posted") or pkg.get("tg_message_id"))
        and ((isinstance(tg_lk, dict) and tg_lk.get("status") == "uncertain") or str(pkg.get("tg_crosspost_status") or "").strip().lower() == "uncertain")
    )
    if tg_is_unc:
        unc_plats.append("tg")
    kb = build_uncertain_resolution_keyboard(pkg_id, unc_plats) if unc_plats else None
    notify(msg, chat_id=cid, reply_markup=kb, silent=True)
    return {"pkg_id": pkg_id, "platform_statuses": sts, "message": msg, "uncertain_platforms": unc_plats}



def resolve_uncertain_platform_outcome(
    pkg_id: str,
    platform: str,
    *,
    verified_published: bool,
    media_id: str = "",
    verified_by: str = "owner",
    chat_id: str = "",
    published_at: int | None = None,
    retry_confirmed: bool = False,
    notify_owner: bool = True,
    expected_anchor: dict | None = None,
) -> dict:
    """
    مسار المالك الصريح لحسم نتيجة نشر غير مؤكدة (V4.13):
      - لو `verified_published=True`: يسجّل نجاح المنصة بمعرّفها المؤكّد (`media_id`) في القفل والحزمة و`published.json` و`idea_registry.json`.
      - لو `verified_published=False`: يفتح القفل ويحوّل حالة هذه المنصة فقط إلى `confirmed_failed` لإتاحة الإعادة اليدوية لها وحدها
        (بدون أي إعادة تلقائية وبدون إضافتها لـ `retry_queue.json`!).
    """
    plat = (platform or "").strip().lower()
    if plat not in ("ig", "fb", "tg"):
        raise ValueError(f"منصة غير صالحة لحسم النتيجة: {platform!r}")

    pkg = load_package(pkg_id)
    cur_sts = compute_package_platform_statuses(pkg)
    if plat == "tg":
        tg_lk_cur = get_publish_inflight_locks().get(f"{pkg_id}:tg")
        is_tg_unc = (
            not (pkg.get("tg_channel_posted") or pkg.get("tg_message_id"))
            and ((isinstance(tg_lk_cur, dict) and tg_lk_cur.get("status") == "uncertain") or str(pkg.get("tg_crosspost_status") or "").strip().lower() == "uncertain")
        )
        if not is_tg_unc:
            raise RuntimeError(
                f"المنصة TG للحزمة #{pkg_id} ليست في حالة «النتيجة غير مؤكدة» (الحالة الحالية: {pkg.get('tg_crosspost_status') or ('published' if pkg.get('tg_channel_posted') else 'not_attempted')})."
            )
    else:
        if (cur_sts.get(plat) or {}).get("status") != "uncertain":
            raise RuntimeError(
                f"المنصة {plat.upper()} للحزمة #{pkg_id} ليست في حالة «النتيجة غير مؤكدة» (الحالة الحالية: {(cur_sts.get(plat) or {}).get('status')})."
            )

    evidence = get_uncertain_evidence_summary(pkg_id, plat)
    cid = chat_id or pkg.get("chat_id", "")
    mid = str(pkg.get("control_message_id") or "")
    ar_name = {"ig": "إنستجرام", "fb": "فيسبوك", "tg": "قناة تليجرام"}[plat]
    # V4.40 (بند 2): التمييز بين حسم المالك الصريح وحسم تلقائي بعد استعادة المنصة.
    _auto_verified = str(verified_by or "").startswith("post_error_auto")
    res_idem_notes: list[str] = []

    retry_queued = False
    if verified_published:
        clean_mid = (_extract_valid_tg_media_id if plat == "tg" else _extract_valid_meta_media_id)(media_id)
        if not clean_mid:
            raise ValueError(f"مطلوب معرّف منشور رقمي صالح (media_id) لتأكيد نجاح النشر على {ar_name} (القيمة المرفوضة: {media_id!r}).")
        if not initialize_published_history_if_empty(_verify_empty_idem_for_first_publish):
            raise RuntimeError("تعذر إثبات إن ده أول سجل نشر؛ القفل محفوظ لحماية التاريخ.")
        cur_lk_raw = get_publish_inflight_locks(strict=True).get(f"{pkg_id}:{plat}")
        lk_has_unknown_ts = bool(
            isinstance(cur_lk_raw, dict)
            and (
                cur_lk_raw.get("ts_unknown")
                or cur_lk_raw.get("prior_ts_unknown")
                or (int(cur_lk_raw.get("ts") or 0) <= 0 and int(cur_lk_raw.get("prior_ts") or 0) <= 0)
            )
        )
        plat_prev_ts = int(((pkg.get("platform_statuses") or {}).get(plat) or {}).get("updated_at") or 0) if plat in ("ig", "fb") else 0
        if published_at is not None:
            orig_pub_ts = int(published_at)
        elif lk_has_unknown_ts:
            orig_pub_ts = 0
        else:
            lk_prior_t = int((cur_lk_raw or {}).get("prior_ts") or 0) if isinstance(cur_lk_raw, dict) else 0
            orig_pub_ts = int(
                lk_prior_t
                or evidence.get("lock_ts")
                or plat_prev_ts
                or pkg.get("created_at")
                or int(time.time())
            )
        if _get_idem_store_config()[0]:
            cm_res_u = idem_commit(pkg_id, clean_mid, plat, ts=orig_pub_ts or int(time.time()))
            if not cm_res_u.get("ok"):
                _record_idem_store_issue(cm_res_u, pkg_id, plat, res_idem_notes)
                if _auto_verified:
                    raise RuntimeError("لم يثبت معرّف المنشور في الحجز الخارجي؛ القفل المحلي ما زال قائماً.")
        resolve_uncertain_publish_lock(
            pkg_id, plat, verified_published=True, media_id=clean_mid, verified_by=verified_by, ts=orig_pub_ts,
        )
        clear_publish_retry(pkg_id, plat)
        ts_field_for_plat = {"ig": "ig_published_at", "fb": "fb_published_at", "tg": "tg_published_at"}[plat]

        if plat == "tg":
            updated_pkg = update_package_publish_state_atomic(
                pkg_id,
                tg_channel_posted=True,
                tg_message_id=clean_mid,
                tg_published_at=orig_pub_ts,
                tg_crosspost_status="",
                tg_crosspost_deferred_reason="",
                compute_statuses_fn=compute_package_platform_statuses,
                fallback_pkg=pkg,
            )
        else:
            updated_pkg = update_package_publish_state_atomic(
                pkg_id,
                ig_media_id=clean_mid if plat == "ig" else "",
                fb_post_id=clean_mid if plat == "fb" else "",
                ig_published_at=orig_pub_ts if plat == "ig" else 0,
                fb_published_at=orig_pub_ts if plat == "fb" else 0,
                attempted_outcomes={plat: {"ok": True, "id": clean_mid, "err_kind": "none", "reason": ""}},
                compute_statuses_fn=compute_package_platform_statuses,
                fallback_pkg=pkg,
            )

        record_idea_status(
            pkg_id,
            title=updated_pkg.get("title", ""),
            core_concept=updated_pkg.get("core_concept", ""),
            pillar=updated_pkg.get("pillar", ""),
            fmt=updated_pkg.get("format", ""),
            status="published",
        )
        if updated_pkg.get("format") == "reel" and updated_pkg.get("voice_name") and orig_pub_ts > 0:
            record_published_reel_voice(
                plat,
                str(updated_pkg.get("voice_name") or ""),
                pkg_id,
                clean_mid,
                published_at=orig_pub_ts,
            )
        pub_entry_res = {
            "pkg_id": pkg_id,
            "published_at": orig_pub_ts,
            "published_hour_utc": now_utc().hour,
            "scheduled_slot": updated_pkg.get("scheduled_slot", ""),
            "format": updated_pkg.get("format", ""),
            "voice_name": str(updated_pkg.get("voice_name") or ""),
            "duration_variant": updated_pkg.get("duration_variant", ""),
            "pillar": updated_pkg.get("pillar", "story_moral"),
            "hook_style": updated_pkg.get("hook_style", "paradox"),
            "evo_tag": updated_pkg.get("evo_tag", "value_70"),
            "theme": updated_pkg.get("theme", "navy"),
            "title": updated_pkg.get("title", ""),
            "core_concept": updated_pkg.get("core_concept", ""),
            "source_reference": updated_pkg.get("source_reference", ""),
            "ig_media_id": updated_pkg.get("ig_media_id", ""),
            "fb_post_id": updated_pkg.get("fb_post_id", ""),
            "verified_resolution_by": verified_by,
        }
        if plat == "tg":
            pub_entry_res["tg_channel_posted"] = True
            pub_entry_res["tg_message_id"] = clean_mid
        if orig_pub_ts > 0:
            pub_entry_res[ts_field_for_plat] = orig_pub_ts
        record_published_item(pub_entry_res)
        if updated_pkg.get("format") == "reel" and int(updated_pkg.get("episode_number") or 0) > 0:
            advance_series_state(int(updated_pkg["episode_number"]), title=updated_pkg.get("title", ""), closing_question=updated_pkg.get("closing_question", ""), pkg_id=pkg_id)
        append_audit_log({
            "action": "resolve_uncertain_published",
            "pkg_id": pkg_id,
            "platform": plat,
            "media_id": clean_mid,
            "verified_by": verified_by,
        })
        res_mode = "confirmed_published"
    else:
        if _get_idem_store_config()[0]:
            clr_res_u = idem_clear(pkg_id, platform=plat, expected=expected_anchor) if expected_anchor is not None else idem_clear(pkg_id, platform=plat)
            if not clr_res_u.get("ok") or clr_res_u.get("conflict"):
                _record_idem_store_issue(clr_res_u, pkg_id, plat, res_idem_notes)
                if _auto_verified:
                    raise RuntimeError("لم يُحرَّر الحجز الخارجي؛ القفل المحلي ما زال قائماً.")
        if retry_confirmed:
            retry_queued, _ = enqueue_publish_retry(pkg_id, plat, "تحقق تلقائي: المحاولة السابقة لم تنشر", delay_sec=180)
        else:
            clear_publish_retry(pkg_id, plat)
        resolve_uncertain_publish_lock(pkg_id, plat, verified_published=False, verified_by=verified_by)
        if plat == "tg":
            updated_pkg = update_package_publish_state_atomic(
                pkg_id,
                tg_crosspost_status="transient_retry_pending" if retry_queued else "failed",
                tg_crosspost_deferred_reason=(
                    "لم يقبل تليجرام الإرسال — مجدول لإعادة المحاولة" if retry_queued else
                    "تحقق تلقائي: لم يُنشر على قناة تليجرام — الإعادة اليدوية متاحة" if _auto_verified else
                    "أكّد المالك عدم النشر على قناة تليجرام بعد التحقق — لن يُعاد تلقائياً — اضغط زر قناة تليجرام"
                ),
                compute_statuses_fn=compute_package_platform_statuses,
                fallback_pkg=pkg,
            )
        else:
            updated_pkg = update_package_publish_state_atomic(
                pkg_id,
                attempted_outcomes={
                    plat: {
                        "ok": False,
                        "id": "",
                        "err_kind": "transient" if retry_queued else "payload_invalid",
                        "reason": (
                            f"تحقق تلقائي بعد استعادة المنصة: المنشور غير موجود على {ar_name} — الإعادة متاحة."
                            if _auto_verified
                            else f"أكّد المالك عدم النشر على {ar_name} بعد التحقق — الإعادة اليدوية متاحة لهذه المنصة فقط."
                        ),
                    }
                },
                compute_statuses_fn=compute_package_platform_statuses,
                fallback_pkg=pkg,
            )
        append_audit_log({
            "action": "resolve_uncertain_not_published",
            "pkg_id": pkg_id,
            "platform": plat,
            "verified_by": verified_by,
        })
        res_mode = "unlocked_retry_queued" if retry_queued else "unlocked_manual_retry_only"

    new_sts = updated_pkg.get("platform_statuses") or compute_package_platform_statuses(updated_pkg)
    if cid and mid:
        kb = build_publish_keyboard(
            updated_pkg["format"],
            pkg_id,
            already_published=updated_pkg.get("published_state", ""),
            platform_statuses=new_sts,
            tg_crosspost_status=str(updated_pkg.get("tg_crosspost_status") or ""),
        )
        safe_edit_reply_markup(cid, mid, kb, context=f"edit_reply_markup({pkg_id})", tg_call_fn=tg_call)

    res_summary_msg = format_package_publish_status_message(updated_pkg, new_sts)
    if res_idem_notes:
        res_summary_msg = res_summary_msg + "\n" + "\n".join(res_idem_notes)
    if notify_owner:
        notify(res_summary_msg, chat_id=cid, silent=False)
    return {
        "ok": True,
        "pkg_id": pkg_id,
        "platform": plat,
        "resolution": res_mode,
        "retry_queued": retry_queued,
        "media_id": media_id if verified_published else "",
        "evidence": evidence,
        "platform_statuses": new_sts,
        "review_status": updated_pkg.get("review_status", ""),
    }


_REASON_CODE_AR_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "idem_commit_failed": (
        "فشل تثبيت النشر في مخزن Idempotency (idem_commit) بعد إرسال المنشور",
        "اتنشر",
    ),
    "stale_inflight_unverified": (
        "وجود محاولة نشر سابقة معلّقة وتعذّر التحقق الثانوي من المنصة",
        "مش عارف",
    ),
    "publish_exception_unverified": (
        "انقطع الاتصال أثناء النشر وتعذّر التحقق الثانوي من المنصة",
        "مش عارف",
    ),
    "provider_response_uncertain": (
        "رد غير مؤكد أو بلا معرّف صالح من المنصة",
        "مش عارف",
    ),
    "tg_prior_crash_unverified": (
        "توقّف تشغيل سابق أثناء الإرسال لقناة تليجرام وتعذّر التحقق من السجل",
        "مش عارف",
    ),
    "tg_stale_inflight_unverified": (
        "محاولة إرسال سابقة معلّقة لقناة تليجرام وتعذّر التحقق من السجل",
        "مش عارف",
    ),
    "tg_missing_message_id": (
        "أُرسل المنشور لقناة تليجرام بدون رجوع رقم رسالة (message_id) صالح",
        "مش عارف",
    ),
    "store_unavailable_unverified": (
        "تعذّر الوصول لمخزن Idempotency وفشل التحقق الثانوي على المنصة",
        "مش عارف",
    ),
    "tg_invalid_message_id": (
        "معرّف رسالة تليجرام المخزّن غير رقمي/غير صالح",
        "مش عارف",
    ),
    "post_error_unverified": (
        "رجع خطأ من المنصة وتعذّر التحقق الثانوي من عدم إنشاء المنشور",
        "مش عارف",
    ),
    "clock_guard_blocked": (
        "إيقاف النشر بسبب حارس الساعة (Clock Guard) لوجود فجوة أو قفزة زمنية",
        "مش اتنشر",
    ),
    "daily_cap_reached": (
        "بلوغ الحد الأقصى اليومي للنشر خلال 24 ساعة",
        "مش اتنشر",
    ),
    "inflight_elsewhere": (
        "توجد عملية نشر نشطة حالياً لنفس الحزمة على مشغّل آخر",
        "مش عارف",
    ),
    "in_progress": (
        "توجد محاولة نشر جارية حالياً لنفس الحزمة",
        "مش عارف",
    ),
    "partial_publish": (
        "نجح النشر على منصة وتعذّر على المنصة الأخرى",
        "مش عارف",
    ),
    "lock_clock_invalid": (
        "رفض قفل نشر يحمل طابعاً زمنياً مستقبلياً غير صالح",
        "مش اتنشر",
    ),
    "auth_permanent": (
        "خطأ مصادقة أو صلاحيات دائمة على المنصة",
        "مش اتنشر",
    ),
    "payload_invalid": (
        "رفض بوابة الجودة أو بيانات الحزمة قبل النشر",
        "مش اتنشر",
    ),
    "transient": (
        "خطأ مؤقت من مزوّد المنصة أثناء النشر",
        "مش اتنشر",
    ),
    "publish_failed": (
        "فشل إرسال المنشور إلى المنصة",
        "مش اتنشر",
    ),
}


def _suggested_step_for_non_success(pkg_id: str, platforms: list[str], outcome: str, reason_code: str) -> str:
    primary_plat = platforms[0] if platforms else "ig"
    if outcome == "uncertain" or reason_code in (
        "idem_commit_failed",
        "stale_inflight_unverified",
        "publish_exception_unverified",
        "provider_response_uncertain",
        "tg_prior_crash_unverified",
        "tg_stale_inflight_unverified",
        "tg_missing_message_id",
        "store_unavailable_unverified",
        "tg_invalid_message_id",
        "post_error_unverified",
    ):
        if reason_code == "idem_commit_failed":
            return f"ثبّت معرّف المنشور بالأمر: /verify_pub {pkg_id} {primary_plat} <POST_ID>"
        return (
            f"راجع الحساب: إن وُجد المنشور نفّذ /verify_pub {pkg_id} {primary_plat} <POST_ID>، "
            f"وإن لم يُنشر نفّذ python main.py --idem-clear {pkg_id} --platform {primary_plat} --confirm"
        )
    if reason_code in ("clock_guard_blocked", "lock_clock_invalid") or outcome == "clock_guard_blocked":
        return "تأكّد من ضبط ساعة النظام ثم نفّذ: python main.py --mode resume"
    if reason_code == "daily_cap_reached" or outcome == "capped":
        return "انتظر انقضاء نافذة الـ 24 ساعة ثم أعد المحاولة يدوياً من لوحة تليجرام"
    if outcome in ("inflight_elsewhere", "in_progress") or reason_code in ("inflight_elsewhere", "in_progress"):
        return f"انتظر انتهاء التشغيل الجاري أو افحص الحالة بالأمر: python main.py --idem-status {pkg_id}"
    if outcome == "partial":
        return f"أعد محاولة المنصة المتبقية يدوياً من زر الحزمة في تليجرام أو افحص الحالة: python main.py --idem-status {pkg_id}"
    return f"راجع سبب الفشل وأعد المحاولة يدوياً من تليجرام أو افحص القفل عبر: python main.py --idem-status {pkg_id}"


def _format_non_success_publish_summary(
    pkg_id: str,
    platforms: list[str],
    outcome: str,
    reason_code: str,
    *,
    detail_text: str = "",
    status_body: str = "",
) -> str:
    clean_plats = [p.strip().upper() for p in platforms if str(p or "").strip()] or ["UNKNOWN"]
    plat_display = " + ".join(clean_plats)
    rc = str(reason_code or "").strip() or (
        "clock_guard_blocked" if outcome == "clock_guard_blocked" else ("daily_cap_reached" if outcome == "capped" else outcome or "publish_failed")
    )
    ar_desc, conf_state = _REASON_CODE_AR_DESCRIPTIONS.get(
        rc,
        (detail_text.strip() or f"تعذّر إكمال النشر ({outcome})", "مش عارف" if outcome == "uncertain" else "مش اتنشر"),
    )
    next_step = _suggested_step_for_non_success(pkg_id, [p.lower() for p in clean_plats], outcome, rc)
    header_icon = "⚠️" if outcome in ("uncertain", "partial", "in_progress") else ("🚨" if outcome in ("inflight_elsewhere", "clock_guard_blocked") else "❌")
    lines = [
        f"{header_icon} ملخص نتيجة النشر ({outcome}) — الحزمة: #{pkg_id} | المنصة: {plat_display}",
        f"• السبب ({rc}): {ar_desc}",
        f"• حالة التأكيد: {conf_state}",
        f"• الخطوة المقترحة: {next_step}",
    ]
    if detail_text:
        lines.append(f"• التفاصيل: {str(detail_text).strip()[:220]}")
    if status_body:
        lines.append("")
        lines.append(status_body)
    return "\n".join(lines)


# ==================== V4.42: إشعارات التشغيل (بدء النشر / الملخص اليومي / Watchdog) ====================

PLATFORM_AR_LABELS = {"ig": "إنستجرام", "fb": "فيسبوك", "tg": "قناة تليجرام"}
WATCHDOG_IDLE_THRESHOLD_SEC = 24 * 3600
_ATTEMPT_AUDIT_ACTIONS = {
    "publish",
    "publish_started",
    "publish_blocked_unverified",
    "clock_guard_blocked",
    "inflight_elsewhere",
    "publish_deferred_same_voice",
    "duplicate_prevented_by_idem_store",
    "duplicate_prevented_after_push_failure",
    "duplicate_recovered_after_commit_failure",
    "duplicate_recovered_after_prior_crash",
    "duplicate_recovered_after_error_response",
    "duplicate_recovered_after_uncertain_response",
    "publish_exception_locked_uncertain",
}

# سياق إشعار «بدأ النشر» للدورة الحالية (thread-local حتى لا تتسرب بين دورات متوازية)
_START_NOTICE_CTX = threading.local()


def _set_start_notifier(fn):
    _START_NOTICE_CTX.fn = fn


def _clear_start_notifier():
    _START_NOTICE_CTX.fn = None


def _fire_start_notice(platform: str = ""):
    fn = getattr(_START_NOTICE_CTX, "fn", None)
    if callable(fn):
        try:
            fn(platform)
        except Exception as exc:
            log_warning("publisher", "fire_start_notice", exc)


def format_ts_cairo_ar(ts: int) -> str:
    """طابع زمني بصيغة العرض بتوقيت القاهرة (V4.42)."""
    try:
        return datetime.datetime.fromtimestamp(int(ts), CAIRO_TZ).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "غير معروف"


def _platforms_ar(platforms: list[str]) -> str:
    labels = [PLATFORM_AR_LABELS.get(str(p), str(p).upper()) for p in platforms if str(p).strip()]
    return " + ".join(labels) if labels else "بدون منصة محددة"


def notify_publish_started(pkg: dict, platforms: list[str], chat_id: str = "",
                           attempt_ts: int | None = None) -> dict:
    """إشعار «بدأ النشر الآن» — رسالة واحدة لكل تشغيل نشر فعلي (V4.42).

    لا يُستدعى في وضع الخطة/dry-run/local-test، ولا قبل اجتياز كل بوابات النشر،
    ولا عندما تكون كل المنصات المطلوبة منشورة بالفعل (النتيجة ساعتها skipped_idempotent).
    """
    pkg_data = pkg if isinstance(pkg, dict) else {}
    pkg_id = str(pkg_data.get("pkg_id") or "").strip()
    title = str(pkg_data.get("title") or "").strip()
    now_ts = int(time.time())
    # V4.78 (بند ٦٧): «بدأ النشر الآن» لتنبيه عمره ١٠ ساعات = تشويش. بنفحص حداثة المحاولة.
    from core import alerts as _alerts_ps
    _attempt = int(attempt_ts if attempt_ts is not None else pkg_data.get("publish_attempt_ts") or 0)
    if _alerts_ps.is_stale_attempt(_attempt, now_ts=now_ts):
        print(f"PUBLISH_ALERT_STALE: attempt={_attempt} now={now_ts} pkg={pkg_id}", flush=True)
        try:
            append_audit_log({"action": "publish_alert_stale", "pkg_id": pkg_id,
                              "attempt_ts": _attempt, "now_ts": now_ts})
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "reason": "stale_attempt", "attempt_ts": _attempt}
    # (الـdedupe مطلوب للتنبيهات الدورية، مش لتنبيه «بدأ النشر» — ده إشعار لكل محاولة نشر فعلية،
    # والمطلوب فيه فحص الحداثة بس.)
    pkg_line = f"📦 الحزمة: #{pkg_id}" + (f" — «{title[:80]}»" if title else "")
    msg = (
        f"🚀 بدأ النشر الآن — {format_ts_cairo_ar(now_ts)} (بتوقيت القاهرة)\n"
        f"{pkg_line}\n"
        f"🌐 المنصات: {_platforms_ar(list(platforms or []))}"
    )
    append_audit_log({
        "action": "publish_started",
        "pkg_id": pkg_id,
        "platforms": [str(p) for p in (platforms or [])],
        "format": str(pkg_data.get("format") or ""),
    })
    return notify(msg, chat_id=chat_id, silent=True)


def _cairo_day_start_ts(now_ts: int) -> int:
    dt = datetime.datetime.fromtimestamp(int(now_ts), CAIRO_TZ)
    return int(dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def _row_published_stamps(row: dict) -> list[int]:
    out: list[int] = []
    if not isinstance(row, dict):
        return out
    for key in ("ig_published_at", "fb_published_at", "tg_published_at", "published_at"):
        try:
            val = int(row.get(key) or 0)
        except Exception:
            val = 0
        if val > 0:
            out.append(val)
    return out


def collect_daily_publish_stats(now_ts: int | None = None) -> dict:
    """إحصاءات نشر اليوم بتوقيت القاهرة (V4.42): منشور/ناجح/فاشل/معلّق + نص الرسالة الجاهز."""
    now_val = int(now_ts if now_ts is not None else time.time())
    day_start = _cairo_day_start_ts(now_val)
    window_end = now_val + 300

    rows: list[dict] = []
    for loader in (load_published_history, load_published_archive):
        try:
            rows.extend([r for r in (loader() or []) if isinstance(r, dict)])
        except Exception as exc:
            log_warning("publisher", "daily_summary_history_read", exc)

    published_pkgs: set[str] = set()
    per_platform = {"ig": 0, "fb": 0, "tg": 0}
    story_pkgs: set[str] = set()
    last_publish_ts = 0
    for row in rows:
        for stamp in _row_published_stamps(row):
            if stamp <= window_end:
                last_publish_ts = max(last_publish_ts, stamp)
        stamps_today = [t for t in _row_published_stamps(row) if day_start <= t <= window_end]
        if not stamps_today:
            continue
        pkg_key = str(row.get("pkg_id") or "").strip()
        if pkg_key:
            published_pkgs.add(pkg_key)
            # قرار عبدالله: الستوري مش بوست — بيتسجل في التقرير لوحده ومش داخل في الحد الأدنى.
            if str(row.get("format") or "").strip() in STORY_FORMATS:
                story_pkgs.add(pkg_key)
        for plat, key in (("ig", "ig_published_at"), ("fb", "fb_published_at"), ("tg", "tg_published_at")):
            try:
                t_plat = int(row.get(key) or 0)
            except Exception:
                t_plat = 0
            if day_start <= t_plat <= window_end:
                per_platform[plat] += 1

    attempts_started = 0
    attempt_pkgs: set[str] = set()
    failed_pkgs: set[str] = set()
    try:
        audit_items = load_audit_log_entries()
    except Exception as exc:
        log_warning("publisher", "daily_summary_audit_read", exc)
        audit_items = []
    for ent in audit_items:
        if not isinstance(ent, dict):
            continue
        try:
            ent_ts = int(ent.get("ts") or 0)
        except Exception:
            ent_ts = 0
        if not (day_start <= ent_ts <= window_end):
            continue
        act = str(ent.get("action") or "")
        pid = str(ent.get("pkg_id") or "").strip()
        if act == "publish_started":
            attempts_started += 1
            if pid:
                attempt_pkgs.add(pid)
        elif act == "publish":
            if pid:
                attempt_pkgs.add(pid)
            if str(ent.get("status") or "") in ("failed", "partial") and pid:
                failed_pkgs.add(pid)
        elif act in ("publish_blocked_unverified", "clock_guard_blocked") and pid:
            failed_pkgs.add(pid)

    pending_items: list[str] = []
    try:
        for key, item in (load_publish_retry_queue() or {}).items():
            if isinstance(item, dict):
                pending_items.append(
                    f"#{item.get('pkg_id') or key}:{str(item.get('platform') or '').upper()} (إعادة مجدولة)"
                )
    except Exception as exc:
        log_warning("publisher", "daily_summary_retry_queue_read", exc)
    try:
        for key, lock in (get_publish_inflight_locks() or {}).items():
            if not isinstance(lock, dict):
                continue
            st = str(lock.get("status") or "")
            if st in ("uncertain", "in_progress"):
                pid_l, _, plat_l = str(key).partition(":")
                lbl = "غير مؤكدة" if st == "uncertain" else "جارية"
                pending_items.append(f"#{pid_l}:{plat_l.upper()} ({lbl})")
    except Exception as exc:
        log_warning("publisher", "daily_summary_locks_read", exc)

    published_count = len(published_pkgs)
    nothing_happened = published_count == 0 and attempts_started == 0 and not failed_pkgs and not pending_items
    lines = [f"📊 ملخص اليوم — HekayaX | حكاية X ({format_ts_cairo_ar(now_val).split(' ')[0]})"]
    if nothing_happened:
        lines.append("• مفيش أي نشر خالص النهاردة — ولا محاولة نشر واحدة اتسجلت.")
        lines.append("• لو ده مش متوقع: راجع جدولة GitHub Actions (cron) والـsecrets وحالة Kill Switch.")
    else:
        lines.append(f"• الحزم المنشورة: {published_count}")
        lines.append(
            f"• نجحت: {published_count} (إنستجرام {per_platform['ig']} | فيسبوك {per_platform['fb']} | قناة تليجرام {per_platform['tg']})"
        )
        lines.append(f"• فشلت أو اتوقفت: {len(failed_pkgs)}")
        lines.append(f"• معلّقة (إعادة/غير مؤكدة): {len(pending_items)}")
        lines.append(f"• محاولات نشر بدأت: {attempts_started}")
        if last_publish_ts > 0:
            lines.append(f"• آخر نشر معروف: {format_ts_cairo_ar(last_publish_ts)} (بتوقيت القاهرة)")
        if published_count == 0:
            lines.append("• مفيش أي نشر ناجح النهاردة لحد دلوقتي.")
    if failed_pkgs:
        lines.append("⚠️ حزم فشلت أو اتوقفت: " + "، ".join(f"#{pid_f}" for pid_f in sorted(failed_pkgs)[:6]))
    if pending_items:
        lines.append("⏳ معلّقة: " + "، ".join(pending_items[:6]))
        if len(pending_items) > 6:
            lines.append(f"   ... وفيه {len(pending_items) - 6} كمان.")

    # V4.63 (بند ٥ب): رسالة واحدة للملخص — النقص عن الحد الأدنى بقى سطر تفسيري جوّاه
    # بدل إشعار ⚠️ منفصل كان بيوصل بعد الملخص بدقايق ويبان كأنه عطل.
    min_posts_cfg = int(DAILY_MIN_POSTS)
    feed_count = max(0, published_count - len(story_pkgs))
    if story_pkgs:
        lines.append(f"• ستوريهات: {len(story_pkgs)} (مش بتتحسب ضمن الحد الأدنى للبوستات)")
    min_shortfall = feed_count < min_posts_cfg
    if min_shortfall:
        lines.append(
            f"• أقل من الحد الأدنى اليومي للبوستات ({min_posts_cfg}): النهاردة {feed_count}/{min_posts_cfg}. "
            "الفرق سببه فترات متخطّاة (شوف /panel) أو حزم مستنية موافقة أو هولد."
        )
    return {
        "message": "\n".join(lines),
        "min_posts_required": min_posts_cfg,
        "feed_posts": feed_count,
        "stories": len(story_pkgs),
        "min_posts_shortfall": bool(min_shortfall),
        "published": published_count,
        "per_platform": dict(per_platform),
        "failed": len(failed_pkgs),
        "pending": len(pending_items),
        "attempts_started": attempts_started,
        "attempt_pkgs": sorted(attempt_pkgs),
        "failed_pkgs": sorted(failed_pkgs),
        "pending_items": pending_items,
        "last_publish_ts": last_publish_ts,
        "day_start_ts": day_start,
        "nothing_happened": nothing_happened,
    }


def send_daily_publish_summary(chat_id: str = "", now_ts: int | None = None) -> dict:
    """رسالة ملخص واحدة في آخر اليوم (V4.42) — صامتة لو كله تمام، وبرن لو فيه فشل/تعليق أو مفيش نشر خالص."""
    stats = collect_daily_publish_stats(now_ts)
    quiet = bool(
        stats["published"] > 0
        and stats["failed"] == 0
        and stats["pending"] == 0
        and not stats.get("min_posts_shortfall")
    )
    try:
        res = notify(stats["message"], chat_id=chat_id, silent=quiet)
        # {} معناها إن مفيش توكن/chat_id فالإشعار ما اتبعتش فعلاً (V4.42)
        delivered = bool(isinstance(res, dict) and res.get("ok") is True)
    except Exception as exc:
        log_warning("publisher", "send_daily_publish_summary", exc)
        delivered = False
    append_audit_log({
        "action": "daily_summary_sent",
        "published": int(stats["published"]),
        "failed": int(stats["failed"]),
        "pending": int(stats["pending"]),
        "attempts_started": int(stats["attempts_started"]),
        "silent": quiet,
        "delivered": delivered,
    })
    # V4.63 (بند ٥ب): النقص عن الحد الأدنى بيتقال كسطر في نفس الملخص (فوق)، مش إشعار تاني.
    min_posts = int(stats.get("min_posts_required") or DAILY_MIN_POSTS)
    published_today = int(stats.get("published") or 0)
    min_alert = {
        "needed": min_posts,
        "published": published_today,
        "shortfall": bool(stats.get("min_posts_shortfall")),
        "alerted": False,
    }
    if min_alert["shortfall"]:
        min_alert["alerted"] = delivered
        append_audit_log({"action": "daily_min_posts_shortfall", "published": published_today, "min_required": min_posts, "alerted": delivered, "channel": "summary_line"})
    out = dict(stats)
    out["silent"] = quiet
    out["delivered"] = delivered
    out["daily_min_posts"] = min_alert
    return out


def get_last_successful_publish_info() -> tuple[int, str]:
    """آخر نشر ناجح فعلي (سجل/أرشيف المنشورات فقط) — أساس Watchdog من V4.63.

    بند ٥أ: الأقفال ومحاولات الطابور مش دليل نشر، فمش داخلين في الحساب ده.
    """
    best_ts, best_src = 0, ""
    for label, loader in (("سجل المنشورات", load_published_history), ("أرشيف المنشورات", load_published_archive)):
        try:
            for row in loader() or []:
                for stamp in _row_published_stamps(row):
                    if stamp > best_ts:
                        best_ts, best_src = stamp, label
        except Exception as exc:
            log_warning("publisher", "watchdog_success_read", exc)
    return best_ts, best_src


def get_last_publish_attempt_info() -> tuple[int, str]:
    """آخر محاولة نشر معروفة (ناجحة أو محاولة مسجّلة) وطابعها ومصدرها — أساس Watchdog (V4.42)."""
    candidates: list[tuple[int, str]] = []
    for label, loader in (("سجل المنشورات", load_published_history), ("أرشيف المنشورات", load_published_archive)):
        try:
            for row in loader() or []:
                for stamp in _row_published_stamps(row):
                    candidates.append((stamp, label))
        except Exception as exc:
            log_warning("publisher", "watchdog_history_read", exc)
    try:
        for _key, lock in (get_publish_inflight_locks() or {}).items():
            if not isinstance(lock, dict):
                continue
            for fld in ("ts", "prior_ts"):
                try:
                    t_lock = int(lock.get(fld) or 0)
                except Exception:
                    t_lock = 0
                if t_lock > 0:
                    candidates.append((t_lock, "قفل نشر"))
    except Exception as exc:
        log_warning("publisher", "watchdog_locks_read", exc)
    try:
        for _key, item in (load_publish_retry_queue() or {}).items():
            if not isinstance(item, dict):
                continue
            try:
                t_q = int(item.get("updated_at") or item.get("next_retry_ts") or 0)
            except Exception:
                t_q = 0
            if t_q > 0:
                candidates.append((t_q, "طابور إعادة المحاولة"))
    except Exception as exc:
        log_warning("publisher", "watchdog_retry_queue_read", exc)
    try:
        for ent in load_audit_log_entries():
            if not isinstance(ent, dict) or str(ent.get("action") or "") not in _ATTEMPT_AUDIT_ACTIONS:
                continue
            try:
                t_a = int(ent.get("ts") or 0)
            except Exception:
                t_a = 0
            if t_a > 0:
                candidates.append((t_a, "سجل التدقيق"))
    except Exception as exc:
        log_warning("publisher", "watchdog_audit_read", exc)
    if not candidates:
        return 0, "لا يوجد سجل"
    best_ts, best_src = max(candidates, key=lambda c: c[0])
    return int(best_ts), best_src


def check_publish_watchdog(
    chat_id: str = "",
    now_ts: int | None = None,
    threshold_sec: int = WATCHDOG_IDLE_THRESHOLD_SEC,
) -> dict:
    """تنبيه Watchdog (V4.42): لو عدّى 24 ساعة من غير أي محاولة نشر، نبّه إن الجدولة ممكن تكون واقفة.

    التنبيه واحد كحد أقصى كل 24 ساعة (dedupe عبر سجل التدقيق) حتى لا يزعج كل ساعة.
    """
    now_val = int(now_ts if now_ts is not None else time.time())
    threshold = max(1, int(threshold_sec))
    # V4.63 (بند ٥أ): الـWatchdog يقيس من آخر نشر ناجح فعلي. المحاولات الفاشلة كانت بتجدّد
    # الطابع فالتنبيه مايضربش أبداً رغم إن مفيش حاجة اتنشرت من أيام.
    last_ts, source = get_last_successful_publish_info()
    attempt_ts, attempt_source = get_last_publish_attempt_info()
    idle = (now_val - last_ts) if last_ts > 0 else -1
    base = {
        # V5.28 (بند ٣٧١): `last_attempt_ts` كان بياخد وقت **آخر نجاح** (نفس last_ts)، فالرسالة
        # ماكانتش تفرّق بين «جرّبنا وفشل» و«مفيش محاولة من الأصل». دلوقتي كل واحد بياخد مصدره.
        "last_attempt_ts": attempt_ts,
        "last_attempt_source": attempt_source,
        "last_success_ts": last_ts,
        "last_success_source": source,
        "last_any_attempt_ts": attempt_ts,
        "last_any_attempt_source": attempt_source,
        "idle_sec": idle,
        "threshold_sec": threshold,
    }
    if last_ts > 0 and idle < threshold:
        return {**base, "alerted": False, "reason": "fresh"}
    try:
        for ent in load_audit_log_entries():
            if not isinstance(ent, dict) or str(ent.get("action") or "") != "watchdog_stale_alert":
                continue
            try:
                prev_ts = int(ent.get("ts") or 0)
            except Exception:
                prev_ts = 0
            if prev_ts > 0 and (now_val - prev_ts) < threshold:
                return {**base, "alerted": False, "reason": "already_alerted", "last_alert_ts": prev_ts}
    except Exception as exc:
        log_warning("publisher", "watchdog_dedupe_read", exc)

    hours = max(1, threshold // 3600)
    if last_ts > 0:
        msg = (
            f"🚨 Watchdog: عدّى {hours} ساعة من غير أي محاولة نشر.\n"
            f"• آخر محاولة نشر معروفة: {format_ts_cairo_ar(last_ts)} (بتوقيت القاهرة) — من {source}\n"
            "• ده معناه إن الجدولة (cron) أو التشغيل نفسه ممكن تكون واقفة. راجع GitHub Actions (آخر run)، والـsecrets، وهل Kill Switch مفعّل."
        )
    else:
        msg = (
            f"🚨 Watchdog: مفيش أي محاولة نشر مسجّلة من الأصل (أكتر من {hours} ساعة).\n"
            "• راجع إن الـcron مرفوع صح على GitHub، والـsecrets متظبطة، وإن مفيش Kill Switch مفعّل."
        )
    append_audit_log({
        "action": "watchdog_stale_alert",
        "last_attempt_ts": attempt_ts,
        "last_success_ts": last_ts,
        "idle_sec": idle,
        "threshold_sec": threshold,
        "source": source,
    })
    try:
        res = notify(msg, chat_id=chat_id, silent=False)
        delivered = bool(isinstance(res, dict) and res.get("ok") is True)
    except Exception as exc:
        log_warning("publisher", "check_publish_watchdog", exc)
        delivered = False
    return {**base, "alerted": True, "reason": "stale", "delivered": delivered}


# ==================== V4.45 (بند 2): حدود نشر إنستجرام قبل النشر ====================
IG_QUOTA_USAGE_HEADER = "X-Business-Use-Case-Usage"


def _parse_business_use_case_usage(resp) -> dict:
    """
    V4.45 (بند 2): بيقرا هيدر `X-Business-Use-Case-Usage` من رد Graph ويرجّع أعلى نسبة استهلاك فيه.
    الهيدر شكله: {"<business-id>": [{"type": "instagram", "call_count": 12, "total_cputime": 5, "total_time": 8, ...}]}
    وأي نسبة فيه من 0 لـ100. أي شكل غير متوقع -> percent=None (مش استثناء).
    """
    out = {"percent": None, "call_count": None, "total_cputime": None, "total_time": None, "type": ""}
    try:
        headers = getattr(resp, "headers", None) or {}
        raw = headers.get(IG_QUOTA_USAGE_HEADER) or headers.get(IG_QUOTA_USAGE_HEADER.lower()) or ""
        if not raw:
            return out
        data = json.loads(raw) if isinstance(raw, str) else raw
        entries: list[dict] = []
        if isinstance(data, dict):
            for val in data.values():
                if isinstance(val, list):
                    entries.extend([e for e in val if isinstance(e, dict)])
                elif isinstance(val, dict):
                    entries.append(val)
        elif isinstance(data, list):
            entries = [e for e in data if isinstance(e, dict)]
        peak = None
        for ent in entries:
            for fld in ("call_count", "total_cputime", "total_time"):
                val = ent.get(fld)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    out[fld] = max(float(val), float(out[fld] or 0.0))
                    peak = max(float(val), float(peak or 0.0))
            if ent.get("type") and not out["type"]:
                out["type"] = str(ent.get("type"))
        if peak is not None:
            out["percent"] = round(peak, 1)
    except Exception as exc:
        log_warning("publisher", "parse_business_use_case_usage", exc)
    return out


def check_ig_publishing_quota() -> dict:
    """
    V4.45 (بند 2): حدود النشر على إنستجرام.
    بنداء `content_publishing_limit` (quota_usage/quota_total) + هيدر `X-Business-Use-Case-Usage`،
    وبيرجّع {"ok", "defer", "percent", "reason", "details"}.
    - defer=True فقط لو النسبة وصلت IG_QUOTA_DEFER_PERCENT% من السقف.
    - أي فشل في النداء نفسه -> ok=False و defer=False (النشر يكمل عادي — الحماية دي مش سبب توقف النشر).
    """
    res = {"ok": False, "defer": False, "percent": None, "reason": "", "details": {}}
    if not IG_QUOTA_GUARD_ENABLED:
        # مفتاح إيقاف الحماية: مفيش أي نداء ولا تأجيل — سلوك V4.44 بالظبط.
        res.update({"ok": True, "reason": "حماية حدود إنستجرام متعطلة (IG_QUOTA_GUARD_ENABLED=false)", "details": {"disabled": True}})
        return res
    if not (IG_USER_ID and IG_ACCESS_TOKEN):
        res["reason"] = "IG_USER_ID أو IG_ACCESS_TOKEN غير مضبوط"
        return res
    try:
        r = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/content_publishing_limit",
            params={"fields": "quota_usage,config", "access_token": IG_ACCESS_TOKEN},
            timeout=20,
        )
    except Exception as exc:
        res["reason"] = f"تعذّر نداء content_publishing_limit: {redact_secrets(str(exc))[:140]}"
        return res
    try:
        payload = r.json() if getattr(r, "text", "") else {}
    except Exception:
        payload = {}
    if not getattr(r, "ok", False):
        res["reason"] = f"content_publishing_limit رجّع HTTP {getattr(r, 'status_code', '?')}"
        return res
    entry: dict = {}
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list) and data and isinstance(data[0], dict):
        entry = data[0]
    usage = entry.get("quota_usage")
    cfg = entry.get("config") if isinstance(entry.get("config"), dict) else {}
    quota_total = cfg.get("quota_total")
    pct_publish = None
    if isinstance(usage, (int, float)) and isinstance(quota_total, (int, float)) and float(quota_total) > 0:
        pct_publish = round(float(usage) / float(quota_total) * 100.0, 1)
    header_usage = _parse_business_use_case_usage(r)
    pct_header = header_usage.get("percent")
    percent = max([p for p in (pct_publish, pct_header) if isinstance(p, (int, float))], default=None)
    res["ok"] = True
    res["percent"] = percent
    eta_regain = entry.get("estimated_time_to_regain_access")
    if not isinstance(eta_regain, (int, float)) or isinstance(eta_regain, bool):
        eta_regain = cfg.get("estimated_time_to_regain_access")
    if not isinstance(eta_regain, (int, float)) or isinstance(eta_regain, bool):
        eta_regain = None
    res["details"] = {
        "quota_usage": usage,
        "quota_total": quota_total,
        "quota_duration": cfg.get("quota_duration"),
        # V4.46 (بند 3): الزمن المقدّر لرجوع الحد (ثواني) لو Graph رجّعه — أساس حساب تأخير إعادة المحاولة.
        "estimated_time_to_regain_access": eta_regain,
        "publish_percent": pct_publish,
        "header_percent": pct_header,
        "header_type": header_usage.get("type"),
        "threshold": IG_QUOTA_DEFER_PERCENT,
    }
    if percent is not None and float(percent) >= float(IG_QUOTA_DEFER_PERCENT):
        res["defer"] = True
        res["reason"] = (
            f"استخدام نشر إنستجرام وصل {percent}% من السقف "
            f"(العتبة {IG_QUOTA_DEFER_PERCENT}% — quota {usage}/{quota_total})"
        )
    return res


def compute_ig_quota_retry_delay(details: dict) -> tuple[int, str]:
    """
    V4.46 (بند 3): تأخير إعادة المحاولة بعد تأجيل إنستجرام، محسوب من نداء الحدود نفسه:
    - `estimated_time_to_regain_access` لو رجع (أدق حاجة).
    - وإلا `quota_duration` (طول نافذة الحصة).
    - وإلا الافتراضي القديم IG_QUOTA_DEFER_DELAY_SEC (30 دقيقة).
    النتيجة محصورة بين IG_QUOTA_DEFER_DELAY_MIN_SEC (5 دقايق) وIG_QUOTA_DEFER_DELAY_MAX_SEC (6 ساعات).
    """
    details = details if isinstance(details, dict) else {}
    raw_delay = None
    source = "default"
    for key in ("estimated_time_to_regain_access", "quota_duration"):
        val = details.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and float(val) > 0:
            raw_delay = int(round(float(val)))
            source = key
            break
    if raw_delay is None:
        raw_delay = int(IG_QUOTA_DEFER_DELAY_SEC)
    clamped = max(int(IG_QUOTA_DEFER_DELAY_MIN_SEC), min(int(IG_QUOTA_DEFER_DELAY_MAX_SEC), int(raw_delay)))
    if clamped != raw_delay:
        source = f"{source}+clamped({raw_delay}->{clamped})"
    return clamped, source


def _load_fresh_ig_quota_cache() -> dict | None:
    """V4.46 (بند 2): نتيجة فحص ناجحة حديثة (أقل من IG_QUOTA_CACHE_TTL_SEC) من ملف الحالة، أو None."""
    try:
        state = load_ig_quota_cache()
    except Exception as exc:
        log_warning("publisher", "ig_quota_cache_read", exc)
        return None
    cached = state.get("result") if isinstance(state, dict) else None
    if not isinstance(cached, dict) or not cached.get("ok"):
        return None
    try:
        ok_ts = float(state.get("ok_ts") or 0)
    except Exception:
        return None
    age = time.time() - ok_ts
    if ok_ts <= 0 or age < 0 or age > float(IG_QUOTA_CACHE_TTL_SEC):
        return None
    out = dict(cached)
    out["cached"] = True
    out["cache_age_sec"] = round(age, 1)
    return out


def _store_ig_quota_cache(result: dict) -> bool:
    """
    V4.46 (بند 2): تخزين نتيجة الفحص الناجحة فقط.
    نتيجة «تأجيل» مش بتتخزّن: الحزمة اللي بعدها في نفس الدورة لازم تقرا الأرقام الحية (والتأخير المحسوب منها)،
    وأي فشل في الفحص ممنوع يتخزّن خالص.
    """
    if not isinstance(result, dict) or not result.get("ok") or result.get("defer"):
        return False
    # الحماية المتعطلة مش نتيجة حقيقية: لو اتخزنت، إعادة تفعيل الحماية خلال الـTTL هتاخد نتيجة «متعطلة».
    if isinstance(result.get("details"), dict) and result["details"].get("disabled"):
        return False
    try:
        state = load_ig_quota_cache()
    except Exception:
        state = {}
    if not isinstance(state, dict):
        state = {}
    state["ok_ts"] = int(time.time())
    state["result"] = {
        "ok": True,
        "defer": False,
        "percent": result.get("percent"),
        "reason": str(result.get("reason") or "")[:200],
        "details": result.get("details") if isinstance(result.get("details"), dict) else {},
    }
    return bool(save_ig_quota_cache(state))


def _audit_ig_quota_check_failure(pkg_id: str, reason: str) -> bool:
    """
    V4.46 (بند 5): قيد audit خفيف عند فشل نداء فحص الحصة نفسه، بحد أقصى قيد واحد كل
    IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC عشان نتابع معدل الفشل من غير ضجيج في كل حزمة.
    """
    try:
        state = load_ig_quota_cache()
    except Exception:
        state = {}
    if not isinstance(state, dict):
        state = {}
    now_ts = int(time.time())
    try:
        last_ts = int(state.get("last_failure_audit_ts") or 0)
    except Exception:
        last_ts = 0
    if last_ts and now_ts - last_ts < int(IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC):
        return False
    state["last_failure_audit_ts"] = now_ts
    state["last_failure_reason"] = str(reason or "")[:200]
    save_ig_quota_cache(state)
    append_audit_log({
        "action": "ig_quota_check_failed",
        "pkg_id": pkg_id,
        "reason": str(reason or "")[:240],
        "interval_sec": int(IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC),
    })
    return True


def _maybe_defer_ig_for_quota(pkg_id: str, pkg: dict, fmt: str, target: str, chat_id: str) -> dict:
    """
    V4.45 (بند 2) + V4.46 (بنود 2 و3 و5): بوابة حدود إنستجرام قبل أي نشر.
    - كاش قصير للنتيجة الناجحة (بدون تأجيل) عشان حزمتين في نفس الدورة مايضربوش Graph مرتين.
    - لو فوق العتبة: تأجيل الحزمة للدورة اللي بعدها (retry_queue) بتأخير محسوب من نداء الحدود،
      + تنبيه واحد للمالك بالسبب، بدل ما النشر يفشل.
    - أي فشل في الفحص نفسه: defer=False والنشر يكمل عادي، مع قيد audit واحد كل فترة.
    """
    out = {"defer": False, "reason": "", "details": {}, "cached": False}
    quota = None
    cached_quota = _load_fresh_ig_quota_cache()
    if cached_quota is not None:
        quota = cached_quota
        out["cached"] = True
    else:
        try:
            quota = check_ig_publishing_quota()
        except Exception as exc:
            log_warning("publisher", f"ig_quota_check_exception({pkg_id})", exc)
            quota = None
            try:
                _audit_ig_quota_check_failure(pkg_id, f"استثناء في فحص الحصة: {redact_secrets(str(exc))[:160]}")
            except Exception as audit_exc:
                log_warning("publisher", f"ig_quota_failure_audit({pkg_id})", audit_exc)
        if isinstance(quota, dict):
            _store_ig_quota_cache(quota)
    if not isinstance(quota, dict):
        return out
    out["details"] = quota.get("details") or {}
    if not quota.get("defer"):
        if not quota.get("ok"):
            log_warning(
                "publisher",
                f"ig_quota_check_unavailable({pkg_id})",
                f"{str(quota.get('reason') or '')[:160]} — النشر بيكمل بلا حماية الحصة",
            )
            # V4.46 (بند 5): قيد audit واحد كل فترة لتتبع معدل فشل الفحص نفسه.
            try:
                _audit_ig_quota_check_failure(pkg_id, str(quota.get("reason") or "فحص الحصة فشل"))
            except Exception as audit_exc:
                log_warning("publisher", f"ig_quota_failure_audit({pkg_id})", audit_exc)
        return out
    reason = str(quota.get("reason") or "")
    out["defer"] = True
    out["reason"] = reason
    # V4.46 (بند 3): التأخير من زمن رجوع الحد بدل 30 دقيقة ثابتة.
    delay_sec, delay_source = compute_ig_quota_retry_delay(out["details"])
    out["delay_sec"] = delay_sec
    out["delay_source"] = delay_source
    queued, attempts = enqueue_publish_retry(pkg_id, "ig", reason, delay_sec=delay_sec)
    already_notified = bool(pkg.get("ig_quota_defer_notified"))
    pkg["review_status"] = "deferred_ig_quota"
    pkg["ig_quota_defer_reason"] = reason[:300]
    pkg["ig_quota_defer_percent"] = quota.get("percent")
    pkg["ig_quota_defer_retry_attempt"] = int(attempts or 0)
    pkg["ig_quota_defer_retry_delay_sec"] = int(delay_sec)
    pkg["ig_quota_defer_retry_delay_source"] = delay_source
    if not already_notified:
        pkg["ig_quota_defer_notified"] = True
        notify(
            f"⏸️ تم تأجيل نشر الحزمة #{pkg_id} على إنستجرام للدورة اللي بعدها (مش فشل):\n"
            f"• السبب: {reason}\n"
            f"• إعادة المحاولة التلقائية بعد ~{max(1, int(delay_sec // 60))} دقيقة من طابور إعادة المحاولة "
            f"(المصدر: {delay_source}).\n"
            f"• لو مستعجل: انشر على فيسبوك بس، أو استنى تجديد الحد.",
            chat_id=chat_id,
            silent=False,
        )
    save_package(pkg)
    append_audit_log({
        "action": "publish_deferred_ig_quota",
        "pkg_id": pkg_id,
        "target": target,
        "format": fmt,
        "percent": quota.get("percent"),
        "threshold": IG_QUOTA_DEFER_PERCENT,
        "details": out["details"],
        "retry_queued": bool(queued),
        "retry_attempts": int(attempts or 0),
        "retry_delay_sec": int(delay_sec),
        "retry_delay_source": delay_source,
        "quota_check_cached": bool(out["cached"]),
        "notified": not already_notified,
        "reason": reason[:240],
    })
    return out


def resolve_publish_caption(pkg_id: str, override_caption: str = "", pkg: dict | None = None) -> str:
    """V4.70: الكابشن اللي هيتنشر فعلاً — كابشن المحتوى بعد شيل أي سطر واجهة بوت.

    القرار:
      1. الكابشن الجاي من رسالة تليجرام (override) بيتنضّف من سطور الواجهة.
      2. لو النضيف مختلف عن كابشن المعاينة المحفوظ ومش مجرد اقتطاع، يبقى المستخدم عدّله فعلاً -> نستخدمه.
      3. غير كده: الكابشن المحفوظ الكامل، ولو هو نفسه متلوّث بيتنضّف ويتحفظ نضيف.
      4. كابشن فاضي بعد التنضيف أو لسه بيبدأ بواجهة -> RuntimeError (ممنوع النشر).
    """
    cur = pkg if isinstance(pkg, dict) else load_package(pkg_id)
    full_saved_cap = (cur.get("caption") or "").strip()
    preview_cap = (cur.get("preview_caption") or "").strip()
    # مفيش fallback هنا: override فاضي معناه «مفيش تعديل من المستخدم»، مش «خُد الكابشن المحفوظ».
    _override_guard = guard_caption((override_caption or "").strip())
    override_clean = _override_guard["caption"]
    if _override_guard["changed"]:
        append_audit_log({
            "action": "publish_caption_sanitized",
            "pkg_id": pkg_id,
            "source": "override_caption",
            "removed": _override_guard["removed"][:6],
        })
    # كابشن الحزمة هو الأصل دايماً. الـoverride بيُقبل بس لو بعد التنضيف مختلف فعلاً عن نص المعاينة
    # وعن كابشن الحزمة — يعني المستخدم عدّل النص بيده من الرد على الرسالة.
    preview_cap_clean = guard_caption(preview_cap)["caption"]
    _override_is_real_edit = bool(
        override_clean
        and override_clean != preview_cap_clean
        and override_clean != full_saved_cap
        and override_clean != full_saved_cap[:1000].strip()
        and not starts_with_meta(override_clean)
    )
    if _override_is_real_edit:
        caption = override_clean
    else:
        caption = full_saved_cap or override_clean
    _final_guard = guard_caption(caption, fallback=full_saved_cap)
    if _final_guard["changed"]:
        caption = _final_guard["caption"]
        append_audit_log({
            "action": "publish_caption_sanitized",
            "pkg_id": pkg_id,
            "source": "final_caption",
            "removed": _final_guard["removed"][:6],
        })
        if full_saved_cap and starts_with_meta(full_saved_cap):
            cur["caption"] = caption
            cur["caption_sanitized_at"] = int(time.time())
            try:
                save_package(cur)
            except Exception as exc:  # noqa: BLE001 - الحفظ مش حرج للنشر نفسه
                log_warning("publisher", f"caption_sanitized_save({pkg_id})", exc)
    if not caption.strip():
        raise RuntimeError(f"كابشن الحزمة #{pkg_id} فاضي بعد التنضيف — ممنوع النشر بلا نص.")
    if starts_with_meta(caption):
        raise RuntimeError(f"كابشن الحزمة #{pkg_id} لسه بيبدأ بسطر واجهة بعد التنضيف — النشر اتوقف.")
    return caption


def execute_publish_package(
    pkg_id: str,
    target: str = "both",
    override_caption: str = "",
    chat_id: str = "",
    message_id: str = "",
    already_published: str = "",
    dry_run: bool = False,
    local_master_video: Path | None = None,
    is_auto: bool = False,
    manual_approved: bool = False,
    propagate_tg_exception: bool = False,
):
    paused, reason = is_system_paused()
    if paused:
        notify(f"⏸️ النشر متوقف حالياً (Kill Switch مفعّل):\n{reason}\nاضغط «استئناف التشغيل» من /panel.", chat_id=chat_id)
        return "paused"

    pkg = load_package(pkg_id)
    # V4.62: حزمة مصدرها/اقتباسها غير متحقق أو كابشنها مخالف لقاعدة الهاشتاجات — ممنوع النشر من أي مسار.
    # V4.65: المنع بيتعاد حسابه من حالة التحقق نفسها وقت النشر، مش بنثق بفلاج publish_blocked المخزّن —
    # حزم قديمة اتولدت قبل المنع (فلاجها null) كانت هتعدّي.
    _unverified_now = unverified_source_reason(pkg)
    if _unverified_now or pkg.get("publish_blocked"):
        _reason = _unverified_now or str(pkg.get("publish_block_reason") or "مصدر غير متحقق")
        notify(
            f"🛑 تم منع نشر الحزمة #{pkg_id}: {_reason}\n"
            f"الحزمة دي مش قابلة للنشر — اعمل «إعادة توليد بلا اقتباس» أو ارفضها.",
            chat_id=chat_id or pkg.get("chat_id", ""), silent=False,
        )
        append_audit_log({"action": "publish_blocked_unverified_source", "pkg_id": pkg_id, "reason": _reason[:300]})
        return "blocked"
    fmt = pkg["format"]
    # V4.49 (بند 6): الأربعة أصوات المعتمدة فقط — أي صوت تاني ممنوع ينشر.
    _pkg_voice_pre = str(pkg.get("voice_name") or "").strip()
    if fmt == "reel" and _pkg_voice_pre and _pkg_voice_pre not in VOICE_ROTATION_IDS:
        notify(
            f"🛑 تم منع نشر الحزمة #{pkg_id}: الصوت «{_pkg_voice_pre}» مش من الأربعة المعتمدة "
            f"({', '.join(VOICE_ROTATION_IDS)}). أعد تجهيز الريل بصوت معتمد.",
            chat_id=chat_id or pkg.get("chat_id", ""), silent=False,
        )
        append_audit_log({"action": "publish_blocked_voice", "pkg_id": pkg_id, "voice": _pkg_voice_pre})
        return "blocked"
    # V4.49 (بند 11): الشغل المجدول بيتحقق من توقيت Africa/Cairo المحلي قبل النشر (الكرونات UTC بتزح ساعة في الصيف).
    if is_auto and not manual_approved and pkg.get("is_scheduled") and pkg.get("scheduled_slot"):
        # V4.67 (بند ١٠): نفس الحزمة/نفس السلوت = إعادة محاولة، بتتقبل حتى لو برّه النافذة.
        _same_slot_retry = any(get_retry_queue_entry(pkg_id, _pl) for _pl in ("ig", "fb", "tg"))
        slot_ok, slot_detail = is_cairo_slot_window_now(str(pkg.get("scheduled_slot")), same_slot_retry=_same_slot_retry)
        if not slot_ok:
            append_audit_log({"action": "publish_skipped_outside_local_slot", "pkg_id": pkg_id, "slot": pkg.get("scheduled_slot"), "detail": slot_detail})
            notify(
                f"⏰ الحزمة #{pkg_id} («{pkg.get('title','')}») ما اتنشرتش: إحنا برّه نافذة السلوت بتوقيت القاهرة ({slot_detail}). "
                f"هتتنشر في نافذتها المحلية الجاية أو بضغطة يدوية منك.",
                chat_id=chat_id or pkg.get("chat_id", ""), silent=True,
            )
            return "skipped_outside_local_slot"
    # V4.70: الكابشن النهائي بيتحدد في دالة واحدة (resolve_publish_caption) وبيمر على حاجز
    # سطور واجهة البوت قبل أي نداء نشر — المصدر الفعلي للتلوّث موثّق في core/caption_guard.py.
    caption = resolve_publish_caption(pkg_id, override_caption=override_caption, pkg=pkg)
    title = pkg.get("title") or caption.split("\n")[0][:100]

    if dry_run:
        print(f"[publisher] DRY_RUN: package #{pkg_id} '{title}' skipped (zero external calls).")
        return "dry_run"

    # الحفاظ الدائم على generated_content_hash الأصلي (ممنوع مسحه عند مراجعة أو تعديل الكابشن!)
    if not pkg.get("generated_content_hash"):
        pkg["generated_content_hash"] = str(pkg.get("content_version_hash") or compute_content_version_hash(pkg))
    gen_hash = str(pkg["generated_content_hash"])

    if manual_approved and not is_auto and pkg.get("review_warning_shown") is True:
        cur_hash = compute_content_version_hash(pkg, override_caption=caption)
        rev_hash = str(pkg.get("reviewed_content_hash") or pkg.get("content_version_hash") or cur_hash)
        if cur_hash == rev_hash:
            pkg["reviewed_content_hash"] = rev_hash
            pkg["content_version_hash"] = rev_hash
            pkg["content_modified_since_generation"] = (rev_hash != gen_hash)
            pkg["manual_approval"] = {
                "approved": True,
                "warning_shown": True,
                "generated_content_hash": gen_hash,
                "reviewed_content_hash": rev_hash,
                "content_version_hash": rev_hash,
                "approved_by": f"telegram:{chat_id or 'owner'}",
                "approved_at": int(time.time()),
            }
            save_package(pkg)
            append_audit_log({
                "action": "explicit_manual_approval",
                "pkg_id": pkg_id,
                "generated_content_hash": gen_hash,
                "reviewed_content_hash": rev_hash,
                "content_version_hash": rev_hash,
                "approved_by": pkg["manual_approval"]["approved_by"],
            })

    ver_ok, ver_reason, used_manual_app = evaluate_publish_verification_gate(pkg, effective_caption=caption)
    if not ver_ok:
        # V4.70: زرار واحد للموافقة على النسخة المعدلة — قبل كده كانت الحزمة بتتحجب ومفيش أي طريق للمالك.
        _approve_kb = {"inline_keyboard": [[
            {"text": "✅ أوافق على النسخة الحالية", "callback_data": f"approve_ver:{pkg_id}"},
            {"text": "🗑️ رفض", "callback_data": f"reject:{pkg_id}"},
        ]]}
        warn_res = notify(
            f"🛡️ تم إيقاف النشر للحزمة #{pkg_id} «{title}»:\n"
            f"السبب: {ver_reason}\n"
            f"لن يُنشر هذا المحتوى تلقائياً. راجعه وسجّل موافقة يدوية صريحة على نفس النسخة قبل إعادة النشر.\n"
            f"لو النسخة الحالية هي اللي عايزها: اضغط «✅ أوافق على النسخة الحالية» وبعدها زرار النشر.",
            reply_markup=_approve_kb,
            chat_id=chat_id,
            silent=False,
        )
        if isinstance(warn_res, dict) and warn_res.get("ok") is True:
            pkg["review_warning_shown"] = True
        reviewed_now = compute_content_version_hash(pkg, override_caption=caption)
        pkg["reviewed_content_hash"] = reviewed_now
        pkg["content_version_hash"] = reviewed_now
        pkg["content_modified_since_generation"] = (reviewed_now != gen_hash)
        save_package(pkg)
        try:
            activate_package_buttons(pkg)
        except Exception as btn_exc:
            log_warning("publisher", f"restore_review_buttons({pkg_id})", btn_exc)
        for blocked_platform in (("ig", "fb") if target == "both" else (target,)):
            if blocked_platform in ("ig", "fb", "tg"):
                clear_publish_retry(pkg_id, blocked_platform)
        append_audit_log({
            "action": "publish_blocked_unverified",
            "pkg_id": pkg_id,
            "generated_content_hash": gen_hash,
            "reviewed_content_hash": reviewed_now,
            "is_auto": bool(is_auto),
            "warning_delivered": bool(isinstance(warn_res, dict) and warn_res.get("ok") is True),
            "reason": ver_reason[:240],
        })
        return "blocked"
    if used_manual_app:
        append_audit_log({
            "action": "manual_approval_used",
            "pkg_id": pkg_id,
            "content_version_hash": pkg.get("manual_approval", {}).get("content_version_hash", ""),
        })

    if target in ("both", "ig", "fb", "tg"):
        if should_probe_server_clock_for_gap():
            probe_server_clock_once()
        # V4.78 (بند ١٢١): sprint mode — أثناء السباقت ريلز بس وبعدد محدد في اليوم،
        # والحارس هنا (مش في الـworkflow) عشان كل المسارات تخضع له ولو الـworkflow اشتغل مرتين.
        try:
            from core import sprint as _sprint
            _ok_sprint, _sprint_reason = _sprint.allow_publish(fmt)
        except Exception:  # noqa: BLE001
            _ok_sprint, _sprint_reason = True, "sprint_unavailable"
        if not _ok_sprint:
            append_audit_log({"action": "sprint_blocked", "pkg_id": pkg_id, "format": fmt,
                              "reason": _sprint_reason})
            print(f"SPRINT_BLOCKED: pkg={pkg_id} format={fmt} reason={_sprint_reason}", flush=True)
            return {"ok": False, "blocked": True, "reason": f"sprint_{_sprint_reason}"}
        ok_cap, cnt_24h = can_publish_within_daily_limit()
        if not ok_cap:
            cap_det = get_last_daily_limit_detail()
            cap_plats = ["fb"] if (target == "fb" or fmt == "text_post") else (["tg"] if target == "tg" else (["ig"] if target == "ig" else ["ig", "fb"]))
            if cap_det.get("blocked_by_clock_guard"):
                append_audit_log({
                    "action": "clock_guard_blocked",
                    "pkg_id": pkg_id,
                    "count": cnt_24h,
                    "wall_count": int(cap_det.get("wall_count") or 0),
                    "jump_hours": float(cap_det.get("jump_hours") or 0.0),
                    "source": str(cap_det.get("source") or ""),
                    "reason": str(cap_det.get("reason") or ""),
                })
                cg_det = f"{cap_det.get('reason') or 'فجوة/قفزة في الساعة'} (العدّ المحسوب: {cnt_24h}/{MAX_DAILY_POSTS}) | أو قسرياً: python main.py --mode resume --force"
                notify(
                    _format_non_success_publish_summary(
                        pkg_id, cap_plats, "clock_guard_blocked", "clock_guard_blocked", detail_text=cg_det,
                    ),
                    chat_id=chat_id,
                    silent=False,
                )
                return "capped"
            notify(
                _format_non_success_publish_summary(
                    pkg_id,
                    cap_plats,
                    "capped",
                    "daily_cap_reached",
                    detail_text=f"وصلت إلى {cnt_24h}/{MAX_DAILY_POSTS} منشوراً خلال آخر 24 ساعة.",
                ),
                chat_id=chat_id,
            )
            return "capped"

    do_ig = (target in ("both", "ig")) and fmt != "text_post"
    do_fb = target in ("both", "fb")
    do_tg = target == "tg"
    # V4.45 (بند 2): حدود إنستجرام قبل النشر — فوق العتبة: تأجيل للدورة الجاية (مش فشل).
    # لو الفحص نفسه فشل -> defer=False والنشر يكمل عادي.
    ig_quota_defer = {"defer": False, "reason": "", "details": {}}
    if do_ig:
        ig_quota_defer = _maybe_defer_ig_for_quota(pkg_id, pkg, fmt, target, chat_id)
        if ig_quota_defer.get("defer"):
            do_ig = False
            if not do_fb:
                try:
                    activate_package_buttons(pkg)
                except Exception as btn_q_exc:
                    log_warning("publisher", f"restore_buttons_ig_quota({pkg_id})", btn_q_exc)
                return "deferred_ig_quota"
    if (do_ig or do_fb or do_tg) and not initialize_published_history_if_empty(_verify_empty_idem_for_first_publish):
        notify(f"⚠️ الحزمة #{pkg_id}: لا يمكن إثبات إن سجل النشر جديد وفارغ. مفيش إرسال قبل توفر فحص مخزن الحجز.",
               chat_id=chat_id or pkg.get("chat_id", ""), silent=False)
        return "uncertain"

    # حارس عدم تكرار نفس الراوي في ريلين متتاليين على كل منصة مطلوبة (بما فيها قناة تليجرام — V4.17):
    # نراجع آخر ريل اتنشر فعلياً على كل منصة مطلوبة بطابع نشرها المستقل (وليس آخر ريل اتجهّز)؛
    # ولا نمنع أبداً إعادة محاولة منصة أخرى لحزمة سبق نجاحها على المنصة الأولى!
    pkg_voice = str(pkg.get("voice_name") or "").strip()
    if fmt == "reel" and pkg_voice in VOICE_ROTATION_IDS:
        voice_conflicts: list[str] = []
        plats_to_check: list[str] = []
        if do_ig:
            ig_alr, _ = is_already_published_on_platform(pkg_id, "ig")
            if not ig_alr and not pkg.get("ig_media_id"):
                plats_to_check.append("ig")
        if do_fb:
            fb_alr, _ = is_already_published_on_platform(pkg_id, "fb")
            if not fb_alr and not pkg.get("fb_post_id"):
                plats_to_check.append("fb")
        if do_tg and not pkg.get("tg_channel_posted"):
            plats_to_check.append("tg")

        ar_plat_names = {"ig": "إنستجرام", "fb": "فيسبوك", "tg": "قناة تليجرام"}
        # V4.63 (بند ٥ج): لو الأصوات الصالحة صوت واحد بس (باقي الأصوات فاشلة/موقوفة)،
        # قاعدة «مفيش نفس الراوي في ريلين متتاليين» مستحيلة التنفيذ وبتقفل النشر للأبد.
        try:
            _eligible_n = len(get_eligible_voice_candidates())
        except Exception:
            _eligible_n = -1
        if _eligible_n == 1:
            append_audit_log({
                "action": "same_voice_rule_skipped_single_voice",
                "pkg_id": pkg_id,
                "voice": pkg_voice,
                "eligible_voices": _eligible_n,
            })
            plats_to_check = []
        for chk_plat in plats_to_check:
            last_pub = get_last_published_reel_voice_for_platform(chk_plat)
            last_v = str(last_pub.get("voice") or "").strip()
            last_pid = str(last_pub.get("pkg_id") or "").strip()
            if last_v == pkg_voice and last_pid != pkg_id:
                ar_p = ar_plat_names.get(chk_plat, chk_plat)
                voice_conflicts.append(
                    f"{ar_p}: آخر ريل منشور فعلياً (#{last_pid or '?'}) استخدم نفس الراوي {format_voice_label_ar(pkg_voice)}"
                )

        if voice_conflicts:
            reason_voice = (
                f"تم تأجيل نشر الريل #{pkg_id} «{title}» لمنع تكرار نفس الراوي في ريلين متتاليين (لم يُغيَّر الصوت بعد الموافقة):\n"
                + "\n".join(f"• {c}" for c in voice_conflicts)
                + "\n• انشر ريلًا براوٍ آخر أولاً ثم أعد النشر، أو جهّز نسخة جديدة بصوت مختلف وموافقة جديدة."
            )
            pkg["review_status"] = "deferred_same_voice"
            pkg["deferred_same_voice_reason"] = " | ".join(voice_conflicts)
            save_package(pkg)
            try:
                activate_package_buttons(pkg)
            except Exception as btn_exc:
                log_warning("publisher", f"restore_buttons_same_voice({pkg_id})", btn_exc)
            notify(f"⏸️ {reason_voice}", chat_id=chat_id, silent=False)
            append_audit_log({
                "action": "publish_deferred_same_voice",
                "pkg_id": pkg_id,
                "target": target,
                "voice_name": pkg_voice,
                "conflicts": voice_conflicts,
            })
            return "deferred_same_voice"

    # V4.42 (بند 1): إشعار «بدأ النشر الآن» — مرة واحدة لكل تشغيل، ويُطلق فقط لحظة أول إرسال فعلي لمزوّد.
    start_notice = {"sent": False}

    def _platform_publish_done(plat: str) -> bool:
        if plat == "ig" and str(pkg.get("ig_media_id") or "").strip():
            return True
        if plat == "fb" and str(pkg.get("fb_post_id") or "").strip():
            return True
        if plat == "tg" and pkg.get("tg_channel_posted") is True and _extract_valid_tg_media_id(pkg.get("tg_message_id")):
            return True
        try:
            return bool(is_already_published_on_platform(pkg_id, plat)[0])
        except Exception:
            return False

    def _notify_start_once(fired_platform: str = ""):
        if start_notice["sent"]:
            return
        planned = [p for p, flag in (("ig", do_ig), ("fb", do_fb), ("tg", do_tg)) if flag and not _platform_publish_done(p)]
        if fired_platform and fired_platform not in planned:
            planned.append(fired_platform)
        if not planned:
            return
        start_notice["sent"] = True
        notify_publish_started(pkg, planned, chat_id=chat_id or str(pkg.get("chat_id") or ""))

    def _restore_preview_markup(cur_pkg: dict):
        c_id = chat_id or cur_pkg.get("chat_id", "")
        m_id = message_id or str(cur_pkg.get("control_message_id") or "")
        if c_id and m_id:
            kb_rest = build_publish_keyboard(
                fmt,
                pkg_id,
                already_published=cur_pkg.get("published_state", ""),
                platform_statuses=cur_pkg.get("platform_statuses"),
                tg_crosspost_status=str(cur_pkg.get("tg_crosspost_status") or ""),
            )
            safe_edit_reply_markup(c_id, m_id, kb_rest, context=f"restore_preview_markup({pkg_id})", tg_call_fn=tg_call)

    def _resolve_existing_platform_ts(plat_key: str, cur_ts: int = 0, *, allow_fallback_now: bool = True) -> int:
        if int(cur_ts or 0) > 0:
            return int(cur_ts)
        ts_field = {"ig": "ig_published_at", "fb": "fb_published_at", "tg": "tg_published_at"}[plat_key]
        if int(pkg.get(ts_field) or 0) > 0:
            return int(pkg[ts_field])
        # P3 #10: أولوية prior_ts الخاص بقفل هذه المنصة قبل published.json (حتى لا يُسحب طابع IG إلى FB في الاسترجاع الجزئي!)
        lk_info = get_publish_inflight_locks(strict=True).get(f"{pkg_id}:{plat_key}")
        if isinstance(lk_info, dict):
            prior_t = int(lk_info.get("prior_ts") or 0)
            if prior_t > 0:
                return prior_t
            if lk_info.get("ts_unknown") or lk_info.get("prior_ts_unknown"):
                return 0
        hist_row_pub_ts = 0
        try:
            for item_h in load_published_history():
                if str(item_h.get("pkg_id") or "") == pkg_id:
                    t_plat_h = int(item_h.get(ts_field) or 0)
                    if t_plat_h > 0:
                        return t_plat_h
                    hist_row_pub_ts = int(item_h.get("published_at") or 0)
                    break
        except Exception:
            pass
        if hist_row_pub_ts > 0:
            return hist_row_pub_ts
        if isinstance(lk_info, dict):
            lk_t = int(lk_info.get("ts") or 0)
            if lk_t > 0:
                return lk_t
        return int(time.time()) if allow_fallback_now else 0

    def _sync_tg_published_state(cur_pkg: dict, tg_mid_val: str, tg_ts_val: int) -> str:
        # V4.35 (بند 4): لا كتابة لأي معرّف نصي وهمي ("tg_sent" / "tg_channel_posted")؛
        # إما message_id حقيقي أو فراغ صريح مع uncertain!
        clean_tg_mid = _extract_valid_tg_media_id(tg_mid_val) or _extract_valid_tg_media_id(cur_pkg.get("tg_message_id"))
        if not clean_tg_mid:
            rsn_empty = f"محاولة مزامنة حالة قناة تليجرام للحزمة #{pkg_id} بدون message_id حقيقي — قفل الحالة كـ uncertain."
            log_warning("publisher", "tg_sync_missing_message_id", rsn_empty)
            complete_publish_lock(
                pkg_id, "tg", success=False, uncertain=True, reason=rsn_empty, reason_code="tg_missing_message_id",
            )
            return ""
        upd_tg = update_package_publish_state_atomic(
            pkg_id,
            tg_channel_posted=True,
            tg_message_id=clean_tg_mid,
            tg_published_at=tg_ts_val,
            tg_crosspost_status="",
            tg_crosspost_deferred_reason="",
            compute_statuses_fn=compute_package_platform_statuses,
            fallback_pkg=cur_pkg,
        )
        cur_pkg.clear()
        cur_pkg.update(upd_tg)
        final_tg_mid = str(cur_pkg.get("tg_message_id") or clean_tg_mid)
        if fmt == "reel" and pkg_voice in VOICE_ROTATION_IDS and int(tg_ts_val or 0) > 0:
            record_published_reel_voice("tg", pkg_voice, pkg_id, final_tg_mid, published_at=tg_ts_val)
        record_idea_status(pkg_id, title=title, core_concept=cur_pkg.get("core_concept", ""), pillar=cur_pkg.get("pillar", ""), fmt=fmt, status="published")
        record_published_item({
            "pkg_id": pkg_id,
            "published_at": tg_ts_val,
            "published_hour_utc": now_utc().hour,
            "scheduled_slot": cur_pkg.get("scheduled_slot", ""),
            "format": fmt,
            "voice_name": pkg_voice,
            "title": title,
            "core_concept": cur_pkg.get("core_concept", ""),
            "source_reference": cur_pkg.get("source_reference", ""),
            "tg_channel_posted": True,
            "tg_message_id": final_tg_mid,
            "tg_published_at": tg_ts_val,
            "master_gdrive_id": str(cur_pkg.get("master_gdrive_id") or ""),
        })
        if fmt == "reel" and int(cur_pkg.get("episode_number") or 0) > 0:
            advance_series_state(int(cur_pkg["episode_number"]), title=title, closing_question=cur_pkg.get("closing_question", ""), pkg_id=pkg_id)
        return final_tg_mid

    idem_summary_notes: list[str] = []

    def _with_idem_notes(msg: str) -> str:
        if not idem_summary_notes:
            return msg
        return msg + "\n" + "\n".join(idem_summary_notes)

    tg_exception: TelegramChannelPublishException | None = None

    def _raise_tg_exception_if_requested():
        if tg_exception is not None and propagate_tg_exception:
            raise tg_exception

    def _sweep_tg_after_success():
        try:
            recover_post_error_unverified_locks("tg", chat_id=chat_id, summary_notes=idem_summary_notes)
        except Exception as exc:
            log_warning("publisher", "post_error_recovery_sweep(tg)", exc)

    def _attempt_tg_channel_publish(cur_pkg: dict) -> tuple[str, str]:
        nonlocal tg_exception
        # V4.36 (بند 4): أي معرّف تليجرام مخزّن غير رقمي (مثل "album-ok") أو tg_channel_posted بلا رقم موجب صالح يُقفل كـ uncertain!
        raw_saved_tg_mid = str(cur_pkg.get("tg_message_id") or "").strip()
        if (raw_saved_tg_mid and not _extract_valid_tg_media_id(raw_saved_tg_mid)) or (
            cur_pkg.get("tg_channel_posted") is True and not _extract_valid_tg_media_id(raw_saved_tg_mid)
        ):
            rsn_inv_mid = f"معرّف رسالة تليجرام المخزّن غير صالح ({raw_saved_tg_mid!r}) — تم إيقاف الإرسال وقفله كـ uncertain."
            log_warning("publisher", "tg_invalid_stored_message_id", rsn_inv_mid)
            complete_publish_lock(
                pkg_id, "tg", success=False, uncertain=True, reason=rsn_inv_mid, reason_code="tg_invalid_message_id",
            )
            return "uncertain", rsn_inv_mid

        alr_tg, prev_tg_id = is_already_published_on_platform(pkg_id, "tg")
        if alr_tg:
            eff_tg_ts = _resolve_existing_platform_ts("tg")
            final_id = _sync_tg_published_state(cur_pkg, prev_tg_id, eff_tg_ts)
            if final_id:
                return "skipped_idempotent", final_id

        tg_fids = list(cur_pkg.get("file_ids") or [])
        tg_album_fp = _compute_tg_album_fingerprint(tg_fids, caption) if fmt == "carousel" else ""
        if tg_album_fp and not cur_pkg.get("tg_album_fingerprint"):
            cur_pkg["tg_album_fingerprint"] = tg_album_fp
            try:
                save_package(cur_pkg)
            except Exception:
                pass

        locked_tg, tok_or_msg, prior_crash = acquire_publish_lock(pkg_id, "tg")
        if not locked_tg:
            if "غير مؤكدة" in tok_or_msg:
                # V4.36 (بند 1 & بند 3): استعادة idem_commit_failed أو tg_prior_crash_unverified عبر idem_get ثم سجل الـwebhook (/tg/recent)!
                lk_tg_u = get_publish_inflight_locks().get(f"{pkg_id}:tg") or {}
                lk_tg_rc = str(lk_tg_u.get("reason_code") or "").strip()
                if lk_tg_u.get("status") == "uncertain" and lk_tg_rc in _RECOVERABLE_SEND_LOCKS["tg"]:
                    tg_u_ts = int(lk_tg_u.get("prior_ts") or lk_tg_u.get("ts") or 0)
                    if _get_idem_store_config()[0]:
                        try:
                            g_tg_u = idem_get(pkg_id, platform="tg")
                        except Exception:
                            g_tg_u = {"ok": False}
                        if g_tg_u.get("ok") and str(g_tg_u.get("status") or "").strip().lower() == "published":
                            g_tg_mid = _extract_valid_tg_media_id(g_tg_u.get("media_id"))
                            if g_tg_mid:
                                resolve_uncertain_publish_lock(pkg_id, "tg", verified_published=True, media_id=g_tg_mid, verified_by="idem_get_recovery", ts=tg_u_ts)
                                final_id = _sync_tg_published_state(cur_pkg, g_tg_mid, tg_u_ts or _resolve_existing_platform_ts("tg"))
                                append_audit_log({"action": "duplicate_recovered_after_commit_failure", "pkg_id": pkg_id, "platform": "tg", "media_id": final_id, "via": "idem_get"})
                                return "skipped_idempotent", final_id
                    if TELEGRAM_CHANNEL_ID:
                        previous_caption = lk_tg_u.get("recovery_caption", caption)
                        previous_fp = _compute_tg_album_fingerprint(tg_fids, previous_caption) if fmt == "carousel" else ""
                        tg_u_st, tg_u_mid = _verify_recent_tg_channel_duplicate(
                            pkg_id, previous_caption, media_format=fmt, album_fingerprint=previous_fp, file_ids=tg_fids,
                            attempt_ts=(tg_u_ts or int(cur_pkg.get("tg_published_at") or cur_pkg.get("published_at") or 0)),
                        )
                        if tg_u_st == "found" and tg_u_mid:
                            if _get_idem_store_config()[0]:
                                try:
                                    idem_commit(pkg_id, tg_u_mid, "tg")
                                except Exception:
                                    pass
                            resolve_uncertain_publish_lock(pkg_id, "tg", verified_published=True, media_id=tg_u_mid, verified_by="secondary_dedup_recovery", ts=tg_u_ts)
                            final_id = _sync_tg_published_state(cur_pkg, tg_u_mid, tg_u_ts or _resolve_existing_platform_ts("tg"))
                            append_audit_log({"action": "duplicate_recovered_after_commit_failure", "pkg_id": pkg_id, "platform": "tg", "media_id": final_id, "via": "tg_ledger_recent"})
                            return "skipped_idempotent", final_id
                return "uncertain", tok_or_msg
            if "طابع مستقبلي" in tok_or_msg:
                return "failed", tok_or_msg
            if "مسبقاً" in tok_or_msg:
                lk_tg = get_publish_inflight_locks(strict=True).get(f"{pkg_id}:tg") or {}
                rec_mid = _extract_valid_tg_media_id(lk_tg.get("media_id")) or _extract_valid_tg_media_id(cur_pkg.get("tg_message_id"))
                if rec_mid:
                    eff_tg_ts = _resolve_existing_platform_ts("tg")
                    final_id = _sync_tg_published_state(cur_pkg, rec_mid, eff_tg_ts)
                    if final_id:
                        return "skipped_idempotent", final_id
            return "in_progress", tok_or_msg

        if prior_crash:
            lk_tg_pc = get_publish_inflight_locks().get(f"{pkg_id}:tg") or {}
            tg_prior_ts = int(lk_tg_pc.get("prior_ts") or 0)
            if TELEGRAM_CHANNEL_ID:
                pc_st, pc_mid = _verify_recent_tg_channel_duplicate(
                    pkg_id, caption, media_format=fmt, album_fingerprint=tg_album_fp, file_ids=tg_fids, attempt_ts=(tg_prior_ts or int(cur_pkg.get("tg_published_at") or cur_pkg.get("published_at") or 0)),
                )
                if pc_st == "found" and pc_mid:
                    if _get_idem_store_config()[0]:
                        try:
                            idem_commit(pkg_id, pc_mid, "tg")
                        except Exception:
                            pass
                    complete_publish_lock(pkg_id, "tg", success=True, media_id=pc_mid, owner_id=tok_or_msg, ts=tg_prior_ts)
                    final_id = _sync_tg_published_state(cur_pkg, pc_mid, tg_prior_ts or _resolve_existing_platform_ts("tg"))
                    append_audit_log({"action": "duplicate_recovered_after_prior_crash", "pkg_id": pkg_id, "platform": "tg", "media_id": final_id})
                    return "skipped_idempotent", final_id
            rsn_crash = "توقّف تشغيل سابق أثناء إرسال قناة تليجرام قبل حفظ النتيجة — تم منع الإرسال المكرر لحين التحقق."
            complete_publish_lock(
                pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=rsn_crash, reason_code="tg_prior_crash_unverified", ts=tg_prior_ts,
            )
            return "uncertain", rsn_crash

        # V4.36: المرساة الخارجية (IdemDO) + سجل الـwebhook (/tg/recent) هما الحماية الأساسية لقناة تليجرام
        tg_idem_active = False
        tg_stale_inflight = False
        tg_migrated_uncertain = False
        try:
            tg_clm = idem_claim(pkg_id, fmt or "tg", platform="tg")
        except Exception as tg_clm_exc:
            tg_clm = {
                "ok": False,
                "reason": "network_error",
                "detail": f"{type(tg_clm_exc).__name__}: {redact_secrets(str(tg_clm_exc))[:140]}",
            }
        if tg_clm.get("ok"):
            tg_idem_active = True
            clm_ok = bool(tg_clm.get("claimed"))
            clm_st = str(tg_clm.get("status") or "").strip().lower()
            clm_mid = _extract_valid_tg_media_id(tg_clm.get("media_id"))
            clm_ts = int(tg_clm.get("ts") or 0)
            if not clm_ok and clm_st == "published" and clm_mid:
                complete_publish_lock(pkg_id, "tg", success=True, media_id=clm_mid, owner_id=tok_or_msg)
                eff_tg_ts = _resolve_existing_platform_ts("tg")
                final_id = _sync_tg_published_state(cur_pkg, clm_mid, eff_tg_ts)
                append_audit_log({
                    "action": "duplicate_prevented_by_idem_store",
                    "pkg_id": pkg_id,
                    "platform": "tg",
                    "media_id": final_id,
                })
                return "skipped_idempotent", final_id
            if not clm_ok and clm_st == "inflight":
                # V4.36 (D4): على runner جديد (بلا قفل محلي) نتحقق من سجل الـwebhook (/tg/recent) قبل قفل 30 دقيقة
                if TELEGRAM_CHANNEL_ID:
                    tg_inf_st, tg_inf_mid = _verify_recent_tg_channel_duplicate(
                        pkg_id, caption, media_format=fmt, album_fingerprint=tg_album_fp, file_ids=tg_fids, attempt_ts=(clm_ts or int(cur_pkg.get("tg_published_at") or cur_pkg.get("published_at") or 0)),
                    )
                    if tg_inf_st == "found" and tg_inf_mid:
                        try:
                            idem_commit(pkg_id, tg_inf_mid, "tg")
                        except Exception:
                            pass
                        complete_publish_lock(pkg_id, "tg", success=True, media_id=tg_inf_mid, owner_id=tok_or_msg)
                        eff_tg_ts = _resolve_existing_platform_ts("tg")
                        final_id = _sync_tg_published_state(cur_pkg, tg_inf_mid, eff_tg_ts)
                        append_audit_log({"action": "duplicate_recovered_after_commit_failure", "pkg_id": pkg_id, "platform": "tg", "media_id": final_id, "via": "tg_ledger_recent"})
                        return "skipped_idempotent", final_id

                age_tg = max(0, int(tg_clm.get("age_sec") or 0))
                complete_publish_lock(pkg_id, "tg", success=False, owner_id=tok_or_msg)
                append_audit_log({
                    "action": "inflight_elsewhere",
                    "pkg_id": pkg_id,
                    "platform": "tg",
                    "inflight_ts": clm_ts,
                    "age_sec": age_tg,
                })
                return "inflight_elsewhere", f"قيد الإرسال حالياً على مشغّل آخر (inflight_elsewhere, age={age_tg}s)"
            if not clm_ok and clm_st == "uncertain":
                tg_migrated_uncertain = True
            elif clm_ok and bool(tg_clm.get("stale_reclaimed")):
                tg_stale_inflight = True
        else:
            _record_idem_store_issue(tg_clm, pkg_id, "tg", idem_summary_notes)

        if tg_stale_inflight or tg_migrated_uncertain:
            tg_att_ts = int(cur_pkg.get("tg_published_at") or cur_pkg.get("published_at") or tg_clm.get("ts") or 0)
            tg_pre_st, tg_pre_mid = _verify_recent_tg_channel_duplicate(
                pkg_id, caption, media_format=fmt, album_fingerprint=tg_album_fp, file_ids=tg_fids, attempt_ts=tg_att_ts,
            )
            if tg_pre_st == "found" and tg_pre_mid:
                idem_commit(pkg_id, tg_pre_mid, "tg")
                complete_publish_lock(pkg_id, "tg", success=True, media_id=tg_pre_mid, owner_id=tok_or_msg)
                eff_tg_ts = _resolve_existing_platform_ts("tg")
                final_id = _sync_tg_published_state(cur_pkg, tg_pre_mid, eff_tg_ts)
                return "skipped_idempotent", final_id
            if tg_stale_inflight or tg_pre_st != "not_found":
                # V4.36 (بند 1): عند stale_inflight لقناة تليجرام أي نتيجة غير found = uncertain؛ وعند migrated_uncertain أي نتيجة غير not_found = uncertain
                rsn_tgu = f"حالة inflight/uncertain لقناة تليجرام وتعذر العثور على تأكيد في سجل الـwebhook ({tg_pre_st}: {tg_pre_mid}) — تم إيقاف الإرسال."
                complete_publish_lock(
                    pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=rsn_tgu, reason_code="tg_stale_inflight_unverified",
                )
                return "uncertain", rsn_tgu
        elif not tg_idem_active:
            if tg_clm.get("reason") == "not_configured" and not _is_idem_unconfigured_allowed():
                rsn_tg_nc = (
                    "مخزن Idempotency غير مضبوط (IDEM_URL) لقناة تليجرام "
                    "— تم إيقاف الإرسال منعاً للتكرار (فعّل IDEM_ALLOW_UNCONFIGURED=1 للتشغيل المحلي فقط)."
                )
                complete_publish_lock(
                    pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=rsn_tg_nc, reason_code="store_unavailable_unverified",
                )
                return "uncertain", rsn_tg_nc
            if TELEGRAM_CHANNEL_ID:
                tg_att_ts = int(cur_pkg.get("tg_published_at") or cur_pkg.get("published_at") or 0)
                tg_pre_st, tg_pre_mid = _verify_recent_tg_channel_duplicate(
                    pkg_id, caption, media_format=fmt, album_fingerprint=tg_album_fp, file_ids=tg_fids, attempt_ts=tg_att_ts,
                )
            else:
                tg_pre_st, tg_pre_mid = "not_found", ""
            if tg_pre_st == "found" and tg_pre_mid:
                complete_publish_lock(pkg_id, "tg", success=True, media_id=tg_pre_mid, owner_id=tok_or_msg)
                eff_tg_ts = _resolve_existing_platform_ts("tg")
                final_id = _sync_tg_published_state(cur_pkg, tg_pre_mid, eff_tg_ts)
                append_audit_log({
                    "action": "duplicate_prevented_after_push_failure",
                    "pkg_id": pkg_id,
                    "platform": "tg",
                    "media_id": final_id,
                })
                return "skipped_idempotent", final_id
            if tg_pre_st != "not_found":
                rsn_tg_unver = f"مخزن Idempotency غير متاح وتعذّر الوصول لسجل قناة تليجرام ({tg_pre_mid}) — تم إيقاف الإرسال منعاً للتكرار."
                complete_publish_lock(
                    pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=rsn_tg_unver, reason_code="store_unavailable_unverified",
                )
                return "uncertain", rsn_tg_unver

        _fire_start_notice("tg")
        try:
            ok_c, res_c = publish_to_telegram_channel(cur_pkg, caption)
        except Exception as tg_exc:
            rsn_exc = f"{type(tg_exc).__name__}: {redact_secrets(str(tg_exc))[:140]}"
            complete_publish_lock(
                pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=rsn_exc,
                reason_code="publish_exception_unverified", recovery_caption=caption,
            )
            append_audit_log({"action": "warning", "severity": "HIGH", "component": "publisher",
                              "context": "publish_package_unexpected_exception", "pkg_id": pkg_id,
                              "target": "tg", "error": rsn_exc})
            tg_exception = TelegramChannelPublishException(rsn_exc)
            try:
                delivered = notify(f"🚨 استثناء غير متوقع أثناء نشر الحزمة #{pkg_id} (TG): {rsn_exc}\n"
                                   "تم حفظ القفل، وهيتراجع سجل القناة تلقائياً قبل أي قرار.",
                                   chat_id=chat_id or cur_pkg.get("chat_id", ""), silent=False)
                tg_exception.hekayax_notified = isinstance(delivered, dict) and delivered.get("ok") is True
            except Exception as alert_exc:
                log_warning("publisher", "tg_publish_exception_notify", alert_exc)
            return "uncertain", rsn_exc

        if ok_c:
            tg_mid_str = _extract_valid_tg_media_id(res_c)
            if not tg_mid_str:
                rsn_no_mid = f"أُرسل المنشور لقناة تليجرام لكن لم يرجع message_id رقمي صالح ({res_c!r}) — تم قفل الحالة كـ unverified منعاً للتكرار."
                log_warning("publisher", "tg_channel_missing_message_id", rsn_no_mid)
                complete_publish_lock(
                    pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=rsn_no_mid, reason_code="tg_missing_message_id", recovery_caption=caption,
                )
                return "uncertain", rsn_no_mid
            if tg_idem_active:
                try:
                    cm_tg = idem_commit(pkg_id, tg_mid_str, "tg")
                except Exception as cm_tg_exc:
                    cm_tg = {"ok": False, "reason": "network_error", "detail": str(cm_tg_exc)[:140]}
                if not cm_tg.get("ok"):
                    cm_tg_err = _record_idem_commit_failure_high(cm_tg, pkg_id, "tg", tg_mid_str, idem_summary_notes)
                    complete_publish_lock(
                        pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=cm_tg_err, reason_code="idem_commit_failed",
                    )
                    return "uncertain", cm_tg_err
            complete_publish_lock(pkg_id, "tg", success=True, media_id=tg_mid_str, owner_id=tok_or_msg)
            tg_pub_ts = int(time.time())
            final_id = _sync_tg_published_state(cur_pkg, tg_mid_str, tg_pub_ts)
            return "published", final_id

        # V4.36 (بند 5): تحقق ثانوي من سجل القناة قبل مسح المرساتين عند فشل الإرسال
        if TELEGRAM_CHANNEL_ID:
            tg_err_st, tg_err_mid = _verify_recent_tg_channel_duplicate(
                pkg_id, caption, media_format=fmt, album_fingerprint=tg_album_fp, file_ids=tg_fids,
                attempt_ts=int(cur_pkg.get("tg_published_at") or cur_pkg.get("published_at") or 0),
            )
            if tg_err_st == "found" and tg_err_mid:
                if tg_idem_active:
                    try:
                        idem_commit(pkg_id, tg_err_mid, "tg")
                    except Exception:
                        pass
                complete_publish_lock(pkg_id, "tg", success=True, media_id=tg_err_mid, owner_id=tok_or_msg)
                eff_tg_ts = _resolve_existing_platform_ts("tg")
                final_id = _sync_tg_published_state(cur_pkg, tg_err_mid, eff_tg_ts)
                append_audit_log({"action": "duplicate_recovered_after_error_response", "pkg_id": pkg_id, "platform": "tg", "media_id": final_id})
                return "skipped_idempotent", final_id
            retry_after = getattr(res_c, "retry_after", 0)
            if tg_err_st != "not_found" or isinstance(res_c, _TelegramUnknownResponse) or retry_after:
                # An empty (or delayed) webhook ledger never authorizes a second send.
                # A structured rate-limit rejection is distinct: retry only after its delay and a healthy recheck.
                rsn_tg_pe = f"إرسال قناة تليجرام يحتاج تحققاً ({tg_err_st}: {tg_err_mid}) — القفل محفوظ حتى الحسم."
                complete_publish_lock(
                    pkg_id, "tg", success=False, owner_id=tok_or_msg, uncertain=True, reason=rsn_tg_pe,
                    reason_code="post_error_unverified", recovery_caption=caption,
                    retry_not_before=int(time.time()) + retry_after if retry_after else 0,
                )
                return "uncertain", rsn_tg_pe

        if tg_idem_active:
            idem_clear(pkg_id, platform="tg")
        complete_publish_lock(pkg_id, "tg", success=False, owner_id=tok_or_msg)
        return "failed", str(res_c)

    if do_tg:
        _set_start_notifier(_notify_start_once)
        try:
            tg_outcome, tg_detail = _attempt_tg_channel_publish(pkg)
        finally:
            _clear_start_notifier()
        if tg_outcome == "uncertain":
            pkg = update_package_publish_state_atomic(
                pkg_id,
                tg_crosspost_status="uncertain",
                tg_crosspost_deferred_reason=f"النتيجة غير مؤكدة: {tg_detail}",
                compute_statuses_fn=compute_package_platform_statuses,
                fallback_pkg=pkg,
            )
            log_warning("publisher", f"tg_manual_publish(#{pkg_id})", f"uncertain: {tg_detail}")
        elif tg_outcome in ("in_progress", "inflight_elsewhere"):
            pkg = update_package_publish_state_atomic(
                pkg_id,
                tg_crosspost_status="in_progress",
                tg_crosspost_deferred_reason=f"جاري إرسال القناة بالفعل: {tg_detail}",
                compute_statuses_fn=compute_package_platform_statuses,
                fallback_pkg=pkg,
            )
            log_warning("publisher", f"tg_manual_publish(#{pkg_id})", f"{tg_outcome}: {tg_detail}")
        elif tg_outcome not in ("published", "skipped_idempotent"):
            pkg = update_package_publish_state_atomic(
                pkg_id,
                tg_crosspost_status="failed",
                tg_crosspost_deferred_reason=f"فشل إرسال القناة: {tg_detail} — لن يُعاد تلقائياً — اضغط زر قناة تليجرام",
                compute_statuses_fn=compute_package_platform_statuses,
                fallback_pkg=pkg,
            )
            log_warning("publisher", f"tg_manual_publish(#{pkg_id})", tg_detail)
        _restore_preview_markup(pkg)
        _raise_tg_exception_if_requested()
        if tg_outcome in ("published", "skipped_idempotent"):
            clear_publish_retry(pkg_id, "tg")
            _sweep_tg_after_success()
        if tg_outcome == "published":
            notify(_with_idem_notes(f"📣 قناة تليجرام: ✅ تم الإرسال (ID: {tg_detail})"), chat_id=chat_id, silent=True)
        elif tg_outcome == "skipped_idempotent":
            notify(_with_idem_notes(f"📣 قناة تليجرام: ✅ منشور مسبقاً — تم منع التكرار (ID: {tg_detail})"), chat_id=chat_id, silent=True)
        elif tg_exception is None or not getattr(tg_exception, "hekayax_notified", False):
            lk_tg_fin = get_publish_inflight_locks().get(f"{pkg_id}:tg") or {}
            tg_fin_rc = str(lk_tg_fin.get("reason_code") or "").strip()
            if not tg_fin_rc:
                if "طابع مستقبلي" in str(tg_detail):
                    tg_fin_rc = "lock_clock_invalid"
                elif tg_outcome in ("inflight_elsewhere", "in_progress"):
                    tg_fin_rc = tg_outcome
                elif tg_outcome == "uncertain":
                    tg_fin_rc = "provider_response_uncertain"
                else:
                    tg_fin_rc = "publish_failed"
            notify(
                _with_idem_notes(
                    _format_non_success_publish_summary(
                        pkg_id, ["tg"], tg_outcome, tg_fin_rc, detail_text=str(tg_detail or ""),
                    )
                ),
                chat_id=chat_id,
                silent=False,
            )
        return tg_outcome

    work_dir = Path(f"build_pub_{uuid.uuid4().hex[:6]}")
    work_dir.mkdir(parents=True, exist_ok=True)
    succeeded: list[str] = []
    skipped_notes: list[str] = []
    errors: list[str] = []
    error_kinds: dict[str, str] = {}
    attempted_outcomes: dict[str, dict] = {}
    ig_id = pkg.get("ig_media_id", "")
    fb_id = pkg.get("fb_post_id", "")
    ig_pub_ts = int(pkg.get("ig_published_at") or 0)
    fb_pub_ts = int(pkg.get("fb_published_at") or 0)
    ig_att_ts = int(pkg.get("ig_published_at") or pkg.get("published_at") or pkg.get("attempt_ts") or 0)
    fb_att_ts = int(pkg.get("fb_published_at") or pkg.get("published_at") or pkg.get("attempt_ts") or 0)

    _set_start_notifier(_notify_start_once)
    try:
        file_ids = pkg.get("file_ids") or []

        if fmt == "reel":
            local_mp4 = work_dir / "reel_master.mp4"
            master_src_label = ""
            if local_master_video and local_master_video.exists():
                local_mp4 = local_master_video
                master_src_label = "الماستر المحلي الكامل"
            elif pkg.get("master_gdrive_id") and is_gdrive_configured():
                download_master_from_gdrive(pkg["master_gdrive_id"], local_mp4)
                master_src_label = "الماستر الكامل من Google Drive"
            elif pkg.get("master_storage") == "github_release" and pkg.get("master_url"):
                # V4.72 (بند ٣): الماستر على GitHub Releases — بننزّله بدل ما نعتبر الفشل حاجز نشر.
                try:
                    _gh_dl = download_master_from_github_release(str(pkg["master_url"]), local_mp4)
                    master_src_label = "الماستر الكامل من GitHub Releases"
                    if not _gh_dl:
                        raise RuntimeError("تنزيل الماستر من GitHub Releases فشل")
                except Exception as _gh_exc:  # noqa: BLE001
                    log_warning("publisher", "github_master_download_failed", _gh_exc)
                    master_src_label = ""
            elif pkg.get("master_upload_failed"):
                # V4.72: فشل رفع الماستر مابقاش يوقف النشر — بيتسجل تحذير وبينشر بمسار المعاينة العادي.
                log_warning("publisher", "master_upload_failed_no_block",
                            "فشل رفع الماستر — النشر هيكمّل بمسار المعاينة (مش حاجز نشر)")
                master_src_label = ""
            elif file_ids and not ALLOW_PREVIEW_AS_MASTER:
                # V4.67 (بند ٧): مفيش ماستر محلي ولا Drive → المعاينة crf23 مش ماستر. ممنوع تنشر بصمت.
                _prev_mb = 0.0
                try:
                    _prev_mb = round(float(pkg.get("preview_size_mb") or 0), 2)
                except Exception:
                    _prev_mb = 0.0
                raise RuntimeError(
                    "تم منع النشر: مفيش ماستر كامل للحزمة (لا ملف محلي ولا Google Drive)، والمتاح "
                    f"معاينة تليجرام مضغوطة (crf{PREVIEW_VIDEO_CRF}"
                    + (f"، {_prev_mb}MB" if _prev_mb else "") + "). ارفع الماستر على Google Drive "
                    "أو أعد التوليد بمحرك ينتج ماستر، وبعدها انشر."
                )
            elif file_ids:
                download_telegram_file_local(file_ids[0], local_mp4)
                master_src_label = "معاينة تليجرام المضغوطة (مفيش ماستر كامل)"
                # V4.56: لازم يبان في السجل إن النشر بيستخدم نسخة مضغوطة — ده كان بيسبب رفض إنستجرام بلا أثر
                log_warning("publisher", "reel_publish_using_telegram_preview",
                            f"pkg={pkg_id}: لا يوجد ماستر محلي ولا Google Drive — سيتم النشر من معاينة تليجرام")
                try:
                    append_audit_log({"action": "reel_publish_using_telegram_preview", "severity": "HIGH", "pkg_id": pkg_id})
                except Exception:
                    pass
            else:
                raise RuntimeError("ملف الفيديو غير متاح للنشر.")

            ok_v_pre, v_pre_issues, _ = validate_media_before_publish(local_mp4, "video")
            if not ok_v_pre:
                v_qa_msg = f"رفض بوابة الجودة قبل رفع الفيديو: {' | '.join(v_pre_issues)}"
                for p_fail, p_lbl in (("ig", "📸 إنستجرام"), ("fb", "📘 فيسبوك")):
                    if (p_fail == "ig" and do_ig) or (p_fail == "fb" and do_fb):
                        attempted_outcomes[p_fail] = {"ok": False, "id": "", "err_kind": "payload_invalid", "reason": v_qa_msg}
                        errors.append(f"{p_lbl}: {v_qa_msg}")
                        error_kinds[p_fail] = "payload_invalid"
                do_ig = False
                do_fb = False

            cover_cdn_url = ""
            if do_ig and REEL_COVER_MODE == "cover_url" and pkg.get("cover_release_url"):
                # V5.29 (طلب المالك): الغلاف اترفع وقت التجهيز كـasset على GitHub Release،
                # ولينكه العام هو اللي بيتبعت لإنستجرام في `cover_url`.
                cover_cdn_url = str(pkg.get("cover_release_url") or "")
            if do_ig and REEL_COVER_MODE == "cover_url" and not cover_cdn_url and pkg.get("cover_file_id"):
                try:
                    cov_local = download_telegram_file_local(pkg["cover_file_id"], work_dir / "reel_cover.png")
                    # V4.67 (بند ٣): الغلاف لازم يكون 1080×1920 قبل أي رفع.
                    _cov_ok, _cov_issues = validate_cover_before_publish(cov_local)
                    if not _cov_ok:
                        raise RuntimeError("غلاف غير صالح: " + " | ".join(_cov_issues))
                    # V4.43 (بند 1): غلاف الريل بيتقرأ من `cover_url` كصورة، فبنرفعه JPEG (أصل إنستجرام فقط)
                    cov_jpg, _cov_jerr = prepare_ig_jpeg(cov_local, work_dir)
                    cov_to_upload = cov_jpg if cov_jpg else cov_local
                    # V5.29 (طلب المالك): الغلاف يترفع كـRelease asset ولينكه العام هو `cover_url`.
                    try:
                        from core.storage import upload_cover_to_github_release as _up_cov_rel
                        _rel = _up_cov_rel(cov_to_upload, name=f"cover_{pkg_id}.jpg")
                        if _rel.get("ok") and _rel.get("url"):
                            cover_cdn_url = str(_rel["url"])
                            try:
                                pkg["cover_release_url"] = cover_cdn_url
                            except Exception:  # noqa: BLE001
                                pass
                    except Exception as _rel_exc:  # noqa: BLE001
                        log_warning("publisher", "reel_cover_release_upload_failed", _rel_exc)
                    if not cover_cdn_url:
                        up_cov = (
                            _upload_fb_unpublished_photo(cov_to_upload, mime_type="image/jpeg")
                            if cov_jpg
                            else _upload_fb_unpublished_photo(cov_local)
                        )
                        cover_cdn_url = (up_cov[1] if len(up_cov) >= 2 else "") or ""
                        cover_cdn_url = cover_cdn_url or ""
                except Exception as cov_exc:
                    # V5.29 (طلب المالك): فشل الغلاف = fallback صريح لـthumb_offset، من غير رسالة للمالك.
                    log_warning("publisher", "reel_cover_upload_failed", cov_exc)
                    append_audit_log({"action": "reel_cover_upload_failed", "pkg_id": pkg_id,
                                      "reason": str(cov_exc)[:300]})
                    cover_cdn_url = ""

            if do_ig and REEL_COVER_MODE == "cover_url" and not cover_cdn_url:
                # V4.78 (بند ٢٨): مفيش غلاف جاهز = fallback صريح لـthumb_offset، مسجّل، مش صامت.
                print(f"COVER_FALLBACK_THUMB_OFFSET: pkg={pkg_id} mode=cover_url cover_file_id="
                      f"{bool(pkg.get('cover_file_id'))} — النشر بإطار الفيديو عند {REEL_THUMB_OFFSET_MS}ms", flush=True)
                try:
                    append_audit_log({"action": "reel_cover_fallback_thumb_offset", "pkg_id": pkg_id,
                                      "had_cover_file_id": bool(pkg.get("cover_file_id")),
                                      "thumb_offset_ms": REEL_THUMB_OFFSET_MS})
                except Exception:  # noqa: BLE001
                    pass

            if do_ig:
                cb_ig_r: dict = {}
                ok, res, ek, skipped = _attempt_platform_publish(
                    pkg_id, "ig", caption,
                    lambda: publish_ig_reel(local_mp4, caption, cover_url=cover_cdn_url, thumb_offset_ms=REEL_THUMB_OFFSET_MS, master_source=master_src_label),
                    media_format=fmt,
                    idem_notes=idem_summary_notes,
                    attempt_ts=ig_att_ts,
                    cb_err_out=cb_ig_r,
                )
                attempted_outcomes["ig"] = {"ok": ok, "id": res if ok else "", "err_kind": ek, "reason": "" if ok else res}
                if ok:
                    ig_id = res
                    ig_pub_ts = int(time.time()) if not skipped else _resolve_existing_platform_ts("ig", ig_pub_ts, allow_fallback_now=False)
                    if pkg_voice in VOICE_ROTATION_IDS and ig_id and ig_pub_ts > 0:
                        record_published_reel_voice("ig", pkg_voice, pkg_id, ig_id, published_at=ig_pub_ts)
                    (skipped_notes if skipped else succeeded).append(f"Instagram Reels ({res})" + (" [منشور مسبقاً]" if skipped else ""))
                    _update_platform_circuit_breaker("ig", True, "none", "", chat_id)
                else:
                    errors.append(f"📸 إنستجرام: {res}")
                    error_kinds["ig"] = ek
                    _update_platform_circuit_breaker("ig", False, cb_ig_r.get("err_kind") or ek, res, chat_id, summary_notes=idem_summary_notes)
            if do_fb:
                cb_fb_r: dict = {}
                ok, res, ek, skipped = _attempt_platform_publish(pkg_id, "fb", caption, lambda: publish_fb_reel(local_mp4, title, caption), media_format=fmt, idem_notes=idem_summary_notes, attempt_ts=fb_att_ts, cb_err_out=cb_fb_r)
                attempted_outcomes["fb"] = {"ok": ok, "id": res if ok else "", "err_kind": ek, "reason": "" if ok else res}
                if ok:
                    fb_id = res
                    fb_pub_ts = int(time.time()) if not skipped else _resolve_existing_platform_ts("fb", fb_pub_ts, allow_fallback_now=False)
                    if pkg_voice in VOICE_ROTATION_IDS and fb_id and fb_pub_ts > 0:
                        record_published_reel_voice("fb", pkg_voice, pkg_id, fb_id, published_at=fb_pub_ts)
                    (skipped_notes if skipped else succeeded).append(f"Facebook Reels ({res})" + (" [منشور مسبقاً]" if skipped else ""))
                    _update_platform_circuit_breaker("fb", True, "none", "", chat_id)
                else:
                    errors.append(f"📘 فيسبوك: {res}")
                    error_kinds["fb"] = ek
                    _update_platform_circuit_breaker("fb", False, cb_fb_r.get("err_kind") or ek, res, chat_id, summary_notes=idem_summary_notes)

        elif fmt in ("card", "story_photo"):
            if not file_ids:
                raise RuntimeError("ملف الصورة غير مسجل في الحزمة.")
            local_img = download_telegram_file_local(file_ids[0], work_dir / "card.png")
            ok_i_pre, i_pre_issues, _ = validate_media_before_publish(local_img, "image")
            if not ok_i_pre:
                i_qa_msg = f"رفض بوابة الجودة قبل رفع الصورة: {' | '.join(i_pre_issues)}"
                for p_fail, p_lbl in (("ig", "📸 إنستجرام"), ("fb", "📘 فيسبوك")):
                    if (p_fail == "ig" and do_ig) or (p_fail == "fb" and do_fb):
                        attempted_outcomes[p_fail] = {"ok": False, "id": "", "err_kind": "payload_invalid", "reason": i_qa_msg}
                        errors.append(f"{p_lbl}: {i_qa_msg}")
                        error_kinds[p_fail] = "payload_invalid"
                do_ig = False
                do_fb = False
            if do_ig:
                def _do_ig_photo():
                    # V4.43 (بند 1): نسخة JPEG عالية الجودة قبل الرفع لـMeta CDN — إنستجرام بيطلب JPEG في الـAPI
                    ig_img, jpg_err = prepare_ig_jpeg(local_img, work_dir)
                    if not ig_img:
                        return False, f"تعذر تجهيز نسخة JPEG لإنستجرام: {jpg_err}", "payload_invalid"
                    up_res = _upload_fb_unpublished_photo(ig_img, mime_type="image/jpeg")
                    meta_cdn_url = up_res[1] if len(up_res) >= 2 else None
                    real_err = up_res[2] if len(up_res) >= 3 else "تعذر الحصول على رابط Meta CDN للصورة"
                    if not meta_cdn_url:
                        return False, real_err, "transient"
                    # V4.49 (بند 3): story_photo بيتنشر ستوري حقيقي (media_type=STORIES) مش صورة فيد.
                    if fmt == "story_photo":
                        return publish_ig_story(meta_cdn_url)
                    # V4.43 (بند 2): alt_text لصور إنستجرام فقط (مش للريلز)
                    return publish_ig_photo(meta_cdn_url, caption, alt_text=build_alt_text(pkg))
                cb_ig_p: dict = {}
                ok, res, ek, skipped = _attempt_platform_publish(pkg_id, "ig", caption, _do_ig_photo, media_format=fmt, idem_notes=idem_summary_notes, attempt_ts=ig_att_ts, cb_err_out=cb_ig_p)
                attempted_outcomes["ig"] = {"ok": ok, "id": res if ok else "", "err_kind": ek, "reason": "" if ok else res}
                if ok:
                    ig_id = res
                    ig_pub_ts = int(time.time()) if not skipped else _resolve_existing_platform_ts("ig", ig_pub_ts, allow_fallback_now=False)
                    _ig_label = "Instagram Story" if fmt == "story_photo" else "Instagram Photo"
                    (skipped_notes if skipped else succeeded).append(f"{_ig_label} ({res})" + (" [منشور مسبقاً]" if skipped else ""))
                    _update_platform_circuit_breaker("ig", True, "none", "", chat_id)
                else:
                    errors.append(f"📸 إنستجرام: {res}")
                    error_kinds["ig"] = ek
                    _update_platform_circuit_breaker("ig", False, cb_ig_p.get("err_kind") or ek, res, chat_id, summary_notes=idem_summary_notes)
            if do_fb:
                cb_fb_p: dict = {}
                _fb_photo_fn = (lambda: publish_fb_story(local_img)) if fmt == "story_photo" else (lambda: publish_fb_photo(local_img, caption, alt_text_custom=build_alt_text(pkg)))
                ok, res, ek, skipped = _attempt_platform_publish(pkg_id, "fb", caption, _fb_photo_fn, media_format=fmt, idem_notes=idem_summary_notes, attempt_ts=fb_att_ts, cb_err_out=cb_fb_p)
                attempted_outcomes["fb"] = {"ok": ok, "id": res if ok else "", "err_kind": ek, "reason": "" if ok else res}
                if ok:
                    fb_id = res
                    fb_pub_ts = int(time.time()) if not skipped else _resolve_existing_platform_ts("fb", fb_pub_ts, allow_fallback_now=False)
                    _fb_label = "Facebook Story" if fmt == "story_photo" else "Facebook Photo"
                    (skipped_notes if skipped else succeeded).append(f"{_fb_label} ({res})" + (" [منشور مسبقاً]" if skipped else ""))
                    _update_platform_circuit_breaker("fb", True, "none", "", chat_id)
                else:
                    errors.append(f"📘 فيسبوك: {res}")
                    error_kinds["fb"] = ek
                    _update_platform_circuit_breaker("fb", False, cb_fb_p.get("err_kind") or ek, res, chat_id, summary_notes=idem_summary_notes)

        elif fmt == "carousel":
            if not file_ids:
                raise RuntimeError("شرائح الكاروسيل غير مسجلة في الحزمة.")
            ig_urls, fb_photo_ids = [], []
            car_upload_errors: list[str] = []
            car_qa_failed = False
            for idx, fid in enumerate(file_ids):
                lp = download_telegram_file_local(fid, work_dir / f"slide_{idx}.png")
                ok_sl, sl_issues, _ = validate_media_before_publish(lp, "image")
                if not ok_sl:
                    car_qa_failed = True
                    car_upload_errors.append(f"شريحة {idx + 1} (جودة): {' | '.join(sl_issues)}")
                    continue
                if do_fb:
                    # V4.43 (بند 1): فيسبوك فاضل PNG زي ما هو + (بند 2) alt_text_custom لكل شريحة
                    up_sl = _upload_fb_unpublished_photo(lp, alt_text_custom=build_alt_text(pkg))
                    fb_pid = up_sl[0]
                    sl_err = up_sl[2] if len(up_sl) >= 3 else ""
                    if fb_pid:
                        fb_photo_ids.append(fb_pid)
                    elif sl_err:
                        car_upload_errors.append(f"شريحة {idx + 1} (فيسبوك): {sl_err}")
                if do_ig:
                    # V4.43 (بند 1): شريحة الكاروسيل تتجهز JPEG عالية الجودة قبل رفعها لـMeta CDN
                    ig_slide, jpg_err = prepare_ig_jpeg(lp, work_dir)
                    if not ig_slide:
                        car_upload_errors.append(f"شريحة {idx + 1} (JPEG): {jpg_err}")
                        continue
                    up_ig = _upload_fb_unpublished_photo(ig_slide, mime_type="image/jpeg")
                    cdn_url = up_ig[1] if len(up_ig) >= 2 else None
                    ig_err = up_ig[2] if len(up_ig) >= 3 else ""
                    if cdn_url:
                        ig_urls.append(cdn_url)
                    elif ig_err:
                        car_upload_errors.append(f"شريحة {idx + 1} (إنستجرام): {ig_err}")
            if car_qa_failed:
                c_qa_msg = f"رفض بوابة الجودة قبل رفع الكاروسيل: {' | '.join(car_upload_errors[:2])}"
                for p_fail, p_lbl in (("ig", "📸 إنستجرام"), ("fb", "📘 فيسبوك")):
                    if (p_fail == "ig" and do_ig) or (p_fail == "fb" and do_fb):
                        attempted_outcomes[p_fail] = {"ok": False, "id": "", "err_kind": "payload_invalid", "reason": c_qa_msg}
                        errors.append(f"{p_lbl}: {c_qa_msg}")
                        error_kinds[p_fail] = "payload_invalid"
                do_ig = False
                do_fb = False

            if do_ig:
                def _do_ig_car():
                    if len(ig_urls) != len(file_ids):
                        return False, (" | ".join(car_upload_errors[:2]) or "تعذر تجهيز روابط Meta CDN لشرائح الكاروسيل."), "transient"
                    return publish_ig_carousel(ig_urls, caption, alt_text=build_alt_text(pkg))
                cb_ig_c: dict = {}
                ok, res, ek, skipped = _attempt_platform_publish(pkg_id, "ig", caption, _do_ig_car, media_format=fmt, idem_notes=idem_summary_notes, attempt_ts=ig_att_ts, cb_err_out=cb_ig_c)
                attempted_outcomes["ig"] = {"ok": ok, "id": res if ok else "", "err_kind": ek, "reason": "" if ok else res}
                if ok:
                    ig_id = res
                    ig_pub_ts = int(time.time()) if not skipped else _resolve_existing_platform_ts("ig", ig_pub_ts, allow_fallback_now=False)
                    (skipped_notes if skipped else succeeded).append(f"Instagram Carousel ({res})" + (" [منشور مسبقاً]" if skipped else ""))
                    _update_platform_circuit_breaker("ig", True, "none", "", chat_id)
                else:
                    errors.append(f"📸 إنستجرام: {res}")
                    error_kinds["ig"] = ek
                    _update_platform_circuit_breaker("ig", False, cb_ig_c.get("err_kind") or ek, res, chat_id, summary_notes=idem_summary_notes)
            if do_fb:
                def _do_fb_car():
                    if len(fb_photo_ids) != len(file_ids):
                        return False, "تعذر رفع شرائح الألبوم إلى فيسبوك.", "transient"
                    return publish_fb_multi_photo(fb_photo_ids, caption)
                cb_fb_c: dict = {}
                ok, res, ek, skipped = _attempt_platform_publish(pkg_id, "fb", caption, _do_fb_car, media_format=fmt, idem_notes=idem_summary_notes, attempt_ts=fb_att_ts, cb_err_out=cb_fb_c)
                attempted_outcomes["fb"] = {"ok": ok, "id": res if ok else "", "err_kind": ek, "reason": "" if ok else res}
                if ok:
                    fb_id = res
                    fb_pub_ts = int(time.time()) if not skipped else _resolve_existing_platform_ts("fb", fb_pub_ts, allow_fallback_now=False)
                    (skipped_notes if skipped else succeeded).append(f"Facebook Album ({res})" + (" [منشور مسبقاً]" if skipped else ""))
                    _update_platform_circuit_breaker("fb", True, "none", "", chat_id)
                else:
                    errors.append(f"📘 فيسبوك: {res}")
                    error_kinds["fb"] = ek
                    _update_platform_circuit_breaker("fb", False, cb_fb_c.get("err_kind") or ek, res, chat_id, summary_notes=idem_summary_notes)

        elif fmt == "text_post":
            if not do_fb:
                errors.append("📸 إنستجرام لا يدعم البوستات النصية بدون صورة — اختر فيسبوك فقط.")
            if do_fb:
                cb_fb_t: dict = {}
                ok, res, ek, skipped = _attempt_platform_publish(pkg_id, "fb", caption, lambda: publish_fb_text_post(caption), media_format=fmt, idem_notes=idem_summary_notes, attempt_ts=fb_att_ts, cb_err_out=cb_fb_t)
                attempted_outcomes["fb"] = {"ok": ok, "id": res if ok else "", "err_kind": ek, "reason": "" if ok else res}
                if ok:
                    fb_id = res
                    fb_pub_ts = int(time.time()) if not skipped else _resolve_existing_platform_ts("fb", fb_pub_ts, allow_fallback_now=False)
                    (skipped_notes if skipped else succeeded).append(f"Facebook Post ({res})" + (" [منشور مسبقاً]" if skipped else ""))
                    _update_platform_circuit_breaker("fb", True, "none", "", chat_id)
                else:
                    errors.append(f"📘 فيسبوك: {res}")
                    error_kinds["fb"] = ek
                    _update_platform_circuit_breaker("fb", False, cb_fb_t.get("err_kind") or ek, res, chat_id, summary_notes=idem_summary_notes)

        done_ig = bool(ig_id) or (already_published == "ig")
        done_fb = bool(fb_id) or (already_published == "fb")
        if fmt == "text_post":
            new_state = "fb" if done_fb else ""
        elif done_ig and done_fb:
            new_state = "both"
        elif done_ig:
            new_state = "ig"
        elif done_fb:
            new_state = "fb"
        else:
            new_state = ""

        req_plats_arg = None
        prev_sel_tgt = str(pkg.get("selected_target") or "").strip().lower()
        prev_req_list = [str(x).strip().lower() for x in (pkg.get("required_platforms") or []) if str(x).strip()]
        prev_ps_map = pkg.get("platform_statuses") if isinstance(pkg.get("platform_statuses"), dict) else {}

        def _had_active_other(other_p: str) -> bool:
            st_o = str((prev_ps_map.get(other_p) or {}).get("status") or "").strip().lower()
            return (
                prev_sel_tgt == "both"
                or st_o in ("published", "confirmed_failed", "transient_retry_pending", "uncertain", "in_progress")
                or (other_p == "ig" and done_ig)
                or (other_p == "fb" and done_fb)
            )

        if target in ("ig", "fb", "both"):
            if target == "ig":
                req_plats_arg = ["ig", "fb"] if (_had_active_other("fb") or (prev_sel_tgt == "both" and "fb" in prev_req_list)) else ["ig"]
            elif target == "fb":
                if fmt == "text_post":
                    req_plats_arg = ["fb"]
                else:
                    req_plats_arg = ["ig", "fb"] if (_had_active_other("ig") or (prev_sel_tgt == "both" and "ig" in prev_req_list)) else ["fb"]
            else:
                req_plats_arg = ["fb"] if fmt == "text_post" else ["ig", "fb"]

        pkg = update_package_publish_state_atomic(
            pkg_id,
            ig_media_id=ig_id,
            fb_post_id=fb_id,
            ig_published_at=ig_pub_ts,
            fb_published_at=fb_pub_ts,
            caption=caption,
            selected_target=target if target in ("ig", "fb", "both") else "",
            required_platforms=req_plats_arg,
            attempted_outcomes=attempted_outcomes,
            compute_statuses_fn=compute_package_platform_statuses,
            fallback_pkg=pkg,
        )
        ig_id = pkg.get("ig_media_id", "")
        fb_id = pkg.get("fb_post_id", "")
        new_state = pkg.get("published_state", "")
        platform_statuses = pkg.get("platform_statuses") or compute_package_platform_statuses(pkg)

        append_audit_log({
            "action": "publish",
            "pkg_id": pkg_id,
            "format": fmt,
            "target": target,
            "title": title,
            "ig_media_id": ig_id,
            "fb_post_id": fb_id,
            "clips": pkg.get("clip_ids") or [],
            "status": "success" if (succeeded and not errors) else ("skipped_idempotent" if (skipped_notes and not succeeded and not errors) else ("partial" if succeeded else "failed")),
            "error_kinds": error_kinds,
            "errors": errors,
        })

        if succeeded or skipped_notes:
            record_idea_status(pkg_id, title=title, core_concept=pkg.get("core_concept", ""), pillar=pkg.get("pillar", ""), fmt=fmt, status="published")
            if succeeded:
                rec_pub_ts = int(time.time())
            else:
                existing_hist_rec = next((it for it in load_published_history() if str(it.get("pkg_id") or "") == pkg_id), None)
                if existing_hist_rec and (not ig_id or existing_hist_rec.get("ig_media_id")) and (not fb_id or existing_hist_rec.get("fb_post_id")):
                    rec_pub_ts = int(existing_hist_rec.get("published_at") or max(ig_pub_ts, fb_pub_ts) or 0)
                else:
                    rec_pub_ts = max(ig_pub_ts, fb_pub_ts)
            pub_item_payload = {
                "pkg_id": pkg_id,
                "published_at": rec_pub_ts,
                "published_hour_utc": now_utc().hour,
                "scheduled_slot": pkg.get("scheduled_slot", ""),
                "format": fmt,
                "voice_name": pkg.get("voice_name", ""),
                "duration_variant": pkg.get("duration_variant", ""),
                "pillar": pkg.get("pillar", "story_moral"),
                "hook_style": pkg.get("hook_style", "paradox"),
                "evo_tag": pkg.get("evo_tag", "value_70"),
                "theme": pkg.get("theme", "navy"),
                "title": title,
                "core_concept": pkg.get("core_concept", ""),
                "source_reference": pkg.get("source_reference", ""),
                "has_fyp": bool(pkg.get("has_fyp", False)),
                "idea_embedding": pkg.get("idea_embedding"),
                "embedding_model": pkg.get("embedding_model", GEMINI_EMBEDDING_MODEL if pkg.get("idea_embedding") else ""),
                "embedding_dim": int(pkg.get("embedding_dim") or (len(pkg["idea_embedding"]) if isinstance(pkg.get("idea_embedding"), list) else 0)),
                "body_excerpt": pkg.get("body_excerpt", ""),
                "hashtags": pkg.get("hashtags_list") or [],
                "ig_media_id": ig_id,
                "fb_post_id": fb_id,
                "master_gdrive_id": str(pkg.get("master_gdrive_id") or ""),
                "multiplied": False,
                "last_score": 0.0,
            }
            if ig_pub_ts:
                pub_item_payload["ig_published_at"] = ig_pub_ts
            if fb_pub_ts:
                pub_item_payload["fb_published_at"] = fb_pub_ts
            record_published_item(pub_item_payload)
            if fmt == "reel" and int(pkg.get("episode_number") or 0) > 0:
                advance_series_state(int(pkg["episode_number"]), title=title, closing_question=pkg.get("closing_question", ""), pkg_id=pkg_id)

        if succeeded:
            if AUTO_CROSSPOST_TG and TELEGRAM_CHANNEL_ID and not pkg.get("tg_channel_posted"):
                tg_voice_conflict = False
                tg_defer_msg = ""
                if fmt == "reel" and pkg_voice in VOICE_ROTATION_IDS:
                    last_tg = get_last_published_reel_voice_for_platform("tg")
                    if last_tg.get("voice") == pkg_voice and str(last_tg.get("pkg_id") or "") != pkg_id:
                        tg_voice_conflict = True
                        tg_defer_msg = f"تأجيل الكروس بوست لقناة تليجرام: آخر ريل منشور (#{last_tg.get('pkg_id') or '?'}) استخدم نفس الراوي {format_voice_label_ar(pkg_voice)}"
                        log_warning("publisher", f"auto_crosspost_tg(#{pkg_id})", tg_defer_msg)
                        pkg = update_package_publish_state_atomic(
                            pkg_id,
                            tg_crosspost_status="deferred",
                            tg_crosspost_deferred_reason=tg_defer_msg,
                            compute_statuses_fn=compute_package_platform_statuses,
                            fallback_pkg=pkg,
                        )
                if not tg_voice_conflict:
                    ch_outcome, ch_res = _attempt_tg_channel_publish(pkg)
                    if ch_outcome in ("published", "skipped_idempotent"):
                        clear_publish_retry(pkg_id, "tg")
                        _sweep_tg_after_success()
                    if ch_outcome == "published":
                        succeeded.append(f"Telegram Channel ({ch_res})")
                    elif ch_outcome == "skipped_idempotent":
                        skipped_notes.append(f"Telegram Channel ({ch_res}) [منشور مسبقاً]")
                    elif ch_outcome == "uncertain":
                        pkg = update_package_publish_state_atomic(
                            pkg_id,
                            tg_crosspost_status="uncertain",
                            tg_crosspost_deferred_reason=f"النتيجة غير مؤكدة: {ch_res}",
                            compute_statuses_fn=compute_package_platform_statuses,
                            fallback_pkg=pkg,
                        )
                        log_warning("publisher", f"tg_crosspost(#{pkg_id})", f"uncertain: {ch_res}")
                        _raise_tg_exception_if_requested()
                    elif ch_outcome == "in_progress":
                        pkg = update_package_publish_state_atomic(
                            pkg_id,
                            tg_crosspost_status="in_progress",
                            tg_crosspost_deferred_reason=f"جاري إرسال القناة بالفعل: {ch_res}",
                            compute_statuses_fn=compute_package_platform_statuses,
                            fallback_pkg=pkg,
                        )
                        log_warning("publisher", f"tg_crosspost(#{pkg_id})", f"in_progress: {ch_res}")
                    else:
                        pkg = update_package_publish_state_atomic(
                            pkg_id,
                            tg_crosspost_status="failed",
                            tg_crosspost_deferred_reason=f"فشل إرسال القناة: {ch_res} — لن يُعاد تلقائياً — اضغط زر قناة تليجرام",
                            compute_statuses_fn=compute_package_platform_statuses,
                            fallback_pkg=pkg,
                        )
                        log_warning("publisher", f"tg_crosspost(#{pkg_id})", ch_res)

        cid = chat_id or pkg.get("chat_id", "")
        mid = message_id or str(pkg.get("control_message_id") or "")
        if cid and mid:
            kb = build_publish_keyboard(fmt, pkg_id, already_published=new_state, platform_statuses=platform_statuses, tg_crosspost_status=str(pkg.get("tg_crosspost_status") or ""))
            safe_edit_reply_markup(cid, mid, kb, context=f"edit_reply_markup({pkg_id})", tg_call_fn=tg_call)

        req_now_plats = [p for p, flag in (("ig", do_ig), ("fb", do_fb)) if flag]
        has_uncertain_out = any((platform_statuses.get(p) or {}).get("status") == "uncertain" for p in ("ig", "fb"))
        inflight_elsewhere_plats = [p for p in req_now_plats if error_kinds.get(p) == "inflight_elsewhere"]
        in_progress_plats = [
            p for p in req_now_plats
            if error_kinds.get(p) == "in_progress" or (platform_statuses.get(p) or {}).get("status") == "in_progress"
        ]
        non_ip_error_kinds = [ek for ek in error_kinds.values() if ek not in ("in_progress", "none", "")]

        if ig_quota_defer.get("defer") and not errors:
            # V4.45 (بند 2): إنستجرام اتأجل بسبب الحصة — النتيجة «مؤجّل» مش «فاشل».
            final_outcome = "deferred_ig_quota"
        elif succeeded and not errors and not has_uncertain_out and not in_progress_plats and not inflight_elsewhere_plats:
            final_outcome = "published"
        elif skipped_notes and not succeeded and not errors and not has_uncertain_out and not in_progress_plats and not inflight_elsewhere_plats:
            final_outcome = "skipped_idempotent"
        elif inflight_elsewhere_plats and not succeeded:
            final_outcome = "inflight_elsewhere"
        elif in_progress_plats and not non_ip_error_kinds and not has_uncertain_out:
            final_outcome = "in_progress"
        elif succeeded:
            final_outcome = "partial"
        elif has_uncertain_out:
            final_outcome = "uncertain"
        else:
            final_outcome = "failed"

        base_status_msg = format_package_publish_status_message(pkg, platform_statuses)
        if final_outcome == "deferred_ig_quota":
            # V4.45 (بند 2): رسالة تأجيل واحدة واضحة (مش رسالة فشل ولا تكرار التنبيه).
            notify(
                _with_idem_notes(
                    f"⏸️ الحزمة #{pkg_id}: نشر إنستجرام اتأجل للدورة اللي بعدها بسبب حدود الحصة"
                    + (" — فيسبوك اتنشر ✅" if succeeded else "")
                    + f"\n• السبب: {ig_quota_defer.get('reason') or ''}"
                    + f"\n{base_status_msg}"
                ),
                chat_id=cid,
                silent=False,
            )
        elif final_outcome in ("published", "skipped_idempotent"):
            notify(_with_idem_notes(base_status_msg), chat_id=cid, silent=True)
        else:
            non_ok_plats = [
                p for p in (req_now_plats or (["fb"] if fmt == "text_post" else ["ig", "fb"]))
                if (platform_statuses.get(p) or {}).get("status") not in ("published", "not_required")
            ] or (req_now_plats or ["fb"])
            cur_lks = get_publish_inflight_locks()
            resolved_rc = ""
            for p_chk in non_ok_plats:
                lk_p = cur_lks.get(f"{pkg_id}:{p_chk}") or {}
                if lk_p.get("status") == "uncertain" and str(lk_p.get("reason_code") or "").strip():
                    resolved_rc = str(lk_p.get("reason_code") or "").strip()
                    break
            if not resolved_rc:
                if final_outcome == "partial":
                    resolved_rc = "partial_publish"
                elif final_outcome in ("inflight_elsewhere", "in_progress"):
                    resolved_rc = final_outcome
                else:
                    for p_chk in non_ok_plats:
                        ek_p = str(error_kinds.get(p_chk) or "").strip()
                        if ek_p and ek_p not in ("none", ""):
                            resolved_rc = ek_p
                            break
            if not resolved_rc:
                resolved_rc = "provider_response_uncertain" if final_outcome == "uncertain" else "publish_failed"
            notify(
                _with_idem_notes(
                    _format_non_success_publish_summary(
                        pkg_id,
                        non_ok_plats,
                        final_outcome,
                        resolved_rc,
                        detail_text=" | ".join(errors[:2]),
                        status_body=base_status_msg,
                    )
                ),
                chat_id=cid,
                silent=False,
            )

        return final_outcome
    except TelegramChannelPublishException:
        # The Telegram send handler already recorded the exception and notified the owner.
        raise
    except Exception as pub_outer_exc:
        # V4.40 (بند 3): أي استثناء غير متوقع في معالجة الحزمة يُسجّل ويُبلّغ المالك بسبب واضح (pkg_id + المنصة + السبب).
        exc_txt = f"{type(pub_outer_exc).__name__}: {redact_secrets(str(pub_outer_exc))[:180]}"
        append_audit_log({
            "action": "warning",
            "severity": "HIGH",
            "component": "publisher",
            "context": "publish_package_unexpected_exception",
            "pkg_id": pkg_id,
            "target": target,
            "error": exc_txt,
        })
        log_warning("publisher", f"publish_package_unexpected_exception(#{pkg_id})", exc_txt)
        try:
            cid_err = chat_id or str((load_package(pkg_id) or {}).get("chat_id") or "")
        except Exception:
            cid_err = chat_id or ""
        notify(
            _with_idem_notes(
                f"🚨 استثناء غير متوقع أثناء نشر الحزمة #{pkg_id} (المنصة المستهدفة: {str(target).upper()}):\n"
                f"• السبب: {exc_txt}\n"
                f"• تم تسجيله في سجل التدقيق، والحلقة تكمّل على الحزمة اللي بعدها. راجع القفل/الحالة قبل أي إعادة نشر."
            ),
            chat_id=cid_err,
            silent=False,
        )
        try:
            setattr(pub_outer_exc, "hekayax_notified", True)
        except Exception:
            pass
        raise
    finally:
        _clear_start_notifier()
        shutil.rmtree(work_dir, ignore_errors=True)


def check_token_expiry(token: str, label: str) -> str:
    if not token or not META_APP_ID or not META_APP_SECRET:
        return ""
    try:
        r = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/debug_token",
            headers={"Authorization": f"Bearer {META_APP_ID}|{META_APP_SECRET}"},
            params={"input_token": token},
            timeout=15,
        )
        if r.ok:
            exp = int(((r.json() or {}).get("data") or {}).get("expires_at") or 0)
            if exp == 0:
                return f"⏳ {label}: توكن دائم (لا ينتهي)"
            days_left = (exp - int(time.time())) // 86400
            if days_left <= 7:
                return f"🚨 تحذير {label}: ينتهي خلال {days_left} أيام فقط! جدّده فوراً."
            return f"⏳ {label}: صالح لمدة {days_left} يوماً."
    except Exception as exc:
        log_warning("publisher", f"debug_token ({label})", exc)
    return ""


def check_worker_health() -> tuple[bool, str]:
    if not WORKER_URL:
        return True, "ℹ️ Cloudflare Worker /ping: أضف WORKER_URL في GitHub Variables لتفعيل المراقبة اليومية"
    ping_url = WORKER_URL.rstrip("/") + "/ping"
    try:
        r = HTTP_GET.get(ping_url, timeout=15)
        d = r.json() if r.text else {}
        if r.ok and d.get("ok"):
            auth_ok = bool(d.get("authorized_configured"))
            wh_ok = bool(d.get("webhook_secret_configured"))
            if not auth_ok or not wh_ok:
                return False, f"🚨 Worker يعمل لكن ناقص تأمين! ALLOWED_CHAT_ID={'✅' if auth_ok else '❌'} | TELEGRAM_WEBHOOK_SECRET={'✅' if wh_ok else '❌'}"
            return True, f"☁️ Cloudflare Worker: ✅ مؤمّن بالكامل (v{d.get('version', '3.0')})"
        return False, f"🚨 Cloudflare Worker لا يستجيب بشكل سليم ({r.status_code})"
    except Exception as exc:
        log_warning("publisher", "check_worker_health", exc)
        return False, f"🚨 فشل الاتصال بـ Cloudflare Worker (/ping): {redact_secrets(str(exc))}"



def check_ai_models_availability() -> tuple[bool, list[str], int]:
    """
    فحص حي يومي لقائمة النماذج الفعلية لدى Groq وGoogle Gemini:
    ينبّه فوراً قبل أول عطل إذا أوقف أحد المزودين نموذجاً مستخدماً في الكود!
    يعيد: (all_ok, status_lines, network_error_count)
    """
    lines: list[str] = []
    all_ok = True
    net_errs = 0

    if GROQ_API_KEY:
        try:
            r = HTTP_GET.get(
                "https://api.groq.com/openai/v1/models",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                timeout=15,
            )
            if r.ok:
                live_ids = {str(m.get("id") or "") for m in (r.json().get("data") or [])}
                missing = [m for m in GROQ_MODELS if m not in live_ids]
                if not missing:
                    lines.append(f"⚡ نماذج Groq: ✅ متاحة ({', '.join(GROQ_MODELS)})")
                else:
                    all_ok = False
                    lines.append(f"🚨 تحذير Groq: نماذج غير موجودة أو أُوقفت: {', '.join(missing)}")
            else:
                all_ok = False
                lines.append(f"⚠️ فحص نماذج Groq: خطأ ({r.status_code})")
        except Exception as exc:
            net_errs += 1
            all_ok = False
            log_warning("publisher", "health Groq models check", exc)
            lines.append(f"⚠️ فحص نماذج Groq: خطأ شبكة — {redact_secrets(str(exc))[:120]}")

    if GEMINI_API_KEY:
        try:
            live_gem: set[str] = set()
            page_token = ""
            ok_gem = True
            last_code = 200
            for _ in range(3):
                params = {"pageSize": "100"}
                if page_token:
                    params["pageToken"] = page_token
                r = HTTP_GET.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": GEMINI_API_KEY},
                    params=params,
                    timeout=15,
                )
                last_code = r.status_code
                if not r.ok:
                    ok_gem = False
                    break
                payload = r.json() if r.text else {}
                for m in (payload.get("models") or []):
                    name = str(m.get("name") or "")
                    if name:
                        live_gem.add(name)
                        if name.startswith("models/"):
                            live_gem.add(name.split("/", 1)[1])
                page_token = str(payload.get("nextPageToken") or "")
                if not page_token:
                    break

            if ok_gem:
                expected = []
                if PREFERRED_GEMINI_MODEL and PREFERRED_GEMINI_MODEL != "auto":
                    expected.append(PREFERRED_GEMINI_MODEL)
                for m in list(GEMINI_TEXT_MODELS) + [GEMINI_EMBEDDING_MODEL]:
                    if m not in expected:
                        expected.append(m)
                missing_g = [m for m in expected if m not in live_gem]
                if not missing_g:
                    lines.append(f"✨ نماذج Gemini: ✅ متاحة ({len(expected)} نماذج نص + embedding)")
                else:
                    all_ok = False
                    lines.append(f"🚨 تحذير Gemini: نماذج غير موجودة أو تقاعدت: {', '.join(missing_g)}")
            else:
                all_ok = False
                lines.append(f"⚠️ فحص نماذج Gemini: خطأ ({last_code})")
        except Exception as exc:
            net_errs += 1
            all_ok = False
            log_warning("publisher", "health Gemini models check", exc)
            lines.append(f"⚠️ فحص نماذج Gemini: خطأ شبكة — {redact_secrets(str(exc))[:120]}")

    return all_ok, lines, net_errs


def _path_size_bytes(path: Path) -> int:
    """حجم كل الملفات داخل مجلد (بلا symlinks) بالبايت — آمن مع أي خطأ قراءة."""
    total = 0
    try:
        root = Path(path)
        if not root.exists():
            return 0
        for p in root.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                continue
    except Exception as exc:
        log_warning("publisher", "path_size_bytes", exc)
    return total


def check_memory_footprint() -> dict:
    """
    V4.45 (بند 3): حماية حجم الريبو.
    بيقيس مجلد `memory/` ونسخة `memory_latest.tar.gz` الأسبوعية ويرجّع تحذيرات لو عدّوا الحد المعقول.
    الحدود مختارة من الكود: `memory/` ملفات JSON بس (مفيش ميديا — الميديا في درايف/تليجرام)،
    وبعد سقف `PUBLISHED_ACTIVE_CAP=500` منشور + 500 فكرة في السجل الحجم الطبيعي ميجابايتات قليلة،
    فـ25MB معناها حاجة غريبة اتنسخت جوه المجلد. النسخة tar.gz بتتعمل كل جمعة في فرع
    `memory-backup` وبتتضاف لتاريخ الريبو، فـ50MB في الأسبوع = حوالي 2.6GB في السنة.

    ملاحظة مهمة (V4.45): ملف الـtar نفسه مش موجود على main (بيتولد ويتكوميت على فرع
    `memory-backup` بس)، فلو مش موجود بنقيس من `memory/memory_backup_state.json` اللي
    بيتكتب لحظة إنشاء النسخة في evolve_job وبيتكوميت على main.
    """
    mem_mb = round(_path_size_bytes(MEMORY_DIR) / (1024 ** 2), 2)
    backup_mb = None
    backup_source = None
    backup_recorded_at = ""
    try:
        backup_path = Path(MEMORY_BACKUP_TAR_FILE)
        if backup_path.exists() and backup_path.is_file():
            backup_mb = round(backup_path.stat().st_size / (1024 ** 2), 2)
            backup_source = "file"
    except Exception as exc:
        log_warning("publisher", "check_memory_footprint(backup)", exc)
    if backup_mb is None:
        try:
            state_path = Path(MEMORY_BACKUP_STATE_FILE)
            if state_path.exists() and state_path.is_file():
                raw_state = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(raw_state, dict) and raw_state.get("backup_mb") is not None:
                    backup_mb = round(float(raw_state["backup_mb"]), 2)
                    backup_source = "state"
                    backup_recorded_at = str(raw_state.get("recorded_at_cairo") or "")
        except Exception as exc:
            log_warning("publisher", "check_memory_footprint(backup_state)", exc)
    warnings: list[str] = []
    if mem_mb >= float(MEMORY_DIR_WARN_MB):
        warnings.append(f"مجلد memory/ وصل {mem_mb}MB (الحد {MEMORY_DIR_WARN_MB}MB)")
    if backup_mb is not None and backup_mb >= float(MEMORY_BACKUP_TAR_WARN_MB):
        warnings.append(f"نسخة memory_latest.tar.gz وصلت {backup_mb}MB (الحد {MEMORY_BACKUP_TAR_WARN_MB}MB)")
    return {
        "ok": not warnings,
        "memory_mb": mem_mb,
        "backup_mb": backup_mb,
        "backup_source": backup_source,
        "backup_recorded_at": backup_recorded_at,
        "warnings": warnings,
        "thresholds": {"memory_dir_mb": MEMORY_DIR_WARN_MB, "backup_tar_mb": MEMORY_BACKUP_TAR_WARN_MB},
        "memory_dir": str(MEMORY_DIR),
        "backup_path": str(MEMORY_BACKUP_TAR_FILE),
        "backup_state_path": str(MEMORY_BACKUP_STATE_FILE),
    }


def check_system_health(chat_id: str = "", alert_only_if_warning: bool = False):
    """فحص صحة مقاوم تماماً لانقطاع الشبكة: لا يتعطل عند أي Timeout ويرسل التقرير دائماً."""
    lines = [f"🔍 تقرير صحة منظومة HekayaX V{APP_VERSION} (Meta {GRAPH_API_VERSION}):\n"]
    has_warning = False
    network_errors = 0

    paused, reason = is_system_paused()
    lines.append(f"⏸️ حالة التشغيل: متوقف ({reason})" if paused else "▶️ حالة التشغيل: نشط وجاهز")
    if paused:
        has_warning = True

    wk_ok, wk_msg = check_worker_health()
    lines.append(wk_msg)
    if not wk_ok:
        has_warning = True

    if IG_USER_ID and IG_ACCESS_TOKEN:
        try:
            r = HTTP_GET.get(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}", params={"fields": "id,username,media_count", "access_token": IG_ACCESS_TOKEN}, timeout=20)
            d = r.json() if r.text else {}
            if r.ok and d.get("username"):
                lines.append(f"📸 إنستجرام: ✅ متصل (@{d['username']})")
            else:
                lines.append(f"📸 إنستجرام: ❌ خطأ ({r.status_code}) — {d}")
                has_warning = True
        except Exception as exc:
            log_warning("publisher", "health IG check", exc)
            network_errors += 1
            lines.append(f"📸 إنستجرام: ❌ خطأ شبكة — {redact_secrets(str(exc))[:140]}")
            has_warning = True
    else:
        lines.append("📸 إنستجرام: ⚠️ المفاتيح غير مضافة")
        has_warning = True

    if FB_PAGE_ID and FB_PAGE_TOKEN:
        try:
            r = HTTP_GET.get(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}", params={"fields": "id,name", "access_token": FB_PAGE_TOKEN}, timeout=20)
            d = r.json() if r.text else {}
            if r.ok and d.get("name"):
                lines.append(f"📘 فيسبوك: ✅ متصل ({d['name']})")
            else:
                lines.append(f"📘 فيسبوك: ❌ خطأ ({r.status_code}) — {d}")
                has_warning = True
        except Exception as exc:
            log_warning("publisher", "health FB check", exc)
            network_errors += 1
            lines.append(f"📘 فيسبوك: ❌ خطأ شبكة — {redact_secrets(str(exc))[:140]}")
            has_warning = True
    else:
        lines.append("📘 فيسبوك: ⚠️ المفاتيح غير مضافة")
        has_warning = True

    probe = IG_ACCESS_TOKEN or FB_PAGE_TOKEN
    if probe:
        try:
            pr = HTTP_GET.get(f"https://graph.facebook.com/{GRAPH_API_VERSION}/me/permissions", params={"access_token": probe}, timeout=15)
            pd = pr.json() if pr.text else {}
            if pr.ok and isinstance(pd.get("data"), list):
                granted = {x.get("permission") for x in pd["data"] if x.get("status") == "granted"}
                required_publish = ["instagram_basic", "instagram_content_publish", "pages_manage_posts"]
                optional_insights = ["instagram_manage_insights", "pages_read_engagement", "read_insights"]
                miss_pub = [p for p in required_publish if p not in granted]
                miss_ins = [p for p in optional_insights if p not in granted]
                if not miss_pub:
                    lines.append("🔐 صلاحيات النشر الأساسية: ✅ مكتملة")
                else:
                    lines.append(f"⚠️ صلاحيات نشر ناقصة: {', '.join(miss_pub)}")
                    has_warning = True
                if not miss_ins:
                    lines.append("📊 صلاحيات التطوير الذاتي (Insights): ✅ مكتملة")
                else:
                    lines.append(f"ℹ️ صلاحيات Insights للتطوير الذاتي: {', '.join(miss_ins)}")
        except Exception as exc:
            log_warning("publisher", "health permissions check", exc)
            network_errors += 1
            lines.append(f"🔐 فحص الصلاحيات: ❌ خطأ شبكة — {redact_secrets(str(exc))[:120]}")
            has_warning = True

    for tok, lbl in [(IG_ACCESS_TOKEN, "توكن إنستجرام"), (FB_PAGE_TOKEN, "توكن فيسبوك")]:
        exp_msg = check_token_expiry(tok, lbl)
        if exp_msg:
            lines.append(exp_msg)
            if "🚨" in exp_msg:
                has_warning = True

    # V4.62 (بند 2): أرقام المزوّدين من **نفس مصدر** سجل التدقيق — البانل مايقولش 0/4 واللوج فيه 30.
    try:
        from core import health_check as _hc
        _counters = _hc.provider_audit_counters(hours=24)
        _per = " | ".join(
            f"{name}: نجاح {_counters['used'].get(name, 0)}/فشل {_counters['failed'].get(name, 0)}"
            for name in ("gemini", "groq", "openrouter", "cloudflare")
        )
        lines.append(f"🤖 المزوّدين آخر 24 ساعة (من سجل التدقيق): {_per}")
        if _counters["total_failed"] and not _counters["total_used"]:
            lines.append("🚨 كل نداءات الـAI في آخر 24 ساعة فشلت — راجع المفاتيح والحصص فوراً.")
            has_warning = True
    except Exception as _hc_exc:  # noqa: BLE001
        log_warning("publisher", "health provider counters", _hc_exc)

    ai_ok, ai_lines, ai_net_errs = check_ai_models_availability()
    lines.extend(ai_lines)
    network_errors += ai_net_errs
    if not ai_ok:
        has_warning = True

    ok_cap, cnt_24h = can_publish_within_daily_limit()
    lines.append(f"📊 النشر آخر 24 ساعة: {cnt_24h}/{MAX_DAILY_POSTS}")
    lines.append(f"☁️ Google Drive Master: {'✅ مفعّل' if is_gdrive_configured() else 'ℹ️ اختياري'}")
    # V4.44 (بند 7): حصة التخزين من Drive about.get(storageQuota) + تنبيه عند العتبة (افتراضي 80%).
    if is_gdrive_configured():
        quota = get_gdrive_storage_quota()
        if quota:
            def _gb(bytes_val: int) -> str:
                return f"{bytes_val / (1024 ** 3):.2f}GB"
            lines.append(
                f"☁️ مساحة Google Drive: {quota['percent']}% ({_gb(int(quota['usage']))} من {_gb(int(quota['limit']))})"
            )
            if float(quota["percent"]) >= float(GDRIVE_QUOTA_ALERT_PERCENT):
                lines.append(
                    f"🚨 مساحة Google Drive وصلت {quota['percent']}% (عتبة التنبيه {GDRIVE_QUOTA_ALERT_PERCENT}%) — "
                    f"امسح ملفات قديمة أو وسّع المساحة قبل ما رفع الماستر يتوقف."
                )
                has_warning = True
                append_audit_log({
                    "action": "gdrive_quota_warning",
                    "percent": quota["percent"],
                    "threshold": GDRIVE_QUOTA_ALERT_PERCENT,
                    "usage": int(quota["usage"]),
                    "limit": int(quota["limit"]),
                })
        else:
            lines.append("☁️ مساحة Google Drive: ⚠️ تعذّر قراءة حصة التخزين (تفصيل اختياري — مش عطل نشر)")
    # V4.50 (بند 5): Pexels مش إجباري طالما Pixabay موجود — الرسالة كانت مضللة وبتحوّل التقرير لإنذار.
    if PEXELS_API_KEY and PIXABAY_API_KEY:
        media_line = "🎥 Pexels: ✅ | Pixabay: ✅ (توزيع 70/30)"
    elif PEXELS_API_KEY:
        media_line = "🎥 Pexels: ✅ | Pixabay: ⚠️ مش مضبوط (اختياري — التوزيع 100% Pexels)"
    elif PIXABAY_API_KEY:
        media_line = "🎥 Pexels: ⚠️ مش مضبوط (اختياري — التوزيع 100% Pixabay) | Pixabay: ✅"
    else:
        # تحذير مش إنذار أحمر: البوابة الحقيقية لمفاتيح الميديا هي preflight (require_media).
        media_line = "⚠️ Pexels وPixabay مش مضبوطين — الريلز مش هتتولد (مطلوب مفتاح واحد على الأقل)"
    lines.append(media_line)
    lines.append(f"🎙️ الصوت: {TTS_PROVIDER} | 🔇 الموسيقى: 0%")
    # V4.45 (بند 3): حجم الذاكرة والنسخة الاحتياطية الأسبوعية — حماية الريبو من التضخم الصامت.
    footprint = check_memory_footprint()
    foot_line = f"🗂️ حجم الذاكرة: memory/ {footprint['memory_mb']}MB"
    if footprint.get("backup_mb") is not None:
        foot_line += f" | النسخة الاحتياطية {footprint['backup_mb']}MB"
        if footprint.get("backup_source") == "state":
            foot_line += f" (قياس مسجّل {footprint.get('backup_recorded_at') or 'بلا تاريخ'} من evolve_job)"
    else:
        foot_line += " | النسخة الاحتياطية: مفيش قياس مسجّل لسه"
    lines.append(foot_line)
    # V4.47 (بند 3): حجم السجل التاريخي (أرشيف تدوير audit_log) في سطر واحد — عدد القيود + الحجم المضغوط.
    try:
        arch_stats = get_audit_archive_stats()
    except Exception as arch_exc:
        arch_stats = {}
        log_warning("publisher", "health audit archive stats", arch_exc)
    if arch_stats.get("exists"):
        lines.append(f"🗄️ أرشيف السجل: {int(arch_stats.get('entries') or 0)} قيد | {arch_stats.get('size_kb', 0.0)}KB")
    else:
        lines.append("🗄️ أرشيف السجل: فاضي (لسه مفيش تدوير)")
    if not footprint.get("ok"):
        for foot_warn in footprint.get("warnings") or []:
            lines.append(f"🚨 {foot_warn} — راجع الملفات الكبيرة قبل ما الريبو/النسخ يتضخم.")
        has_warning = True
        append_audit_log({
            "action": "memory_footprint_warning",
            "memory_mb": footprint.get("memory_mb"),
            "backup_mb": footprint.get("backup_mb"),
            "backup_source": footprint.get("backup_source"),
            "backup_recorded_at": footprint.get("backup_recorded_at"),
            "thresholds": footprint.get("thresholds"),
            "warnings": footprint.get("warnings"),
        })

    if network_errors >= 2:
        lines.insert(1, "⚠️ الفحص اليومي نفسه لم يتمكن من الوصول لخدمات ميتا بسبب انقطاع/عطل شبكة عام — راجع الاتصال أو حالة السيرفر.")

    append_audit_log({
        "action": "health_check",
        "has_warning": has_warning,
        "network_errors": network_errors,
        "summary": " | ".join(lines[1:6])[:320],
    })

    if not alert_only_if_warning or has_warning:
        report_txt = "\n".join(lines)
        # V4.78 (بند ٦٤-٦٥): تقرير الصحة بيتكرر كل ساعة (worker scheduled) — بوابة واحدة بمفتاح يومي.
        # فشل توكن Drive نوع مستقل، ولوحده مايخلّيش تقرير الصحة الكامل يتبعت كل مرة.
        from core import alerts as _alerts
        _txt_l = report_txt.lower()
        _drive_only = any(k in _txt_l for k in ("drive", "oauth", "refresh token", "توكن")) and not any(
            k in _txt_l for k in ("instagram", "facebook", "meta", "انستجرام", "فيسبوك"))
        _kind = "drive_oauth" if _drive_only else "health"
        _day = _alerts.today_key()
        if not _alerts.should_send_alert(_alerts.alert_key(_kind, _day), 24 * 3600):
            print(f"HEALTH_ALERT_DEDUPED: kind={_kind} date={_day}", flush=True)
            append_audit_log({"action": "health_alert_deduped", "kind": _kind, "date": _day})
            return
        res = notify(report_txt, chat_id=chat_id, silent=False)
        if not res or not res.get("ok"):
            print(f"[health] الفحص اليومي لم يتمكن من إرسال التقرير لتليجرام (انقطاع شبكة كامل). التقرير:\n{report_txt}")
            log_warning("publisher", "check_system_health telegram delivery failed (full outage)", str(res))


def send_rich_status_report(chat_id: str = ""):
    """تقرير حالة غني لـ /status: يعمل بأمان حتى عند تلف أو قفل published.json ويعرض سبب الإيقاف بوضوح."""
    paused, reason = is_system_paused()
    history_err = ""
    try:
        history = load_published_history()
        _, cnt_24h = can_publish_within_daily_limit()
    except RuntimeError as h_exc:
        history = []
        cnt_24h = 0
        history_err = str(h_exc)[:180]
        paused, reason = is_system_paused()
    series = load_series_state()
    strategy = load_strategy()
    sched = load_schedule_state()
    audits = _read_json(AUDIT_LOG_FILE, [], critical=False)
    last_warn = next((a for a in reversed(audits) if a.get("action") == "warning" or a.get("status") == "failed"), None)

    last_post = history[-1] if history else None
    last_post_line = (f"⚠️ سجل النشر معزول/تالف: {history_err}" if history_err else (f"«{last_post.get('title')}» ({last_post.get('format')})" if last_post else "لا يوجد منشورات منشورة بعد"))
    last_err_line = (
        f"{last_warn.get('component', last_warn.get('action'))}: {str(last_warn.get('error') or last_warn.get('errors') or '')[:120]}"
        if last_warn
        else "لا توجد أخطاء مسجلة ✅"
    )

    weekly_skipped = count_skipped_slots_last_7_days()
    if sched.get("last_skipped_reason"):
        skipped_line = (
            f"• السلوتات المتخطّاة (آخر 7 أيام): {weekly_skipped} | "
            f"آخرها: {sched.get('last_skipped_slot')} ({sched.get('last_skipped_at')}) — {sched.get('last_skipped_reason')}\n"
        )
    else:
        skipped_line = f"• السلوتات المتخطّاة (آخر 7 أيام): {weekly_skipped}\n"

    recent_reels = get_recent_reel_attempts(limit=3)
    if recent_reels:
        reels_str = " | ".join(
            f"{'✅' if r.get('status') == 'ok' else '❌'} {r.get('title', 'ريلز')[:24]} ({r.get('elapsed_s', 0)}ث)"
            for r in recent_reels
        )
        reels_line = f"• آخر 3 محاولات ريلز: {reels_str}\n"
    else:
        reels_line = ""

    ah = load_analytics_history()
    snaps = ah.get("snapshots") or []
    if snaps:
        ls = snaps[-1]
        flags = []
        if ls.get("rate_limited"):
            flags.append("429")
        if ls.get("permission_missing"):
            flags.append("نقص صلاحية")
        if ls.get("network_errors"):
            flags.append("خطأ شبكة")
        flag_str = f" [⚠️ {'، '.join(flags)}]" if flags else ""
        analytics_line = f"• آخر سحب تحليلات: {ls.get('date_cairo', '')} — عدد النداءات: {int(ls.get('api_calls') or 0)}{flag_str}\n"
    else:
        analytics_line = "• آخر سحب تحليلات: لم يُسحب بعد\n"

    th_low, th_high, th_cal = get_semantic_thresholds()
    win_hooks = get_recent_winning_hooks(limit=5)
    if win_hooks:
        hooks_fmt = "\n".join(f"  - [{int(h.get('score') or 0)}/100] {str(h.get('hook') or '')[:55]}" for h in win_hooks)
        hooks_line = f"• آخر {len(win_hooks)} خطافات فائزة:\n{hooks_fmt}\n"
    else:
        hooks_line = ""

    q_sum = get_queue_status_summary()
    wv_list = q_sum["waiting_voice"]
    we_list = q_sum["voice_exhausted"]
    wa_list = q_sum["waiting_approval"]
    fu_list = q_sum["failed_or_uncertain"]
    pb_list = q_sum.get("permanently_blocked") or []

    voice_wait_str = (
        f"{len(wv_list)} تلقائي (" + "، ".join(f"#{x['pkg_id']} [محاولة {x['attempts']}]" for x in wv_list[:3]) + ")"
        if wv_list else "0"
    )
    voice_exh_str = (
        f" | ⏸️ استنفد المحاولات: {len(we_list)} (" + "، ".join(f"#{x['pkg_id']}" for x in we_list[:3]) + ")"
        if we_list else ""
    )
    approval_str = (
        f"{len(wa_list)} (" + "، ".join(f"#{x['pkg_id']} «{x['title'][:28]}»" for x in wa_list[:3]) + ")"
        if wa_list else "0"
    )
    failed_str = (
        f"{len(fu_list)} (" + "، ".join(f"#{x['pkg_id']}" for x in fu_list[:4]) + ")"
        if fu_list else "0"
    )
    # V4.68 (بند ٣): المقفولة نهائياً (مسودة محلية غير متحققة) مالهاش علاقة بالموافقة — سطر مستقل.
    pb_str = (
        f"{len(pb_list)} (" + "، ".join(f"#{x['pkg_id']}" for x in pb_list[:4]) + ")"
        if pb_list else "0"
    )
    v_rot = load_voice_rotation_state()
    next_v_id = VOICE_ROTATION_IDS[int(v_rot.get("next_index") or 0) % len(VOICE_ROTATION_IDS)]
    last_ig_v = get_last_published_reel_voice_for_platform("ig").get("voice") or "—"
    last_fb_v = get_last_published_reel_voice_for_platform("fb").get("voice") or "—"
    last_tg_v = get_last_published_reel_voice_for_platform("tg").get("voice") or "—"
    queue_state_block = (
        f"• 🎙️ مستني الصوت (تدوير 4 أصوات): {voice_wait_str}{voice_exh_str}\n"
        f"• 🔁 دور الصوت القادم: {format_voice_label_ar(next_v_id)} | آخر منشور IG={format_voice_label_ar(last_ig_v)} | FB={format_voice_label_ar(last_fb_v)} | TG={format_voice_label_ar(last_tg_v)}\n"
        f"• ⏳ مستني الموافقة: {approval_str}\n"
        f"• 🔒 مقفولة نهائياً (مسودة محلية غير متحققة): {pb_str}\n"
        f"• ⚠️ فشل / غير مؤكد: {failed_str}\n"
    )

    msg = (
        f"📊 لوحة حالة HekayaX | حكاية X (V{APP_VERSION})\n\n"
        f"• Kill Switch: {'🛑 متوقف (' + reason + ')' if paused else '✅ نشط'}\n"
        f"{queue_state_block}"
        f"• منشورات آخر 24 ساعة: {cnt_24h}/{MAX_DAILY_POSTS}\n"
        f"• آخر منشور: {last_post_line}\n"
        f"• السلسلة الحالية: الموسم {series.get('season_number', 1)} «{series.get('season_name', '')}» — حلقة منشورة: {series.get('episode_number', 0)}\n"
        f"• آخر جدول صباحي: {sched.get('last_morning_date') or 'لم يُشغّل بعد'} | مسائي (8–10 م): {sched.get('last_evening_date') or 'لم يُشغّل بعد'}\n"
        f"{analytics_line}"
        f"{skipped_line}"
        f"{reels_line}"
        f"{hooks_line}"
        f"• عتبات التكرار الدلالي ({GEMINI_EMBEDDING_MODEL}/{EMBEDDING_DIM}d): {th_low:.2f}–{th_high:.2f} ({'معايرة على بياناتك ✅' if th_cal else 'افتراضية — عايرها بعد 20 منشوراً عبر calibrate_embeddings.py'})\n"
        f"• عدّاد أعطال مزوّدي AI: {int(strategy.get('consecutive_llm_failures') or 0)}/4\n"
        f"• آخر تحذير/خطأ: {last_err_line}"
    )
    print(msg)
    res = notify(msg, chat_id=chat_id, silent=False)
    if not res or not res.get("ok"):
        log_warning("publisher", "send_rich_status_report telegram delivery", f"Telegram sendMessage returned: {res}")


def has_recent_platform_post_within_hours(hours: float = 4) -> tuple[bool, str]:
    """
    حارس إضافي على منصة ميتا نفسها عند AUTO_PUBLISH المجدول:
    لو فشل git push في تشغيل سابق، يتحقق من آخر منشور على فيسبوك/إنستجرام خلال آخر 4 ساعات لمنع النشر المكرر.
    """
    import datetime as _dt
    # V5.29 (بند ٥٠٢): الحارس كان **ميت**: المتصل بيبعت 25/60 = 0.4167 ساعة، وint(0.4167)=0
    # ⇒ cutoff = الآن ⇒ الشرط مستحيل يتحقق. دلوقتي بالثواني وبـfloat.
    cutoff = now_utc() - _dt.timedelta(seconds=float(hours) * 3600.0)
    try:
        if FB_PAGE_ID and FB_PAGE_TOKEN:
            r = HTTP_GET.get(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{FB_PAGE_ID}/posts",
                params={"fields": "id,created_time", "limit": 1, "access_token": FB_PAGE_TOKEN},
                timeout=15,
            )
            if r.ok:
                data = r.json().get("data") or []
                if data and data[0].get("created_time"):
                    ts = _dt.datetime.strptime(data[0]["created_time"], "%Y-%m-%dT%H:%M:%S%z")
                    if ts >= cutoff:
                        return True, f"fb_recent:{data[0]['id']}"
    except Exception as exc:
        log_warning("publisher", "has_recent_platform_post_within_hours(fb)", exc)

    try:
        if IG_USER_ID and IG_ACCESS_TOKEN:
            r = HTTP_GET.get(
                f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}/media",
                params={"fields": "id,timestamp", "limit": 1, "access_token": IG_ACCESS_TOKEN},
                timeout=15,
            )
            if r.ok:
                data = r.json().get("data") or []
                if data and data[0].get("timestamp"):
                    ts = _dt.datetime.strptime(data[0]["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
                    if ts >= cutoff:
                        return True, f"ig_recent:{data[0]['id']}"
    except Exception as exc:
        log_warning("publisher", "has_recent_platform_post_within_hours(ig)", exc)

    return False, ""


def process_due_publish_retries(chat_id: str = "") -> list[dict]:
    paused, _ = is_system_paused()
    if paused:
        return []
    # Reconcile durable holds even if no package is already in retry_queue.json.
    for platform in ("ig", "fb", "tg"):
        recover_post_error_unverified_locks(platform, chat_id=chat_id)
    if is_system_paused()[0]:
        return []
    due = get_due_publish_retries()
    results = []
    for item in due:
        pid = item.get("pkg_id", "")
        plat = item.get("platform", "")
        if not pid or plat not in ("ig", "fb", "tg"):
            continue
        if is_system_paused()[0]:
            break
        current = get_retry_queue_entry(pid, plat, strict=True)
        if current and int(current.get("next_retry_ts") or 0) > int(time.time()):
            continue
        if (get_publish_inflight_locks().get(f"{pid}:{plat}") or {}).get("status") == "uncertain":
            continue
        try:
            pub_outcome = execute_publish_package(pkg_id=pid, target=plat, chat_id=chat_id, is_auto=True, propagate_tg_exception=True)
            if plat == "tg" and pub_outcome == "failed":
                clear_publish_retry(pid, plat)
            if pub_outcome in ("blocked", "paused"):
                st_lbl = pub_outcome
            elif pub_outcome in ("deferred_same_voice", "capped", "deferred_ig_quota"):
                # تأجيل موعد المحاولة القادمة في retry_queue.json مع سقف تأجيلات (MAX_PUBLISH_DEFER_CYCLES) والتمييز عن غياب المدخل!
                still_queued, defer_cnt = defer_publish_retry(pid, plat, delay_sec=1800, reason=f"مؤجّل مؤقتاً ({pub_outcome})")
                if still_queued:
                    st_lbl = pub_outcome
                elif defer_cnt > 0:
                    notify(
                        f"⏹️ تم إيقاف إعادة المحاولة التلقائية للحزمة #{pid} على {plat.upper()} "
                        f"بعد تجاوز سقف التأجيلات ({MAX_PUBLISH_DEFER_CYCLES} تأجيلات فعلية — المحاولة {defer_cnt}) بسبب: {pub_outcome}.\n"
                        f"• يمكنك المراجعة وإعادة النشر يدوياً متى شئت.",
                        chat_id=chat_id,
                        silent=False,
                    )
                    st_lbl = f"{pub_outcome}_exhausted"
                else:
                    # المدخل غير موجود بالفعل في retry_queue.json -> لا يُرسل إشعار استنفاد خاطئ!
                    st_lbl = f"{pub_outcome}_not_queued"
            elif pub_outcome in ("failed", "uncertain", "skipped_idempotent"):
                st_lbl = pub_outcome
            elif pub_outcome in ("published", "partial"):
                st_lbl = "retried"
            else:
                st_lbl = str(pub_outcome or "no_publish_outcome")
            results.append({"pkg_id": pid, "platform": plat, "status": st_lbl})
        except TelegramChannelPublishException as exc:
            results.append({"pkg_id": pid, "platform": exc.platform, "status": "publish_exception", "error": str(exc),
                            "notified": getattr(exc, "hekayax_notified", False)})
        except FileNotFoundError:
            clear_publish_retry(pid, plat)
        except Exception as exc:
            log_warning("publisher", f"retry_pending({pid}:{plat})", exc)
            results.append({"pkg_id": pid, "platform": plat, "status": "error", "error": redact_secrets(str(exc))[:160]})
    return results

