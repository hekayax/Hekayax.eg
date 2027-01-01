#!/usr/bin/env python3
"""Helper utilities called cleanly from GitHub Actions workflow (eliminates multi-line inline YAML Python)."""
import hashlib
import json
import os
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from core.config import now_cairo
from core.memory import get_due_pending_voice_reels, resolve_active_daily_slot, should_run_scheduled_slot


def cmd_check_slot(slot_arg: str):
    cairo_dt = now_cairo()
    today = cairo_dt.date().isoformat()
    sched_p = pathlib.Path("memory/schedule_state.json")
    st = json.loads(sched_p.read_text(encoding="utf-8")) if sched_p.exists() else {}
    paused_p = pathlib.Path("memory/paused.flag")
    if paused_p.exists() and st.get("last_paused_alert_date") == today:
        print("false")
        return

    if slot_arg == "daily_auto":
        cfg, _ = resolve_active_daily_slot(cairo_dt)
        print("true" if cfg is not None else "false")
        return

    ok, _ = should_run_scheduled_slot(slot_arg, cairo_dt)
    print("true" if ok else "false")


def cmd_verify_fonts():
    for fname, env_k in [
        ("IBMPlexSansArabic-Bold.ttf", "IBMPLEX_FONT_SHA256"),
        ("Amiri-Bold.ttf", "AMIRI_FONT_SHA256"),
    ]:
        p = pathlib.Path("assets/fonts") / fname
        raw = p.read_bytes()
        assert len(raw) > 20000 and raw[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true"), f"Invalid TTF header: {fname}"
        sha = hashlib.sha256(raw).hexdigest()
        expected = os.environ.get(env_k, "").strip().lower()
        if expected:
            assert sha == expected, f"SHA256 mismatch for {fname}: got {sha}"
        print(f"FONT OK: {fname} ({len(raw)} bytes, sha256={sha[:16]}...)")
    from core.design_studio import verify_all_editorial_fonts
    print("VERIFIED COMMITTED FONTS (cmap Format 4+12+6):", verify_all_editorial_fonts())


def _post_telegram_stdlib(token: str, chat_id: str, text: str) -> tuple[bool, str]:
    """V5.08 (بند ٢٧٦): إرسال التنبيه بلا أي حزمة خارجية.

    العيب الحقيقي: smoke #1430 فشل في خطوة تثبيت الحزم، فالتنبيه نفسه وقع لأن `requests`
    مكانش متثبت — يعني إحنا عميان وقت الحاجة بالظبط. `urllib` من المكتبة القياسية دايمًا موجود.
    """
    import json as _json
    import urllib.error as _urlerr
    import urllib.request as _urlreq
    body = _json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = _urlreq.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                          headers={"Content-Type": "application/json"}, method="POST")
    try:
        with _urlreq.urlopen(req, timeout=20) as resp:
            return True, f"http_{resp.status}"
    except _urlerr.HTTPError as exc:
        return False, f"http_{exc.code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}"


def cmd_alert_failure(job_name: str, reason: str = ""):
    from core.memory import alerts_test_mode, log_alert_locally

    cid = os.environ.get("CHAT_ID", "").strip()
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    run_url = os.environ.get("RUN_URL", "").strip()
    eff_reason = (reason or os.environ.get("PUBLISH_OUTCOME", "")).strip()
    reason_line = f"\n• السبب / النتيجة: {eff_reason}" if eff_reason else ""
    text = f"🚨 فشل تشغيل ({job_name}) على GitHub Actions.{reason_line}\n{run_url}"
    # V4.50 (بند 3): في وضع الاختبار التنبيه يتسجل محلياً بدل أي إرسال حقيقي.
    if alerts_test_mode():
        res = log_alert_locally(text, source=f"ci_helpers.alert_failure:{job_name}", silent=False)
        print(json.dumps(res, ensure_ascii=False))
        return
    if cid and tok:
        _ok, _why = _post_telegram_stdlib(tok, cid, text)
        print(f"ALERT_SENT_STDLIB: ok={_ok} detail={_why}")

def cmd_alert_success(job_name: str, detail: str = ""):
    """
    V4.51 (بند 2): رسالة نجاح قصيرة بعد ما الفحص يعدّي.

    العيب المرصود: البوت بيقول «جاري فحص Preflight» وبعدين بيسكت لو نجح، لأن الوركفلو كان
    فيه `alert_failure` بس — فالمستخدم بيفضل معلق مش عارف عدّى ولا لأ.
    تحترم HEKAYAX_ALERT_TEST_MODE: في وضع الاختبار تروح لسجل محلي مش تليجرام.
    """
    from core.memory import alerts_test_mode, log_alert_locally

    cid = os.environ.get("CHAT_ID", "").strip()
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    run_url = os.environ.get("RUN_URL", "").strip()
    check_label = (detail or "").strip() or job_name
    now_str = now_cairo().strftime("%Y-%m-%d %H:%M")
    text = (
        f"✅ عدّى: {check_label}\n"
        f"• الفحص: {job_name}\n"
        f"• وقت التشغيل: {now_str} (القاهرة)"
    )
    if run_url:
        text += f"\n{run_url}"
    # V4.51 (بند 2): في وضع الاختبار التنبيه يتسجل محلياً بدل أي إرسال حقيقي.
    if alerts_test_mode():
        res = log_alert_locally(text, source=f"ci_helpers.alert_success:{job_name}", silent=False)
        print(json.dumps(res, ensure_ascii=False))
        return
    if cid and tok:
        _ok, _why = _post_telegram_stdlib(tok, cid, text)
        print(f"ALERT_SENT_STDLIB: ok={_ok} detail={_why}")




VOICE_RETRY_POLL_CRON = "30 * * * *"


def cmd_record_backup_size(size_mb_arg: str = ""):
    """
    V4.45 (بند 3): يسجّل حجم نسخة `memory_latest.tar.gz` لحظة إنشائها في evolve_job (قبل الكوميت).
    ملف الـtar نفسه بيتكوميت على فرع `memory-backup` بس، فالنتيجة بتتكتب في
    `memory/memory_backup_state.json` اللي بيتكوميت على main وبيتقرأ منه `check_tokens`.
    """
    from core.config import MEMORY_BACKUP_STATE_FILE, MEMORY_BACKUP_TAR_FILE, MEMORY_BACKUP_TAR_WARN_MB

    tar_p = pathlib.Path(MEMORY_BACKUP_TAR_FILE)
    size_bytes = None
    if tar_p.exists() and tar_p.is_file():
        size_bytes = int(tar_p.stat().st_size)
    if (size_mb_arg or "").strip():
        try:
            size_bytes = int(float(size_mb_arg.strip()) * 1024 * 1024)
        except (ValueError, TypeError):
            print(f"RECORD_BACKUP_SIZE: --size-mb غير صالح ({size_mb_arg!r}) — تم تجاهله")
    if size_bytes is None:
        print("RECORD_BACKUP_SIZE: skipped (مفيش ملف نسخة ولا --size-mb)")
        return
    size_mb = round(size_bytes / (1024 ** 2), 2)
    state = {
        "backup_mb": size_mb,
        "backup_bytes": int(size_bytes),
        "threshold_mb": MEMORY_BACKUP_TAR_WARN_MB,
        "over_threshold": size_mb >= float(MEMORY_BACKUP_TAR_WARN_MB),
        "recorded_at": int(time.time()),
        "recorded_at_cairo": now_cairo().strftime("%Y-%m-%d %H:%M"),
        "source": "evolve_job",
        "tar_path": str(tar_p),
    }
    out_p = pathlib.Path(MEMORY_BACKUP_STATE_FILE)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = out_p.with_name(out_p.name + ".tmp")
    tmp_p.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_p.replace(out_p)
    flag = "OVER_THRESHOLD" if state["over_threshold"] else "ok"
    print(f"RECORD_BACKUP_SIZE: {size_mb}MB ({flag}) -> {out_p}")


def _pkg_format_from_queue(pkg_id: str) -> str:
    """V4.55 (بند 2): نوع الحزمة المطلوب إعادة صياغتها من الطابور (عشان ffmpeg يتظبط صح)."""
    clean = "".join(ch for ch in str(pkg_id or "") if ch.isalnum() or ch in "-_")
    if not clean:
        return ""
    p = pathlib.Path("queue") / f"pkg_{clean}.json"
    try:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            return str(data.get("format") or "").strip().lower()
    except Exception:
        return ""
    return ""


def resolve_workflow_route(
    *,
    event_name: str,
    action_name: str,
    payload_format: str = "",
    auto_publish: str = "false",
    dry_run: str = "false",
    schedule_cron: str = "",
    schedule_should_run: bool | None = None,
    has_due_voice_reel: bool | None = None,
    pkg_id: str = "",
) -> dict:
    ev = (event_name or "").strip().lower()
    act = (action_name or "").strip().lower()
    cron_s = (schedule_cron or "").strip()
    fmt = (payload_format or "").strip().lower() or "reel"
    dry_flag = str(dry_run or "false").strip().lower() == "true"
    auto_flag = str(auto_publish or "false").strip().lower() == "true"

    is_local_test = (act == "local_test") or dry_flag
    is_plan = (act in ("plan", "plan_content")) and not is_local_test
    is_resume_voice = (act == "resume_voice_reel") and not is_local_test
    # V4.55 (بند 2): «أعد صياغة نفس الفكرة» — توليد جديد لنفس الفكرة، مش نشر ومش رفض.
    is_rephrase = (act == "rephrase_package") and not is_local_test
    is_voice_queue_only = (act == "process_voice_queue") and not is_local_test
    is_voice_poll_cron = (ev == "schedule") and (cron_s == VOICE_RETRY_POLL_CRON) and not is_local_test and not is_plan
    is_sched = (ev == "schedule") and not is_local_test and not is_plan and not is_resume_voice and not is_voice_queue_only and not is_voice_poll_cron
    sched_slot = ""
    skip = False
    due_voice = bool(get_due_pending_voice_reels(limit=1)) if has_due_voice_reel is None else bool(has_due_voice_reel)
    run_voice_queue = bool(is_voice_queue_only)
    run_generate = False

    if is_resume_voice:
        fmt = "reel"
        auto_flag = False  # زر «كمّل تجهيز نفس الريل» للتجهيز فقط وليس للنشر!
    elif is_rephrase:
        fmt = _pkg_format_from_queue(pkg_id) or fmt or "reel"
        auto_flag = False  # إعادة الصياغة بترجع لمعاينة، مش نشر تلقائي
        run_generate = False
    elif is_voice_queue_only:
        fmt = "reel"
        run_voice_queue = True
    elif is_voice_poll_cron:
        # دورة فحص سريعة كل ساعة عند :30 (24/7) لالتقاط أي ريل مستحق للصوت فقط — لا تولّد فترة يومية جديدة!
        fmt = "reel"
        run_voice_queue = due_voice
        run_generate = False
        if not due_voice:
            skip = True
    elif is_sched:
        fmt = "daily_auto"
        sched_slot = "daily_auto"
        if schedule_should_run is None:
            cairo_dt = now_cairo()
            cfg, _ = resolve_active_daily_slot(cairo_dt)
            should_run = cfg is not None
        else:
            should_run = bool(schedule_should_run)
        run_voice_queue = due_voice
        run_generate = should_run
        if (not should_run) and (not due_voice):
            skip = True
    else:
        run_generate = (not is_local_test) and (not is_plan)

    if is_local_test:
        route = "local_test"
        auto_flag = False
        dry_flag = True
    elif is_plan:
        route = "plan"
    elif is_resume_voice:
        route = "resume_voice_reel"
    elif is_rephrase:
        route = "rephrase"
    elif is_voice_queue_only or (is_voice_poll_cron and run_voice_queue) or (is_sched and run_voice_queue and not run_generate):
        route = "process_voice_queue"
    elif skip:
        route = "skip"
    else:
        route = "generate"

    needs_ffmpeg = (
        route in ("resume_voice_reel", "process_voice_queue")
        or run_voice_queue
        or ((route in ("local_test", "generate", "rephrase")) and (fmt in ("reel", "episode_zero", "response_episode", "daily_auto")))
    )
    allow_git_push = route in ("generate", "resume_voice_reel", "process_voice_queue", "rephrase")
    allow_telegram = route in ("generate", "plan", "resume_voice_reel", "process_voice_queue", "rephrase")

    return {
        "route": route,
        "skip": "true" if skip else "false",
        "is_plan": "true" if is_plan else "false",
        "is_local_test": "true" if is_local_test else "false",
        "is_resume_voice": "true" if is_resume_voice else "false",
        "is_rephrase": "true" if is_rephrase else "false",
        "has_due_voice_reel": "true" if run_voice_queue else "false",
        "run_generate": "true" if run_generate else "false",
        "format": fmt,
        "is_scheduled": "true" if is_sched else "false",
        "sched_slot": sched_slot,
        "needs_ffmpeg": "true" if needs_ffmpeg else "false",
        "auto_publish": "true" if auto_flag else "false",
        "dry_run": "true" if dry_flag else "false",
        "allow_git_push": "true" if allow_git_push else "false",
        "allow_telegram": "true" if allow_telegram else "false",
    }


def cmd_resolve_route():
    out = resolve_workflow_route(
        event_name=os.environ.get("EVENT_NAME", ""),
        action_name=os.environ.get("ACTION_NAME", ""),
        payload_format=os.environ.get("PAYLOAD_FORMAT", ""),
        auto_publish=os.environ.get("AUTO_PUB", "false"),
        dry_run=os.environ.get("DRY_RUN_IN", "false"),
        schedule_cron=os.environ.get("SCHEDULE_CRON", ""),
        pkg_id=os.environ.get("PKG_ID_IN", ""),
    )
    gh_out = os.environ.get("GITHUB_OUTPUT", "").strip()
    lines = [f"{k}={v}" for k, v in out.items()]
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print(json.dumps(out, ensure_ascii=False))




def resolve_control_action(
    *,
    event_name: str,
    action_name: str,
    pause_action: str = "",
    pkg_id: str = "",
) -> dict:
    ev = (event_name or "").strip().lower()
    act = (action_name or "").strip().lower()
    p_act = (pause_action or "").strip().lower()
    pid = (pkg_id or "").strip()

    if act == "toggle_pause" or p_act in ("pause", "resume"):
        mode = p_act if p_act in ("pause", "resume") else "pause"
        return {"mode": mode, "args": ["--mode", mode], "read_only": False}
    if act == "package_status":
        return {"mode": "package_status", "args": ["--mode", "package_status", "--pkg-id", pid], "read_only": True, "pkg_id": pid}
    if act == "resolve_uncertain":
        return {"mode": "resolve_uncertain", "args": ["--mode", "resolve_uncertain", "--pkg-id", pid], "read_only": False, "pkg_id": pid}
    if act == "status_report":
        return {"mode": "status_report", "args": ["--mode", "status_report"], "read_only": True}
    if ev == "schedule":
        return {"mode": "check_tokens", "args": ["--mode", "check_tokens", "--alert-only"], "read_only": False}
    return {"mode": "check_tokens", "args": ["--mode", "check_tokens"], "read_only": False}


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "check_slot":
        cmd_check_slot(sys.argv[2] if len(sys.argv) > 2 else "daily_auto")
    elif action == "verify_fonts":
        cmd_verify_fonts()
    elif action == "resolve_route":
        cmd_resolve_route()
    elif action == "alert_failure":
        cmd_alert_failure(sys.argv[2] if len(sys.argv) > 2 else "workflow", sys.argv[3] if len(sys.argv) > 3 else "")
    elif action == "alert_success":
        cmd_alert_success(sys.argv[2] if len(sys.argv) > 2 else "workflow", sys.argv[3] if len(sys.argv) > 3 else "")
    elif action == "record_backup_size":
        cmd_record_backup_size(sys.argv[2] if len(sys.argv) > 2 else "")
    else:
        raise SystemExit(f"Unknown action: {action}")
