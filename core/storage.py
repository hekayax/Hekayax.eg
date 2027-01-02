"""طبقة تخزين الماستر الكامل (Google Drive المجاني): تفصل جودة الماستر الكامل عن ضغط معاينة تليجرام."""
import base64
import hashlib
import json
import re
import time
from pathlib import Path

import requests

from core.config import (
    GDRIVE_CLIENT_ID,
    GDRIVE_CLIENT_SECRET,
    GDRIVE_FOLDER_ID,
    GDRIVE_REFRESH_TOKEN,
    GDRIVE_SA_SCOPE,
    GDRIVE_SA_TOKEN_URI,
    GDRIVE_SERVICE_ACCOUNT_JSON,
    HTTP_DELETE,
    HTTP_GET,
    HTTP_POST,
    MASTER_ARCHIVE_DAYS,
    env_str,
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


# ==================== V4.71: مصادقة Google Drive (Service Account أولاً، OAuth احتياطياً) ====================
# السبب: OAuth فشل مرتين على التوالي (invalid_grant بعدها unauthorized_client بعدها invalid_grant).
# Service Account مش محتاج refresh token ولا شاشة موافقة ولا وضع Testing، فمفيش موت كل 7 أيام.
# الترتيب: GDRIVE_SERVICE_ACCOUNT_JSON موجود -> هو المستخدم (ولو بايظ بنفشل برسالة واضحة، مش بنرجع
# بصمت لطريقة تانية). غير موجود -> OAuth القديم (client_id + client_secret + refresh_token).

GDRIVE_SA_REQUIRED_FIELDS = ("client_email", "private_key")
GDRIVE_SA_HINT = (
    "افتح Google Cloud Console → IAM & Admin → Service Accounts → أنشئ حساب خدمة → Keys → Add key → JSON، "
    "وبعدين شارك مجلد Drive مع إيميل الحساب (صلاحية Editor) وحط محتوى الملف كامل في السر "
    "GDRIVE_SERVICE_ACCOUNT_JSON."
)


def _normalize_private_key(raw: str) -> str:
    """V4.71: السر بيتحفظ أحياناً وفي وسطه `\\n` حرفية — لازم تتحول لأسطر حقيقية قبل التوقيع."""
    key = str(raw or "")
    if "\\n" in key and "-----BEGIN" in key:
        key = key.replace("\\r\\n", "\n").replace("\\n", "\n")
    return key.strip()


def parse_service_account(raw: str | None = None) -> dict:
    """يفكّ JSON حساب الخدمة ويتحقق من الحقول. بيرجع {"ok": bool, "error": str, "account": {...}}."""
    blob = str(GDRIVE_SERVICE_ACCOUNT_JSON if raw is None else raw or "").strip()
    out = {"ok": False, "error": "", "account": {}}
    if not blob:
        out["error"] = "GDRIVE_SERVICE_ACCOUNT_JSON مش مضبوط."
        return out
    try:
        data = json.loads(blob)
    except Exception as exc:  # noqa: BLE001
        out["error"] = (f"محتوى GDRIVE_SERVICE_ACCOUNT_JSON مش JSON صالح ({type(exc).__name__}: {str(exc)[:120]}). "
                        "لازم تحط محتوى ملف الـJSON كامل زي ما نزّلته من Google.")
        return out
    if not isinstance(data, dict):
        out["error"] = "محتوى GDRIVE_SERVICE_ACCOUNT_JSON لازم يكون كائن JSON (مش قايمة ولا نص)."
        return out
    missing = [f for f in GDRIVE_SA_REQUIRED_FIELDS if not str(data.get(f) or "").strip()]
    if missing:
        out["error"] = (f"ملف حساب الخدمة ناقص حقول: {', '.join(missing)}. "
                        "نزّل الـJSON من Google تاني بدل ما تكتبه بإيدك. " + GDRIVE_SA_HINT)
        return out
    key = _normalize_private_key(str(data.get("private_key") or ""))
    if "-----BEGIN" not in key or "PRIVATE KEY-----" not in key:
        out["error"] = ("private_key في ملف حساب الخدمة مش مفتاح PEM صالح (لازم يبدأ بـ-----BEGIN PRIVATE KEY-----). "
                        "لو نقلت الملف بالنسخ واللصق، الأسطر الجديدة غالباً اتكسرت — استخدم محتوى الملف كما هو.")
        return out
    data["private_key"] = key
    data.setdefault("token_uri", GDRIVE_SA_TOKEN_URI)
    out.update(ok=True, account=data)
    return out


def gdrive_auth_method() -> str:
    """service_account | oauth | none — الـService Account ليه الأولوية لو السر موجود."""
    if str(GDRIVE_SERVICE_ACCOUNT_JSON or "").strip():
        return "service_account"
    if GDRIVE_CLIENT_ID and GDRIVE_CLIENT_SECRET and GDRIVE_REFRESH_TOKEN:
        return "oauth"
    return "none"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _pem_to_der(pem: str) -> bytes:
    body = re.sub(r"-----[A-Z ]+-----", "", pem or "")
    body = re.sub(r"\s+", "", body)
    return base64.b64decode(body + "=" * (-len(body) % 4))


def _der_read_tlv(data: bytes, pos: int) -> tuple[int, int, int]:
    """يقرا TLV واحد: (tag, length, value_start)."""
    if pos >= len(data):
        raise ValueError("DER قصير")
    tag = data[pos]
    pos += 1
    if pos >= len(data):
        raise ValueError("DER قصير في الطول")
    first = data[pos]
    pos += 1
    if first & 0x80:
        n = first & 0x7F
        if n == 0 or pos + n > len(data):
            raise ValueError("طول DER غير صالح")
        length = int.from_bytes(data[pos:pos + n], "big")
        pos += n
    else:
        length = first
    if pos + length > len(data):
        raise ValueError("قيمة DER أطول من البيانات")
    return tag, length, pos


def _rsa_params_from_pem(pem: str) -> tuple[int, int]:
    """(n, d) من مفتاح RSA خاص بصيغة PKCS#1 أو PKCS#8 — بلا أي مكتبة خارجية."""
    der = _pem_to_der(pem)
    tag, length, pos = _der_read_tlv(der, 0)
    if tag != 0x30:
        raise ValueError("مفتاح PEM مش تسلسل DER")
    # أول عنصر جوه التسلسل: INTEGER version في الصيغتين
    t1, l1, p1 = _der_read_tlv(der, pos)
    if t1 != 0x02:
        raise ValueError("مفتاح RSA غير متوقع (مفيش نسخة)")
    cursor = p1 + l1
    t2, l2, p2 = _der_read_tlv(der, cursor)
    if t2 == 0x30:
        # PKCS#8: version, AlgorithmIdentifier(SEQ), OCTET STRING(المفتاح بصيغة PKCS#1)
        t3, l3, p3 = _der_read_tlv(der, p2 + l2)
        if t3 != 0x04:
            raise ValueError("PKCS#8 بدون OCTET STRING")
        inner = der[p3:p3 + l3]
        return _rsa_params_from_pem(
            "-----BEGIN RSA PRIVATE KEY-----\n"
            + base64.b64encode(inner).decode("ascii")
            + "\n-----END RSA PRIVATE KEY-----"
        )
    if t2 == 0x02:
        # PKCS#1: version, modulus(n), publicExponent(e), privateExponent(d), ...
        n = int.from_bytes(der[p2:p2 + l2], "big")
        t3, l3, p3 = _der_read_tlv(der, p2 + l2)
        if t3 != 0x02:
            raise ValueError("PKCS#1 بدون معامل عام")
        t4, l4, p4 = _der_read_tlv(der, p3 + l3)
        if t4 != 0x02:
            raise ValueError("PKCS#1 ناقص المعامل الخاص")
        return n, int.from_bytes(der[p4:p4 + l4], "big")
    raise ValueError("صيغة مفتاح PEM غير مدعومة (المتوقع PKCS#1 أو PKCS#8)")


# DigestInfo prefix لـSHA-256 (RFC 8017) — التوقيع RS256 قياسي.
_SHA256_DIGESTINFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def _rs256_sign(message: bytes, private_key_pem: str) -> bytes:
    n, d = _rsa_params_from_pem(private_key_pem)
    digest = hashlib.sha256(message).digest()
    k = (n.bit_length() + 7) // 8
    t = _SHA256_DIGESTINFO_PREFIX + digest
    if k < len(t) + 11:
        raise ValueError("مفتاح RSA أقصر من اللازم للتوقيع")
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    sig = pow(int.from_bytes(em, "big"), d, n)
    return sig.to_bytes(k, "big")


def build_service_account_assertion(account: dict, *, scope: str | None = None, lifetime_sec: int = 3600,
                                    now_ts: int | None = None) -> str:
    """JWT موقّع RS256 لتبادل حساب الخدمة بتوكن وصول (بلا مكتبات خارجية)."""
    if not isinstance(account, dict) or not account.get("client_email") or not account.get("private_key"):
        raise ValueError("حساب الخدمة ناقص client_email أو private_key.")
    now = int(now_ts if now_ts is not None else time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": str(account.get("client_email")),
        "scope": str(scope or GDRIVE_SA_SCOPE),
        "aud": str(account.get("token_uri") or GDRIVE_SA_TOKEN_URI),
        "iat": now,
        "exp": now + max(60, int(lifetime_sec)),
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    )
    signature = _rs256_sign(signing_input.encode("ascii"), str(account.get("private_key")))
    return signing_input + "." + _b64url(signature)


def _get_service_account_access_token() -> str:
    parsed = parse_service_account()
    if not parsed["ok"]:
        raise RuntimeError(f"مصادقة Google Drive بحساب الخدمة فشلت: {parsed['error']}")
    account = parsed["account"]
    assertion = build_service_account_assertion(account)
    r = _gdrive_call(
        "GDrive service-account token",
        lambda: HTTP_POST.post(
            str(account.get("token_uri") or GDRIVE_SA_TOKEN_URI),
            data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
            timeout=25,
        ),
    )
    if not getattr(r, "ok", False):
        body = redact_secrets(str(getattr(r, "text", ""))[:300])
        low = body.lower()
        hint = ""
        if "invalid_grant" in low:
            hint = ("السبب الغالب: حساب الخدمة مش مفعّل، أو الساعة غلط، أو الـscope مرفوض. "
                    "تأكد إن الحساب موجود في نفس المشروع وإن الـDrive API مفعّل.")
        elif "unauthorized_client" in low or "invalid_client" in low:
            hint = "السبب الغالب: private_key مش مطابق للـclient_email (ملف JSON مختلف أو مفتاح اتعدّل)."
        elif "403" in low:
            hint = ("الحساب اتعمل صح بس مش عنده صلاحية على المكان — شارك مجلد Drive مع "
                    f"{account.get('client_email')} بصلاحية Editor.")
        raise RuntimeError(
            f"Google Drive (Service Account) رفض إصدار توكن ({getattr(r, 'status_code', '?')}): {body}"
            + (f"\n• {hint}" if hint else "")
            + f"\n• إيميل الحساب اللي لازم تشارك معاه المجلد: {account.get('client_email')}"
        )
    token = (r.json() or {}).get("access_token")
    if not token:
        raise RuntimeError("Google Drive (Service Account) رجّع رد بدون access_token.")
    return str(token)


def gdrive_auth_diagnostics(*, check_connection: bool = False) -> dict:
    """تقرير مصادقة Drive: الطريقة، صلاحيتها، إيميل الحساب، و(اختياري) نجاح الاتصال الفعلي."""
    method = gdrive_auth_method()
    out = {
        "method": method,
        "label": {"service_account": "Service Account (GDRIVE_SERVICE_ACCOUNT_JSON)",
                  "oauth": "OAuth (client_id + client_secret + refresh_token)",
                  "none": "غير مضبوط"}.get(method, method),
        "ok": False,
        "detail": "",
        "service_account_email": "",
        "scope": GDRIVE_SA_SCOPE,
        "connected": None,
    }
    if method == "service_account":
        parsed = parse_service_account()
        if not parsed["ok"]:
            out.update(ok=False, detail=parsed["error"])
            return out
        out.update(ok=True, detail="ملف حساب الخدمة اتقرأ صح.",
                   service_account_email=str(parsed["account"].get("client_email") or ""))
    elif method == "oauth":
        out.update(ok=True, detail="بيانات OAuth الثلاثة موجودة (الصلاحية بتتأكد وقت أول نداء).")
    else:
        out.update(ok=False,
                   detail="مفيش أي طريقة مصادقة لـDrive (لا Service Account ولا OAuth) — حط GDRIVE_SERVICE_ACCOUNT_JSON، أو GDRIVE_CLIENT_ID + GDRIVE_CLIENT_SECRET + GDRIVE_REFRESH_TOKEN. الماستر مش هيتحفظ في Drive.")
        return out
    if check_connection:
        try:
            _get_gdrive_access_token()
            out["connected"] = True
            out["detail"] = (out["detail"] + " الاتصال بـGoogle نجح.").strip()
        except Exception as exc:  # noqa: BLE001
            out["connected"] = False
            out["ok"] = False
            out["detail"] = f"{out['detail']} فشل الاتصال: {redact_secrets(str(exc))[:300]}".strip()
    return out


def is_gdrive_configured() -> bool:
    """V4.71: Drive مضبوط لو فيه Service Account (وله الأولوية) أو بيانات OAuth الثلاثة كاملة."""
    return gdrive_auth_method() != "none"


def _get_gdrive_access_token() -> str:
    """V4.71: توكن Drive حسب الطريقة المستخدمة — Service Account أولاً، وإلا OAuth."""
    method = gdrive_auth_method()
    if method == "service_account":
        return _get_service_account_access_token()
    if method == "none":
        raise RuntimeError(
            "مصادقة Google Drive مش مضبوطة: مفيش GDRIVE_SERVICE_ACCOUNT_JSON ولا "
            "GDRIVE_CLIENT_ID/GDRIVE_CLIENT_SECRET/GDRIVE_REFRESH_TOKEN. " + GDRIVE_SA_HINT
        )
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
        low_body = body.lower()
        if r.status_code in (400, 401) and ("invalid_grant" in low_body or "expired" in low_body):
            notify(
                "🚨 تنبيه Google Drive (طريقة OAuth): جوجل رفضت تجديد التوكن.\n"
                "• السبب الشائع: تطبيق OAuth في وضع Testing (الـrefresh token بيموت بعد 7 أيام) أو التوكن اتلغى.\n"
                "• الحل الأسرع والأثبت: استخدم Service Account — حط محتوى ملف الـJSON في السر "
                "GDRIVE_SERVICE_ACCOUNT_JSON وشارك مجلد Drive مع إيميل الحساب (Editor)، ومش هتحتاج تجديد توكن تاني.\n"
                "• الحل القديم: حوّل التطبيق لـProduction وجدّد GDRIVE_REFRESH_TOKEN.\n"
                "لحد ما تصلحها، أي ريل أكبر من 18.5MB مش هيتنشر (ممنوع نشر نسخة مضغوطة).",
                silent=False,
            )
        _oauth_hint = ""
        if "invalid_grant" in low_body:
            _oauth_hint = ("\n• invalid_grant معناه إن التوكن نفسه مرفوض/منتهي — جدّده أو انتقل لـService Account.")
        elif "unauthorized_client" in low_body:
            _oauth_hint = ("\n• unauthorized_client معناه إن نوع التطبيق مش مسموح له بالمسار ده — "
                           "استخدم Service Account (الطريقة الموصى بها).")
        raise RuntimeError(
            f"فشل تجديد توكن Google Drive بالطريقة OAuth ({r.status_code}): {body}{_oauth_hint}"
        )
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


# ==================== V4.72 (بند ٣): GitHub Releases كبديل للدرايف في تخزين الماستر ====================
# الدرايف بقى اختياري: لو مش متظبط مفيش انتظار ومفيش اعتباره فشل. الرفع لـReleases نداء HTTP واحد
# بتوكن الوركفلو (contents: write) من غير أي سر جديد ومن غير أي نداء ذكاء اصطناعي.
GITHUB_MASTERS_TAG = "reels-masters"
GITHUB_MASTERS_RELEASE_NAME = "Reels Masters"


def github_master_config() -> tuple:
    """(توكن، repo) — من بيئة Actions أو من الإعدادات. فاضي = GitHub Releases مش متظبط."""
    token = (env_str("GITHUB_TOKEN", "") or env_str("GH_PAT_BACKUP", "")).strip()
    repo = (env_str("GITHUB_REPOSITORY", "") or env_str("GITHUB_REPO", "")).strip()
    if "/" not in repo:
        owner = (env_str("GITHUB_OWNER", "") or "").strip()
        repo = f"{owner}/{repo}" if owner and repo else ""
    return token, repo


_REPO_PRIVATE_CACHE: dict = {}


def repo_visibility(token: str, repo: str) -> str:
    """V4.77 (بند ٤): هل ريبو الماسترز عام ولا خاص؟ ("private" | "public" | "unknown").

    أصول الـRelease في ريبو **عام** أي حد عنده اللينك يقدر ينزّلها (الماسترز الكاملة).
    نداء واحد مخزّن لكل تشغيل — التحذير بيتسجل مرة واحدة بس.
    """
    key = f"{repo}"
    if key in _REPO_PRIVATE_CACHE:
        return str(_REPO_PRIVATE_CACHE[key])
    verdict = "unknown"
    try:
        r = HTTP_GET.get(f"https://api.github.com/repos/{repo}",
                         headers=_gh_headers(token, accept="application/vnd.github+json"), timeout=10)
        if int(getattr(r, "status_code", 0) or 0) == 200:
            payload = r.json() if getattr(r, "text", "") else {}
            if isinstance(payload, dict):
                verdict = "private" if bool(payload.get("private")) else "public"
    except Exception:  # noqa: BLE001
        verdict = "unknown"
    _REPO_PRIVATE_CACHE[key] = verdict
    return verdict


def warn_if_release_assets_public(token: str, repo: str) -> str:
    """لو الريبو عام: تحذير واحد (لوج + أوديت) إن أصول الماسترز قابلة للتنزيل بأي لينك."""
    verdict = repo_visibility(token, repo)
    if verdict != "public":
        return verdict
    if _REPO_PRIVATE_CACHE.get("_warned_" + repo):
        return verdict
    _REPO_PRIVATE_CACHE["_warned_" + repo] = True
    msg = (f"ريبو {repo} عام: أصول الـRelease (الماسترز) أي حد عنده اللينك يقدر ينزّلها — "
           "يستاهل ريبو خاص أو مسار محمي")
    try:
        from core.memory import append_audit_log, log_warning
        log_warning("storage", "github_release_public_repo", msg)
        append_audit_log({"action": "github_release_public_repo_warning", "repo": repo})
    except Exception:  # noqa: BLE001
        pass
    return verdict


def is_github_master_configured() -> bool:
    token, repo = github_master_config()
    return bool(token and "/" in repo)


def _gh_headers(token: str, *, accept: str = "application/vnd.github+json") -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "HekayaX-Master-Upload"}


def _ensure_github_release(token: str, repo: str, tag: str = GITHUB_MASTERS_TAG) -> tuple:
    """(release_id, error) — بيجيب الـrelease الثابتة أو ينشئها مرة واحدة."""
    base = f"https://api.github.com/repos/{repo}/releases"
    try:
        r = HTTP_GET.get(f"{base}/tags/{tag}", headers=_gh_headers(token), timeout=20)
        if getattr(r, "status_code", 0) == 200:
            data = r.json() if r.text else {}
            rid = int((data or {}).get("id") or 0)
            if rid:
                return rid, ""
        elif getattr(r, "status_code", 0) not in (404,):
            return 0, f"تعذر قراءة release «{tag}» (HTTP {getattr(r, 'status_code', '?')})"
        created = HTTP_POST.post(
            base,
            headers=_gh_headers(token),
            json={"tag_name": tag, "name": GITHUB_MASTERS_RELEASE_NAME,
                  "body": "ماستر ريلز HekayaX (تخزين أرشيفي — بيستخدمه النشر لما الماستر أكبر من حد تليجرام).",
                  "prerelease": True},
            timeout=30,
        )
        sc = int(getattr(created, "status_code", 0) or 0)
        if sc in (200, 201):
            data = created.json() if created.text else {}
            rid = int((data or {}).get("id") or 0)
            if rid:
                append_audit_log({"action": "github_release_created", "tag": tag, "release_id": rid})
                return rid, ""
        return 0, f"تعذر إنشاء release «{tag}» (HTTP {sc}): {redact_secrets(str(getattr(created, 'text', ''))[:160])}"
    except Exception as exc:  # noqa: BLE001
        return 0, f"{type(exc).__name__}: {redact_secrets(str(exc))[:160]}"


def upload_master_to_github_release(local_path: Path, *, name: str = "", tag: str = GITHUB_MASTERS_TAG,
                                    mime_type: str = "video/mp4") -> dict:
    """يرفع الماستر كـasset في release ثابتة ويرجّع لينك التنزيل. نداء HTTP واحد (+نداء الضمان مرة واحدة).

    يرجّع {"ok": bool, "url": str, "asset_id": str, "storage": "github_release", "error": str}
    """
    out = {"ok": False, "url": "", "asset_id": "", "storage": "github_release", "error": ""}
    token, repo = github_master_config()
    if not token or "/" not in repo:
        out["error"] = "GitHub Releases غير متظبط (GITHUB_TOKEN/GITHUB_REPOSITORY)"
        return out
    p = Path(local_path)
    if not p.exists():
        out["error"] = f"ملف الماستر مش موجود: {p}"
        return out
    rid, err = _ensure_github_release(token, repo, tag)
    if not rid:
        out["error"] = err
        return out
    asset_name = (name or p.name or "master.mp4").strip()
    try:
        data = p.read_bytes()
        r = HTTP_POST.post(
            f"https://uploads.github.com/repos/{repo}/releases/{rid}/assets",
            headers=_gh_headers(token, accept="application/vnd.github+json"),
            params={"name": asset_name},
            data=data,
            files=None,
            timeout=300,
        )
        sc = int(getattr(r, "status_code", 0) or 0)
        payload = {}
        try:
            payload = r.json() if getattr(r, "text", "") else {}
        except Exception:
            payload = {}
        if sc in (200, 201) and isinstance(payload, dict):
            url = str(payload.get("browser_download_url") or "")
            asset_id = str(payload.get("id") or "")
            if url:
                # V4.77 (بند ٤): تحذير مرة واحدة لو الريبو عام (الأصول بتتنزّل بأي لينك).
                try:
                    warn_if_release_assets_public(token, repo)
                except Exception:  # noqa: BLE001
                    pass
                out.update({"ok": True, "url": url, "asset_id": asset_id})
                append_audit_log({"action": "master_uploaded_github_release", "asset": asset_name,
                                  "asset_id": asset_id, "mb": round(len(data) / (1024 * 1024), 2)})
                return out
        out["error"] = f"رفع الـasset فشل (HTTP {sc}): {redact_secrets(str(payload)[:180])}"
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {redact_secrets(str(exc))[:160]}"
    return out


def upload_cover_to_github_release(local_path: Path, *, name: str = "",
                                   tag: str = GITHUB_MASTERS_TAG) -> dict:
    """V5.29 (طلب المالك): الغلاف بيترفع كـasset زي الماستر، ولينكه العام هو اللي يتبعت
    لإنستجرام في `cover_url` وقت النشر — بدل ما يتبعت رسالة غلاف في المعاينة.

    إنستجرام مش بيقرا غلاف مدمج في mp4، فلازم لينك عام من الـAPI. بيرجّع نفس شكل
    `upload_master_to_github_release` ({ok, url, asset_id, error}).
    """
    out = {"ok": False, "url": "", "asset_id": "", "storage": "github_release", "error": ""}
    token, repo = github_master_config()
    if not token or "/" not in repo:
        out["error"] = "GitHub Releases غير متظبط (GITHUB_TOKEN/GITHUB_REPOSITORY)"
        return out
    p = Path(local_path)
    if not p.exists():
        out["error"] = f"ملف الغلاف مش موجود: {p}"
        return out
    rid, err = _ensure_github_release(token, repo, tag)
    if not rid:
        out["error"] = err
        return out
    asset_name = (name or p.name or "cover.png").strip()
    try:
        data = p.read_bytes()
        r = HTTP_POST.post(
            f"https://uploads.github.com/repos/{repo}/releases/{rid}/assets",
            headers=_gh_headers(token, accept="application/vnd.github+json"),
            params={"name": asset_name},
            data=data,
            files=None,
            timeout=120,
        )
        sc = int(getattr(r, "status_code", 0) or 0)
        try:
            payload = r.json() if getattr(r, "text", "") else {}
        except Exception:  # noqa: BLE001
            payload = {}
        if sc in (200, 201) and isinstance(payload, dict):
            url = str(payload.get("browser_download_url") or "")
            if url:
                out.update({"ok": True, "url": url, "asset_id": str(payload.get("id") or "")})
                print(f"COVER_RELEASE_UPLOADED: asset={asset_name} url={url}", flush=True)
                append_audit_log({"action": "cover_uploaded_github_release", "asset": asset_name,
                                  "kb": round(len(data) / 1024, 1)})
                return out
        out["error"] = f"رفع الغلاف فشل (HTTP {sc}): {redact_secrets(str(payload)[:160])}"
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {redact_secrets(str(exc))[:160]}"
    print(f"COVER_RELEASE_UPLOAD_FAILED: {out['error'][:160]}", flush=True)
    return out


def download_master_from_github_release(url: str, out_path: Path) -> Path:
    """V4.72: ينزّل asset الماستر من GitHub Releases (توكن لو متاح؛ الريبو العام بيفتح من غيره)."""
    token, _repo = github_master_config()
    headers = _gh_headers(token, accept="application/octet-stream") if token else {}
    r = HTTP_GET.get(url, headers=headers, timeout=300, allow_redirects=True)
    content = getattr(r, "content", b"") or b""
    if int(getattr(r, "status_code", 0) or 0) != 200 or not content:
        raise RuntimeError(f"تعذر تنزيل الماستر من GitHub Releases (HTTP {getattr(r, 'status_code', '?')})")
    Path(out_path).write_bytes(content)
    return Path(out_path)


def upload_master_auto(local_path: Path, *, name: str = "", mime_type: str = "video/mp4") -> dict:
    """V4.72: GitHub Releases الأول (لو متظبط)، وبعده الدرايف (لو متظبط). مفيش انتظار لأي منهما.

    يرجّع {"ok", "storage" ("github_release"|"gdrive"|""), "url", "id", "error"}
    """
    res = {"ok": False, "storage": "", "url": "", "id": "", "error": ""}
    if is_github_master_configured():
        gh = upload_master_to_github_release(local_path, name=name, mime_type=mime_type)
        if gh.get("ok"):
            res.update({"ok": True, "storage": "github_release", "url": gh.get("url", ""),
                        "id": gh.get("asset_id", "")})
            return res
        res["error"] = gh.get("error", "")
    if is_gdrive_configured():
        try:
            gid = upload_master_to_gdrive(local_path, mime_type=mime_type)
        except Exception as exc:  # noqa: BLE001
            gid = ""
            res["error"] = (res["error"] + " | " if res["error"] else "") + f"gdrive: {redact_secrets(str(exc))[:120]}"
        if gid:
            res.update({"ok": True, "storage": "gdrive", "id": gid,
                        "url": f"https://drive.google.com/file/d/{gid}/view"})
            return res
    return res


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


def purge_github_master_asset_for(pkg_id: str, *, reason: str = "") -> dict:
    """V5.28 (بند ٣٨١): حذف أصل الماستر من GitHub Releases **لحزمة واحدة** بعد ما قفلت
    (نُشرت بنجاح، أو اترفضت، أو فشلت نهائياً) — بدل ما الفيديو يفضل متاح باللينك في ريبو عام.

    مفيش حذف لو الحزمة لسه مفتوحة (قفل نشر أو طابور إعادة): القرار للمتصل، والدالة
    بتحذف الأسماء اللي فيها معرّف الحزمة بس.
    """
    pid = str(pkg_id or "").strip()
    out = {"ok": True, "configured": is_github_master_configured(), "pkg": pid, "reason": reason,
           "deleted": 0, "failed": 0, "names": [], "errors": []}
    if not pid:
        out["ok"] = False
        out["errors"].append("pkg_id فاضي")
        return out
    if not out["configured"]:
        out["skipped"] = "github_not_configured"
        return out
    token, repo = github_master_config()
    try:
        rid, err = _ensure_github_release(token, repo)
        if not rid:
            out["ok"] = False
            out["errors"].append(err)
            return out
        r = HTTP_GET.get(f"https://api.github.com/repos/{repo}/releases/{rid}/assets?per_page=100",
                         headers=_gh_headers(token), timeout=30)
        if int(getattr(r, "status_code", 0) or 0) != 200:
            out["ok"] = False
            out["errors"].append(f"تعذر قراءة assets (HTTP {getattr(r, 'status_code', '?')})")
            return out
        assets = r.json() if r.text else []
        for a in assets if isinstance(assets, list) else []:
            if not isinstance(a, dict):
                continue
            name = str(a.get("name") or "")
            if pid not in name:
                continue
            aid = str(a.get("id") or "")
            try:
                d = HTTP_DELETE.delete(f"https://api.github.com/repos/{repo}/releases/assets/{aid}",
                                       headers=_gh_headers(token), timeout=30)
                if int(getattr(d, "status_code", 0) or 0) in (200, 204):
                    out["deleted"] += 1
                    out["names"].append(name)
                else:
                    out["failed"] += 1
                    out["errors"].append(f"{name}: HTTP {getattr(d, 'status_code', '?')}")
            except Exception as exc:  # noqa: BLE001
                out["failed"] += 1
                out["errors"].append(f"{name}: {type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["errors"].append(f"{type(exc).__name__}: {redact_secrets(str(exc))[:160]}")
    if out["deleted"] or out["failed"]:
        print(f"GITHUB_MASTER_ASSET_PURGED: pkg={pid} deleted={out['deleted']} failed={out['failed']} "
              f"reason={reason or '-'}", flush=True)
        try:
            append_audit_log({"action": "github_master_asset_purged", "pkg": pid,
                              "reason": reason, "deleted": out["deleted"], "names": out["names"][:5]})
        except Exception:  # noqa: BLE001
            pass
    return out


def purge_github_master_assets(older_than_days: int | None = None, *, locks: dict | None = None) -> dict:
    """V4.72 (بند ١-الاحتفاظ): يمسح assets الماستر من GitHub Releases بعد MASTER_ARCHIVE_DAYS.

    نفس أمان purge_masters: مفيش حذف لحزمة عليها قفل نشر مفتوح أو في طابور إعادة المحاولة.
    """
    days = max(1, int(older_than_days if older_than_days is not None else MASTER_ARCHIVE_DAYS))
    cutoff = int(time.time()) - days * 86400
    out = {"ok": True, "configured": is_github_master_configured(), "days": days,
           "scanned": 0, "deleted": 0, "kept": 0, "failed": 0, "errors": [], "purged": []}
    if not out["configured"]:
        out["skipped"] = "github_not_configured"
        return out
    token, repo = github_master_config()
    lock_keys = [str(k) for k in (locks or {}).keys()]
    try:
        retry_keys = set()
        try:
            from core.memory import get_due_publish_retries  # noqa: F401
            from core.config import RETRY_QUEUE_FILE
            _raw = Path(RETRY_QUEUE_FILE).read_text(encoding="utf-8") if Path(RETRY_QUEUE_FILE).exists() else "{}"
            _q = json.loads(_raw) if _raw.strip() else {}
            retry_keys = {str(k).split(":")[0] for k in (_q or {}).keys()}
        except Exception:
            retry_keys = set()
        rid, err = _ensure_github_release(token, repo)
        if not rid:
            out["ok"] = False
            out["errors"].append(err)
            return out
        r = HTTP_GET.get(f"https://api.github.com/repos/{repo}/releases/{rid}/assets?per_page=100",
                         headers=_gh_headers(token), timeout=30)
        if int(getattr(r, "status_code", 0) or 0) != 200:
            out["ok"] = False
            out["errors"].append(f"تعذر قراءة assets (HTTP {getattr(r, 'status_code', '?')})")
            return out
        assets = r.json() if r.text else []
        for a in assets if isinstance(assets, list) else []:
            if not isinstance(a, dict):
                continue
            out["scanned"] += 1
            name = str(a.get("name") or "")
            pid = name[len("master_"):] if name.startswith("master_") else name
            pid = pid.rsplit(".", 1)[0]
            created = 0
            try:
                created = int(time.mktime(time.strptime(str(a.get("created_at") or "")[:19], "%Y-%m-%dT%H:%M:%S")))
            except Exception:
                created = 0
            if created <= 0 or created > cutoff:
                out["kept"] += 1
                continue
            if pid and (any(k.startswith(f"{pid}:") for k in lock_keys) or pid in retry_keys):
                out["kept"] += 1
                continue
            aid = str(a.get("id") or "")
            try:
                d = HTTP_DELETE.delete(f"https://api.github.com/repos/{repo}/releases/assets/{aid}",
                                       headers=_gh_headers(token), timeout=30)
                if int(getattr(d, "status_code", 0) or 0) in (200, 204):
                    out["deleted"] += 1
                    out["purged"].append(name)
                else:
                    out["failed"] += 1
                    out["errors"].append(f"{name}: HTTP {getattr(d, 'status_code', '?')}")
            except Exception as exc:  # noqa: BLE001
                out["failed"] += 1
                out["errors"].append(f"{name}: {type(exc).__name__}")
        if out["deleted"]:
            append_audit_log({"action": "github_master_assets_purged", "deleted": out["deleted"],
                              "names": out["purged"][:10], "days": days})
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["errors"].append(f"{type(exc).__name__}: {redact_secrets(str(exc))[:160]}")
    return out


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
    # V4.72 (بند ١-الاحتفاظ): GitHub Releases كمان — ومفيش خروج مبكر لما الدرايف مش متظبط.
    report["github_configured"] = is_github_master_configured()
    if not report["gdrive_configured"] and not report["github_configured"]:
        report["skipped"] = "no_master_backend_configured"
        return report
    if report["github_configured"]:
        try:
            _locks_now = get_publish_inflight_locks()
        except Exception:
            _locks_now = {}
        gh_purge = purge_github_master_assets(days, locks=_locks_now)
        report["github"] = gh_purge
        report["deleted"] += int(gh_purge.get("deleted") or 0)
        report["failed"] += int(gh_purge.get("failed") or 0)
        report["ok"] = bool(report["ok"] and gh_purge.get("ok", True))
        report["errors"].extend([str(e) for e in (gh_purge.get("errors") or [])][:5])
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
