import json
import shutil
import time
from pathlib import Path

import requests

from core.config import FPS, BASE_DIR, CHAT_ID, HTTP_GET, HTTP_POST, TELEGRAM_BOT_TOKEN, TELEGRAM_CHANNEL_ID, TG_429_MAX_INLINE_WAIT_SEC, redact_secrets
from core.memory import alerts_test_mode, log_alert_locally, log_warning
from core.quote_guard import unverified_source_reason

# V4.43 (بند 5): إعادة محاولة واحدة للأخطاء العابرة فقط (5xx / اتصال / timeout) — مش للأخطاء الدائمة (401/403/400/429).
TG_RETRY_ATTEMPTS = 2
TG_RETRY_BACKOFF_SEC = 0.8
TG_TRANSIENT_STATUS = frozenset({500, 502, 503, 504})
# الأفعال اللي بتغيّر حالة المحادثة: الـtimeout بعد الإرسال عليها معناه «مش عارف إذا وصل»، فممنوع نعيدها
# (إعادة الإرسال هنا بتعمل بوست مكرر في القناة). المسار الآمن ليها موجود بالفعل في publisher (ledger/uncertain).
TG_NON_IDEMPOTENT_METHODS = frozenset({
    "sendMessage", "sendPhoto", "sendVideo", "sendAnimation", "sendDocument", "sendAudio",
    "sendVoice", "sendMediaGroup", "sendLocation", "sendVenue", "sendPoll", "sendSticker",
    "copyMessage", "forwardMessage",
})


def _tg_is_transient_exception(exc: Exception, method: str) -> bool:
    """الخطأ العابر اللي يجوز نعيده: اتصال ماوصلش للسيرفر (يشمل ConnectTimeout)، أو 5xx/timeout لأفعال آمنة الإعادة."""
    if isinstance(exc, requests.exceptions.ConnectionError):
        return True
    if isinstance(exc, requests.exceptions.Timeout):
        return method not in TG_NON_IDEMPOTENT_METHODS
    return False


def _tg_rewind_files(files) -> None:
    """إعادة مؤشر الملفات قبل المحاولة التانية (الملف بيكون اتقرأ بالكامل في المحاولة الأولى)."""
    if not files:
        return
    try:
        for value in files.values():
            if isinstance(value, tuple):
                for part in value:
                    if hasattr(part, "seek"):
                        part.seek(0)
            elif hasattr(value, "seek"):
                value.seek(0)
    except Exception:
        pass


def _tg_retry_after_sec(res) -> float | None:
    """
    V4.44 (بند 9): استخراج مدة الانتظار من رد 429 — `parameters.retry_after` أو هيدر `Retry-After`.
    بترجع None لو الرد مفيهوش رقم واضح (فنسلّم الرد زي ما هو).
    """
    try:
        body = res.json() if getattr(res, "text", "") else {}
    except Exception:
        body = {}
    candidates = []
    if isinstance(body, dict):
        params = body.get("parameters")
        if isinstance(params, dict):
            candidates.append(params.get("retry_after"))
        candidates.append(body.get("retry_after"))
    headers = getattr(res, "headers", None) or {}
    try:
        candidates.append(headers.get("Retry-After") or headers.get("retry-after"))
    except Exception:
        pass
    for raw in candidates:
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if val >= 0:
            return val
    return None


# V4.77 (بند ١٣): حارس إرسال على جانب الإرسال — نفس (المحادثة + نص الرسالة + الأزرار) في نافذة
# قصيرة = رسالة مكررة. بيمنع الازدواج اللي بيجي من إعادة تشغيل أو إعادة محاولة على مستوى الوركفلو
# (إعادة المحاولة الداخلية على مستوى HTTP في tg_call نفسها مابتتأثرش — الفحص بيحصل مرة عند الدخول).
TG_SEND_DEDUPE_WINDOW_SEC = 600
_RECENT_SENDS: dict[str, float] = {}
_RECENT_SENDS_MAX = 400


def _send_dedupe_key(payload: dict) -> str:
    import hashlib as _hashlib
    chat = str((payload or {}).get("chat_id") or "")
    text = str((payload or {}).get("text") or (payload or {}).get("caption") or "")
    markup = json.dumps((payload or {}).get("reply_markup") or {}, ensure_ascii=False, sort_keys=True)
    return _hashlib.sha256(f"{chat}|{text}|{markup}".encode("utf-8")).hexdigest()[:24]


def _prune_recent_sends(now: float) -> None:
    for key, ts in list(_RECENT_SENDS.items()):
        if now - ts >= TG_SEND_DEDUPE_WINDOW_SEC:
            _RECENT_SENDS.pop(key, None)
    while len(_RECENT_SENDS) > _RECENT_SENDS_MAX:
        _RECENT_SENDS.pop(next(iter(_RECENT_SENDS)), None)


def reset_send_dedupe_for_tests() -> None:
    """تصفير الحارس بين الاختبارات (حالة عملية في الموديول)."""
    _RECENT_SENDS.clear()


def _record_send(key: str) -> None:
    now = time.time()
    _prune_recent_sends(now)
    _RECENT_SENDS[key] = now


def _recent_send_duplicate(key: str) -> bool:
    now = time.time()
    _prune_recent_sends(now)
    ts = _RECENT_SENDS.get(key)
    return bool(ts) and (now - ts) < TG_SEND_DEDUPE_WINDOW_SEC


def tg_call(method: str, payload: dict | None = None, files: dict | None = None, timeout: int = 35) -> dict:
    if not TELEGRAM_BOT_TOKEN:
        return {}
    # V4.77 (بند ١٣): رسالة نصية مكررة خلال ١٠ دقايق مبتتبعتش تاني — بتتسجل في اللوج والتقرير.
    dedupe_key = ""
    if method == "sendMessage" and not files and isinstance(payload, dict):
        dedupe_key = _send_dedupe_key(payload)
        if _recent_send_duplicate(dedupe_key):
            log_warning("telegram_ui", "duplicate_send_suppressed",
                        f"رسالة مكررة اتلغت (نفس النص في آخر {TG_SEND_DEDUPE_WINDOW_SEC} ث): "
                        f"{str(payload.get('text') or '')[:80]}")
            try:
                from core.memory import append_audit_log as _audit
                _audit({"action": "telegram_duplicate_send_suppressed",
                        "chat_id": str(payload.get("chat_id") or ""),
                        "text_head": str(payload.get("text") or "")[:120]})
            except Exception:  # noqa: BLE001
                pass
            return {"ok": True, "suppressed": True, "duplicate": True}
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    last_exc: Exception | None = None
    rate_limited_retry_used = False
    for attempt in range(TG_RETRY_ATTEMPTS):
        is_last = attempt >= TG_RETRY_ATTEMPTS - 1
        try:
            if files:
                r = HTTP_POST.post(url, data=payload or {}, files=files, timeout=timeout)
            else:
                r = HTTP_POST.post(url, json=payload or {}, timeout=timeout)
            status = int(getattr(r, "status_code", 200) or 200)
            # V4.44 (بند 9): 429 مش «فشل نهائي» — ننام مدة retry_after ونعيد مرة واحدة،
            # وبشرط إن المدة معقولة (<= TG_429_MAX_INLINE_WAIT_SEC) عشان ما نعلّقش تشغيل Actions.
            # أي مدة أطول بترجع للمتصل في شكل رد 429 عادي عشان retry_queue يتولاها.
            if status == 429 and not rate_limited_retry_used and not is_last:
                wait_s = _tg_retry_after_sec(r)
                if wait_s is not None and wait_s <= float(TG_429_MAX_INLINE_WAIT_SEC):
                    rate_limited_retry_used = True
                    log_warning(
                        "telegram_ui",
                        f"tg_call({method}) HTTP 429 — انتظار {wait_s:g}ث وإعادة محاولة واحدة",
                        f"retry_after={wait_s:g}",
                    )
                    _tg_rewind_files(files)
                    if wait_s > 0:
                        time.sleep(wait_s)
                    continue
                log_warning(
                    "telegram_ui",
                    f"tg_call({method}) HTTP 429 بمدة {wait_s if wait_s is not None else 'غير معروفة'} ث — فوق السقف المسموح ({TG_429_MAX_INLINE_WAIT_SEC} ث)، الرد بيرجع للمُجدوِل",
                    f"retry_after={wait_s}",
                )
            if status in TG_TRANSIENT_STATUS and not is_last:
                log_warning("telegram_ui", f"tg_call({method}) HTTP {status} — إعادة محاولة عابرة {attempt + 2}/{TG_RETRY_ATTEMPTS}", f"status_code={status}")
                _tg_rewind_files(files)
                time.sleep(TG_RETRY_BACKOFF_SEC * (attempt + 1))
                continue
            if dedupe_key and status < 300:
                _record_send(dedupe_key)
            return r.json() if r.text else {}
        except Exception as exc:
            last_exc = exc
            if not is_last and _tg_is_transient_exception(exc, method):
                log_warning("telegram_ui", f"tg_call({method}) خطأ عابر — إعادة محاولة {attempt + 2}/{TG_RETRY_ATTEMPTS}", exc)
                _tg_rewind_files(files)
                time.sleep(TG_RETRY_BACKOFF_SEC * (attempt + 1))
                continue
            log_warning("telegram_ui", f"tg_call({method})", exc)
            return {}
    if last_exc is not None:
        log_warning("telegram_ui", f"tg_call({method}) فشلت كل المحاولات", last_exc)
    return {}


# V4.68 (بند ٥): أخطاء تليجرام اللي معناها «الرسالة اللي بنعدّلها مش موجودة».
# في الحالة دي مفيش فايدة من إعادة المحاولة — لازم تتبعت معاينة جديدة كاملة.
# V4.78 (بند ٦٣): مطابقة على **العبارة الكاملة** مش بادئة عامة. الـmarker القديم
# "bad request: message" كان بيمطّ تليجرام على «Bad Request: message is not modified» (وهو رد
# على تعديل بنفس المحتوى = دليل إن الرسالة **موجودة**)، فخمس معاينات شغالة اتسجلت
# «message gone» ومسار إعادة الإرسال اترفض بحاجز الساعة.
_MISSING_MESSAGE_MARKERS = (
    "message to edit not found",
    "message can't be edited",
    "message_id_invalid",
    "message identifier not specified",
    "message not found",
    "replied message not found",
    "message to delete not found",
)
# ردود معناها «الرسالة موجودة ومحصلش تغيير» — مش غياب أبداً.
_MESSAGE_EXISTS_MARKERS = (
    "message is not modified",
    "message content and reply markup are exactly the same",
)
# مطابقة «bad request: message …» بس للحالات المعروفة دي، مش كبادئة عامة.
_MISSING_BAD_REQUEST_SUFFIXES = (
    "bad request: message to edit not found",
    "bad request: message can't be edited",
    "bad request: message not found",
)


def is_missing_message_error(exc_or_text) -> bool:
    """هل الخطأ معناه إن الرسالة نفسها مش موجودة (مش مشكلة شبكة ولا صلاحية)؟"""
    txt = str(exc_or_text or "").lower()
    # V4.78 (بند ٦٣): «not modified» = الرسالة موجودة بنفس المحتوى — ترجع False قبل أي مطابقة.
    if any(marker in txt for marker in _MESSAGE_EXISTS_MARKERS):
        return False
    if any(marker in txt for marker in _MISSING_MESSAGE_MARKERS):
        return True
    if any(marker in txt for marker in _MISSING_BAD_REQUEST_SUFFIXES):
        return True
    # أي رد غير معروف مابيتعاملش كغياب — بيتسجل ويعدّي (عشان مايفتحش مسار إعادة إرسال).
    if txt.strip():
        print(f"TELEGRAM_UNKNOWN_ERROR: {txt[:200]}", flush=True)
    return False


def edit_reply_markup_status(
    chat_id_val: str | int | None,
    message_id_val: str | int | None,
    reply_markup: dict,
    *,
    context: str = "edit_reply_markup",
    tg_call_fn=None,
) -> str:
    """زي safe_edit_reply_markup بس بيرجّع الحالة: ok | missing | failed (V4.68)."""
    cid = str(chat_id_val or "").strip()
    mid_raw = str(message_id_val or "").strip()
    if not cid or not mid_raw:
        return "missing"
    try:
        mid_int = int(mid_raw)
    except (ValueError, TypeError) as exc:
        log_warning("telegram_ui", context, f"invalid non-numeric message_id={mid_raw!r}: {exc}")
        return "missing"
    caller = tg_call_fn if callable(tg_call_fn) else tg_call
    try:
        res = caller("editMessageReplyMarkup", {"chat_id": cid, "message_id": mid_int, "reply_markup": reply_markup})
    except Exception as exc:  # noqa: BLE001
        if is_missing_message_error(exc):
            log_warning("telegram_ui", context, f"message gone ({mid_int}): {redact_secrets(str(exc))[:160]}")
            return "missing"
        log_warning("telegram_ui", context, redact_secrets(str(exc)))
        return "failed"
    if isinstance(res, dict) and res.get("ok") is False:
        desc = f"{res.get('description') or ''} {res.get('error_code') or ''}"
        if is_missing_message_error(desc):
            log_warning("telegram_ui", context, f"message gone ({mid_int}): {redact_secrets(desc)[:160]}")
            return "missing"
        # V4.78 (بند ٦٣): رد غير معروف = «failed» ومش مسار غياب — وبنسجّله بالكود والوصف.
        print(f"TELEGRAM_UNKNOWN_ERROR: code={res.get('error_code')} "
              f"description={redact_secrets(str(res.get('description') or ''))[:200]}", flush=True)
        return "failed"
    return "ok"


class PreviewMediaMissing(RuntimeError):
    """V4.78 (بند ٧٢): ميديا الحزمة مش موجودة — ممنوع نبعت نص ونقول معاينة."""


class PreviewSendFailed(RuntimeError):
    """V4.78 (بند ٦٩): فشل إرسال معاينة — بيرفع بصوت عالي بدل رجوع صامت."""


def resend_package_preview(pkg: dict, *, manual_request: bool = False,
                           reason: str = "manual_request") -> dict:
    """V4.68 (بند ٥): معاينة جديدة كاملة لما الرسالة القديمة مش موجودة، مع تحديث control_message_id.

    V4.78 (بند ٦٩): إعادة إرسال بطلب يدوي من المالك بتتجاوز حاجز الساعة **مرة واحدة**، والرد
    بيتحقق من `result` نفسه (PREVIEW_SENT_VERIFIED) وبيتأكد إن الشات موصل (getChat).
    """
    if not isinstance(pkg, dict):
        return {"ok": False, "reason": "bad_pkg"}
    pid = str(pkg.get("pkg_id") or "").strip()
    chat = str(pkg.get("chat_id") or CHAT_ID or "").strip()
    if not pid or not chat:
        return {"ok": False, "reason": "no_chat_or_pkg"}
    _old_control = str(pkg.get("control_message_id") or "")
    # V4.69 (عيب ١): حاجز التكرار — معاينة اتبعتت في آخر ساعة = ممنوع إرسال تاني.
    # V4.78 (بند ٦٩): الطلب اليدوي بيتجاوزه مرة واحدة، وبتجاوز صريح متسجل.
    try:
        from core.preview_recovery import preview_sent_recently

        if preview_sent_recently(pkg):
            if manual_request:
                print(f"PREVIEW_RESEND_OVERRIDE: pkg={pid} old_msg={_old_control} reason={reason}", flush=True)
                try:
                    append_audit_log({"action": "preview_resend_override", "pkg_id": pid,
                                      "old_msg": _old_control, "reason": reason})
                except Exception:  # noqa: BLE001
                    pass
            else:
                log_warning("telegram_ui", f"resend_preview({pid})",
                            "اتخطّى: معاينة اتبعتت للحزمة دي في آخر ساعة (منع التكرار)")
                return {"ok": False, "reason": "recent"}
    except Exception:  # noqa: BLE001 - الحاجز مش حرج؛ لو وقع بنكمل بالمسار العادي
        pass
    _unv = unverified_source_reason(pkg)
    if pkg.get("publish_blocked") or _unv:
        kb = build_blocked_keyboard(pid, str(pkg.get("publish_block_reason") or _unv or ""))
    else:
        kb = build_publish_keyboard(
            str(pkg.get("format") or "reel"), pid,
            already_published=pkg.get("published_state", ""),
            platform_statuses=pkg.get("platform_statuses"),
            tg_crosspost_status=str(pkg.get("tg_crosspost_status") or ""),
        )
    caption = str(pkg.get("caption") or pkg.get("preview_caption") or pkg.get("post_text") or pkg.get("title") or "")
    # V4.70: ممنوع أي سطر واجهة جوه نص الرسالة — الـworker بياخد نص الرسالة كـoverride_caption وقت
    # الضغط على «نشر»، فأي سطر هنا بيوصل للكابشن المنشور (ده اللي حصل في #47103b95).
    from core.caption_guard import guard_caption as _guard_caption

    caption = _guard_caption(caption)["caption"] or caption
    text = caption.strip()
    file_ids = [str(x) for x in (pkg.get("file_ids") or []) if x]
    fmt = str(pkg.get("format") or "")
    # V4.78 (بند ٧٢): المعاينة تتبعت **بشكل الحزمة نفسها** — ريل بفيديو، كاروسيل بألبوم صور،
    # بطاقة/ستوري بصورة، وبوست نص. قبل كده أي نوع غير الريل كان بيتبعت نص، فالمالك كان بيشوف
    # «بوست نص» بدل الريل اللي طلبه (وده سبب سكوت الصفحة ٦ أيام).
    _send_method = "sendMessage"
    _fmt_l = str(fmt or "").lower()
    _is_reel = _fmt_l in ("reel", "reels", "video")
    _is_carousel = _fmt_l in ("carousel", "slides", "carousel_post")
    _is_photo = _fmt_l in ("card", "story", "story_photo", "photo", "image")
    if _is_reel:
        _send_method = "sendVideo"
        if not file_ids:
            print(f"PREVIEW_MEDIA_MISSING: pkg={pid} type={_fmt_l} expected=video file_ids=[] "
                  "reason=مفيش ملف فيديو مرفوع للحزمة", flush=True)
            raise PreviewMediaMissing(f"معاينة الريل #{pid} ملهاش فيديو (file_ids فاضي) — ممنوع إرسال نص مكان الفيديو")
    elif _is_carousel:
        _send_method = "sendMediaGroup"
        if len(file_ids) < 2:
            print(f"PREVIEW_MEDIA_MISSING: pkg={pid} type={_fmt_l} expected=2+ photos file_ids={file_ids} "
                  "reason=الكاروسيل محتاج صورتين على الأقل", flush=True)
            raise PreviewMediaMissing(f"معاينة الكاروسيل #{pid} محتاجة صورتين على الأقل (عندنا {len(file_ids)})")
    elif _is_photo:
        _send_method = "sendPhoto"
        if not file_ids:
            print(f"PREVIEW_MEDIA_MISSING: pkg={pid} type={_fmt_l} expected=image file_ids=[] "
                  "reason=مفيش صورة مرفوعة للحزمة", flush=True)
            raise PreviewMediaMissing(f"معاينة {_fmt_l} #{pid} ملهاش صورة (file_ids فاضي)")
    try:
        if _is_reel:
            res = tg_call("sendVideo", {"chat_id": chat, "video": file_ids[0], "caption": text[:1024], "reply_markup": kb})
        elif _is_carousel:
            _media = [{"type": "photo", "media": fid} for fid in file_ids[:10]]
            res = tg_call("sendMediaGroup", {"chat_id": chat, "media": json.dumps(_media, ensure_ascii=False)})
        elif _is_photo:
            res = tg_call("sendPhoto", {"chat_id": chat, "photo": file_ids[0], "caption": text[:1024], "reply_markup": kb})
        else:
            res = tg_call("sendMessage", {"chat_id": chat, "text": text[:4000], "reply_markup": kb,
                                          "disable_web_page_preview": True})
    except Exception as exc:  # noqa: BLE001
        log_warning("telegram_ui", f"resend_preview({pid})", redact_secrets(str(exc)))
        return {"ok": False, "reason": "send_failed"}
    # V4.78 (بند ٦٩): إثبات الإرسال من رد تليجرام نفسه — مش من نجاح النداء.
    _result = (res or {}).get("result") if isinstance(res, dict) else None
    if _send_method == "sendMediaGroup" and isinstance(_result, list):
        # الألبوم بيرجّع list؛ أول رسالة هي اللي بنمسكها كرسالة تحكم، والكابشن والأزرار
        # بيتبعتوا في رسالة منفصلة مربوطة بيها (تليجرام مابيدعمش أزرار على sendMediaGroup).
        _first = next((m for m in _result if isinstance(m, dict)), None)
        _mid_album = (_first or {}).get("message_id")
        if not _mid_album:
            print(f"PREVIEW_SEND_FAILED: pkg={pid} error_code=album_incomplete description=مفيش message_id",
                  flush=True)
            raise PreviewSendFailed(f"ألبوم الكاروسيل #{pid} رجع بدون message_id")
        _album_ids = [(m.get("photo") or [{}])[-1].get("file_id", "") for m in _result if isinstance(m, dict)]
        _alb_cap = text[:4000] or "—"
        _alb_res = tg_call("sendMessage", {"chat_id": chat, "text": _alb_cap, "reply_markup": kb,
                                          "disable_web_page_preview": True})
        print(f"PREVIEW_FORMAT_VERIFIED: pkg={pid} type={_fmt_l} method=sendMediaGroup msg_id={_mid_album} "
              f"slides={len([x for x in _album_ids if x])}", flush=True)
        mid = _mid_album
        _result = {"message_id": _mid_album, "chat": (_first or {}).get("chat") or {}}
        if not (isinstance(_alb_res, dict) and _alb_res.get("ok")):
            log_warning("telegram_ui", f"resend_preview({pid})", "كابشن الألبوم مش اتبعت — الألبوم نفسه وصل")
    else:
        mid = (_result or {}).get("message_id") if isinstance(_result, dict) else None
    if not (isinstance(res, dict) and res.get("ok") and mid):
        _code = (res or {}).get("error_code") if isinstance(res, dict) else ""
        _desc = redact_secrets(str((res or {}).get("description") or "")) if isinstance(res, dict) else "no_response"
        print(f"PREVIEW_SEND_FAILED: pkg={pid} error_code={_code} description={_desc[:200]}", flush=True)
        log_warning("telegram_ui", f"resend_preview({pid})", f"PREVIEW_SEND_FAILED {_code} {_desc[:160]}")
        # V4.78: الطلب اليدوي بيرفع بصوت عالي؛ المسارات التلقائية بترجع {"ok": False} زي الأول
        # (عشان مايتغيّرش سلوك النشر التلقائي).
        if manual_request:
            raise PreviewSendFailed(f"فشل إرسال معاينة الحزمة #{pid}: {_code} {_desc[:200]}")
        return {"ok": False, "reason": "send_failed", "error_code": _code, "description": _desc[:200]}
    print(f"PREVIEW_FORMAT_VERIFIED: pkg={pid} type={_fmt_l or 'text'} method={_send_method} msg_id={mid}",
          flush=True)
    print(f"PREVIEW_SENT_VERIFIED: pkg={pid} chat_id={chat} "
          f"username={(_result.get('chat') or {}).get('username') or '-'} "
          f"type={(_result.get('chat') or {}).get('type') or '-'} msg_id={mid} ts={int(time.time())}",
          flush=True)
    # V4.78 (بند ٧٠): فحص وصول الشات — تنبيه مرة واحدة، ومش بيفشّل الحزمة.
    try:
        _chat_res = tg_call("getChat", {"chat_id": chat})
        if not (isinstance(_chat_res, dict) and _chat_res.get("ok")):
            _c_code = (_chat_res or {}).get("error_code") if isinstance(_chat_res, dict) else ""
            _c_desc = redact_secrets(str((_chat_res or {}).get("description") or ""))[:200]
            print(f"PREVIEW_CHAT_UNREACHABLE: chat_id={chat} error_code={_c_code} description={_c_desc}",
                  flush=True)
            try:
                from core import alerts as _alerts_pv
                if _alerts_pv.should_send_alert(_alerts_pv.alert_key("preview_chat_unreachable", chat,
                                                                     _alerts_pv.today_key()), 24 * 3600):
                    notify(f"⚠️ تعذر الوصول لشات المعاينة {chat}: {_c_code} {_c_desc}",
                           chat_id=CHAT_ID, silent=True)
            except Exception:  # noqa: BLE001
                pass
    except Exception as _chat_exc:  # noqa: BLE001
        print(f"PREVIEW_CHAT_UNREACHABLE: chat_id={chat} error_code=? "
              f"description={redact_secrets(str(_chat_exc))[:160]}", flush=True)
    pkg["control_message_id"] = mid
    pkg["preview_resent_at"] = int(time.time())
    pkg["preview_sent_at"] = pkg["preview_resent_at"]
    pkg["preview_resend_count"] = int(pkg.get("preview_resend_count") or 0) + 1
    try:
        from core.memory import save_package

        save_package(pkg)
    except Exception as exc:  # noqa: BLE001 - الرسالة وصلت؛ الحفظ الفاشل بيتسجل ومش بيرجّعنا
        log_warning("telegram_ui", f"resend_preview({pid}) save", exc)
    return {"ok": True, "message_id": mid}


# V4.68: آخر نتيجة تعديل أزرار (ok | missing | failed) — activate_package_buttons بيقراها عشان
# يقرر: لو الرسالة نفسها مش موجودة يبعت معاينة جديدة كاملة بدل ما يفشل ويكمّل.
_LAST_EDIT_RESULT: dict = {"token": 0, "status": "", "message_id": "", "context": ""}


def safe_edit_reply_markup(
    chat_id_val: str | int | None,
    message_id_val: str | int | None,
    reply_markup: dict,
    *,
    context: str = "edit_reply_markup",
    tg_call_fn=None,
) -> bool:
    """تعديل آمن لأزرار الرسالة في تليجرام يحمي من `message_id` غير الرقمي وأخطاء الشبكة دون كسر المسار (V4.20)."""
    status = edit_reply_markup_status(chat_id_val, message_id_val, reply_markup,
                                     context=context, tg_call_fn=tg_call_fn)
    _LAST_EDIT_RESULT.update(token=_LAST_EDIT_RESULT["token"] + 1, status=status,
                             message_id=str(message_id_val or ""), context=context)
    return status == "ok"


def notify(text: str, chat_id: str | None = None, reply_markup: dict | None = None, silent: bool = False,
           kind: str = "", pkg_id: str = "") -> dict:
    """V5.16 (بند ٣٠٨): التنبيهات بقت متوقّتة — كانت بتاكل وقت بلا أي سطر في 

    V5.29 (طلب المالك): `kind` + `pkg_id` بيشغّلوا كاتم التكرار — نفس النوع لنفس الحزمة
    مايتكررش، والتكرار بيتجمّع ويتحسب، ورسالة واحدة مجمّعة بعد ساعة لو الحالة مستمرة.
    الفشل النهائي ورسائل القرار ممنوع كتمها (`message_gate.FINAL_KINDS`).
    """
    if kind:
        try:
            from core import message_gate as _gate
            _send, _info = _gate.allow(kind, pkg_id)
            if not _send:
                return {"ok": False, "throttled": True, "repeat_count": _info.get("repeat_count", 0)}
            if _info.get("digest") and int(_info.get("repeat_count") or 0) > 0:
                text = (f"🔁 تذكير مجمّع: نفس التنبيه اتكرر {_info['repeat_count']} مرة في آخر ساعة "
                        f"ومااتبعتش (كتم تكرار). آخر حالة:\n\n{text}")
        except Exception as _g_exc:  # noqa: BLE001
            print(f"MESSAGE_GATE_FAILED: {type(_g_exc).__name__}", flush=True)
    import time as _t_notify
    _t0_notify = _t_notify.monotonic()
    try:
        _res_notify = _notify_impl(text, chat_id=chat_id, reply_markup=reply_markup, silent=silent)
    finally:
        _el = round(_t_notify.monotonic() - _t0_notify, 1)
        if _el >= 1.0:
            print(f"STAGE_TIME: name=notify elapsed={_el}s", flush=True)
    return _res_notify


def _notify_impl(text: str, chat_id: str | None = None, reply_markup: dict | None = None, silent: bool = False) -> dict:
    # V4.50 (بند 3): في وضع الاختبار مفيش أي إرسال حقيقي — التنبيه يتسجل محلياً ويرجع ok.
    if alerts_test_mode():
        return log_alert_locally(text, source="telegram_ui.notify", silent=silent)
    cid = (chat_id or CHAT_ID or "").strip()
    if not TELEGRAM_BOT_TOKEN or not cid:
        return {}
    payload: dict = {"chat_id": cid, "text": redact_secrets(text)[:4000], "disable_notification": silent}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return tg_call("sendMessage", payload, timeout=20)


def _is_local_dry_run(dry_run: bool) -> bool:
    """وضع التجربة المحلي الحقيقي: إذا فُعّل dry_run ولم يتوفر CHAT_ID أو توكن، يحفظ النواتج محلياً دون توقف."""
    return bool(dry_run and (not CHAT_ID or not TELEGRAM_BOT_TOKEN))


def _save_local_dry_run_artifact(src_paths: list[Path], caption: str, pkg_id: str):
    out_dir = BASE_DIR / "dry_run_output" / f"pkg_{pkg_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    for sp in src_paths:
        if sp and sp.exists():
            shutil.copyfile(sp, out_dir / sp.name)
    (out_dir / "caption.txt").write_text(caption, encoding="utf-8")
    print(f"[LOCAL DRY-RUN] Saved preview artifacts to {out_dir}")


def _require_chat_id():
    if not CHAT_ID or not TELEGRAM_BOT_TOKEN:
        raise RuntimeError("أضف TELEGRAM_BOT_TOKEN وTELEGRAM_CHAT_ID في GitHub Secrets حتى تصلك المعاينات على تليجرام.")


def build_platform_choice_keyboard(content_format: str, pkg_id: str) -> dict:
    """خطوة اختيار المنصة بعد ضغط «نشر» — لا ترسل ولا تنشر حتى يؤكد المستخدم الاختيار (V4.15)."""
    if content_format == "text_post":
        return {
            "inline_keyboard": [
                [
                    {"text": "📘 تأكيد النشر على فيسبوك", "callback_data": f"pub:fb:{pkg_id}"},
                    {"text": "↩️ رجوع", "callback_data": f"pub_back_text:{pkg_id}"},
                ]
            ]
        }
    rows = [
        [{"text": "🚀 إنستجرام + فيسبوك", "callback_data": f"pub:both:{pkg_id}"}],
        [
            {"text": "📸 إنستجرام فقط", "callback_data": f"pub:ig:{pkg_id}"},
            {"text": "📘 فيسبوك فقط", "callback_data": f"pub:fb:{pkg_id}"},
        ],
    ]
    if TELEGRAM_CHANNEL_ID:
        rows.append([{"text": "📣 قناة تليجرام", "callback_data": f"pub:tg:{pkg_id}"}])
    rows.append([{"text": "↩️ رجوع", "callback_data": f"pub_back:{pkg_id}"}])
    return {"inline_keyboard": rows}


def build_voice_resume_keyboard(pkg_id: str) -> dict:
    """زر واحد فقط على رسالة الريل بعد استنفاد محاولات صوت حامد — للتجهيز فقط وليس للنشر (V4.15)."""
    return {
        "inline_keyboard": [
            [{"text": "🎙️ كمّل تجهيز نفس الريل", "callback_data": f"resume_voice:{pkg_id}"}]
        ]
    }


def build_uncertain_resolution_keyboard(pkg_id: str, uncertain_platforms: list[str]) -> dict:
    """أزرار حسم النتيجة غير المؤكدة داخل رسالة «حالة النشر» فقط (IG / FB / قناة تليجرام) — بلا زر إعادة قبل التأكيد."""
    ar_names = {"ig": "إنستجرام", "fb": "فيسبوك", "tg": "قناة تليجرام"}
    rows: list[list[dict]] = []
    for plat in uncertain_platforms:
        if plat not in ar_names:
            continue
        ar = ar_names[plat]
        rows.append([
            {"text": f"✅ تأكيد نشر {ar} بمعرّف", "callback_data": f"unc_confirm_hint:{plat}:{pkg_id}"},
            {"text": f"🔍 تأكيد عدم النشر ({ar})", "callback_data": f"unc_clear:{plat}:{pkg_id}"},
        ])
    return {"inline_keyboard": rows}


def build_publish_keyboard(
    content_format: str,
    pkg_id: str,
    already_published: str = "",
    dry_run: bool = False,
    platform_statuses: dict | None = None,
    tg_crosspost_status: str = "",
) -> dict:
    """
    لوحة الأزرار المختصرة والسياقية (V4.15):
      - المعاينة الجاهزة: «🚀 نشر» و«🗑️ رفض» فقط (اختيار المنصة يظهر بعد «نشر» من غير إرسال حتى التأكيد).
      - بعد محاولة النشر:
          • «🔄 إعادة محاولة <المنصة>» للمنصة التي تأكّد فشلها فقط (`confirmed_failed`)، و«📣 إعادة إرسال القناة» عند فشل القناة (`tg_crosspost_status == "failed"`).
          • «📊 حالة النشر» للنتيجة غير المؤكدة (`uncertain`) أو المعلّقة (`transient_retry_pending`/`in_progress`) على أي منصة بما فيها قناة تليجرام — مع إخفاء أزرار «🚀 نشر» و«🗑️ رفض» حتى الحسم.
          • لا يوجد أي زر «وافق وجدول».
    """
    if dry_run:
        return {"inline_keyboard": [[{"text": "🧪 وضع التجربة (Dry-Run) — لم يُنشر شيء", "callback_data": "noop"}]]}

    if isinstance(platform_statuses, dict) and any(
        isinstance(platform_statuses.get(p), dict) and platform_statuses[p].get("status") not in (None, "", "not_attempted", "not_required")
        for p in ("ig", "fb")
    ):
        ig_st = str((platform_statuses.get("ig") or {}).get("status") or ("not_required" if content_format == "text_post" else "not_attempted"))
        fb_st = str((platform_statuses.get("fb") or {}).get("status") or "not_attempted")

        action_btns: list[dict] = []
        if ig_st == "confirmed_failed":
            action_btns.append({"text": "🔄 إعادة محاولة إنستجرام", "callback_data": f"pub:ig:{pkg_id}"})
        if fb_st == "confirmed_failed":
            action_btns.append({"text": "🔄 إعادة محاولة فيسبوك", "callback_data": f"pub:fb:{pkg_id}"})

        tg_st_norm = str(tg_crosspost_status or "").strip().lower()
        tg_retry_needed = tg_st_norm == "failed"
        tg_status_needed = tg_st_norm in ("uncertain", "in_progress", "transient_retry_pending")
        needs_status_btn = any(st in ("uncertain", "in_progress", "transient_retry_pending") for st in (ig_st, fb_st)) or tg_status_needed
        rows: list[list[dict]] = []
        if action_btns:
            rows.append(action_btns)
        if tg_retry_needed:
            rows.append([{"text": "📣 إعادة إرسال القناة", "callback_data": f"pub:tg:{pkg_id}"}])
        if needs_status_btn:
            rows.append([{"text": "📊 حالة النشر", "callback_data": f"pstatus:{pkg_id}"}])
        return {"inline_keyboard": rows}

    tg_st_norm = str(tg_crosspost_status or "").strip().lower()
    tg_retry_needed = tg_st_norm == "failed"
    tg_status_needed = tg_st_norm in ("uncertain", "in_progress", "transient_retry_pending")
    tg_retry_row = [{"text": "📣 إعادة إرسال القناة", "callback_data": f"pub:tg:{pkg_id}"}]
    tg_status_row = [{"text": "📊 حالة النشر", "callback_data": f"pstatus:{pkg_id}"}]

    def _append_tg_rows(r_list: list[list[dict]]) -> list[list[dict]]:
        if tg_retry_needed:
            r_list.append(tg_retry_row)
        if tg_status_needed:
            r_list.append(tg_status_row)
        return r_list

    if already_published == "both" or (content_format == "text_post" and already_published == "fb"):
        return {"inline_keyboard": _append_tg_rows([])}
    if already_published == "ig":
        return {"inline_keyboard": _append_tg_rows([[{"text": "📘 نشر على فيسبوك", "callback_data": f"pub:fb:{pkg_id}"}]])}
    if already_published == "fb" and content_format != "text_post":
        return {"inline_keyboard": _append_tg_rows([[{"text": "📸 نشر على إنستجرام", "callback_data": f"pub:ig:{pkg_id}"}]])}

    # توحيد سلوك النتيجة غير المؤكدة/الجارية على قناة تليجرام فقط: إخفاء «🚀 نشر» و«🗑️ رفض» وإظهار «📊 حالة النشر» فقط (V4.24)
    if tg_status_needed:
        return {"inline_keyboard": [tg_status_row]}

    pub_cb = f"pub_menu_text:{pkg_id}" if content_format == "text_post" else f"pub_menu:{pkg_id}"
    return {
        "inline_keyboard": _append_tg_rows([
            [
                {"text": "🚀 نشر", "callback_data": pub_cb},
                {"text": "🗑️ رفض", "callback_data": f"reject:{pkg_id}"},
            ]
        ])
    }


def build_blocked_keyboard(pkg_id: str, reason: str = "") -> dict:
    """
    V4.62: حزمة فيها اقتباس/نسبة غير متحققة أو كابشن مخالف لقاعدة الهاشتاجات — مفيش زر نشر خالص.
    المتاح: رفض الحزمة، أو إعادة توليد نفس الفكرة بلا اقتباس.
    """
    short = (reason or "").strip()
    if len(short) > 60:
        short = short[:57].rstrip() + "…"
    label = f"🚫 النشر مقفول — {short}" if short else "🚫 النشر مقفول (مصدر غير متحقق)"
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": "noop"}],
            [
                {"text": "♻️ إعادة توليد بلا اقتباس", "callback_data": f"rephrase:{pkg_id}"},
                {"text": "🗑️ رفض", "callback_data": f"reject:{pkg_id}"},
            ],
        ]
    }


def _pending_keyboard() -> dict:
    return {"inline_keyboard": [[{"text": "⏳ جاري حفظ الحزمة في GitHub وتفعيل أزرار النشر...", "callback_data": "noop"}]]}


def _make_tg_media_preview_caption(full_caption: str, budget: int = 1024) -> tuple[str, bool]:
    """يقتطع معاينة تليجرام فقط عند حد الكابشن مع إشارة واضحة، بينما يُحفظ النص الكامل 100% للنشر الفعلي."""
    # V5.29 (طلب المالك): المعاينة رسالة واحدة، فالمعاينة بتاخد أقصى اللي بيسمح بيه حد
    # الكابشن (1024) — مفيش رسالة «النص الكامل» منفصلة بعدها. `budget` بيحجز مكان الفوتر.
    _lim = max(80, int(budget or 1024))
    if len(full_caption) <= _lim:
        return full_caption, False
    return full_caption[:max(40, _lim - 44)].rstrip() + "\n... (النص الكامل محفوظ للنشر ↓)", True


def build_subtitle_timing_note(meta: dict) -> str:
    """
    V4.47 (بند 1): سطر واحد مختصر في رسالة المعاينة يوضّح هل توقيت الترجمة مقاس ولا تقديري.
    - كل المشاهد word_boundary (الحالة العادية) -> سطر فاضي (مش بيظهر خالص).
    - أي مشهد بتوقيت مقاس بـsilencedetect أو تقديري بالحروف -> سطر قصير واحد.
    """
    report = (meta or {}).get("scene_report")
    if not isinstance(report, list):
        return ""
    scenes = [sc for sc in report if isinstance(sc, dict)]
    total = len(scenes)
    if total <= 0:
        return ""
    sources = [str(sc.get("subtitle_timing_source") or "").strip() for sc in scenes]
    measured = sum(1 for src in sources if src in ("word_boundary", "silencedetect"))
    estimated = total - measured
    if estimated == 0 and all(src == "word_boundary" for src in sources):
        return ""
    if measured == 0:
        return f"🧭 التوقيت: تقديري بالحروف ({total} مشاهد)"
    if estimated:
        return f"🧭 التوقيت: مقاس {measured}/{total} مشاهد ({estimated} تقديري)"
    return f"🧭 التوقيت: مقاس {measured}/{total} مشاهد"


def send_reel_preview(
    preview_video_path: Path,
    audio_mp3_path: Path | None,
    caption: str,
    title: str,
    pkg_id: str,
    meta: dict,
    defer_buttons: bool = True,
    dry_run: bool = False,
    standalone_cover_path: Path | None = None,
) -> dict:
    if _is_local_dry_run(dry_run):
        _save_local_dry_run_artifact([p for p in (preview_video_path, audio_mp3_path, standalone_cover_path) if p], caption, pkg_id)
        return {"control_message_id": None, "file_ids": [], "audio_file_id": "", "cover_file_id": "", "cover_release_url": "", "preview_caption": caption}

    _require_chat_id()
    sfx_str = "، ".join(meta.get("sfx_used") or []) or "تقليب الصفحة + صوت الراوي الصافي فقط"
    dry_tag = " [🧪 Dry-Run]" if dry_run else ""
    storage_note = (
        f"☁️ الماستر الكامل ({meta.get('master_mb')}MB) محفوظ في Google Drive للنشر بجودة كاملة | معاينة: {meta.get('preview_mb')}MB"
        if meta.get("master_gdrive_id")
        else f"💾 الحجم: {meta.get('preview_mb')}MB (اربط Google Drive لحفظ ماستر غير مضغوط فوق 18.5MB)"
    )
    est_warn = (
        f"\n⚠️ تنبيه كاريوكي: استُخدم مسار صوتي بديل بتوقيت تقديري (انحراف <= {meta.get('karaoke_max_dev_ms', 150)}ms)."
        if meta.get("karaoke_estimated_warning")
        else ""
    )
    lufs_str = f" | 🎚️ {meta.get('measured_lufs')} LUFS" if meta.get("measured_lufs") is not None else ""
    # V4.47 (بند 1): سطر مصدر توقيت الترجمة (مقاس/تقديري) — بيختفي لو كله word_boundary.
    timing_note = build_subtitle_timing_note(meta)
    timing_line = f"\n{timing_note}" if timing_note else ""
    # V5.29 (طلب المالك): المعاينة رسالة واحدة — معلومات التشخيص (الحجم/الـfps/المؤثرات/سطر
    # التوقيت) بقت فوتر في نفس كابشن المعاينة بدل رسالة حالة منفصلة، و`caption_guard`
    # بيشيل سطور الواجهة دي وقت النشر فالكابشن المنشور مايتلوّثش.
    meta_footer = (
        f"🎬 {title[:80]}{dry_tag}\n"
        f"🎞️ 1080×1920 @{FPS}fps | ⏱️ {meta.get('duration_s', 0)}ث{lufs_str} | 🎙️ {', '.join(meta.get('tts_providers') or ['edge-tts'])}\n"
        f"{storage_note}\n"
        f"🎥 لقطات حقيقية: {meta.get('stock_clips_used', 0)}/{meta.get('total_scenes', 0)} (فيديو: {meta.get('stock_videos_used', 0)}، صور بزوم: {meta.get('stock_photos_used', 0)}) | 🔇 بدون موسيقى\n"
        f"🔊 المؤثرات: {sfx_str}{est_warn}{timing_line}"
    )
    _budget = 1024 - len(meta_footer) - 2
    _body_cap, _was_truncated = _make_tg_media_preview_caption(caption, budget=_budget)
    prev_cap = (_body_cap + "\n\n" + meta_footer).strip()
    markup = _pending_keyboard() if (defer_buttons and not dry_run) else build_publish_keyboard("reel", pkg_id, dry_run=dry_run)
    with open(preview_video_path, "rb") as vf:
        res = tg_call(
            "sendVideo",
            payload={"chat_id": CHAT_ID, "caption": prev_cap, "supports_streaming": "true", "reply_markup": json.dumps(markup, ensure_ascii=False)},
            files={"video": (preview_video_path.name, vf, "video/mp4")},
            timeout=180,
        )
    if not res.get("ok"):
        raise RuntimeError(f"فشل إرسال معاينة الريلز إلى تليجرام: {redact_secrets(str(res))}")
    msg = res.get("result") or {}
    video_file_id = (msg.get("video") or {}).get("file_id", "")
    msg_id = msg.get("message_id")
    if not msg_id or not video_file_id:
        raise RuntimeError(f"استجابة غير مكتملة من تليجرام عند إرسال الفيديو: {redact_secrets(str(res))[:200]}")

    # V5.29 (طلب المالك): مفيش رسالة «النص الكامل» منفصلة — اتدمجت في كابشن المعاينة.

    # V5.29 (طلب المالك): المعاينة الصوتية اتشالت من معاينة الريل — بتزوّد رسالة مفيش حد
    # بيستخدمها. الصوت لقناة تليجرام بيترفع وقت النشر نفسه (`publisher` سطر ~2149)، مش هنا.
    audio_file_id = ""

    # V5.29 (طلب المالك): الغلاف مابقاش رسالة في المعاينة — بيترفع Release asset ولينكه
    # العام بيتحفظ في `cover_release_url` ويتبعت لإنستجرام وقت النشر كـ`cover_url`.
    cover_file_id = ""
    cover_release_url = ""
    if standalone_cover_path and standalone_cover_path.exists():
        try:
            from core.storage import upload_cover_to_github_release as _up_cov_rel
            _rel = _up_cov_rel(standalone_cover_path, name=f"cover_{pkg_id}.png")
            if _rel.get("ok") and _rel.get("url"):
                cover_release_url = str(_rel["url"])
        except Exception as _cov_exc:  # noqa: BLE001
            print(f"REEL_COVER_RELEASE_UPLOAD_FAILED: pkg={pkg_id} err={type(_cov_exc).__name__}", flush=True)

    return {
        "control_message_id": msg_id,
        "file_ids": [video_file_id],
        "audio_file_id": audio_file_id,
        "cover_file_id": cover_file_id,
        "cover_release_url": cover_release_url,
        "preview_caption": prev_cap,
    }


def send_card_preview(image_path: Path, caption: str, pkg_id: str, theme: str, fmt: str = "card", defer_buttons: bool = True, dry_run: bool = False) -> dict:
    if _is_local_dry_run(dry_run):
        _save_local_dry_run_artifact([image_path], caption, pkg_id)
        return {"control_message_id": None, "file_ids": [], "audio_file_id": "", "preview_caption": caption}

    _require_chat_id()
    theme_ar = "كحلي ليلي" if theme != "ivory" else "عاجي ورقي"
    label_ar = "حكاية في صورة" if fmt == "story_photo" else "بطاقة حكمة (جاهزة للسكرين شوت)"
    prev_cap, was_truncated = _make_tg_media_preview_caption(caption)
    markup = _pending_keyboard() if (defer_buttons and not dry_run) else build_publish_keyboard(fmt, pkg_id, dry_run=dry_run)
    # V4.69 (عيب ٤): رسالة واحدة بس فيها الصورة والنص. قبل كده كان بيتبعت بعدها تنبيه نصي
    # «جاهزة للمعاينة» لوحده، فكان بيوصل كرسالة فاضية من غير صورة واضحة.
    photo_caption = f"{prev_cap}\n\n🖼️ {label_ar} ({theme_ar} — 1080×1350) | ✏️ لتعديل الوصف: اعمل Reply على الصورة نفسها."
    photo_caption, _cap_trimmed = _make_tg_media_preview_caption(photo_caption)
    with open(image_path, "rb") as pf:
        res = tg_call(
            "sendPhoto",
            payload={"chat_id": CHAT_ID, "caption": photo_caption, "reply_markup": json.dumps(markup, ensure_ascii=False)},
            files={"photo": (image_path.name, pf, "image/png")},
            timeout=90,
        )
    if not res.get("ok"):
        raise RuntimeError(f"فشل إرسال معاينة البطاقة إلى تليجرام: {redact_secrets(str(res))}")
    msg = res.get("result") or {}
    photos = msg.get("photo") or []
    photo_file_id = (photos[-1] if photos else {}).get("file_id", "")
    msg_id = msg.get("message_id")
    if not msg_id or not photo_file_id:
        raise RuntimeError(f"استجابة غير مكتملة من تليجرام عند إرسال الصورة: {redact_secrets(str(res))[:200]}")
    if was_truncated or _cap_trimmed:
        notify(f"📖 النص الكامل المحفوظ للنشر ({len(caption)} حرفاً — سيُنشر كاملاً على إنستجرام وفيسبوك دون اقتطاع):\n\n{caption[:3900]}", silent=True)
    return {
        "control_message_id": msg_id,
        "file_ids": [photo_file_id],
        "audio_file_id": "",
        "preview_caption": prev_cap,
    }


def send_carousel_preview(slide_paths: list[Path], caption: str, pkg_id: str, theme: str, defer_buttons: bool = True, dry_run: bool = False) -> dict:
    if _is_local_dry_run(dry_run):
        _save_local_dry_run_artifact(slide_paths, caption, pkg_id)
        return {"control_message_id": None, "file_ids": [], "audio_file_id": "", "preview_caption": caption}

    _require_chat_id()
    media, files, opened = [], {}, []
    try:
        for i, sp in enumerate(slide_paths):
            key = f"slide{i}"
            fobj = open(sp, "rb")
            opened.append(fobj)
            files[key] = (sp.name, fobj, "image/png")
            media.append({"type": "photo", "media": f"attach://{key}"})
        res = tg_call("sendMediaGroup", payload={"chat_id": CHAT_ID, "media": json.dumps(media, ensure_ascii=False)}, files=files, timeout=150)
    finally:
        for fobj in opened:
            fobj.close()

    if not res.get("ok"):
        raise RuntimeError(f"فشل إرسال ألبوم الكاروسيل إلى تليجرام: {redact_secrets(str(res))}")

    file_ids = [m["photo"][-1]["file_id"] for m in (res.get("result") or []) if isinstance(m.get("photo"), list) and m["photo"] and m["photo"][-1].get("file_id")]
    if not file_ids or len(file_ids) < len(slide_paths):
        raise RuntimeError(f"استجابة غير مكتملة من تليجرام عند إرسال ألبوم الكاروسيل (استُلم {len(file_ids)} من {len(slide_paths)} شرائح): {redact_secrets(str(res))[:200]}")
    theme_ar = "كحلي ليلي" if theme != "ivory" else "عاجي ورقي"
    prev_cap = caption[:3800]
    markup = _pending_keyboard() if (defer_buttons and not dry_run) else build_publish_keyboard("carousel", pkg_id, dry_run=dry_run)
    ctrl = notify(prev_cap, reply_markup=markup, silent=False)
    if not ctrl.get("ok"):
        raise RuntimeError(f"فشل إرسال رسالة تحكم الكاروسيل: {redact_secrets(str(ctrl))}")
    ctrl_msg_id = (ctrl.get("result") or {}).get("message_id")
    if not ctrl_msg_id:
        raise RuntimeError(f"استجابة غير مكتملة من تليجرام لرسالة تحكم الكاروسيل (message_id مفقود): {redact_secrets(str(ctrl))[:200]}")

    notify(f"📚 ألبوم كاروسيل ({len(file_ids)} شرائح — {theme_ar}) جاهز للمعاينة.\n✏️ لتعديل الوصف: اعمل Reply على رسالة الوصف.", silent=True)
    return {"control_message_id": ctrl_msg_id, "file_ids": file_ids, "audio_file_id": "", "preview_caption": prev_cap}


def send_text_post_preview(post_body: str, pkg_id: str, defer_buttons: bool = True, dry_run: bool = False) -> dict:
    if _is_local_dry_run(dry_run):
        _save_local_dry_run_artifact([], post_body, pkg_id)
        return {"control_message_id": None, "file_ids": [], "audio_file_id": "", "preview_caption": post_body}

    _require_chat_id()
    prev_cap = post_body[:3950]
    markup = _pending_keyboard() if (defer_buttons and not dry_run) else build_publish_keyboard("text_post", pkg_id, dry_run=dry_run)
    res = notify(prev_cap, reply_markup=markup, silent=False)
    if not res.get("ok"):
        raise RuntimeError(f"فشل إرسال معاينة البوست النصي إلى تليجرام: {redact_secrets(str(res))}")
    msg_id = (res.get("result") or {}).get("message_id")
    if not msg_id:
        raise RuntimeError(f"استجابة غير مكتملة من تليجرام عند إرسال البوست النصي (message_id مفقود): {redact_secrets(str(res))[:200]}")
    notify("✍️ بوست نصي تفاعلي جاهز للمعاينة.\n✏️ لتعديل النص: اعمل Reply على رسالة البوست.", silent=True)
    return {"control_message_id": msg_id, "file_ids": [], "audio_file_id": "", "preview_caption": prev_cap}


def activate_package_buttons(pkg: dict) -> str:
    """يرجّع الحالة: ok | resent | blocked | failed (V4.68).

    لو الرسالة اللي بنعدّلها مش موجودة (اتمسحت/الشات اتعاد)، تتبعت معاينة جديدة كاملة
    ويتحدّث control_message_id — بدل ما المسار يفشل ويكمّل والحزمة تقعد بلا أزرار.
    """
    chat_id = pkg.get("chat_id") or CHAT_ID
    msg_id = pkg.get("control_message_id")
    # V4.65: بنعيد حساب المنع من حالة التحقق، فالفلاج المخزّن لوحده مش كفاية (حزم قديمة فلاجها null).
    _unverified = unverified_source_reason(pkg)
    _blocked = bool(pkg.get("publish_blocked") or _unverified)
    if _blocked:
        # V4.62: ممنوع أي زر نشر لحزمة مصدرها غير متحقق — الأزرار تبقى رفض/إعادة توليد بس.
        kb = build_blocked_keyboard(pkg["pkg_id"], str(pkg.get("publish_block_reason") or _unverified or ""))
    else:
        kb = build_publish_keyboard(pkg["format"], pkg["pkg_id"], already_published=pkg.get("published_state", ""), platform_statuses=pkg.get("platform_statuses"), tg_crosspost_status=str(pkg.get("tg_crosspost_status") or ""))
    _ctx = f"activate_package_buttons({pkg.get('pkg_id', '')})"
    _token_before = _LAST_EDIT_RESULT["token"]
    _ok = safe_edit_reply_markup(chat_id, msg_id, kb, context=_ctx)
    if _ok:
        return "ok"
    # لو الدالة اتستبدلت (اختبار أو غلاف) مفيش نتيجة مسجّلة — بنعاملها كتعديل عادي مش «رسالة ضايعة».
    status = _LAST_EDIT_RESULT["status"] if _LAST_EDIT_RESULT["token"] != _token_before else "ok"
    if status == "ok":
        return "ok"
    if _blocked:
        # V4.68: الحزمة المقفولة نهائياً ممنوع تتبعت لها معاينة — الأزرار بس لو الرسالة موجودة.
        return "blocked"
    if status == "missing":
        resent = resend_package_preview(pkg)
        if resent.get("ok"):
            return "resent"
        # V4.69: معاينة اتبعتت في آخر ساعة -> مش فشل، ده منع تكرار مقصود.
        return "skipped_recent" if resent.get("reason") == "recent" else "failed"
    return "failed"


# V4.65: حد Bot API لتنزيل الملفات. أي ملف أكبر منه بيرجع من getFile بلا file_path.
TELEGRAM_BOT_DOWNLOAD_LIMIT_MB = 20.0


def download_telegram_file_local(file_id: str, out_path: Path) -> Path:
    info = tg_call("getFile", {"file_id": file_id}, timeout=25)
    result = info.get("result") or {}
    fpath = result.get("file_path")
    size_mb = 0.0
    try:
        size_mb = round(float(result.get("file_size") or 0) / (1024 * 1024), 2)
    except Exception:
        size_mb = 0.0
    if not fpath:
        # V4.65: رسالة واضحة بالحجم الفعلي والحد بدل «تأكد أن الحجم تحت 20 ميجابايت» المبهمة.
        size_txt = f"{size_mb} ميجابايت" if size_mb else "غير معروف (تليجرام بيرفض حتى الإبلاغ بالحجم فوق الحد)"
        raise RuntimeError(
            f"تعذر تنزيل الملف من تليجرام: الحجم الفعلي {size_txt}، والحد الأقصى للتنزيل عبر Bot API "
            f"{TELEGRAM_BOT_DOWNLOAD_LIMIT_MB} ميجابايت. الحل: أعد ترميز الملف بحجم أصغر، أو ارفع الماستر "
            "على Google Drive عشان النشر يستخدمه بدل معاينة تليجرام."
        )
    if size_mb and size_mb > TELEGRAM_BOT_DOWNLOAD_LIMIT_MB:
        raise RuntimeError(
            f"تعذر تنزيل الملف من تليجرام: الحجم الفعلي {size_mb} ميجابايت أكبر من حد Bot API "
            f"({TELEGRAM_BOT_DOWNLOAD_LIMIT_MB} ميجابايت). أعد ترميز الملف بحجم أصغر أو ارفع الماستر على Drive."
        )
    url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{fpath}"
    r = HTTP_GET.get(url, timeout=120)
    r.raise_for_status()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(r.content)
    return out_path
