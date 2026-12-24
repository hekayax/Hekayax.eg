"""V4.68 (بنود ٥–٨): استرجاع معاينات الحزم المعلّقة بدل الفشل الصامت.

المشكلة الحقيقية: الحزمة معاها `control_message_id` مسجّل، بس الرسالة نفسها مش موجودة في الشات
(اتمسحت، أو الشات اتعاد، أو الرسالة اتبعتت من جلسة تانية). `repair_buttons` و`activate_batch`
كانوا بيحاولوا يعدّلوا رسالة مش موجودة، يفشلوا، ويكمّلوا — فالحزمة تقعد معلّقة بلا أزرار
وبلا معاينة يشوفها المالك.

القرار هنا (V4.68):
  • حزمة معاينتها موجودة           → تعديل ناجح، مفيش إرسال جديد.
  • معاينتها مش موجودة             → معاينة جديدة كاملة + control_message_id جديد (resent).
  • ريل قديم اتبنى قبل 4.67        → ممنوع تتبعت معاينته القديمة: يتعاد بناؤه بالكود الجديد،
                                     ولو مش ممكن (مفيش موضوع/مصادر) يترمي من الطابور.
  • مقفولة نهائياً (مسودة محلية)    → متتبعتش خالص.
  • نص قديم فيه غلط ميكانيكي        → يتصلّح ويتسجل التصحيح، وبعدها تتبعت المعاينة.
  • نص قديم فيه مشكلة معنى/صياغة    → ميتصلحش باليد: يتعاد توليده.
"""
from __future__ import annotations

import time
from typing import Any

from core import memory

# V4.69 (عيب ١): نافذة منع التكرار — أي حزمة اتبعتت لها معاينة في آخر ساعة ممنوع تتبعت تاني،
# حتى لو الرسالة مش موجودة. الإرسال المكرر لعبدالله (13 حزمة مرتين) كان أخطر من رسالة ناقصة.
PREVIEW_DEDUPE_WINDOW_SEC = 3600


def last_preview_sent_at(pkg: dict) -> int:
    """وقت آخر إرسال معاينة (أصلي أو معاد) — 0 لو مش معروف."""
    if not isinstance(pkg, dict):
        return 0
    best = 0
    for key in ("preview_sent_at", "preview_resent_at"):
        try:
            best = max(best, int(pkg.get(key) or 0))
        except Exception:  # noqa: BLE001
            continue
    return best


def preview_sent_recently(pkg: dict, window_sec: int = PREVIEW_DEDUPE_WINDOW_SEC, now_ts: int | None = None) -> bool:
    """هل اتبعتت معاينة للحزمة دي في آخر `window_sec` ثانية؟"""
    sent_at = last_preview_sent_at(pkg)
    if sent_at <= 0:
        return False
    now = int(now_ts if now_ts is not None else time.time())
    return 0 <= (now - sent_at) < max(0, int(window_sec))


# أقل نسخة اتبنى فيها الريل بمواصفات 4.67 (1080 عرض، 30 فريم، crf 18، غلاف مصمم).
MIN_REEL_BUILD_VERSION = (4, 67)
# الحزم المقفولة نهائياً: مسودة محلية/اختبار بلا أي تحقق مصدر — مستحيل تتنشر.
PERMANENTLY_BLOCKED_STATUSES = ("local_fixture_skipped", "local_offline_fixture")
# الحالات اللي معناها إن المحتوى نفسه ما اتولدش (فشل توليد، مش فشل نشر).
GENERATION_FAILURE_STATUSES = ("generation_failed", "failed_generation", "generation_error", "no_content")


def parse_version(raw: Any) -> tuple:
    """'4.67' -> (4, 67). أي حاجة مش مفهومة -> () (يعني نسخة مجهولة = قديمة)."""
    txt = str(raw or "").strip()
    if not txt:
        return ()
    parts = []
    for piece in txt.split(".")[:3]:
        digits = "".join(ch for ch in piece if ch.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def pkg_app_version(pkg: dict) -> tuple:
    """نسخة الكود اللي بنت الحزمة: من الحزمة نفسها أو من report_<pkg>.json."""
    if not isinstance(pkg, dict):
        return ()
    ver = parse_version(pkg.get("app_version"))
    if ver:
        return ver
    pid = str(pkg.get("pkg_id") or "").strip()
    if not pid:
        return ()
    try:
        q_dir = memory.QUEUE_DIR
        report = memory._read_json(q_dir / f"report_{pid}.json", {}, critical=False)  # noqa: SLF001
        if isinstance(report, dict):
            return parse_version(report.get("app_version"))
    except Exception:  # noqa: BLE001 - النسخة المجهولة بتتعامل كقديمة
        return ()
    return ()


def blocked_status(pkg: dict) -> str:
    """حالة القفل النهائي (أو نص فاضي)."""
    if not isinstance(pkg, dict):
        return ""
    for field in ("quote_verification", "source_verification"):
        rep = pkg.get(field) or {}
        if isinstance(rep, dict) and str(rep.get("status") or "") in PERMANENTLY_BLOCKED_STATUSES:
            return str(rep.get("status") or "")
    st = str(pkg.get("status") or "")
    return st if st in PERMANENTLY_BLOCKED_STATUSES else ""


def _content_view(pkg: dict) -> dict:
    """نص الحزمة بالشكل اللي حمايات النص بتفهمه."""
    view = {k: pkg.get(k) for k in ("title", "caption", "hook", "script", "post_text", "body") if pkg.get(k)}
    scenes = pkg.get("scenes")
    if isinstance(scenes, list):
        view["scenes"] = scenes
    return view


def _has_content(pkg: dict) -> bool:
    for key in ("caption", "script", "post_text", "body", "title"):
        if str(pkg.get(key) or "").strip():
            return True
    return False


def review_package_text(pkg: dict) -> dict:
    """يمرّر نص الحزمة القديمة على حمايات النص الحالية (word/text/grammar) بنفس شروط التوليد."""
    try:
        from core import text_review as _text_review

        return _text_review.deterministic_review(_content_view(pkg)) or {}
    except Exception as exc:  # noqa: BLE001 - أي فشل في الحمايات معناه «مش متحقق» -> إعادة توليد
        return {"ok": False, "corrections": [], "issues": [{"kind": "review_error", "reason": str(exc)[:160]}]}


def apply_mechanical_corrections(pkg: dict, report: dict) -> list[dict]:
    """تطبيق التصحيحات الميكانيكية (كلمة غلط، همزة، تاء مربوطة، مسافة) على نص الحزمة."""
    applied: list[dict] = []
    for corr in (report.get("corrections") or []):
        if not isinstance(corr, dict):
            continue
        field = str(corr.get("field") or "")
        after = corr.get("after")
        before = corr.get("before")
        if not field or after is None:
            continue
        cur = pkg.get(field)
        if isinstance(cur, str):
            new_val = str(after)
            if str(before or "") in cur:
                new_val = cur.replace(str(before), str(after), 1)
            if new_val != cur:
                pkg[field] = new_val
                applied.append({"field": field, "before": before, "after": after})
    return applied


def plan_package_recovery(pkg: dict) -> dict:
    """قرار واحد لكل حزمة معلّقة: send | rebuild | drop | blocked."""
    plan: dict = {"action": "send", "reasons": [], "corrections": [], "app_version": ""}
    if not isinstance(pkg, dict) or not pkg:
        plan.update(action="drop", reasons=["empty_package"])
        return plan
    ver = pkg_app_version(pkg)
    plan["app_version"] = ".".join(str(x) for x in ver) if ver else ""
    topic = str(pkg.get("topic") or "").strip()

    blocked = blocked_status(pkg)
    if blocked:
        plan.update(action="blocked", reasons=[f"permanently_blocked:{blocked}"])
        return plan

    status = str(pkg.get("status") or "")
    if status in GENERATION_FAILURE_STATUSES or not _has_content(pkg):
        plan["reasons"].append(f"generation_incomplete:{status or 'no_content'}")
        plan["action"] = "rebuild" if topic else "drop"
        return plan

    fmt = str(pkg.get("format") or "")
    if fmt == "reel" and (not ver or ver < MIN_REEL_BUILD_VERSION):
        plan["reasons"].append(f"old_reel_build:{plan['app_version'] or 'unknown'}")
        plan["action"] = "rebuild" if topic else "drop"
        return plan

    # V4.69 (عيب ٢): قبل أي إرسال لحزمة قديمة، نصها بيعدّي حارس المعنى كمان — خطأ معنى = إعادة توليد.
    try:
        from core import meaning_guard as _meaning_guard

        _mg = _meaning_guard.guard_content(_content_view(pkg))
        if _mg.get("corrected"):
            plan["corrections"] = list(plan.get("corrections") or []) + list(_mg.get("corrected") or [])
            plan["reasons"].append(f"meaning_guard_corrected:{len(_mg.get('corrected') or [])}")
        if not _mg.get("ok"):
            plan["reasons"].append(f"meaning_issues:{len(_mg.get('issues') or [])}")
            plan["action"] = "rebuild" if topic else "drop"
            return plan
    except Exception:  # noqa: BLE001 - الحارس مش حرج؛ المسح الحتمي جوه review_package_text بيفضل شغّال
        pass

    report = review_package_text(pkg)
    corrections = apply_mechanical_corrections(pkg, report)
    if corrections:
        plan["corrections"] = corrections
        plan["reasons"].append(f"mechanical_corrections:{len(corrections)}")
    if (report.get("issues") or []) or report.get("ok") is False:
        plan["reasons"].append(f"text_issues:{len(report.get('issues') or [])}")
        plan["action"] = "rebuild" if topic else "drop"
        return plan
    return plan


def retire_package(pkg: dict, plan: dict) -> dict:
    """إخراج الحزمة من الطابور: طلب إعادة توليد بنفس الموضوع، أو رميها لو مفيش موضوع."""
    pid = str((pkg or {}).get("pkg_id") or "").strip()
    topic = str((pkg or {}).get("topic") or "").strip()
    fmt = str((pkg or {}).get("format") or "reel")
    queued = False
    if plan.get("action") == "rebuild" and topic:
        try:
            memory.enqueue_generation_retry(pid, fmt, topic, reason="; ".join(plan.get("reasons") or ["needs_rebuild"])[:160])
            queued = True
        except Exception:  # noqa: BLE001 - لو الطابور رفض، بنرميها بأمان
            queued = False
    removed = False
    try:
        memory.reject_and_delete_package(pid)
        removed = True
    except Exception:  # noqa: BLE001
        removed = False
    try:
        memory.append_audit_log({
            "action": "preview_package_retired",
            "pkg_id": pid,
            "decision": "rebuild" if queued else "drop",
            "reasons": plan.get("reasons") or [],
            "app_version": plan.get("app_version") or "",
            "topic": topic[:120],
            "removed": removed,
        })
    except Exception:  # noqa: BLE001
        pass
    return {"pkg_id": pid, "decision": "rebuild" if queued else "drop", "removed": removed}


def summarize(decisions: list[dict]) -> dict:
    """أرقام التقرير النهائي: كام تتبعت، كام اتعاد، كام مقفولة، كام اترمت."""
    out = {"send": 0, "resent": 0, "repaired": 0, "rebuilt": 0, "blocked": 0, "dropped": 0,
           "corrected": 0, "failed": 0, "skipped_recent": 0, "scanned": len(decisions)}
    for d in decisions:
        act = str(d.get("decision") or "")
        if act in out:
            out[act] += 1
        if d.get("corrections"):
            out["corrected"] += 1
    return out
