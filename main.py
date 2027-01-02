import sys
import os
import re
import hashlib
import argparse
import asyncio
import json
import shutil
import time
from pathlib import Path

from core.audio_studio import (
    HamedVoiceUnavailableError,
    get_voice_speed,
    synthesize_voice_with_timings,
    voice_provider_or_default,
)
from core import config as config
from core import brain as brain_mod
from core import package_lifecycle as _lifecycle_mod
from core import meaning_guard as _meaning_guard
from core import preview_recovery as _preview_recovery
from core.brain import (GeneratorFaultError, LLMBudgetExhausted, LLMCallCapExceeded,
                        generate_content, generate_local_offline_fixture)
from core.quote_guard import (
    content_has_literal_quote,
    describe_for_report as describe_quote_verification,
    unverified_source_reason,
    verify_content_quotes,
)
from core.text_integrity import TextIntegrityError, sanitize_content
from core.word_integrity import check_content as check_word_integrity, describe_report as describe_word_integrity
from core.grammar_guard import check_content as check_grammar_integrity, describe_report as describe_grammar_guard
from core import text_review as _text_review
from core import anonymity as anonymity_guard
from core import source_grounding as _source_grounding
from core.package_lifecycle import (
    alert_once as alert_once_lifecycle,
    finish_package as finish_package_lifecycle,
    mark_package_started as mark_package_started_lifecycle,
    sweep_dead_packages as sweep_dead_packages_lifecycle,
)
import core.config as _cfg_mod
import core.memory as memory
from core.config import (
    APP_VERSION,
    CARD_H,
    DAILY_MIN_POSTS,
    CARD_W,
    CHAT_ID,
    FIRST_POSTS_APPROVAL_GATE,
    LOCAL_TEST_OUT_DIR,
    GEMINI_API_KEY,
    GROQ_API_KEY,
    MESSAGE_ID,
    OPENROUTER_API_KEY,
    PEXELS_API_KEY,
    PIXABAY_API_KEY,
    STORY_H,
    STORY_W,
    TELEGRAM_BOT_TOKEN,
    env_str,
    now_cairo,
    redact_secrets,
    resolve_logo_path,
)
from core.design_studio import check_arabic_shaping_available, render_carousel_slides, render_wisdom_card, verify_all_editorial_fonts
from core.evolver import run_weekly_evolution, sync_post_and_account_analytics
from core.media_studio import ensure_coverr_credit, estimate_reel_media_requests, get_media_budget_status
from core.memory import (
    archive_old_published_history,
    calibrate_semantic_thresholds_from_history,
    HTTP_DATE_JUMP_THRESHOLD_SEC,
    append_audit_log,
    clear_published_corrupt_lock,
    fetch_raw_server_clock_utc,
    get_last_daily_limit_detail,
    log_warning,
    reset_clock_guard,
    compute_content_version_hash,
    record_explicit_manual_approval,
    record_idea_status,
    has_recent_activity_within_hours,
    is_first_posts_approval_required,
    classify_voice_failure,
    expire_due_holds,
    get_due_holds,
    get_due_pending_voice_reels,
    is_system_paused,
    load_pending_voice_reel_draft,
    load_pending_voice_reels,
    log_warning,
    mark_pending_voice_reel_completed,
    mark_pending_voice_reel_notified,
    isolated_local_state,
    load_batch_pkg_ids,
    load_package,
    load_published_archive,
    load_published_history,
    load_series_state,
    collect_local_known_pkg_ids,
    load_strategy,
    mark_living_archive_completed,
    build_monthly_harvest_summary,
    is_cairo_slot_window_now,
    series_parts_overdue,
    mark_paused_alert_sent_today,
    mark_scheduled_slot_done,
    new_pkg_id,
    next_editorial_theme,
    record_batch_pkg_ids,
    record_reel_attempt,
    record_skipped_slot,
    purge_local_fixture_packages,
    is_local_fixture_package,
    LocalFixtureQueueError,
    reembed_mismatched_history,
    reject_and_delete_package,
    release_episode_number,
    resolve_active_daily_slot,
    missed_slots_today,
    save_build_report,
    save_package,
    probe_tts_available,
    save_pending_media_draft,
    save_pending_voice_reel_draft,
    save_strategy,
    set_system_paused,
    should_run_scheduled_slot,
    should_send_paused_alert_today,
)
from core.storage import purge_masters
from core.publisher import (
    check_publish_watchdog,
    check_system_health,
    execute_publish_package,
    idem_audit,
    idem_clear,
    idem_get,
    idem_migrate,
    has_recent_platform_post_within_hours,
    process_due_publish_retries,
    TelegramChannelPublishException,
    resolve_uncertain_platform_outcome,
    send_daily_publish_summary,
    send_package_publish_status,
    send_rich_status_report,
)
from core.qa_gate import hashtag_rule_issues, inspect_image_quality_gate, normalize_brand_hashtags, validate_caption_quality
from core.safety import has_ambiguous_review_flags
from core.telegram_ui import (
    activate_package_buttons,
    notify,
    send_card_preview,
    send_carousel_preview,
    send_reel_preview,
    build_voice_resume_keyboard,
    send_text_post_preview,
    tg_call,
)
from core.errors import PackageLevelError, ProviderOutageError, MediaSceneEmptyError, MediaSourceOutageError
from core.config import GENERATION_RETRY_MAX_ATTEMPTS, PLATFORM_DEDUP_WINDOW_HOURS, VOICE_HOLD_MAX_HOURS
from core.memory import (
    due_generation_retries,
    drop_generation_retry,
    repair_unconfirmed_published,
    enqueue_generation_retry,
    restore_rejected_ideas,
    trim_generation_retry_queue,
    generation_retry_delay,
    record_failed_topic,
    record_generation_retry_attempt,
)
from core.video_studio import QualityGateError, build_editorial_reel


# V4.40 (بند 3): استثناءات غير متوقعة أثناء معالجة حزمة تُسجّل هنا، والحلقة تكمّل، وكود الخروج يصبح غير صفر في الآخر.
_RUN_UNEXPECTED_EXCEPTIONS: list[dict] = []
# V4.55 (بند 5): إحصائيات الدفعة — فشل حزمة واحدة ما يوقفش الـjob، والفشل الحقيقي هو فشل **كل** الحزم.
_RUN_BATCH_STATS: dict = {"attempted": 0, "succeeded": 0, "failed": 0, "skipped": 0}
UNEXPECTED_EXCEPTION_EXIT_CODE = 3
# V4.59 (بند 4): فشل بوابة جودة داخل حزمة واحدة (زي المدة بره النطاق) — بيتسجل ويتبعت للمالك،
# ومش بيفشّل الـjob. أخطاء البنية والكود (الاستثناءات غير المتوقعة) لسه بتفشّل الـjob زي الأول.
_RUN_QUALITY_GATE_FAILURES: list[dict] = []


def record_quality_gate_failure(pkg_id: str, platform: str, exc: BaseException, *, stage: str = "", chat_id: str = "") -> dict:
    """يسجّل فشل بوابة جودة (مش عطل بنية) في السجل والتدقيق من غير ما يضيفه لقايمة الاستثناءات غير المتوقعة."""
    rec = {
        "pkg_id": str(pkg_id or ""),
        "platform": str(platform or ""),
        "stage": str(stage or ""),
        "error": f"{type(exc).__name__}: {redact_secrets(str(exc))[:300]}",
        "ts": int(time.time()),
    }
    _RUN_QUALITY_GATE_FAILURES.append(rec)
    append_audit_log({
        "action": "quality_gate_failed",
        "severity": "MEDIUM",
        "component": "main",
        "pkg_id": rec["pkg_id"],
        "platform": rec["platform"],
        "stage": rec["stage"],
        "error": rec["error"],
    })
    log_warning("main", f"quality_gate_failed({rec['pkg_id'] or 'unknown'}:{rec['platform'] or 'unknown'})", rec["error"])
    return rec


def record_unexpected_package_exception(pkg_id: str, platform: str, exc: BaseException, *, stage: str = "", chat_id: str = "") -> dict:
    """يسجّل الاستثناء غير المتوقع (سجل تدقيق + لوج + إشعار للمالك) ويرجّع سجلاً بالتفاصيل."""
    rec = {
        "pkg_id": str(pkg_id or ""),
        "platform": str(platform or ""),
        "stage": str(stage or ""),
        "error": f"{type(exc).__name__}: {redact_secrets(str(exc))[:200]}",
        "ts": int(time.time()),
        # V5.01 (بند ٢٦٧): فشل على مستوى الحزمة (بوابة جودة/انقطاع مزوّدين) ≠ عطل كود.
        # الأول بيتسجل والـrun بيخرج بنجاح، والتاني لازم يفضح نفسه بخروج غير صفر.
        "package_level": isinstance(exc, PackageLevelError),
    }
    _RUN_UNEXPECTED_EXCEPTIONS.append(rec)
    append_audit_log({
        "action": "warning",
        "severity": "HIGH",
        "component": "main",
        "context": "unexpected_exception_during_package_processing",
        "pkg_id": rec["pkg_id"],
        "platform": rec["platform"],
        "stage": rec["stage"],
        "error": rec["error"],
    })
    log_warning("main", f"unexpected_exception({rec['pkg_id'] or 'unknown'}:{rec['platform'] or 'unknown'})", rec["error"])
    # ممنوع إشعار مكرر: مسار النشر نفسه بيبلّغ المالك ويوسم الاستثناء بـ hekayax_notified.
    if not getattr(exc, "hekayax_notified", False):
        try:
            notify(
                f"🚨 استثناء غير متوقع أثناء معالجة الحزمة #{rec['pkg_id'] or '؟'} — المنصة: {(rec['platform'] or '؟').upper()}\n"
                f"• السبب: {rec['error']}\n"
                f"• تم تسجيله في سجل التدقيق، والحلقة كملت على الحزمة اللي بعدها. راجع القفل/الحالة قبل أي إعادة نشر.",
                chat_id=chat_id or CHAT_ID,
                silent=False,
            )
        except Exception as notify_exc:
            log_warning("main", "unexpected_exception_notify_failed", notify_exc)
    return rec


def _safe_auto_publish(pkg_id: str, *, target: str, chat_id: str, message_id: str = "", local_master_video: Path | None = None) -> str:
    """V4.40 (بند 3): استثناء غير متوقع من دالة النشر ما يوقّعش الـrun كله — يترجع كـ `publish_exception` والحلقة تكمّل."""
    try:
        out = execute_publish_package(
            pkg_id=pkg_id,
            target=target,
            chat_id=chat_id,
            message_id=message_id,
            local_master_video=local_master_video,
            is_auto=True,
            propagate_tg_exception=True,
        )
        return str(out) if out else "no_publish_outcome"
    except Exception as pub_exc:
        record_unexpected_package_exception(pkg_id, getattr(pub_exc, "platform", target), pub_exc, stage="auto_publish", chat_id=chat_id)
        return "publish_exception"


def health_preflight_verdict(rep: dict) -> tuple:
    """V5.28 (بند ٣٥٧): قرار فحص الصحة قبل التوليد.

    بيرجّع ("block", السبب) لو النقص بيمنع التوليد فعلاً (مفيش مزوّد AI شغّال أو مفاتيح ناقصة)،
    و("warn", السبب) لأي مشكلة تانية (worker/Cloudflare/توكن الصفحة) — دي بتتنبه ومابتوقفش
    التوليد، وإلا حزمة سليمة تتحرق على مشكلة نشر.
    """
    problems = [str(x) for x in (rep.get("problems") or [])]
    text = " | ".join(problems) or "سبب غير معروف"
    live = list(rep.get("live_providers") or [])
    fatal = (not live) or any(("مفاتيح ناقصة" in p or "مفيش ولا مزوّد" in p) for p in problems)
    return ("block" if fatal else "warn", text)


class _HealthWarnOnly(Exception):
    """V5.28 (بند ٣٥٧): ملاحظات صحة مش موقفة للتوليد — بتتنبه ويكمّل."""


def run_health_preflight(*, chat_id: str = "", send_always: bool = False) -> dict:
    """
    V4.62 (بند 1): فحص صحة حقيقي قبل التوليد — مفاتيح المزوّدين بالاسم، نداء حي لكل مزوّد،
    توكن الصفحة، توكن Cloudflare، وworker /ping. رسالة واحدة: كله تمام أو الناقص بالظبط.
    لو كله تمام مابيبعتش إلا لو send_always=True (عشان الرسالة اليومية تبقى واحدة في اليوم).
    """
    from core import health_check

    rep = health_check.build_report(live_probe=True)
    text = health_check.format_report(rep)
    print(text, flush=True)
    try:
        append_audit_log({
            "action": "health_preflight",
            "ok": bool(rep.get("ok")),
            "problems": rep.get("problems") or [],
            "live_providers": rep.get("live_providers") or [],
            "audit_counters": rep.get("audit") or {},
        })
    except Exception as exc:  # noqa: BLE001
        log_warning("main", "health_preflight_audit", exc)
    if (not rep.get("ok")) or send_always:
        try:
            notify(text, chat_id=chat_id or CHAT_ID, silent=False)
        except Exception as exc:  # noqa: BLE001
            log_warning("main", "health_preflight_notify", exc)
    return rep


async def _drain_generation_retries(**kwargs) -> list[str]:
    """
    V4.63 (عيب أ): معالجة طابور إعادة التوليد **بدون أي انتظار داخل التشغيل**.
    الدورة دي بتعالج بس المدخلات المستحقة فعلاً (next_at <= الآن)؛ أي مدخل لسه مش مستحق بيفضل
    على القرص للدورة الجاية، وأي محاولة فاشلة بتحدّث next_at فترجع الدورة اللي بعدها.
    السقف هو GENERATION_RETRY_MAX_ATTEMPTS وبعده رسالة فشل نهائي واحدة.
    السبب: مهلة تشغيل GitHub Actions 25 دقيقة (workflow:168)، والانتظار 300+900+1800 ثانية
    كان بيقتل الـjob قبل أي رسالة فشل نهائي.
    """
    # V4.78 (بند ١٥٣): التشغيل التعويضي ممنوع ينشر دفعة واحدة — ٥ حزم اتسجلوا في ٢٥ ثانية.
    # سقف ٢ في التشغيل، وفاصل دقيقة على الأقل بين حزمة وأخرى (الباقي يفضل للدورة الجاية).
    # V5.01 (بند ٢٦٧): محاولة إعادة واحدة في التشغيل — الباقي للدورة الجاية.
    _COMP_MAX_PER_RUN = 1 if bool(getattr(_cfg_mod, "SINGLE_PACKAGE_PER_RUN", True)) else 2
    _COMP_MIN_GAP_SEC = 60.0
    recovered: list[str] = []
    _done_this_run = 0
    _last_done_at = 0.0
    for _guard in range(int(GENERATION_RETRY_MAX_ATTEMPTS) + 2):
        if _done_this_run >= _COMP_MAX_PER_RUN:
            print(f"RETRY_COMPENSATION_CAPPED: processed={_done_this_run} "
                  f"cap={_COMP_MAX_PER_RUN} — الباقي للدورة الجاية", flush=True)
            break
        if _done_this_run and (time.monotonic() - _last_done_at) < _COMP_MIN_GAP_SEC:
            print(f"RETRY_COMPENSATION_SPACED: elapsed="
                  f"{round(time.monotonic() - _last_done_at, 1)}s < {_COMP_MIN_GAP_SEC:g}s "
                  f"— الباقي للدورة الجاية", flush=True)
            break
        due = due_generation_retries()
        if not due:
            break
        entry = sorted(due, key=lambda e: int(e.get("next_at") or 0))[0]
        pid = str(entry.get("pkg_id") or "")
        attempts = int(entry.get("attempts") or 0)
        if attempts >= int(GENERATION_RETRY_MAX_ATTEMPTS):
            drop_generation_retry(pid, "استنفد كل محاولات الإعادة")
            # V5.28 (بند ٣٨١): فشل نهائي = الحزمة قفلت بلا نشر، فماسترها مايتسابش على Releases.
            try:
                from core import storage as _st_fin
                _st_fin.purge_github_master_asset_for(pid, reason="final_failure")
            except Exception as _fin_exc:  # noqa: BLE001
                print(f"GITHUB_MASTER_PURGE_FAILED: pkg={pid} {type(_fin_exc).__name__}", flush=True)
            notify(
                f"❌ الحزمة #{pid} فشلت نهائياً بعد {attempts} محاولات إعادة "
                f"(الموضوع: «{entry.get('topic') or '؟'}»).\n• آخر سبب: {entry.get('last_reason') or entry.get('reason') or '؟'}\n"
                "الحزمة اتشالت من طابور الإعادة — محتاجة مراجعة يدوية أو موضوع تاني.",
                chat_id=CHAT_ID, silent=False,
            )
            continue
        # V4.63 (عيب أ): ممنوع أي انتظار جوه التشغيل. المدخل اللي لسه مش مستحق مابيرجعش من
        # due_generation_retries أصلاً، وأي فشل بيحدّث next_at فيفضل للدورة الجاية.
        print(f"[generate] retry {pid}: محاولة {attempts + 1}/{GENERATION_RETRY_MAX_ATTEMPTS} (بلا انتظار داخل التشغيل)")
        try:
            new_pid = await run_generate_one(
                content_format=str(entry.get("format") or kwargs.get("content_format") or "card"),
                topic=str(entry.get("topic") or ""),
                theme_pref=kwargs.get("theme_pref", "auto"),
                auto_publish=bool(kwargs.get("auto_publish")),
                defer_buttons=bool(kwargs.get("defer_buttons", True)),
                dry_run=bool(kwargs.get("dry_run")),
                is_scheduled=bool(kwargs.get("is_scheduled")),
                scheduled_slot_name=str(kwargs.get("scheduled_slot_name") or ""),
                active_slot_cfg=kwargs.get("active_slot_cfg"),
                local_test=bool(kwargs.get("dry_run")),
                local_out_dir=kwargs.get("local_out_dir"),
            )
        except Exception as retry_exc:  # noqa: BLE001
            record_generation_retry_attempt(pid, f"{type(retry_exc).__name__}: {redact_secrets(str(retry_exc))[:200]}")
            continue
        _done_this_run += 1
        _last_done_at = time.monotonic()
        if new_pid:
            drop_generation_retry(pid, "نجحت إعادة المحاولة")
            recovered.append(new_pid)
        else:
            record_generation_retry_attempt(pid, "إعادة المحاولة ماأنتجتش حزمة")
    return recovered


async def _run_generate_batch(
    count: int,
    *,
    content_format: str,
    topic: str,
    theme_pref: str,
    auto_publish: bool,
    defer_buttons: bool,
    dry_run: bool,
    is_scheduled: bool,
    scheduled_slot_name: str,
    active_slot_cfg: dict | None,
    local_out_dir: str = "",
) -> list[str]:
    """حلقة التجهيز: لو حزمة وقعت باستثناء غير متوقع تتسجل وتتخطى، والباقي يكمّل (V4.55 بند 5)."""
    generated_ids: list[str] = []
    total = max(1, int(count))
    for i in range(total):
        out_dir_p = Path(local_out_dir) if local_out_dir else None
        _RUN_BATCH_STATS["attempted"] = int(_RUN_BATCH_STATS.get("attempted") or 0) + 1
        try:
            pid = await run_generate_one(
                content_format=content_format,
                topic=topic if i == 0 else "",
                theme_pref=theme_pref,
                auto_publish=auto_publish,
                defer_buttons=defer_buttons,
                dry_run=dry_run,
                is_scheduled=is_scheduled,
                scheduled_slot_name=scheduled_slot_name,
                active_slot_cfg=active_slot_cfg,
                local_test=dry_run,
                local_out_dir=out_dir_p,
            )
        except Exception as gen_exc:
            _RUN_BATCH_STATS["failed"] = int(_RUN_BATCH_STATS.get("failed") or 0) + 1
            if isinstance(gen_exc, PackageLevelError):
                # V4.59 (بند 4) + V4.62: فشل على مستوى الحزمة (بوابة جودة أو انقطاع كل مزوّدي الـAI) —
                # بيتسجل واتبلّغ عنه المالك، والـjob بيفضل أخضر. الأعطال الحقيقية (كود/بنية) لسه بتفشّل الـjob.
                record_quality_gate_failure("", content_format, gen_exc, stage=f"generate_loop[{i + 1}/{total}]", chat_id=CHAT_ID)
                # V4.63 (عيب ب): مفيش رسالة تانية هنا. الرسالة الوحيدة بتتبعت من
                # finish_package_lifecycle جوه run_generate_one (notify_failure=True) وبتشيل سبب الانقطاع.
                print(f"[generate] Package-level failure on item {i + 1}/{total} (job stays green): "
                      f"{type(gen_exc).__name__}: {redact_secrets(str(gen_exc))[:300]}")
                # V4.62: الحزمة الفاشلة بتدخل طابور إعادة المحاولة (5د → 15د → 30د) والموضوع بيتسجل
                # عشان المحاولة الجاية ماتكرّرهوش. خط الأنابيب مابيقفش.
                # V5.14 (بند ٢٩٩): ممنوع طبقتين إعادة محاولة فوق بعض. فشل **المدة بعد حلقة
                # الرندر** (محاولتين بالفعل) مش بيتحل بتوليد تالت من الأول — ده اللي عمل
                # generate_content تالت في #1437 بعد دورتين كاملتين. بيتسجل موضوع فاشل وبس.
                _is_duration_fail = (
                    isinstance(gen_exc, QualityGateError)
                    and "فشل الريل بعد" in str(gen_exc)
                )
                # V5.24 (بند ٣٢٤): القصير مش زي الطويل — القصير محتاج محتوى زيادة، فبيتحفظ للطابور
                # بدل ما يتخطى الإعادة.
                _is_short_dur = bool(_is_duration_fail and "DURATION_SHORT_AFTER_ATTEMPTS" in str(gen_exc))
                if _is_short_dur:
                    print("DURATION_SHORT_RETRY: stage=package enqueue=True", flush=True)
                    _is_duration_fail = False
                if _is_duration_fail:
                    print("PACKAGE_RETRY_SKIPPED: duration_failed_after_render_attempts "
                          "(الحلقة جوه الرندر استنفدت محاولاتها — مفيش توليد تالت)", flush=True)
                    try:
                        append_audit_log({"action": "package_retry_skipped", "reason": "duration_after_render_attempts",
                                          "item": i + 1, "detail": str(gen_exc)[:200]})
                    except Exception:  # noqa: BLE001
                        pass
                    record_failed_topic(topic or "", fmt=content_format, reason=str(gen_exc)[:200])
                    continue
                try:
                    enqueue_generation_retry(
                        f"retry_{int(time.time())}_{i + 1}", content_format, topic or "",
                        f"{type(gen_exc).__name__}: {redact_secrets(str(gen_exc))[:200]}",
                    )
                    record_failed_topic(topic or "", fmt=content_format, reason=str(gen_exc)[:200])
                except Exception as retry_exc:  # noqa: BLE001
                    log_warning("main", "generation_retry_enqueue_failed", retry_exc)
                continue
            record_unexpected_package_exception("", content_format, gen_exc, stage=f"generate_loop[{i + 1}/{total}]", chat_id=CHAT_ID)
            print(f"[generate] Unexpected exception on item {i + 1}/{total}: {type(gen_exc).__name__} — continuing with the next package.")
            continue
        if pid:
            _RUN_BATCH_STATS["succeeded"] = int(_RUN_BATCH_STATS.get("succeeded") or 0) + 1
            generated_ids.append(pid)
        else:
            _RUN_BATCH_STATS["skipped"] = int(_RUN_BATCH_STATS.get("skipped") or 0) + 1
    return generated_ids


def _raise_if_unexpected_package_exceptions() -> None:
    """
    V4.55 (بند 5): فشل حزمة واحدة **ما يوقفش الـjob كله**. الاستثناءات بتتسجل وبتتبعت رسالة فشل
    للحزمة الواحدة، والـjob بيكمّل ويكون أخضر لو باقي الحزم عدّت. الفشل الحقيقي (كود خروج غير صفر)
    بقى لما **كل** الحزم اللي اتعملت تفشل، أو لما مفيش أي حزمة ناجحة والاستثناءات موجودة.
    """
    if not _RUN_UNEXPECTED_EXCEPTIONS:
        return
    succeeded = int(_RUN_BATCH_STATS.get("succeeded") or 0)
    attempted = int(_RUN_BATCH_STATS.get("attempted") or 0)
    if _RUN_QUALITY_GATE_FAILURES:
        print(f"GENERATE_QUALITY_GATE_FAILURES: {len(_RUN_QUALITY_GATE_FAILURES)} (لا تفشّل الـjob — كل حزمة اتسجلت واتبلّغ عنها المالك)")
        for rec in _RUN_QUALITY_GATE_FAILURES:
            print(f"  - pkg={rec.get('pkg_id') or '?'} stage={rec.get('stage') or '?'} error={rec.get('error')}")
    print(f"GENERATE_UNEXPECTED_EXCEPTIONS: {len(_RUN_UNEXPECTED_EXCEPTIONS)}")
    for rec in _RUN_UNEXPECTED_EXCEPTIONS:
        print(
            f"  - pkg={rec.get('pkg_id') or '?'} platform={rec.get('platform') or '?'} "
            f"stage={rec.get('stage') or '?'} error={rec.get('error')}"
        )
    if succeeded > 0:
        print(
            f"GENERATE_PARTIAL_FAILURES_ISOLATED: {int(_RUN_BATCH_STATS.get('failed') or 0)} فشلت، "
            f"{succeeded} نجحت من {attempted} — الحزم معزولة والـjob بيكمّل بنجاح."
        )
        return
    # V5.01 (بند ٢٦٧): فشل الحزمة الوحيدة **بيتسجل** والـrun بيخرج بنجاح — الفشل اتسجل في
    # الطابور والتقرير والتنبيه، وrun أحمر مش بيعلّم حد بحاجة. الدورة اللي بعدها بتبني حزمة جديدة.
    _all_package_level = all(bool(r.get("package_level")) for r in _RUN_UNEXPECTED_EXCEPTIONS)
    if (bool(getattr(_cfg_mod, "SINGLE_PACKAGE_PER_RUN", True)) and attempted <= 1
            and _all_package_level):
        print(
            f"GENERATE_SINGLE_PACKAGE_FAILED_RECORDED: attempted={attempted} failed={int(_RUN_BATCH_STATS.get('failed') or 0)} "
            "— الفشل اتسجل والـrun بيخرج بنجاح (قرار المالك: حزمة واحدة في التشغيل)"
        )
        return
    raise SystemExit(UNEXPECTED_EXCEPTION_EXIT_CODE)


def run_preflight_checks(*, require_telegram: bool = True, require_fonts: bool = True, require_media: bool = False,
                         check_gdrive: bool = False, publish_capable: bool = True) -> dict:
    errors: list[str] = []
    warnings: list[str] = []

    if require_telegram and (not TELEGRAM_BOT_TOKEN or not CHAT_ID):
        errors.append("TELEGRAM_BOT_TOKEN أو TELEGRAM_CHAT_ID غير مضبوط.")

    eff_idem_url = (
        str(getattr(_cfg_mod, "IDEM_URL", "") or "")
        or str(getattr(_cfg_mod, "CLOUDFLARE_KV_URL", "") or "")
        or env_str("IDEM_URL", "")
        or env_str("CLOUDFLARE_KV_URL", "")
    ).strip()
    if env_str("GITHUB_ACTIONS", "").lower() == "true" and not eff_idem_url:
        _idem_msg = ("تشغيل إنتاجي بدون مخزن Idempotency (IDEM_URL) ممنوع في GitHub Actions — "
                     "اضبط IDEM_URL وIDEM_TOKEN.")
        if publish_capable:
            errors.append(_idem_msg)
        else:
            # V4.78 (بند ١٩): حارس الإنتاج ده بيحمي النشر من التكرار. تشغيل **مايقدرش ينشر**
            # (dry-run / local test) مالوش دعوة بيه — كان بيقفل أول Dry Run على ريبو جديد.
            warnings.append("Idempotency: IDEM_URL مش مضبوط — مسموح في تشغيل ماينشرش (dry-run/local test). "
                            + _idem_msg)

    # V4.71: تقرير مصادقة Drive بالطريقة الفعلية (Service Account أولاً، وإلا OAuth) + إيميل الحساب
    # اللي لازم يتشارك معاه المجلد. قبل كده كان بيقول «ناقص client_id…» حتى لو فيه Service Account.
    gdrive_info: dict = {}
    try:
        from core.storage import gdrive_auth_diagnostics

        gdrive_info = gdrive_auth_diagnostics(check_connection=bool(check_gdrive))
    except Exception as _gd_exc:  # noqa: BLE001 - التقرير مش حرج للـpreflight نفسه
        gdrive_info = {"method": "unknown", "ok": False, "detail": f"تعذر فحص مصادقة Drive: {_gd_exc}"}
    if not gdrive_info.get("ok"):
        warnings.append(f"Google Drive: {gdrive_info.get('detail') or 'غير مضبوط'} — الماستر مش هيتحفظ في Drive، "
                        "والنشر هيعتمد على معاينة تليجرام المضغوطة (حد 18.5 ميجا).")
    elif gdrive_info.get("method") == "service_account":
        _sa_email = gdrive_info.get("service_account_email") or ""
        _conn = gdrive_info.get("connected")
        _conn_txt = ("الاتصال نجح ✅" if _conn is True else ("الاتصال فشل ❌" if _conn is False else "الاتصال لم يُفحص"))
        warnings.append(
            f"Google Drive: Service Account ({_sa_email}) — {_conn_txt}. "
            f"لازم تكون شاركت مجلد Drive (ID: {env_str('GDRIVE_FOLDER_ID', '') or 'غير مضبوط'}) مع الإيميل ده بصلاحية Editor."
        )

    if not (GROQ_API_KEY or GEMINI_API_KEY or OPENROUTER_API_KEY):
        warnings.append("لا يوجد مفتاح GROQ/GEMINI/OPENROUTER — مفيش أي مزوّد ذكاء اصطناعي متاح، والتوليد هيفشل.")

    # V4.78 (بند ٣٥): تعارض (مهلة الخطوة، ميزانية الحزمة) = فشل صريح، مش جوب يتقتل في نص الليل.
    try:
        _plan = _cfg_mod.package_timeout_plan()
        if not _plan.get("ok"):
            errors.append(
                f"تعارض مهل: ميزانية الحزمة {_plan['wall_budget_sec']}ث + هامش {_plan['headroom_required_sec']}ث "
                f"أكبر من مهلة الخطوة {_plan['step_timeout_sec']}ث — ظبط PACKAGE_STEP_TIMEOUT_MIN/"
                "PACKAGE_WALL_BUDGET_SEC أو مهلة الخطوة في الوركفلو."
            )
        else:
            warnings.append(
                f"ميزانية الحزمة {_plan['wall_budget_sec']}ث داخل مهلة خطوة {_plan['step_timeout_sec']}ث "
                f"(هامش {_plan['headroom_sec']}ث)."
            )
    except Exception as _plan_exc:  # noqa: BLE001
        warnings.append(f"تعذر فحص مهل الحزمة: {str(_plan_exc)[:120]}")

    fonts_info = {}
    if require_fonts:
        try:
            check_arabic_shaping_available()
            fonts_info = verify_all_editorial_fonts()
        except Exception as f_err:
            errors.append(f"فشل فحص الخطوط أو التشكيل العربي: {f_err}")

    memory_ok = True
    try:
        load_published_history()
        load_strategy()
        load_series_state()
    except Exception as m_err:
        memory_ok = False
        errors.append(f"تلف في ملفات الذاكرة الحرجة: {m_err}")

    budget = get_media_budget_status()
    if require_media:
        if not (PEXELS_API_KEY or PIXABAY_API_KEY):
            errors.append("مفاتيح الميديا مفقودة (PEXELS_API_KEY وPIXABAY_API_KEY) — ممنوع إنتاج ريلز بخلفية سادة.")
        elif not budget["ok"]:
            errors.append(f"ميزانية طلبات الميديا ممتلئة (الساعة: {budget['used_hour']}/120، اليوم: {budget['used_day']}/600).")

    # V4.63 (بند ١): مفتاح tts في الفحص الاستباقي — توفّر الصوت شرط للتوليد.
    tts_info = {"available": True, "cached": False, "detail": "skipped"}
    try:
        tts_info = probe_tts_available()
        if not tts_info.get("available"):
            warnings.append("صوت edge-tts مش متاح دلوقتي — الريلز هتتحفظ على الهولد لحد ما يرجع (مش فشل حزمة).")
    except Exception as t_err:  # noqa: BLE001
        warnings.append(f"فحص توفّر الصوت فشل: {t_err}")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "fonts": fonts_info,
        "memory_ok": memory_ok,
        "media_budget": budget,
        "tts": tts_info,
    }


def pick_scheduled_format(slot: str, active_slot_cfg: dict | None = None) -> str:
    s = (slot or "reel").strip().lower()
    if s in ("reel", "carousel", "card", "story_photo", "text_post", "comment_card", "response_episode", "episode_zero"):
        return s

    if active_slot_cfg and active_slot_cfg.get("default_format"):
        # V4.63 (بند ٦): الفورمات بييجي من جدول الـ13 موعد حرفياً — مفيش فروع صباحي/مسائي/بوست نصي.
        return active_slot_cfg["default_format"]

    return "reel"


def resolve_part2_topic(part2_pkg_id: str) -> str:
    clean_id = (part2_pkg_id or "").strip()
    if not clean_id:
        raise ValueError("معرّف الحزمة الأصلية لـ --part2-of فارغ.")
    try:
        orig_pkg = load_package(clean_id)
        orig_title = str(orig_pkg.get("title") or "").strip()
        if orig_title:
            return f"الجزء الثاني من «{orig_title}» بزاوية أعمق وقصة متابعة موثّقة"
    except FileNotFoundError:
        pass

    for src_hist in (load_published_history(), load_published_archive()):
        for item in src_hist:
            if str(item.get("pkg_id") or "") == clean_id and str(item.get("title") or "").strip():
                orig_title = str(item["title"]).strip()
                return f"الجزء الثاني من «{orig_title}» بزاوية أعمق وقصة متابعة موثّقة"

    raise FileNotFoundError(f"تعذر العثور على الحزمة الأصلية #{clean_id} في queue/ أو published.json أو published_archive.json لإنتاج الجزء الثاني (ممنوع اختراع موضوع بديل بصمت).")


def maybe_send_monthly_harvest(chat_id: str = "", *, force: bool = False) -> dict:
    """
    V4.49 (بند 2): لو «حصاد الشهر» مستحق — نبعت ملخص أرقام على تليجرام (مش منشور) ونعلّمه كمكتمل.

    V4.50 (بند 4): `force=True` للطلب اليدوي من زرار البانل — يبعت التقرير فوراً حتى لو مش مستحق،
    ومن غير ما يعلّم دورة الشهر كمكتملة (التعليم بيحصل فقط لو كان مستحقاً فعلاً).
    """
    try:
        strat = load_strategy()
        due = bool(strat.get("living_archive_due"))
        if not due and not force:
            return {"sent": False, "reason": "not_due"}
        summary = build_monthly_harvest_summary()
        text = "🗓️ حصاد الشهر — تقرير (مش منشور):\n" + str(summary.get("text") or "")
        res = notify(text, chat_id=chat_id or CHAT_ID, silent=False)
        if isinstance(res, dict) and res.get("ok") is True:
            if due:
                mark_living_archive_completed()
            append_audit_log({
                "action": "monthly_harvest_report_sent",
                "manual": bool(force and not due),
                "totals": summary.get("totals"),
                "top_video_title": summary.get("top_video_title"),
            })
            return {"sent": True, "manual": bool(force and not due), "summary": summary}
        return {"sent": False, "reason": "telegram_failed", "summary": summary}
    except Exception as exc:
        log_warning("main", "monthly_harvest_report", exc)
        return {"sent": False, "reason": str(exc)[:160]}


def send_series_overdue_alerts(chat_id: str = "") -> list[dict]:
    """V4.49 (بند 9): تنبيه لو فيه جزء سلسلة مستحق متأخر — عشان الأجزاء متتنسيش."""
    try:
        overdue = series_parts_overdue()
        if not overdue:
            return []
        lines = ["🧵 أجزاء سلسلة مستحقة ولسه ما اتنشرتش:"]
        for it in overdue[:5]:
            lines.append(f"• «{it.get('name') or it['series_id']}» الجزء {it['part']} — متأخر {it.get('age_days')} يوم")
        lines.append("النظام هينتج الجزء المستحق في أول ريل جديد، ولو الأجزاء اتأخرت أكتر راجع السلسلة من /panel.")
        notify("\n".join(lines), chat_id=chat_id or CHAT_ID, silent=False)
        append_audit_log({"action": "series_parts_overdue_alert", "items": overdue[:5]})
        return overdue
    except Exception as exc:
        log_warning("main", "series_overdue_alert", exc)
        return []


# ==================== V4.62: مين مسموح له يوصّل لزر نشر ====================
# V4.63 (عيب ج): ثوابت المسودة المحلية اتشالت — مفيش حزمة مسودة محلية بتوصل لمسار النشر.


def check_package_wall_budget(elapsed_s: float, stage: str = "", *, budget_sec: float | None = None,
                              min_left_sec: float = 240.0) -> dict:
    """V4.78 (بند ٣٠ج/٣٥): حارس ميزانية الحزمة — قابل للاختبار بساعة وهمية.

    بيرمي PackageLevelError (الحزمة تتحفظ للإعادة) قبل ما الجوب يتقتل، وبيرجّع الأرقام في الحالة العادية.
    """
    budget = float(budget_sec if budget_sec is not None else _cfg_mod.PACKAGE_WALL_BUDGET_SEC)
    left = budget - float(elapsed_s)
    plan = _cfg_mod.package_timeout_plan()
    if left < float(min_left_sec):
        append_audit_log({"action": "package_wall_budget_exceeded", "elapsed_s": round(float(elapsed_s), 1),
                          "budget_s": int(budget), "left_s": round(left, 1), "stage": stage,
                          "step_timeout_min": plan.get("step_timeout_min")})
        raise PackageLevelError(
            f"ميزانية الحزمة الزمنية خلصت ({int(budget)}ث، استُهلك {round(float(elapsed_s), 1)}ث "
            f"قبل {stage or 'الرندر'}) — الحزمة اتحفظت للإعادة بدل ما الجوب يتقتل."
        )
    return {"elapsed_s": round(float(elapsed_s), 1), "budget_s": budget,
            "left_s": round(left, 1), "stage": stage}


def _publish_block_reason(content: dict) -> str:
    """
    V4.63 (عيب ج): سبب منع النشر (أو "" لو الحزمة قابلة للنشر):
      1. اقتباس حرفي مش متطابق مع المصدر المذكور، أو مصدره غير متحقق.
      2. الكابشن ما بيحققش قاعدة الهاشتاجات (5 بالظبط و#fyp أولهم).
    فرع «مسودة محلية» اتشال: الحالة دي مستحيلة بعد V4.62 — المسودة المحلية بتتولد بس في وضع
    local_test المعزول اللي مابينشرش أصلاً، ومفيش مسار إنتاجي بيعمل generation_fallback محلي.
    """
    # V4.78 (بند ٣٣): كلمة غير معروفة باقية بعد الإصلاح/إعادة الصياغة = نشر مقفول (مش تحذير صامت).
    _unknown = content.get("unknown_words_review") or []
    if _unknown:
        _words = "، ".join(str(w.get("word") or "") for w in _unknown[:5] if isinstance(w, dict))
        return f"كلمات غير معروفة في النص ({_words}) — لازم تتصحّح أو تتبدّل قبل النشر"
    qv = content.get("quote_verification") or {}
    if content_has_literal_quote(content):
        if not qv.get("ok"):
            return f"الاقتباس مش متحقق من مصدره: {qv.get('reason') or describe_quote_verification(qv)}"
    # V5.29 (منع «التعديل الأدنى» — قرار المالك): كل ريل لازم فيه عنصر أصلي واحد على الأقل
    # (سؤال تفاعل / تحليل مكتوب / مقارنة / رقم موثّق مش في الصوت). ده حاجز صلب.
    try:
        from core import originality as _orig_mod
        if content.get("scenes"):
            _els = content.get("_originality_elements") or _orig_mod.original_elements(content)
            if not _els.get("ok"):
                print("ORIGINALITY_ELEMENT_MISSING: مفيش عنصر أصلي في الريل — النشر متوقف", flush=True)
                try:
                    append_audit_log({"action": "originality_element_missing",
                                      "pkg_id": str(content.get("pkg_id") or "")})
                except Exception:  # noqa: BLE001
                    pass
                return ("مفيش عنصر أصلي في الريل (سؤال تفاعل / تحليل مكتوب / مقارنة / رقم موثّق "
                        "بمصدر) — سياسة التعديل الأدنى بتمنع النشر")
    except Exception as _og_exc:  # noqa: BLE001
        log_warning("main", "originality_element_gate", _og_exc)
    # V5.17 (بند ٣١٠): تغطية التشكيل كلمة بكلمة — كلمة بلا حركة = نطق غلط محتمل، والحزمة ما تنشرش.
    try:
        _gaps = list(content.get("tashkeel_gaps") or [])
        # V5.29 (بند ٥٠٥): غياب القياس كان بيتحوّل 1.0 ⇒ البوابة **بتفتح** لما القياس نفسه
        # ما اتعملش. دلوقتي الغياب = مجهول ⇒ منع النشر بسبب صريح.
        _cov_raw = content.get("tashkeel_coverage")
        # البوابة دي للريلز بس (هي اللي بتقيس التشكيل على نص الصوت). الكاروسيل/الكارت/
        # البوست النصي مفيهومش صوت، فغياب القياس عندهم طبيعي مش عيب.
        _has_voice = bool(content.get("scenes"))
        if _cov_raw is None and _has_voice:
            # حزمة قديمة محفوظة قبل V5.23 مفيهاش القياس — بنحسبه دلوقتي من نص الصوت بدل ما
            # نمنع النشر بلا داعي. لو مفيش نص عربي أصلاً، القياس بيفضل None ⇒ منع صريح.
            try:
                from core.pronunciation import tashkeel_coverage as _cov_fn
                _spoken = " ".join(str((sc or {}).get("narration_tts") or (sc or {}).get("narration") or "")
                                   for sc in (content.get("scenes") or []) if isinstance(sc, dict))
                _calc = _cov_fn(_spoken)
                if _calc.get("coverage") is not None:
                    content["tashkeel_coverage"] = _calc["coverage"]
                    content.setdefault("tashkeel_gaps", list(_calc.get("gaps") or [])[:20])
                    _gaps = list(content.get("tashkeel_gaps") or [])
                    _cov_raw = _calc["coverage"]
                    print(f"TASHKEEL_COVERAGE_RECOMPUTED: coverage={_cov_raw} gaps={len(_gaps)}", flush=True)
            except Exception as _tc_exc:  # noqa: BLE001
                log_warning("main", "tashkeel_coverage_recompute", _tc_exc)
        if _cov_raw is None and _has_voice:
            print("TASHKEEL_GATE: missing — مفيش قياس تغطية تشكيل، النشر متوقف", flush=True)
            try:
                append_audit_log({"action": "tashkeel_gate_missing",
                                  "pkg_id": str(content.get("pkg_id") or "")})
            except Exception:  # noqa: BLE001
                pass
            return "تغطية التشكيل مش مقاسة (tashkeel_coverage ناقص) — ممنوع النشر قبل القياس"
        _cov = float(_cov_raw) if _cov_raw is not None else 1.0
        if _gaps and _cov < float(_cfg_mod.TASHKEEL_MIN_COVERAGE):
            return (f"تغطية التشكيل ناقصة في نص الصوت ({_cov:.2f} < {float(_cfg_mod.TASHKEEL_MIN_COVERAGE):.2f}) — "
                    f"كلمات بلا حركة: {'، '.join(str(w) for w in _gaps[:6])}")
    except Exception:  # noqa: BLE001 - الفحص مش حرج للبناء
        pass
    caption = str(content.get("caption") or "")
    if caption.strip():
        tag_issues = hashtag_rule_issues(caption)
        if tag_issues:
            return "قاعدة الهاشتاجات: " + " | ".join(tag_issues)
    return ""


def _enforce_hashtag_rule(content: dict) -> list[str]:
    """V4.62: تسجيل مخالفة قاعدة الهاشتاجات (5 بالظبط و#fyp أولهم) — والمخالفة معناها نشر مقفول.

    V4.69 (عيب ٣): قبل الفحص، كل أشكال هاشتاج العلامة بتتوحّد للشكل القانوني الواحد من config.
    """
    caption = str(content.get("caption") or "")
    normalized, brand_changes = normalize_brand_hashtags(caption)
    if brand_changes:
        content["caption"] = normalized
        content["brand_hashtag_normalized"] = brand_changes
        append_audit_log({"action": "brand_hashtag_normalized", "changes": brand_changes[:4]})
        caption = normalized
    issues = hashtag_rule_issues(caption)
    if issues:
        flags = content.setdefault("safety_flags", [])
        if "publish_blocked:hashtag_rule" not in flags:
            flags.append("publish_blocked:hashtag_rule")
        append_audit_log({
            "action": "hashtag_rule_violation",
            "issues": issues[:4],
            "caption_tail": str(content.get("caption") or "")[-120:],
        })
    return issues


# ==================== V4.52: بوابات النص المولّد قبل الرندر/النشر ====================
def _enforce_generation_guards(content: dict) -> dict:
    """V4.72 (بند ٣): بوابة المراجعة ليها ميزانية نداءات مستقلة ومحدودة، عشان ميزانية التوليد
    اللي خلصت متحوّلش كل حزمة لنشر بلا مراجعة، وفي نفس الوقت ماتاكلش وقت الفيديو."""
    with brain_mod.llm_budget_scope(config.LLM_GUARD_BUDGET_SEC):
        return _enforce_generation_guards_impl(content)


def _enforce_generation_guards_impl(content: dict) -> dict:
    """
    بوابة واحدة بتتنادى قبل أي رندر أو نشر — **مرورين** (V4.55 بند 1):
      1) مرور حتمي واحد بلا شبكة: حروف غريبة/شبه عربية، همزات، إملاء، كلمات مشوّهة، مطابقة الصفة.
      2) مراجعة تحريرية واحدة بالموديل: قواعد الدقة كلها مرة واحدة + قايمة مشاكل منظمة.
    وبين المرورين: أي اقتباس حرفي لازم يكون متحقق حرفياً ومصدره موجود — وإلا الحزمة تترفض.
    """
    det_review = _text_review.deterministic_review(content)
    content["text_integrity"] = (det_review.get("engines") or {}).get("chars") or {}
    content["word_integrity"] = (det_review.get("engines") or {}).get("words") or {}
    content["grammar_guard"] = (det_review.get("engines") or {}).get("grammar") or {}
    # V4.69 (عيب ٢): حارس المعنى — كلمة صحيحة إملائياً بس غلط في السياق (التاني/التأني وأمثالها).
    # خطأ الرسم بيتصلّح ويتسجل؛ خطأ المعنى بيوقف الحزمة وتتعاد توليدها — ممنوع تتبعت.
    if bool(getattr(config, "MEANING_GUARD_ENABLED", True)):
        # V4.74 (بند ١): فحص المعنى بالـLLM بقى جوه النداء التحريري الموحّد (نوع issue = meaning)،
        # فالحارس هنا بيعمل الحتمي بس — مفيش لفة نداء رابعة.
        try:
            _csum = brain_mod.llm_calls_summary()
            # V4.83 (بند ١٩٨): الهدف (١٥) جنب الفعلي — أول تشغيل حقيقي يقولنا وصلنا لكام.
            print(f"LLM_CALLS_SUMMARY: generation={_csum['generation']} helper={_csum['helper']} "
                  f"diacritics={_csum['diacritics']} total={_csum.get('total')} "
                  f"target={_csum.get('target')} limit={_csum['limit']}", flush=True)
            # V5.26 (بند ٣٣٦): عدد النداءات والمزوّدين اللي استُخدموا في الحزمة.
            print(f"LLM_CALLS: n={_csum.get('total')} "
                  f"providers_used={','.join(getattr(brain_mod, '_LLM_PROVIDERS_USED', []) or [])}",
                  flush=True)
        except Exception:  # noqa: BLE001
            pass
        _mg = _meaning_guard.guard_content(content, allow_llm=False)
        content["meaning_guard"] = {
            "ok": bool(_mg.get("ok")),
            "corrected": _mg.get("corrected") or [],
            "issues": _mg.get("issues") or [],
            "llm_checked": bool(_mg.get("llm_checked")),
        }
        if _mg.get("corrected"):
            append_audit_log({"action": "meaning_guard_corrected", "corrected": (_mg.get("corrected") or [])[:8]})
        if not _mg.get("ok"):
            _first = (_mg.get("issues") or [{}])[0]
            raise RuntimeError(
                "الحزمة فيها خطأ معنى (كلمة صحيحة إملائياً بس غلط في السياق) — اتلغت قبل الرندر: "
                f"«{_first.get('found', '')}» المفروض «{_first.get('suggested', '')}» — {_first.get('reason', '')}. "
                "الحل: إعادة توليد النص، مش نشر نسخة فيها غلط."
            )
    qv = content.get("quote_verification") or {}
    # V4.62: «local_fixture_skipped» اتشالت من القائمة — مسودة محلية مالهاش أي تحقق، وممنوع تعدّي كأنها متحققة.
    verified_status = qv.get("status") in ("verified", "regenerated_without_quote", "no_quote")
    if content_has_literal_quote(content) and not (verified_status and qv.get("ok")):
        qv = verify_content_quotes(content)
        content["quote_verification"] = qv
    elif not content_has_literal_quote(content):
        qv = {"ok": True, "status": "no_quote", "checked": False, "quotes": [],
              "source_check": {}, "reason": "مفيش اقتباس حرفي في الحزمة — مفيش حاجة تتحقق."}
        content["quote_verification"] = qv
    # V4.79 (بند ١٧٤): وجود المصدر بيتحقق دايماً لما فيه source_reference — حتى لو مفيش اقتباس
    # حرفي. قبل كده الفاحص ماكانش بيتنادى خالص في مسار التوليد العادي (مفيش ماركر في اللوج).
    _sv_block = content.get("source_verification") or {}
    if _sv_block.get("source_check") and not content.get("source_check"):
        content["source_check"] = _sv_block["source_check"]      # نفس الفحص، بلا نداء تاني
    if str(content.get("source_reference") or "").strip() and not (content.get("source_check") or {}).get("source_exists"):
        try:
            from core.quote_guard import verify_source_title as _verify_src
            _sc = _verify_src(str(content.get("source_reference") or ""))
            content["source_check"] = _sc
            print(f"SOURCE_CHECK: source_found={bool(_sc.get('source_exists'))} "
                  f"provider={_sc.get('provider') or '-'} status={_sc.get('status')} "
                  f"crossref_hits={_sc.get('crossref_hits', 0)}", flush=True)
        except Exception as _sc_exc:  # noqa: BLE001
            print(f"SOURCE_CHECK_SKIPPED: {type(_sc_exc).__name__}: {str(_sc_exc)[:120]}", flush=True)
    if content_has_literal_quote(content) and not qv.get("ok"):
        raise RuntimeError(
            "حزمة فيها اقتباس غير متحقق — اتلغت قبل الرندر:\n"
            f"• السبب: {qv.get('reason', '')}\n• {describe_quote_verification(qv)}"
        )
    # V4.62: قاعدة الهاشتاجات على الكابشن النهائي — المخالفة بتقفل النشر (مش بتفشّل الرندر).
    hashtag_issues = _enforce_hashtag_rule(content)
    # V4.74 (بند ١): المراجعة التحريرية نداء واحد لكل حزمة — لو الحزمة اتولّدت واترجعت بمراجعة تحريرية
    # جاهزة بنستخدمها زي ما هي، ولو مفيش مساحة نداء في سقف الحزمة بنكمّل بالمرور الحتمي بس.
    _existing_ed = (content.get("text_review") or {}).get("editorial") or {}
    if _existing_ed and _existing_ed.get("pass") == "editorial":
        ed_review = _existing_ed
    elif not brain_mod.llm_optional_call_allowed():
        ed_review = _text_review.skipped_editorial("سقف نداءات الحزمة (٣) خلص — المرور الحتمي بس")
    else:
        try:
            ed_review = _text_review.editorial_review(content, deterministic=det_review)
        except brain_mod.LLMCallCapExceeded as _cap_exc:
            ed_review = _text_review.skipped_editorial(f"سقف نداءات الحزمة خلص: {str(_cap_exc)[:120]}")
    review = _text_review.combine_reports(det_review, ed_review)
    content["text_review"] = review
    content["text_integrity"] = review.get("text_integrity") or {}
    content["word_integrity"] = review.get("word_integrity") or {}
    content["grammar_guard"] = review.get("grammar_guard") or {}
    if review.get("corrections"):
        append_audit_log({
            "action": "text_review_corrections_applied",
            "corrections": review["corrections"][:12],
            "unverified": review.get("unverified", [])[:12],
            "issues": review.get("issues", [])[:8],
        })
    # V4.55 (بند 6): بوابة المصدر — ادعاء واقعي بلا مصدر متحقق يوقف الحزمة للمراجعة اليدوية
    ground = _source_grounding.ground_content(
        content, extra_claims=[i.get("text", "") for i in (review.get("claims_flagged") or [])],
    )
    if ground.get("status") == "unsupported" and not ground.get("accepted"):
        content["source_grounding_manual_review"] = True
        flags = content.setdefault("safety_flags", [])
        if "review_required:unsupported_factual_claim" not in flags:
            flags.append("review_required:unsupported_factual_claim")
        append_audit_log({
            "action": "source_grounding_manual_review",
            "stage": "generation_guards",
            "claims": [str(u.get("claim") or "")[:140] for u in (ground.get("unsupported") or [])[:3]],
            "reason": str(ground.get("reason") or "")[:300],
        })
    return {"text_integrity": content["text_integrity"], "word_integrity": content["word_integrity"],
            "grammar_guard": content["grammar_guard"], "quote_verification": qv,
            "text_review": review, "source_grounding": ground, "hashtag_issues": hashtag_issues}


async def run_smoke_test():
    fonts = verify_all_editorial_fonts()
    logo_found = resolve_logo_path()
    work_dir = Path("build_smoke_test")
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        card_path = render_wisdom_card(
            badge_ar="اختبار الستاك",
            quote="الانتظام الهادئ في خطوة صغيرة كل يوم يصنع ما تعجز عنه الحماسة المؤقتة.",
            reflection="اختبار كامل للخطوط واللوجو والتباين على 1080×1350.",
            theme="ivory",
            output_path=work_dir / "smoke_card.png",
            source_attribution=f"HekayaX V{APP_VERSION}",
            cover_hook="اختبار النجاح",
        )
        ok_img, img_iss = inspect_image_quality_gate(card_path)
        if not ok_img:
            raise RuntimeError("فشل فحص صورة اختبار الستاك: " + " | ".join(img_iss))
        audio_path = work_dir / "smoke_voice.mp3"
        events, tts_used = await synthesize_voice_with_timings(
            "أَهْلًا بِكَ فِي حِكَايَةٍ وَفِكْرَةٍ. هَذَا اخْتِبَارٌ سَرِيعٌ لِلصَّوْتِ وَالْخُطُوطِ الْعَرَبِيَّةِ مِنْ دُونِ مُوسِيقَى.",
            "deep",
            audio_path,
        )
        font_lines = " | ".join(f"{k}: {v}" for k, v in fonts.items())
        logo_line = f"✅ اللوجو: {logo_found.name}" if logo_found else "ℹ️ اللوجو غير مرفوع بعد (تم استخدام نص HekayaX)"
        with open(card_path, "rb") as pf:
            tg_call(
                "sendPhoto",
                payload={
                    "chat_id": CHAT_ID,
                    "caption": (
                        f"🧪 نتيجة الاختبار الكامل (Smoke Test — V{APP_VERSION}):\n"
                        f"✅ الخطوط (cmap): {font_lines}\n"
                        f"{logo_line}\n"
                        f"✅ الصوت يعمل عبر: {tts_used} (WordBoundary: {len(events)} كلمة)"
                    ),
                },
                files={"photo": ("smoke_card.png", pf, "image/png")},
                timeout=60,
            )
        if audio_path.exists():
            with open(audio_path, "rb") as af:
                tg_call(
                    "sendAudio",
                    payload={
                        "chat_id": CHAT_ID,
                        "title": "اختبار صوت الراوي (5 ثواني)",
                        "performer": "HekayaX | حكاية X",
                        "caption": f"🎙️ مزوّد الصوت: {tts_used} | 🔇 بدون موسيقى",
                    },
                    files={"audio": ("smoke_voice.mp3", af, "audio/mpeg")},
                    timeout=60,
                )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def run_plan_only(content_format: str, topic: str) -> dict:
    fmt = pick_scheduled_format(content_format)
    content = generate_content(fmt, topic=topic, dry_plan=True)
    plan_report: dict = {
        "mode": "plan_only",
        "format": content["format"],
        "pillar": content.get("pillar"),
        "title": content.get("title"),
        "core_concept": content.get("core_concept"),
        "source_reference": content.get("source_reference"),
        "hashtags": content.get("hashtags_list"),
        "caption_qa": validate_caption_quality(content.get("caption", ""), content.get("hashtags_list")),
    }
    if content["format"] == "reel":
        plan_report["scenes_count"] = len(content.get("scenes") or [])
        plan_report["scenes"] = [
            {"scene": i + 1, "narration": sc["narration"], "stock_query": sc["stock_query"], "sfx": sc["sfx"]}
            for i, sc in enumerate(content.get("scenes") or [])
        ]
        plan_report["media_request_estimate"] = estimate_reel_media_requests(
            content.get("scenes") or [], visual_family=content.get("visual_family", "")
        )
    print(json.dumps(plan_report, ensure_ascii=False, indent=2))
    return plan_report


def _compute_files_sha256(paths: list[Path]) -> str:
    h = hashlib.sha256()
    any_file = False
    for p in paths:
        if p and p.exists() and p.is_file():
            any_file = True
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
    return h.hexdigest()[:24] if any_file else ""


# ==================== V5.09 (بند ٢٨٠): زمن كل مرحلة ====================
def _stage_time(name: str, t0: float, **extra) -> None:
    """كل مرحلة بتطبع زمنها. قبل كده كان في التشغيلة ١٧ دقيقة و٥ دقايق بس متسجّلين
    (media/tts/render)، والـ١٢ دقيقة بتاعة التوليد والبوابات والرفع كانت مجهولة تمامًا."""
    _extra = " ".join(f"{k}={v}" for k, v in extra.items())
    _elapsed = round(time.monotonic() - t0, 1)
    print(f"STAGE_TIME: name={name} elapsed={_elapsed}s"
          + (f" {_extra}" if _extra else ""), flush=True)
    # V5.28 (بند ٣٧٢): الزمن بيتجمّع كأرقام قابلة للمقارنة، مش سطر في اللوج بس.
    try:
        from core import stage_timer as _st
        _st.record(name, _elapsed)
    except Exception:  # noqa: BLE001
        pass


_ARTIFACT_OUT = "artifact_out"


def _preserve_build_artifacts(work_dir, pkg_id: str) -> str:
    """V5.09 (بند ٢٨١): مجلد البناء `build_gen_<pkg>` بيتمسح في `finally` **قبل** خطوة
    «Stage reel media for artifact» في الـworkflow — فالـstaging كان بيلاقي `staged=0`
    والماستر بيضيع مع إنه اترندر بنجاح. بننسخ الميديا والتقارير لمجلد ثابت قبل المسح."""
    src = Path(str(work_dir))
    dst = Path(_ARTIFACT_OUT) / str(pkg_id or "unknown")
    copied = 0
    try:
        if not src.exists():
            return ""
        for pat in ("*.mp4", "*.mp3", "*.json", "*.srt", "*.png", "*.txt"):
            for f in sorted(src.rglob(pat)):
                try:
                    if not f.is_file() or f.stat().st_size <= 0:
                        continue
                    target = dst / f.relative_to(src)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, target)
                    copied += 1
                except Exception:  # noqa: BLE001
                    continue
        print(f"ARTIFACT_PRESERVED: pkg={pkg_id} dir={dst} files={copied}", flush=True)
    except Exception as exc:  # noqa: BLE001
        log_warning("main", "artifact_preserve_failed", exc)
        return ""
    return str(dst) if copied else ""


async def run_generate_one(
    content_format: str,
    topic: str,
    theme_pref: str,
    auto_publish: bool,
    defer_buttons: bool,
    dry_run: bool,
    is_scheduled: bool = False,
    scheduled_slot_name: str = "",
    active_slot_cfg: dict | None = None,
    local_test: bool = False,
    local_out_dir: Path | None = None,
    offline_fixture: bool = False,
    allow_network: bool = False,
    rephrase_of: str = "",
    rephrase_title: str = "",
) -> str:
    """
    V4.53 (بند 2): أي تشغيل معزول (local_test) أو أوفلاين (offline_fixture) بيدخل وضع الأوفلاين
    من إعدادات المشروع نفسها — ممنوع جواه أي نداء LLM أو شبكة، حتى لو المفاتيح موجودة.
    الاستثناء الوحيد طلب صريح من صاحب المشروع: --online (allow_network=True).
    """
    offline = bool(offline_fixture or (local_test and not allow_network))
    with _cfg_mod.offline_mode_ctx(offline):
        return await _run_generate_one_impl(
            content_format, topic, theme_pref, auto_publish, defer_buttons, dry_run,
            is_scheduled=is_scheduled, scheduled_slot_name=scheduled_slot_name,
            active_slot_cfg=active_slot_cfg, local_test=local_test,
            local_out_dir=local_out_dir, offline_fixture=offline_fixture,
            rephrase_of=rephrase_of, rephrase_title=rephrase_title,
        )


async def _run_generate_one_impl(
    content_format: str,
    topic: str,
    theme_pref: str,
    auto_publish: bool,
    defer_buttons: bool,
    dry_run: bool,
    is_scheduled: bool = False,
    scheduled_slot_name: str = "",
    active_slot_cfg: dict | None = None,
    local_test: bool = False,
    local_out_dir: Path | None = None,
    offline_fixture: bool = False,
    rephrase_of: str = "",
    rephrase_title: str = "",
) -> str:
    isolated_local = bool(local_test or dry_run)
    t_impl0 = time.monotonic()
    # V4.78 (بند ٣٩): موعد نهاية ميزانية الحزمة — brain وvideo_studio بيفحصوه قبل كل خطوة غالية.
    try:
        brain_mod.set_package_wall_deadline(t_impl0 + float(_cfg_mod.PACKAGE_WALL_BUDGET_SEC))
    except Exception:  # noqa: BLE001
        pass
    # V5.20 (بند ٣١٦): أرقام الميزانية أول الحزمة — عشان أي فشل ميزانية يتقرأ من السطر ده.
    try:
        _pb_plan = _cfg_mod.package_timeout_plan()
        try:
            brain_mod.print_llm_daily_budget()
        except Exception:  # noqa: BLE001
            pass
        print(f"PACKAGE_BUDGET: wall={int(_pb_plan['wall_budget_sec'])}s "
              f"attempt_min={int(_cfg_mod.PACKAGE_ATTEMPT_MIN_SEC)}s "
              f"job_timeout={int(_pb_plan['step_timeout_sec'])}s", flush=True)
    except Exception:  # noqa: BLE001
        pass
    # V5.15 (بند ٣٠٥): قبل ما نبدأ أي حزمة، اتأكد إن الميزانية المتبقية تكفي محاولة كاملة.
    # #1437 بدأ محاولة تالتة وفيها -78.6ث متبقية ⇒ شغل مستحيل يخلص وقطع بالـtimeout.
    try:
        _wall_left_start = brain_mod.package_wall_left()
        if (_wall_left_start is not None and not isolated_local
                and float(_wall_left_start) < float(_cfg_mod.PACKAGE_ATTEMPT_MIN_SEC)):
            print(f"PACKAGE_BUDGET_STOP: remaining={round(float(_wall_left_start), 1)}s "
                  f"needed={float(_cfg_mod.PACKAGE_ATTEMPT_MIN_SEC):.0f}s stage=preflight "
                  f"has_result=False", flush=True)
            try:
                append_audit_log({"action": "package_budget_stop", "stage": "preflight",
                                  "remaining_s": round(float(_wall_left_start), 1),
                                  "needed_s": float(_cfg_mod.PACKAGE_ATTEMPT_MIN_SEC)})
            except Exception:  # noqa: BLE001
                pass
            # V5.28 (بند ٣٤٤): كان بيرجع "" بلا أي رسالة — المالك يشوف «المنظومة بطلت تنشر»
            # ومش عارف ليه. تنبيه واحد قصير بالسبب، والسلوت بيدخل طابور التعويض.
            _slot_for_comp = str(scheduled_slot_name or "")
            if _slot_for_comp and not isolated_local:
                try:
                    record_skipped_slot(_slot_for_comp, "PACKAGE_BUDGET_STOP: ميزانية الحزمة أقل من الحد",
                                        now_cairo())
                except Exception as _sk_exc:  # noqa: BLE001
                    log_warning("main", "record_skipped_slot(budget_stop)", _sk_exc)
            if not isolated_local:
                try:
                    notify(
                        kind="slot_budget_stop", pkg_id="",
                        text=f"⏳ لم تبدأ حزمة في سلوت «{_slot_for_comp or 'غير محدد'}»: الوقت المتبقي "
                        f"{round(float(_wall_left_start), 0):.0f}ث أقل من الحد المطلوب "
                        f"{float(_cfg_mod.PACKAGE_ATTEMPT_MIN_SEC):.0f}ث.\n"
                        "السلوت اتسجل كمتخطّي ومحتاج تعويض في التشغيل الجاي.",
                        chat_id=CHAT_ID, silent=True,
                    )
                except Exception as _nf_exc:  # noqa: BLE001
                    log_warning("main", "notify(package_budget_stop)", _nf_exc)
            return ""
    except Exception as _pb_exc:  # noqa: BLE001 - الفحص مش حرج
        log_warning("main", "package_budget_preflight_check_failed", _pb_exc)
    pkg_id = new_pkg_id()

    if isolated_local:
        base_out = Path(local_out_dir) if local_out_dir else LOCAL_TEST_OUT_DIR
        local_run_dir = base_out / f"run_{pkg_id}"
        local_mem_dir = local_run_dir / "memory"
        local_queue_dir = local_run_dir / "queue"
        local_media_dir = local_run_dir / "media"
        local_mem_dir.mkdir(parents=True, exist_ok=True)
        local_queue_dir.mkdir(parents=True, exist_ok=True)
        local_media_dir.mkdir(parents=True, exist_ok=True)
        work_dir = local_run_dir / "work"
        state_ctx = isolated_local_state(local_mem_dir, local_queue_dir)
    else:
        local_run_dir = None
        local_mem_dir = None
        local_queue_dir = None
        local_media_dir = None
        work_dir = Path(f"build_gen_{pkg_id}")
        import contextlib
        state_ctx = contextlib.nullcontext()

    with state_ctx:
        if ONLINE_DRYRUN_ACTIVE:
            # fail-closed: لو أي مسار حالة طلع بره مجلد التشغيلة، بنفشل قبل أي توليد
            assert_online_dryrun_isolation(local_run_dir=local_run_dir, isolated_local=isolated_local,
                                           auto_publish=auto_publish, dry_run=dry_run)
        fmt = pick_scheduled_format(content_format, active_slot_cfg=active_slot_cfg)
        # V4.49 (بند 11): تحقق صريح من توقيت Africa/Cairo قبل أي شغل مجدول (الكرونات UTC بتزح ساعة في الصيف).
        if is_scheduled and scheduled_slot_name and not isolated_local:
            slot_ok, slot_detail = is_cairo_slot_window_now(scheduled_slot_name)
            if not slot_ok:
                record_skipped_slot(scheduled_slot_name, f"خارج نافذة السلوت بتوقيت القاهرة ({slot_detail})", now_cairo().strftime("%Y-%m-%d %H:%M"))
                print(f"SCHEDULED_SLOT_OUTSIDE_CAIRO_WINDOW: {slot_detail}")
                # V5.28 (بند ٣٤٤): التخطي الصامت ممنوع — سطر واحد للمالك بالسبب.
                try:
                    notify(kind="slot_outside_window", pkg_id="",
                           text=f"⏳ سلوت «{scheduled_slot_name}» اتخطى: التشغيل برّه نافذة القاهرة "
                           f"({slot_detail}).", chat_id=CHAT_ID, silent=True)
                except Exception as _nf2_exc:  # noqa: BLE001
                    log_warning("main", "notify(slot_outside_window)", _nf2_exc)
                return ""
        stage = "preflight"
        _t_stage = time.monotonic()
        work_dir.mkdir(parents=True, exist_ok=True)
        reserved_ep_num = 0
        saved_successfully = False
        content: dict = {}

        def _write_failure_report(err: Exception):
            fail_rep = {
                "pkg_id": pkg_id,
                "app_version": APP_VERSION,
                "mode": "local_test" if isolated_local else "production",
                "status": "failed",
                "stage": stage,
                "format": content.get("format") or fmt,
                "title": content.get("title") or "",
                "source_reference": content.get("source_reference") or "",
                "error_type": type(err).__name__,
                "error": redact_secrets(str(err))[:600],
                "generated_at": int(time.time()),
            }
            try:
                if isolated_local and local_queue_dir is not None:
                    (local_queue_dir / f"report_{pkg_id}.json").write_text(
                        json.dumps(fail_rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                    )
                else:
                    save_build_report(pkg_id, fail_rep)
            except Exception:
                pass

        try:
            # V4.78 (بند ١٩): حارس Idempotency بيتفعّل بس للتشغيل اللي **يقدر ينشر** فعلاً.
            _publish_capable = bool(auto_publish) and not dry_run and not isolated_local
            pre = run_preflight_checks(
                require_telegram=(not isolated_local),
                require_fonts=(fmt != "text_post"),
                require_media=(fmt in ("reel", "episode_zero", "response_episode") and not offline_fixture),
                publish_capable=_publish_capable,
            )
            if not pre["ok"]:
                raise RuntimeError("فشل الفحص الاستباقي (Preflight):\n• " + "\n• ".join(pre["errors"]))

            if not isolated_local:
                paused, reason = is_system_paused()
                if paused and is_scheduled:
                    today_str = now_cairo().date().isoformat()
                    if should_send_paused_alert_today(today_str):
                        alert_res = notify(
                            f"⏸️ تنبيه يومي واحد: تم إيقاف النشر المجدول اليوم ({today_str}) لأن Kill Switch مفعّل:\n{reason}\n"
                            f"لن تصلك إشعارات مكررة بقية اليوم حتى تضغط «استئناف التشغيل» من /panel.",
                            chat_id=CHAT_ID,
                            silent=True,
                        )
                        if alert_res and alert_res.get("ok"):
                            mark_paused_alert_sent_today(today_str)
                    return ""

                if is_scheduled:
                    cairo_ts_str = now_cairo().strftime("%Y-%m-%d %H:%M")
                    has_local, local_ref = has_recent_activity_within_hours(hours=1.5, slot_name=scheduled_slot_name)
                    if has_local:
                        reason_txt = f"حارس التكرار (نشاط حديث لنفس الفترة: {local_ref})"
                        record_skipped_slot(scheduled_slot_name or content_format, reason_txt, cairo_ts_str)
                        print(f"Anti-duplicate guard: skipping ({scheduled_slot_name}) — {reason_txt}")
                        return ""
                    if auto_publish:
                        # V4.63 (عيب د): 25 دقيقة مش ساعة — المواعيد الجديدة كل ساعة، ونافذة ساعة
                        # كانت هتخبط مع السلوت اللي بعده وتحجب نشر سليم.
                        has_plat, plat_ref = has_recent_platform_post_within_hours(hours=PLATFORM_DEDUP_WINDOW_HOURS)
                        if has_plat:
                            reason_txt = f"حارس التكرار (منشور حديث على ميتا: {plat_ref})"
                            record_skipped_slot(scheduled_slot_name or content_format, reason_txt, cairo_ts_str)
                            return ""

            effective_auto_pub = False if isolated_local else bool(auto_publish)
            need_approval, pub_cnt = (False, 0) if isolated_local else is_first_posts_approval_required()
            if effective_auto_pub and need_approval:
                effective_auto_pub = False
                print(f"First-5 approval gate active ({pub_cnt}/{FIRST_POSTS_APPROVAL_GATE}): holding post for owner approval on Telegram.")

            if isolated_local:
                pref_t = (theme_pref or "auto").strip().lower()
                theme = pref_t if pref_t in ("navy", "ivory") else "navy"
            else:
                theme = next_editorial_theme(theme_pref)

            _stage_time("preflight", _t_stage)
            _t_stage = time.monotonic()
            stage = "generate_content"
            # V4.55 (بند 4): تسجيل بداية الحزمة — من هنا فيه ضمانة إنها هتنتهي برسالة.
            if not isolated_local:
                mark_package_started_lifecycle(
                    pkg_id, fmt=fmt, topic=topic,
                    mode="scheduled" if is_scheduled else "manual", slot=scheduled_slot_name,
                )
            try:
                if isolated_local and offline_fixture:
                    content = generate_local_offline_fixture(fmt, topic=topic)
                else:
                    content = generate_content(fmt, topic=topic, pkg_id=pkg_id, dry_plan=isolated_local,
                                               rephrase_of=rephrase_of, rephrase_title=rephrase_title)
            except LLMCallCapExceeded as cap_exc:
                # V4.75 (بند ٢): سقف النداءات اللي بيطلع من خطوة **اختيارية** ممنوع يعمل retry للحزمة
                # ولا يدخلها حلقة موت (كانت بتتسجل retry ثم dropped). بنسجّل تحذير ونقفل الحزمة بهدوء.
                _cap_reason = f"LLMCallCapExceeded: {redact_secrets(str(cap_exc))[:240]}"
                print(f"LLM_CALL_CAP_SKIPPED: {_cap_reason}")
                try:
                    append_audit_log({"action": "llm_call_cap_skipped_package",
                                      "pkg_id": pkg_id, "reason": _cap_reason[:300]})
                except Exception:  # noqa: BLE001
                    pass
                if not isolated_local:
                    _release_library_item_if_unpublished("cap_skipped")
                    finish_package_lifecycle(pkg_id, "skipped", reason=_cap_reason, fmt=fmt)
                    notify(
                        "⚠️ الحزمة اتخطت: سقف نداءات الذكاء الاصطناعي (٣) خلص في خطوة اختيارية — "
                        "مفيش إعادة محاولة ولا نشر:\n" + _cap_reason,
                        chat_id=CHAT_ID,
                    )
                return ""
            except LLMBudgetExhausted as llm_budget_exc:
                # V4.74 (بند ٣): الميزانية/السقف خلصوا في النص = الحزمة تتحفظ retry، مش تموت كعطل كود.
                _reason = f"{type(llm_budget_exc).__name__}: {redact_secrets(str(llm_budget_exc))[:240]}"
                # V4.78 (بند ٤٣): سطر الحبس لازم يقول الميزانية المتبقية وقت الحبس — عشان مايتقريش غلط.
                try:
                    _wall_left_hold = brain_mod.package_wall_left()
                    _scope_left_hold = brain_mod.llm_budget_remaining()
                except Exception:  # noqa: BLE001
                    _wall_left_hold = _scope_left_hold = None
                print(f"LLM_BUDGET_HOLD: wall_left="
                      f"{round(_wall_left_hold, 1) if _wall_left_hold is not None else 'none'}s "
                      f"llm_scope_left="
                      f"{round(_scope_left_hold, 1) if _scope_left_hold is not None else 'none'}s :: {_reason}")
                try:
                    enqueue_generation_retry(pkg_id or f"retry_{int(time.time())}", fmt, topic or "", _reason)
                except Exception as retry_exc:  # noqa: BLE001
                    log_warning("main", "generation_retry_enqueue_failed", retry_exc)
                if not isolated_local:
                    finish_package_lifecycle(pkg_id, "retry", reason=_reason, fmt=fmt)
                    # V4.77 (بند ١٣): رسالة «اتحفظت لإعادة محاولة» **مرة واحدة لكل حزمة** — إعادة
                    # محاولة نفس الحزمة بعدين مابتكررهاش (الحالة بتتسجل في سجل دورة الحياة وبتفضل
                    # عبر التشغيلات)، عشان البوت مايفضلش يبعت نفس الرسالة كل محاولة.
                    if alert_once_lifecycle(pkg_id, "retry_saved_budget"):
                        notify(
                            kind="retry_saved", pkg_id=pkg_id,
                            text="⏳ الحزمة اتحفظت لإعادة محاولة (ميزانية نداءات الذكاء الاصطناعي خلصت في النص) — "
                            "مفيش نشر ومفيش ضياع للسلوت:\n" + _reason,
                            chat_id=CHAT_ID,
                        )
                return ""
            except ProviderOutageError as outage_exc:
                # V4.78 (بند ٥٦): كل المزوّدين واقعين (429/503 على الخطة المجانية) = **مش** حزمة فاشلة.
                _down_reason = f"ProviderOutageError: {redact_secrets(str(outage_exc))[:240]}"
                # V4.78 (بند ١٤٠): المكتبة **قبل** الطابور. النظام وقف ٥ ساعات وفيه مكتبة ١١٩٦ عنصر،
                # وده بالظبط اللي المكتبة اتعملت عشانه: أول ما المزوّدين يقعوا بناخد عنصر ونكمّل
                # رندر ونشر عادي. الطابور آخر حل بس لو المكتبة نفسها خلصت أو فشلت.
                _lib_content = None
                try:
                    from core import library as _libmod
                    _lib_pick = (_libmod.take_next_with_source(pillar=str(pillar or ""), reason="providers_exhausted")
                                  if _libmod.library_health().get("ok") else None)
                    if _lib_pick and isinstance(_lib_pick.get("item"), dict):
                        _lib_content = brain_mod.build_content_from_library_item(
                            _lib_pick["item"], pillar=str(_lib_pick["item"].get("pillar") or ""),
                            fmt=fmt)
                        print(f"LIBRARY_FALLBACK_USED: id={_lib_pick['item'].get('id')} "
                              f"reason=providers_exhausted remaining={_lib_pick.get('remaining')}",
                              flush=True)
                except Exception as lib_exc:  # noqa: BLE001
                    log_warning("main", "library_fallback_failed", lib_exc)
                    _lib_content = None
                if _lib_content is None:
                    # المكتبة خلصت/فشلت ⇒ الطابور آخر حل.
                    try:
                        _q_entry = enqueue_generation_retry(pkg_id or f"retry_{int(time.time())}",
                                                            fmt, topic or "", _down_reason)
                        _attempts = int((_q_entry or {}).get("attempts") or 0)
                        # V4.78 (بند ١٤٠): الرقم اللي بيتبعت للمستخدم بالدقايق — كان بيطبع الثواني
                        # مكتوب عليها «دقيقة» (300 دقيقة بدل ٥).
                        _delay_min = round(generation_retry_delay(max(1, _attempts)) / 60, 1)
                        print(f"LLM_ALL_DOWN_REQUEUED: attempt={max(1, _attempts)} "
                              f"next={_delay_min}min pkg={pkg_id}", flush=True)
                    except Exception as retry_exc:  # noqa: BLE001
                        log_warning("main", "generation_retry_enqueue_failed", retry_exc)
                        _delay_min = 0
                    if not isolated_local:
                        _release_library_item_if_unpublished("all_providers_down_retry")
                        finish_package_lifecycle(pkg_id, "retry", reason=_down_reason, fmt=fmt)
                        if alert_once_lifecycle(pkg_id, "retry_saved_all_down"):
                            notify(
                                kind="all_providers_down", pkg_id=pkg_id,
                                text="⏳ كل مزوّدي الذكاء الاصطناعي واقعين دلوقتي (حدود الخطة المجانية) — "
                                f"الحزمة رجعت للطابور وهتتعاد بعد {_delay_min} دقيقة، مفيش محتوى ضايع:",
                                chat_id=CHAT_ID,
                            )
                    return ""
                # مسار المكتبة: الحزمة جاهزة، بنكمّل في نفس الخط (رندر + كابشن + نشر).
                content = _lib_content
                print(f"LIBRARY_FALLBACK_ACCEPTED: id={content.get('library_item_id')} "
                      f"scenes={len(content.get('scenes') or [])} pkg={pkg_id}", flush=True)
                if not isolated_local:
                    alert_once_lifecycle(pkg_id, "library_fallback_used")
                    # V4.78 (بند ١٥٤): ممنوع وعد بنشر قبل ما النشر يحصل فعلاً — الرسالة كانت
                    # بتقول «كمّل رندر ونشر» والحزمة تفشل في نفس الثانية بـKeyError.
                    notify(
                        kind="library_fallback", pkg_id=pkg_id,
                        text="📚 اشتغلت من المكتبة لأن مزوّدي الذكاء الاصطناعي وقعوا — "
                        f"العنصر {content.get('library_item_id')} جاري رندره، وهبعتلك نتيجة النشر "
                        "لما تخلص.",
                        chat_id=CHAT_ID,
                    )
            except GeneratorFaultError as gf_err:
                # V4.49 (بند 7): ممنوع ضياع السلوت بصمت — بنسجل السلوت كمتخطّى بسبب واضح ونبلّغ،
                # والمولّد نفسه بقى عنده خطوة بحث عن موضوع جديد قبل الوصول لهنا.
                if not isolated_local:
                    notify(
                        f"🛠️ تنبيه خلل في مولّد الأفكار (5 إخفاقات متتالية + خطوة بحث عن موضوع جديد):\n{redact_secrets(str(gf_err))}\n"
                        f"لم يتم إيقاف النشر ولم يُنشر محتوى مكرر — راجع المولّد وسجل التدقيق.",
                        chat_id=CHAT_ID,
                        silent=False,
                    )
                    if is_scheduled:
                        record_skipped_slot(
                            scheduled_slot_name or content_format,
                            f"مولد الأفكار فشل بعد خطوة البحث: {str(gf_err)[:120]}",
                            now_cairo().strftime("%Y-%m-%d %H:%M"),
                        )
                print(f"GENERATOR_FAULT_SLOT_SKIPPED: {str(gf_err)[:200]}")
                # V4.91 (بند ٢٣٥): الحزمة فشلت ⇒ عنصر المكتبة يرجع، مش يتحرق.
                _release_library_item_if_unpublished("generator_fault")
                if not isolated_local:
                    finish_package_lifecycle(pkg_id, "skipped", reason=f"مولد الأفكار فشل: {str(gf_err)[:300]}", fmt=fmt)
                return ""

            _stage_time("generate_content", _t_stage)
            # V4.52: بوابات الحروف الغريبة والاقتباس الحرفي قبل أي رندر/نشر
            stage = "generation_guards"
            generation_guards = _enforce_generation_guards(content)

            reserved_ep_num = 0 if isolated_local else int(content.get("episode_number") or 0)
            effective_fmt = content["format"]

            src_ver = content.get("source_verification") or {}
            source_exists = bool(src_ver.get("source_exists", False))
            claim_supported = bool(src_ver.get("claim_supported", False))
            is_internal_ed = (src_ver.get("status") in ("editorial_internal", "advice_only_no_claim"))
            has_evidence = is_internal_ed or (
                bool(str(src_ver.get("evidence_url") or "").strip())
                and bool(str(src_ver.get("evidence_excerpt") or "").strip())
            )
            source_verified = bool(
                content.get("source_verified") is True
                and (is_internal_ed or (source_exists and claim_supported and has_evidence))
            )
            ambiguous_review_needed = has_ambiguous_review_flags(content.get("safety_flags") or [])
            # V4.55 (بند 6د): ادعاء واقعي بلا مصدر متحقق يوقف النشر للمراجعة اليدوية حتى لو بوابة المصدر القديمة عدّت.
            # V4.73 (بند ٢): قرار واحد مشترك — لو المرجع موجود وبيُسند الادعاء أو التصنيف تحريري داخلي
            # تبقى مقبولة ومفيش مراجعة يدوية، ولو مش كده القرار بيرجع لفلاج الحزمة نفسه.
            grounding_review_needed = _source_grounding.grounding_review_needed(content)
            requires_manual_review = (not source_verified) or ambiguous_review_needed or grounding_review_needed
            # V4.62: سبب منع النشر (اقتباس غير متحقق / مسودة محلية / هاشتاجات) — مرة واحدة لكل حزمة.
            publish_block_reason = _publish_block_reason(content)

            source_unverified_forced_review = False
            if requires_manual_review and effective_auto_pub:
                effective_auto_pub = False
                source_unverified_forced_review = True
                print(
                    f"Manual review gate: holding post for explicit approval "
                    f"(source_verified={source_verified}, ambiguous_arabic={ambiguous_review_needed})"
                )

            _stage_time("generation_guards", _t_stage)
            _t_stage = time.monotonic()
            stage = "caption_qa"
            # V4.78 (بند ٢٦): حارس الخصوصية — قبل أي رندر أو نشر، مش بعدهم.
            anonymity_guard.assert_anonymous(content, pillar=str(content.get("pillar") or ""))
            # V4.78 (بند ١٣٤): بوابة + منظّف تلقائي (لحد ٣ مرات) — التكرار البسيط بيتشال
            # أوتوماتيك بدل ما يقتل الرن، والبوابة تفضل صارمة، والفشل النهائي بيطبع الكابشن كامل.
            from core.qa_gate import enforce_caption_quality as _enforce_cap
            # V4.78 (بند ١٣٦): إعادة بناء أي حقل ناقص من حقول الحزمة قبل الفحص.
            _cap_in = str(content.get("caption") or "")
            # V4.78 (بند ١٣٩): حقول الحزمة بتتبعت للمنظّف، فأي حقل اتشال (محتواه كان العنوان)
            # بيتبني من الحقول دي جوه enforce_caption_quality — السطر الفاضي مايرجعش.
            _cap_fields = {
                "idea": content.get("caption_idea") or content.get("core_concept") or "",
                "application": content.get("caption_application") or "",
                "evidence": content.get("caption_evidence") or content.get("source_reference") or "",
            }
            _cap_final, ok_cap, cap_issues = _enforce_cap(
                _cap_in, hashtags_list=content.get("hashtags_list"),
                pillar=str(content.get("pillar") or ""), fields=_cap_fields)
            content["caption"] = _cap_final
            if not ok_cap:
                print(f"CAPTION_GATE_FAIL: {_cap_final}", flush=True)
                raise RuntimeError("فشل بوابة جودة الكابشن قبل التسليم:\n• " + "\n• ".join(cap_issues))

            delivery = {"control_message_id": None, "file_ids": [], "audio_file_id": "", "cover_file_id": "", "preview_caption": ""}
            clip_ids: list[str] = []
            master_gdrive_id = ""
            # V4.72 (بند ٣): الحقول دي بتتكتب في الحزمة لكل الصيغ، لازم تكون معرّفة قبل أي فرع.
            master_storage = ""
            master_url = ""
            master_upload_failed = False
            local_master_mp4: Path | None = None
            reel_voice_name = ""
            reel_voice_speed = get_voice_speed()
            reel_voice_provider = ""
            local_artifacts: dict[str, str] = {}
            rendered_media_paths: list[Path] = []
            build_report: dict = {
                "app_version": APP_VERSION,
                "status": "ok",
                "mode": "local_test" if isolated_local else "production",
                "format": effective_fmt,
                "pillar": content.get("pillar"),
                "title": content.get("title"),
                "source_reference": content.get("source_reference"),
                "source_exists": source_exists,
                "claim_supported": claim_supported,
                "source_verified": source_verified,
                "source_verification_label": content.get("source_verification_label", "غير متحقق منها" if not source_verified else "موثّق ومتحقق منه"),
                "source_verification": src_ver,
                "quote_verification": content.get("quote_verification") or {},
                "quote_verification_line": describe_quote_verification(content.get("quote_verification") or {}),
                "text_review": content.get("text_review") or {},
                "text_review_line": _text_review.describe_report(content.get("text_review") or {}),
                "source_grounding": content.get("source_grounding") or {},
                "source_grounding_line": _source_grounding.describe_for_report(content.get("source_grounding") or {}),
                "text_integrity": content.get("text_integrity") or {},
                "text_integrity_corrections": len((content.get("text_integrity") or {}).get("corrections") or []),
                "word_integrity": content.get("word_integrity") or {},
                "word_integrity_corrections": len((content.get("word_integrity") or {}).get("corrections") or []),
                "word_integrity_line": describe_word_integrity(content.get("word_integrity") or {}),
                "grammar_guard": content.get("grammar_guard") or {},
                "grammar_guard_corrections": len((content.get("grammar_guard") or {}).get("corrections") or []),
                "grammar_guard_line": describe_grammar_guard(content.get("grammar_guard") or {}),
                "stopped_claims": src_ver.get("stopped_claims") or [],
                "advice_skipped": src_ver.get("advice_skipped") or [],
                "ambiguous_arabic_review_needed": ambiguous_review_needed,
                "requires_manual_review": requires_manual_review,
                "source_unverified_forced_review": source_unverified_forced_review,
                "scheduled_slot": scheduled_slot_name,
                "approval_gate_forced": bool(auto_publish and not effective_auto_pub),
                "preflight": {"fonts": pre["fonts"], "media_budget": pre["media_budget"]},
                "dedup_meta": content.get("dedup_meta") or {},
                "checks": {"caption_qa": True},
            }

            stage = f"build_{effective_fmt}"
            # V4.78 (بند ٣٠ج): ميزانية جدار ساعة للحزمة — ممنوع نقرب من مهلة الجوب (٢٠ دقيقة).
            _wall_elapsed = time.monotonic() - t_impl0
            _wall = check_package_wall_budget(_wall_elapsed, stage) if effective_fmt == "reel" else {
                "elapsed_s": round(_wall_elapsed, 1),
                "budget_s": float(_cfg_mod.PACKAGE_WALL_BUDGET_SEC),
                "left_s": round(float(_cfg_mod.PACKAGE_WALL_BUDGET_SEC) - _wall_elapsed, 1),
                "stage": stage,
            }
            print(f"PACKAGE_WALL_BUDGET: elapsed={_wall['elapsed_s']}s budget={int(_wall['budget_s'])}s "
                  f"left={_wall['left_s']}s stage={stage}", flush=True)
            _stage_time("caption_qa", _t_stage)
            if effective_fmt == "reel":
                t0_reel = time.monotonic()
                try:
                    master_mp4, preview_mp4, mp3_path, standalone_cover_png, meta = await build_editorial_reel(
                        content, work_dir, pkg_id, local_test=isolated_local, offline_fixture=offline_fixture,
                        deadline_mono=t_impl0 + float(_cfg_mod.PACKAGE_WALL_BUDGET_SEC),
                    )
                    if not isolated_local:
                        record_reel_attempt(content.get("title", "ريلز"), "ok", time.monotonic() - t0_reel)
                except MediaSourceOutageError as media_err:
                    # V4.63 (بند ٤): كل مصادر الميديا واقعة → هولد (مش فشل حزمة، ومفيش أي بديل زوم).
                    if not isolated_local:
                        record_reel_attempt(content.get("title", "ريلز"), "pending_media", time.monotonic() - t0_reel, error=str(media_err))
                        _m_entry = save_pending_media_draft(
                            pkg_id, content, theme=theme, reserved_ep_num=reserved_ep_num,
                            is_scheduled=bool(is_scheduled), scheduled_slot_name=scheduled_slot_name,
                            requested_auto_publish=bool(auto_publish), error=str(media_err),
                        )
                        notify(
                            f"⏸️ الريل #{pkg_id} «{content.get('title', '')[:60]}» محفوظ: كل مصادر الميديا واقعة دلوقتي.\n"
                            f"• هيُستكمل تلقائياً لحد {VOICE_HOLD_MAX_HOURS} ساعة، وبعدها الفكرة ترجع للمخزون.",
                            chat_id=CHAT_ID, silent=True,
                        )
                        _release_library_item_if_unpublished("pending_media")
                        finish_package_lifecycle(pkg_id, "pending_media", reason="بانتظار توفّر مصادر الميديا", fmt="reel")
                        return pkg_id
                    raise
                except HamedVoiceUnavailableError as voice_err:
                    # V4.63 (بند ١): انقطاع المزوّد = هولد لحد 72 ساعة. خطأ محلي = فشل عادي برسالة واحدة.
                    _hold_kind = classify_voice_failure(voice_err)
                    if _hold_kind != "provider_outage":
                        raise
                    if not isolated_local:
                        record_reel_attempt(content.get("title", "ريلز"), "waiting_voice", time.monotonic() - t0_reel, error=str(voice_err))
                        entry, just_exhausted = save_pending_voice_reel_draft(
                            pkg_id,
                            content,
                            theme=theme,
                            reserved_ep_num=reserved_ep_num,
                            is_scheduled=bool(is_scheduled),
                            scheduled_slot_name=scheduled_slot_name,
                            requested_auto_publish=bool(auto_publish),
                            error=str(voice_err),
                            reason=_hold_kind,
                        )
                        record_idea_status(
                            pkg_id,
                            title=content.get("title", ""),
                            core_concept=content.get("core_concept", ""),
                            pillar=content.get("pillar", ""),
                            fmt="reel",
                            status="pending_review",
                            reason="بانتظار توفّر صوت مؤهّل",
                        )
                        saved_successfully = True
                        _notify_pending_voice_status(entry, just_exhausted=just_exhausted, chat_id=CHAT_ID)
                        _release_library_item_if_unpublished("pending_voice")
                        finish_package_lifecycle(pkg_id, "pending_voice", reason="بانتظار توفّر صوت مؤهّل", fmt="reel")
                        return pkg_id
                    raise
                except Exception as reel_err:
                    if not isolated_local:
                        record_reel_attempt(content.get("title", "ريلز"), "failed", time.monotonic() - t0_reel, error=str(reel_err))
                    raise
                # V4.63 (بند ٢): مفيش تنبيه صوت بديل — مفيش صوت بديل أصلاً.
                _stage_time("reel_render", t0_reel, clips=len(meta.get("clip_ids") or []))
                local_master_mp4 = master_mp4
                rendered_media_paths = [master_mp4, preview_mp4, mp3_path]
                clip_ids = meta.get("clip_ids") or []
                master_gdrive_id = "" if isolated_local else meta.get("master_gdrive_id", "")
                # V4.72 (بند ٣+٤): الماستر بقى ليه backend ولينك صريحين، والدرايف واحد من الاحتمالات.
                master_storage = "" if isolated_local else str(meta.get("master_storage") or "")
                master_url = "" if isolated_local else str(meta.get("master_url") or "")
                master_upload_failed = False if isolated_local else bool(meta.get("master_upload_failed", False))
                reel_voice_name = str(meta.get("voice_name") or "")
                reel_voice_speed = float(meta.get("voice_speed") or get_voice_speed())
                reel_voice_provider = str(meta.get("voice_provider") or "")
                # V4.97 (بند ٢٥٨): publish_blocked = فشل في تقرير الحزمة، مش pass.
                _qa_meta_final = dict(meta.get("qa_metrics") or {})
                if publish_block_reason:
                    _qa_meta_final["passed"] = False
                    _qa_meta_final["publish_blocked"] = True
                    _qa_meta_final["publish_block_reason"] = publish_block_reason
                    _qa_meta_final["issues"] = list(_qa_meta_final.get("issues") or []) + [
                        f"publish_blocked: {publish_block_reason}"]
                    print(f"PACKAGE_QA_FAILED: publish_blocked reason={str(publish_block_reason)[:160]}", flush=True)
                build_report.update({
                    "duration_s": meta.get("duration_s"),
                    "measured_lufs": meta.get("measured_lufs"),
                    "pause_stats": meta.get("pause_stats"),
                    # V4.97 (بند ٢٥٨): بوابة الميديا ممكن تعدّي والحزمة publish_blocked —
                    # التقرير ما كانش بيعرف الفرق، فكان بيحتفل بحزمة مش قابلة للنشر.
                    "qa_metrics": _qa_meta_final,
                    "scenes": meta.get("scene_report"),
                    "media_api_requests": meta.get("media_api_requests"),
                    "stock_clips_used": meta.get("stock_clips_used"),
                    "voice_name": meta.get("voice_name", "ar-SA-HamedNeural"),
                    "voice_speed": meta.get("voice_speed", get_voice_speed()),
                    "voice_attempts": meta.get("voice_attempts") or [],
                    "voice_provider": voice_provider_or_default(meta),
                    "tts_providers": meta.get("tts_providers"),
                    "karaoke_estimated_warning": meta.get("karaoke_estimated_warning"),
                    "master_gdrive_id": master_gdrive_id,
                    "master_storage": master_storage,
                    "master_url": master_url,
                    "master_upload_failed": master_upload_failed,
                    # V4.67 (بند ١٢): الإسناد بيقرأ sources_sequence — لازم تكون في التقرير فعلاً.
                    "sources_sequence": meta.get("sources_sequence") or [],
                    "clip_ids": meta.get("clip_ids") or [],
                })
                build_report["checks"]["video_qa"] = True
                # V4.64 (بند ١): إسناد Coverr مرة واحدة في كابشن المنشور لو أي كليب من Coverr.
                try:
                    content["caption"] = ensure_coverr_credit(
                        content.get("caption") or "", build_report.get("sources_sequence") or []
                    )
                except Exception as _credit_exc:  # noqa: BLE001
                    log_warning("main", "coverr_credit", _credit_exc)
                if isolated_local and local_media_dir is not None:
                    m_dest = local_media_dir / master_mp4.name
                    p_dest = local_media_dir / preview_mp4.name
                    a_dest = local_media_dir / mp3_path.name
                    shutil.copyfile(master_mp4, m_dest)
                    shutil.copyfile(preview_mp4, p_dest)
                    shutil.copyfile(mp3_path, a_dest)
                    local_artifacts = {"master_mp4": str(m_dest), "preview_mp4": str(p_dest), "audio_mp3": str(a_dest)}
                    if standalone_cover_png and standalone_cover_png.exists():
                        c_dest = local_media_dir / standalone_cover_png.name
                        shutil.copyfile(standalone_cover_png, c_dest)
                        local_artifacts["cover_png"] = str(c_dest)
                else:
                    stage = "telegram_preview"
                    delivery = send_reel_preview(
                        preview_mp4, mp3_path, content["caption"], content["title"], pkg_id, meta,
                        defer_buttons=(defer_buttons and not effective_auto_pub), dry_run=False,
                        standalone_cover_path=standalone_cover_png,
                    )
            elif effective_fmt in ("card", "story_photo"):
                verify_all_editorial_fonts()
                # V4.49 (بند 3): story_photo بقى ستوري حقيقي 1080×1920 (مش كارت فيد 1080×1350).
                story_size = (STORY_W, STORY_H) if effective_fmt == "story_photo" else (CARD_W, CARD_H)
                img_path = render_wisdom_card(
                    badge_ar=content["badge_ar"],
                    # V4.78 (بند ١٥٢): مفيش KeyError على 'quote' — حزمة الكارت من المكتبة
                    # مفيهاش الحقل ده، وكانت بتوقّع الرن كله.
                    quote=(content.get("quote") or content.get("caption_idea")
                           or content.get("core_concept") or content.get("title") or ""),
                    reflection=(content.get("reflection") or content.get("body_excerpt")
                                or content.get("caption_application") or ""),
                    theme=theme,
                    output_path=work_dir / f"{effective_fmt}_{pkg_id}.png",
                    source_attribution=content.get("source_attribution", ""),
                    cover_hook=content.get("cover_hook", ""),
                    show_down_arrow=bool(content.get("show_down_arrow", False)),
                    canvas_size=story_size,
                )
                ok_img, img_issues = inspect_image_quality_gate(img_path, expected_size=story_size)
                if not ok_img:
                    raise RuntimeError("فشل بوابة جودة الصورة:\n• " + "\n• ".join(img_issues))
                rendered_media_paths = [img_path]
                build_report["checks"]["image_qa"] = True
                if isolated_local and local_media_dir is not None:
                    i_dest = local_media_dir / img_path.name
                    shutil.copyfile(img_path, i_dest)
                    local_artifacts = {"image_png": str(i_dest)}
                else:
                    stage = "telegram_preview"
                    delivery = send_card_preview(
                        img_path, content["caption"], pkg_id, theme, fmt=effective_fmt,
                        defer_buttons=(defer_buttons and not effective_auto_pub), dry_run=False,
                    )
            elif effective_fmt == "carousel":
                verify_all_editorial_fonts()
                slide_paths = render_carousel_slides(content, theme=theme, output_dir=work_dir / "slides")
                for sp in slide_paths:
                    ok_img, img_issues = inspect_image_quality_gate(sp)
                    if not ok_img:
                        raise RuntimeError(f"فشل بوابة جودة شريحة الكاروسيل ({sp.name}):\n• " + "\n• ".join(img_issues))
                rendered_media_paths = list(slide_paths)
                build_report["checks"]["carousel_images_qa"] = True
                build_report["slides_count"] = len(slide_paths)
                if isolated_local and local_media_dir is not None:
                    copied = []
                    for sp in slide_paths:
                        sd = local_media_dir / sp.name
                        shutil.copyfile(sp, sd)
                        copied.append(str(sd))
                    local_artifacts = {"slides": copied}
                else:
                    stage = "telegram_preview"
                    delivery = send_carousel_preview(
                        slide_paths, content["caption"], pkg_id, theme,
                        defer_buttons=(defer_buttons and not effective_auto_pub), dry_run=False,
                    )
            elif effective_fmt == "text_post":
                if isolated_local and local_media_dir is not None:
                    tp_file = local_media_dir / f"text_post_{pkg_id}.txt"
                    tp_file.write_text(content["post_body"], encoding="utf-8")
                    local_artifacts = {"text_post": str(tp_file)}
                    rendered_media_paths = [tp_file]
                else:
                    stage = "telegram_preview"
                    delivery = send_text_post_preview(
                        content["post_body"], pkg_id,
                        defer_buttons=(defer_buttons and not effective_auto_pub), dry_run=False,
                    )

            review_warning_shown = False
            if not isolated_local:
                if requires_manual_review:
                    warn_lines = []
                    if not source_verified:
                        # V4.64 (بند ٥ب): الرسالة بتحدد الكائن بالظبط — اقتباس البطاقة الأصلي مش محتاج
                        # مرجع خارجي، واللي محتاج مرجع هو ادعاء الوصف.
                        _quote_v = content.get("quote_verification") or {}
                        _quote_ok = bool(_quote_v.get("ok")) if isinstance(_quote_v, dict) else False
                        if not _quote_ok:
                            _obj = "الاقتباس الأصلي في البطاقة"
                            _need = ("الاقتباس الأصلي مش محتاج مرجع خارجي — اللي محتاج مرجع هو ادعاء الوصف. "
                                     "المطلوب: تعديل الاقتباس أو استبداله بنص متحقق.")
                        else:
                            _obj = "الادعاء الواقعي في الوصف"
                            _need = ("الادعاء ده محتاج مصدر يسانده (اسم مرجع + صفحة/رابط)، أو يتشال من الوصف خالص.")
                        warn_lines.append(
                            f"⚠️ الكائن اللي عليه ملاحظة: {_obj}\n"
                            f"• حالة التحقق: «{content.get('source_verification_label', 'غير متحقق منها')}» ({content.get('source_reference', '')})\n"
                            f"• المرجع موجود: {'نعم' if source_exists else 'لا'} | يُسند الادعاء: {'نعم' if claim_supported else 'لا'}\n"
                            f"• السبب: {src_ver.get('reason', 'تعذر إثبات سند الادعاء')}\n"
                            f"• المطلوب: {_need}\n"
                            f"• {describe_quote_verification(_quote_v)}"
                        )
                    if ambiguous_review_needed:
                        amb_list = [f for f in (content.get("safety_flags") or []) if str(f).startswith("review_required:")]
                        warn_lines.append(f"⚠️ صياغة عربية ملتبسة تحتاج مراجعة بشرية: {', '.join(amb_list)}")
                    warn_lines.append("🛡️ تم إيقاف النشر التلقائي — راجع النص ثم اضغط زر النشر لتسجيل موافقتك اليدوية الصريحة على هذه النسخة.")
                    if publish_block_reason:
                        warn_lines.append(f"🚫 النشر مقفول على الحزمة دي: {publish_block_reason}")
                    w_res = notify("\n".join(warn_lines), chat_id=CHAT_ID, silent=False)
                    review_warning_shown = bool(isinstance(w_res, dict) and w_res.get("ok") is True)
                elif auto_publish and not effective_auto_pub:
                    notify(
                        f"🛡️ بوابة الموافقة لأول {FIRST_POSTS_APPROVAL_GATE} منشورات ({pub_cnt}/{FIRST_POSTS_APPROVAL_GATE}): "
                        f"أُوقف النشر التلقائي لهذا المنشور بانتظار ضغطتك على زر النشر.",
                        chat_id=CHAT_ID,
                        silent=True,
                    )

            media_sha256 = _compute_files_sha256(rendered_media_paths)
            req_platforms = ["fb"] if effective_fmt == "text_post" else ["ig", "fb"]
            pkg = {
                "pkg_id": pkg_id,
                "is_scheduled": bool(is_scheduled),
                "scheduled_slot": scheduled_slot_name,
                "format": effective_fmt,
                "required_platforms": req_platforms,
                "voice_name": reel_voice_name if effective_fmt == "reel" else "",
                "voice_speed": reel_voice_speed if effective_fmt == "reel" else 0.0,
                # V4.46 (بند 6): أي حزمة ريل بتطلع فيها المزوّد، وبافتراض edge-tts لو meta مالهاش مزوّد.
                "voice_provider": voice_provider_or_default(reel_voice_provider) if effective_fmt == "reel" else "",
                "duration_variant": content.get("duration_variant", ""),
                "pillar": content["pillar"],
                "badge_ar": content["badge_ar"],
                "episode_number": reserved_ep_num,
                "closing_question": content.get("closing_question", ""),
                "hook_style": content["hook_style"],
                "evo_tag": content["evo_tag"],
                "theme": theme,
                "title": content["title"],
                "core_concept": content.get("core_concept", ""),
                "quote": content.get("quote", ""),
                "reflection": content.get("reflection", ""),
                "post_body": content.get("post_body", ""),
                "scenes": content.get("scenes") or [],
                "slides": content.get("slides") or [],
                "source_reference": content.get("source_reference", ""),
                "source_url": content.get("source_url", ""),
                "source_grounding": content.get("source_grounding") or {},
                "source_grounding_manual_review": bool(content.get("source_grounding_manual_review")),
                "text_review": content.get("text_review") or {},
                "text_review_line": _text_review.describe_report(content.get("text_review") or {}),
                "quote_verification": content.get("quote_verification") or {},
                "text_integrity": content.get("text_integrity") or {},
                "source_exists": source_exists,
                "claim_supported": claim_supported,
                "source_verified": source_verified,
                "source_verification_label": content.get("source_verification_label", ""),
                "source_verification": src_ver,
                "quote_verification_line": describe_quote_verification(content.get("quote_verification") or {}),
                "text_integrity_corrections": len((content.get("text_integrity") or {}).get("corrections") or []),
                "word_integrity": content.get("word_integrity") or {},
                "word_integrity_corrections": len((content.get("word_integrity") or {}).get("corrections") or []),
                "word_integrity_line": describe_word_integrity(content.get("word_integrity") or {}),
                "grammar_guard": content.get("grammar_guard") or {},
                "grammar_guard_corrections": len((content.get("grammar_guard") or {}).get("corrections") or []),
                "grammar_guard_line": describe_grammar_guard(content.get("grammar_guard") or {}),
                "stopped_claims": src_ver.get("stopped_claims") or [],
                "advice_skipped": src_ver.get("advice_skipped") or [],
                "evidence_url": str(src_ver.get("evidence_url") or ""),
                "evidence_excerpt": str(src_ver.get("evidence_excerpt") or ""),
                "review_warning_shown": review_warning_shown,
                "publish_blocked": bool(publish_block_reason),
                "publish_block_reason": publish_block_reason,
                "manual_approval": None,
                "has_fyp": bool(content.get("has_fyp", False)),
                "idea_embedding": content.get("idea_embedding"),
                "embedding_model": content.get("embedding_model", ""),
                "embedding_dim": int(content.get("embedding_dim") or 0),
                "body_excerpt": content.get("body_excerpt", ""),
                "caption": content["caption"],
                "preview_caption": delivery.get("preview_caption", ""),
                "hashtags_list": content.get("hashtags_list") or [],
                "clip_ids": clip_ids,
                "media_sha256": media_sha256,
                "master_gdrive_id": master_gdrive_id,
                "master_storage": master_storage,
                "master_url": master_url,
                "master_upload_failed": master_upload_failed,
                "safety_flags": content.get("safety_flags") or [],
                "chat_id": "" if isolated_local else CHAT_ID,
                "control_message_id": delivery["control_message_id"],
                # V4.69 (عيب ١): وقت إرسال المعاينة — أساس حاجز منع التكرار.
                "preview_sent_at": int(time.time()) if delivery.get("control_message_id") else 0,
                "file_ids": delivery["file_ids"],
                "audio_file_id": delivery.get("audio_file_id", ""),
                "cover_file_id": delivery.get("cover_file_id", ""),
                "cover_release_url": delivery.get("cover_release_url", ""),
                "published_state": "",
                "ig_media_id": "",
                "fb_post_id": "",
            }
            # V5.28 (بند ٣٦٦): نسبة المحتوى الأصلي — تتبّع في تقرير الحزمة (مفيش تغيير محتوى).
            try:
                from core import originality as _orig
                _orig_rep = _orig.measure(content, from_library=bool(content.get("from_library")
                                                                     or content.get("library_item_id")))
                print(_orig.format_line(_orig_rep), flush=True)
                build_report["originality"] = _orig_rep
                # V5.29 (منع «التعديل الأدنى»): النسبة تتطبع كمقترح بس (قرار المالك)،
                # والحاجز الصلب هو وجود عنصر أصلي واحد على الأقل.
                _els = _orig.original_elements(content)
                print(_orig.gate_line(_orig_rep, _els), flush=True)
                build_report["originality_elements"] = _els
                content["_originality_elements"] = _els
            except Exception as _orig_exc:  # noqa: BLE001
                log_warning("main", "originality_measure", _orig_exc)
            # V5.28 (بند ٣٧٢): أزمنة المراحل في التقرير نفسه.
            try:
                from core import stage_timer as _stg
                build_report["stage_times"] = _stg.snapshot()
                build_report["stage_time_total_s"] = _stg.total()
            except Exception as _stg_exc:  # noqa: BLE001
                log_warning("main", "stage_times_snapshot", _stg_exc)
            content_hash = compute_content_version_hash(pkg)
            pkg["generated_content_hash"] = content_hash
            pkg["reviewed_content_hash"] = content_hash
            pkg["content_version_hash"] = content_hash
            pkg["content_modified_since_generation"] = False
            pkg["evidence_bound_hash"] = content_hash if source_verified else ""
            build_report["generated_content_hash"] = content_hash
            build_report["reviewed_content_hash"] = content_hash
            build_report["content_version_hash"] = content_hash
            build_report["media_sha256"] = media_sha256

            if isolated_local and local_queue_dir is not None:
                pkg["local_test"] = True
                pkg["local_artifacts"] = local_artifacts
                build_report["local_artifacts"] = local_artifacts
                (local_queue_dir / f"pkg_{pkg_id}.json").write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                (local_queue_dir / f"report_{pkg_id}.json").write_text(json.dumps(build_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                if ONLINE_DRYRUN_ACTIVE:
                    print(format_online_dryrun_report(pkg, build_report, time.monotonic() - t_impl0), flush=True)
                saved_successfully = True
                print(f"[local_test] Saved isolated package & report in {local_queue_dir} (zero Telegram/Drive/Meta/prod-queue/memory side effects).")
                return pkg_id

            save_package(pkg)
            save_build_report(pkg_id, build_report)
            record_idea_status(pkg_id, title=pkg.get("title", ""), core_concept=pkg.get("core_concept", ""), pillar=pkg.get("pillar", ""), fmt=effective_fmt, status="pending_review")
            saved_successfully = True
            finish_package_lifecycle(
                pkg_id, "preview_sent", fmt=effective_fmt, title=str(pkg.get("title") or ""),
                reason=("معاينة اتبعتت للمالك" if not isolated_local else "local_test"),
            )

            if effective_auto_pub:
                target = "fb" if effective_fmt == "text_post" else "both"
                pub_outcome = _safe_auto_publish(
                    pkg_id,
                    target=target,
                    chat_id=CHAT_ID,
                    message_id=str(delivery["control_message_id"] or ""),
                    local_master_video=local_master_mp4,
                )
                eff_outcome = str(pub_outcome) if pub_outcome else "no_publish_outcome"
                if eff_outcome == "capped" and get_last_daily_limit_detail().get("blocked_by_clock_guard"):
                    eff_outcome = "clock_guard_blocked"
                build_report["auto_publish_outcome"] = eff_outcome
                save_build_report(pkg_id, build_report)
                if eff_outcome in ("published", "skipped_idempotent"):
                    finish_package_lifecycle(pkg_id, "published", fmt=effective_fmt, reason=f"نشر تلقائي: {eff_outcome}")
                if eff_outcome == "inflight_elsewhere":
                    print("PUBLISH_OUTCOME: inflight_elsewhere")
                    gh_out_ie = os.environ.get("GITHUB_OUTPUT", "").strip()
                    if gh_out_ie:
                        try:
                            with open(gh_out_ie, "a", encoding="utf-8") as gh_fh:
                                gh_fh.write("outcome=inflight_elsewhere\n")
                        except Exception:
                            pass
                    if not dry_run:
                        record_batch_pkg_ids([pkg_id])
                    print(f"[generate] Auto-publish stopped for #{pkg_id}: inflight_elsewhere.")
                    raise SystemExit(2)
                if eff_outcome == "clock_guard_blocked":
                    print("PUBLISH_OUTCOME: clock_guard_blocked")
                    gh_out_g = os.environ.get("GITHUB_OUTPUT", "").strip()
                    if gh_out_g:
                        try:
                            with open(gh_out_g, "a", encoding="utf-8") as gh_fh:
                                gh_fh.write("outcome=clock_guard_blocked\n")
                        except Exception:
                            pass
                    cap_det_g = get_last_daily_limit_detail()
                    if not cap_det_g.get("blocked_by_clock_guard"):
                        append_audit_log({
                            "action": "clock_guard_blocked",
                            "pkg_id": pkg_id,
                            "source": "generate_auto_publish",
                            "reason": "تم إيقاف النشر التلقائي بسبب حارس الساعة (Clock Guard).",
                        })
                    if not dry_run:
                        record_batch_pkg_ids([pkg_id])
                    print(f"[generate] Auto-publish blocked by clock guard for #{pkg_id}: clock_guard_blocked.")
                    raise SystemExit(2)
                if eff_outcome == "deferred_same_voice":
                    print(f"[generate] Auto-publish deferred for #{pkg_id}: deferred_same_voice (نشر مؤجّل لمنع تكرار الراوي).")
                elif eff_outcome == "publish_exception":
                    print(f"[generate] Auto-publish crashed for #{pkg_id}: publish_exception (تم التسجيل والإشعار، والحلقة تكمّل).")
                elif eff_outcome in ("paused", "capped", "blocked", "failed", "uncertain", "no_publish_outcome"):
                    print(f"[generate] Auto-publish did not publish for #{pkg_id}: {eff_outcome}.")
            return pkg_id
        except Exception as build_err:
            _write_failure_report(build_err)
            if not isolated_local and not saved_successfully and reserved_ep_num > 0:
                release_episode_number(reserved_ep_num, pkg_id=pkg_id)
            # V4.55 (بند 4): أي فشل بيطلع رسالة فشل واحدة واضحة (والباقي بيكمّل — بند 5).
            if not isolated_local:
                try:
                    finish_package_lifecycle(
                        pkg_id, "failed",
                        reason=("كل مزوّدي الذكاء الاصطناعي فشلوا — " if isinstance(build_err, ProviderOutageError) else "")
                        + f"{type(build_err).__name__}: {redact_secrets(str(build_err))[:400]}",
                        notify_failure=True, chat_id=CHAT_ID, fmt=fmt,
                        title=str(content.get("title") or ""),
                    )
                    setattr(build_err, "hekayax_notified", True)
                except Exception as life_exc:
                    log_warning("main", "package_lifecycle_failure_notify", life_exc)
            raise
        finally:
            if not isolated_local:
                _preserve_build_artifacts(work_dir, pkg_id)
            shutil.rmtree(work_dir, ignore_errors=True)



def _notify_pending_voice_status(entry: dict, *, just_exhausted: bool, chat_id: str = ""):
    pid = str(entry.get("pkg_id") or "")
    title = str(entry.get("title") or pid)[:90]
    att = int(entry.get("attempts") or 1)
    err_s = redact_secrets(str(entry.get("last_error") or ""))[:150]
    cid = chat_id or CHAT_ID

    if just_exhausted:
        msg = (
            f"⏸️ الصوت غير متاح مؤقتاً — تعذّر تجهيز الصوت بكل الأصوات المؤهّلة للريل #{pid} «{title}» "
            f"بعد {att} محاولات متباعدة.\n"
            f"• ده انقطاع في خدمة الصوت (edge-tts) مش مشكلة في المحتوى ولا في الفكرة.\n"
            f"• تم حفظ نفس الريل بفكرته ونصّه وخطة مشاهده دون تبديل الصوت أو توليد فكرة جديدة.\n"
            f"• السبب الأخير: {err_s}\n"
            f"• اضغط الزر أدناه عند عودة الصوت لاستكمال تجهيز نفس الريل فقط (وليس للنشر)."
        )
        kb = build_voice_resume_keyboard(pid)
        res = tg_call("sendMessage", {"chat_id": cid, "text": msg[:4000], "reply_markup": kb}) if cid else {}
        mid = ((res.get("result") or {}).get("message_id")) if isinstance(res, dict) and res.get("ok") else None
        mark_pending_voice_reel_notified(pid, exhausted_notified=True, status_message_id=mid)
        return

    if entry.get("status") == "waiting_voice" and att == 1:
        msg = (
            f"🎙️ الريل #{pid} «{title}» محفوظ بانتظار توفّر صوت مؤهّل عبر edge-tts (محاولة {att}) — "
            f"الصوت غير متاح مؤقتاً، والمحتوى سليم.\n"
            f"• هيُستكمل نفس الريل تلقائياً لحد {VOICE_HOLD_MAX_HOURS} ساعة، وبعدها الفكرة ترجع للمخزون."
        )
        res = notify(msg, chat_id=cid, silent=True)
        mid = ((res.get("result") or {}).get("message_id")) if isinstance(res, dict) and res.get("ok") else None
        if mid is not None:
            mark_pending_voice_reel_notified(pid, status_message_id=mid)


async def resume_pending_voice_reel(
    pkg_id: str,
    *,
    is_manual_resume: bool = False,
    defer_buttons: bool = False,
    chat_id: str = "",
) -> dict:
    clean_id = str(pkg_id or "").strip()
    reg = load_pending_voice_reels()
    existing_meta = reg.get(clean_id) if isinstance(reg.get(clean_id), dict) else {}
    if existing_meta.get("status") == "completed":
        return {"ok": True, "pkg_id": clean_id, "status": "already_completed"}
    import core.memory as _mem_mod
    if (_mem_mod.QUEUE_DIR / f"pkg_{clean_id}.json").exists():
        mark_pending_voice_reel_completed(clean_id)
        return {"ok": True, "pkg_id": clean_id, "status": "already_exists_in_queue"}

    draft = load_pending_voice_reel_draft(clean_id)
    content = draft["content"]
    # V4.52: نفس بوابات النص المولّد قبل استكمال ريل محفوظ
    _enforce_generation_guards(content)
    theme = str(draft.get("theme") or "navy")
    reserved_ep_num = int(draft.get("reserved_ep_num") or 0)
    is_scheduled = bool(draft.get("is_scheduled", False))
    scheduled_slot_name = str(draft.get("scheduled_slot_name") or "")
    requested_auto_publish = bool(draft.get("requested_auto_publish", False))
    cid = chat_id or CHAT_ID

    pre = run_preflight_checks(require_telegram=True, require_fonts=True, require_media=True)
    if not pre["ok"]:
        raise RuntimeError("فشل الفحص الاستباقي (Preflight) قبل استكمال الريل:\n• " + "\n• ".join(pre["errors"]))

    work_dir = Path(f"build_resume_{clean_id}")
    work_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    try:
        try:
            master_mp4, preview_mp4, mp3_path, standalone_cover_png, meta = await build_editorial_reel(
                content, work_dir, clean_id, local_test=False, offline_fixture=False,
                deadline_mono=t0 + float(_cfg_mod.PACKAGE_WALL_BUDGET_SEC),
            )
        except HamedVoiceUnavailableError as voice_err:
            # V4.63 (بند ١): نفس تصنيف الهولد في مسار الاستكمال.
            _hold_kind = classify_voice_failure(voice_err)
            if _hold_kind != "provider_outage":
                raise
            record_reel_attempt(content.get("title", "ريلز"), "waiting_voice", time.monotonic() - t0, error=str(voice_err))
            entry, just_exhausted = save_pending_voice_reel_draft(
                clean_id,
                content,
                theme=theme,
                reserved_ep_num=reserved_ep_num,
                is_scheduled=is_scheduled,
                scheduled_slot_name=scheduled_slot_name,
                requested_auto_publish=requested_auto_publish,
                error=str(voice_err),
                reason=_hold_kind,
            )
            if just_exhausted:
                _notify_pending_voice_status(entry, just_exhausted=True, chat_id=cid)
            elif is_manual_resume:
                notify(
                    f"⏸️ لا يوجد صوت مؤهّل متاح حالياً عبر edge-tts للريل #{clean_id} «{content.get('title', '')[:60]}».\n"
                    f"• بقيت نفس المسودة محفوظة بلا تبديل صوت — جرّب زر الاستكمال لاحقاً.",
                    chat_id=cid,
                    silent=False,
                )
            return {"ok": False, "pkg_id": clean_id, "status": entry["status"], "attempts": entry["attempts"]}

        record_reel_attempt(content.get("title", "ريلز"), "ok", time.monotonic() - t0)

        src_ver = content.get("source_verification") or {}
        source_exists = bool(src_ver.get("source_exists", False))
        claim_supported = bool(src_ver.get("claim_supported", False))
        is_internal_ed = (src_ver.get("status") in ("editorial_internal", "advice_only_no_claim"))
        has_evidence = is_internal_ed or (
            bool(str(src_ver.get("evidence_url") or "").strip())
            and bool(str(src_ver.get("evidence_excerpt") or "").strip())
        )
        source_verified = bool(
            content.get("source_verified") is True
            and (is_internal_ed or (source_exists and claim_supported and has_evidence))
        )
        ambiguous_review_needed = has_ambiguous_review_flags(content.get("safety_flags") or [])
        grounding_review_needed = _source_grounding.grounding_review_needed(content)
        requires_manual_review = (not source_verified) or ambiguous_review_needed or grounding_review_needed
        # V4.62: سبب منع النشر (اقتباس غير متحقق / مسودة محلية / هاشتاجات) — مرة واحدة لكل حزمة.
        publish_block_reason = _publish_block_reason(content)

        paused, _ = is_system_paused()
        need_first5, _ = is_first_posts_approval_required()

        effective_auto_pub = bool(
            (not is_manual_resume)
            and requested_auto_publish
            and (not paused)
            and (not need_first5)
            and (not requires_manual_review)
        )
        if effective_auto_pub:
            has_loc, _ = has_recent_activity_within_hours(hours=1.5, slot_name=scheduled_slot_name)
            # V4.63 (عيب د): نفس نافذة 25 دقيقة في مسار استكمال الريل المنتظر للصوت.
            has_plat, _ = has_recent_platform_post_within_hours(hours=PLATFORM_DEDUP_WINDOW_HOURS)
            if has_loc or has_plat:
                effective_auto_pub = False

        delivery = send_reel_preview(
            preview_mp4, mp3_path, content["caption"], content["title"], clean_id, meta,
            defer_buttons=(defer_buttons and not effective_auto_pub), dry_run=False,
            standalone_cover_path=standalone_cover_png,
        )

        review_warning_shown = False
        if requires_manual_review:
            w_res = notify(
                f"⚠️ الريل المستكمَل #{clean_id} يحتاج مراجعة بشرية قبل النشر (حالة المصدر: {content.get('source_verification_label', 'غير متحقق منها')}).",
                chat_id=cid,
                silent=False,
            )
            review_warning_shown = bool(isinstance(w_res, dict) and w_res.get("ok") is True)

        media_sha256 = _compute_files_sha256([master_mp4, preview_mp4, mp3_path])
        pkg = {
            "pkg_id": clean_id,
            "is_scheduled": is_scheduled,
            "scheduled_slot": scheduled_slot_name,
            "resumed_from_voice_wait": True,
            "format": "reel",
            "required_platforms": ["ig", "fb"],
            "voice_name": str(meta.get("voice_name") or ""),
            "voice_speed": float(meta.get("voice_speed") or get_voice_speed()),
            "voice_provider": voice_provider_or_default(meta),
            "duration_variant": content.get("duration_variant", ""),
            "pillar": content["pillar"],
            "badge_ar": content["badge_ar"],
            "episode_number": reserved_ep_num,
            "closing_question": content.get("closing_question", ""),
            "hook_style": content["hook_style"],
            "evo_tag": content["evo_tag"],
            "theme": theme,
            "title": content["title"],
            "core_concept": content.get("core_concept", ""),
            "scenes": content.get("scenes") or [],
            "source_reference": content.get("source_reference", ""),
            "source_exists": source_exists,
            "claim_supported": claim_supported,
            "source_verified": source_verified,
            "source_verification_label": content.get("source_verification_label", ""),
            "source_verification": src_ver,
            "stopped_claims": src_ver.get("stopped_claims") or [],
            "advice_skipped": src_ver.get("advice_skipped") or [],
            "evidence_url": str(src_ver.get("evidence_url") or ""),
            "evidence_excerpt": str(src_ver.get("evidence_excerpt") or ""),
            "review_warning_shown": review_warning_shown,
            "publish_blocked": bool(publish_block_reason),
            "publish_block_reason": publish_block_reason,
            "manual_approval": None,
            "has_fyp": bool(content.get("has_fyp", False)),
            "idea_embedding": content.get("idea_embedding"),
            "embedding_model": content.get("embedding_model", ""),
            "embedding_dim": int(content.get("embedding_dim") or 0),
            "body_excerpt": content.get("body_excerpt", ""),
            "caption": content["caption"],
            "preview_caption": delivery.get("preview_caption", ""),
            "hashtags_list": content.get("hashtags_list") or [],
            "clip_ids": meta.get("clip_ids") or [],
            "media_sha256": media_sha256,
            "master_gdrive_id": meta.get("master_gdrive_id", ""),
            "master_upload_failed": bool(meta.get("master_upload_failed", False)),
            "safety_flags": content.get("safety_flags") or [],
            "chat_id": cid,
            "control_message_id": delivery["control_message_id"],
            # V4.69 (عيب ١): وقت إرسال المعاينة — أساس حاجز منع التكرار.
            "preview_sent_at": int(time.time()) if delivery.get("control_message_id") else 0,
            "file_ids": delivery["file_ids"],
            "audio_file_id": delivery.get("audio_file_id", ""),
            "cover_file_id": delivery.get("cover_file_id", ""),
            "cover_release_url": delivery.get("cover_release_url", ""),
            "published_state": "",
            "ig_media_id": "",
            "fb_post_id": "",
        }
        content_hash = compute_content_version_hash(pkg)
        pkg["generated_content_hash"] = content_hash
        pkg["reviewed_content_hash"] = content_hash
        pkg["content_version_hash"] = content_hash
        pkg["content_modified_since_generation"] = False
        pkg["evidence_bound_hash"] = content_hash if source_verified else ""

        build_report = {
            "app_version": APP_VERSION,
            "status": "ok",
            "resumed_from_voice_wait": True,
            "format": "reel",
            "title": content["title"],
            "voice_name": meta.get("voice_name", "ar-SA-HamedNeural"),
            "voice_speed": meta.get("voice_speed", get_voice_speed()),
            "voice_attempts": meta.get("voice_attempts") or [],
            "voice_provider": voice_provider_or_default(meta),
            "tts_providers": meta.get("tts_providers"),
            "duration_s": meta.get("duration_s"),
            "measured_lufs": meta.get("measured_lufs"),
            "scenes": meta.get("scene_report"),
            "preflight": {"fonts": pre["fonts"], "media_budget": pre["media_budget"]},
            "generated_content_hash": content_hash,
            "reviewed_content_hash": content_hash,
            "content_version_hash": content_hash,
            "media_sha256": media_sha256,
        }
        save_package(pkg)
        save_build_report(clean_id, build_report)
        mark_pending_voice_reel_completed(clean_id)

        if defer_buttons and not effective_auto_pub:
            existing_batch = load_batch_pkg_ids()
            if clean_id not in existing_batch:
                record_batch_pkg_ids(existing_batch + [clean_id])

        if effective_auto_pub:
            pub_outcome = _safe_auto_publish(
                clean_id,
                target="both",
                chat_id=cid,
                message_id=str(delivery["control_message_id"] or ""),
                local_master_video=master_mp4,
            )
            eff_outcome = str(pub_outcome) if pub_outcome else "no_publish_outcome"
            build_report["auto_publish_outcome"] = eff_outcome
            save_build_report(clean_id, build_report)
            if eff_outcome == "deferred_same_voice":
                return {"ok": True, "pkg_id": clean_id, "status": "deferred_same_voice"}
            if eff_outcome in ("paused", "capped", "blocked", "failed", "uncertain", "partial", "no_publish_outcome"):
                return {"ok": True, "pkg_id": clean_id, "status": f"resumed_publish_{eff_outcome}"}
            if eff_outcome in ("published", "skipped_idempotent"):
                return {"ok": True, "pkg_id": clean_id, "status": "resumed_and_auto_published"}
            return {"ok": True, "pkg_id": clean_id, "status": f"resumed_publish_{eff_outcome}"}
        return {"ok": True, "pkg_id": clean_id, "status": "resumed_preview_only"}
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def process_due_voice_reels(max_per_run: int = 1, defer_buttons: bool = False, chat_id: str = "") -> list[dict]:
    """V4.63 (بند ١): يستكمل ريلًا واحداً من الهولدات المستحقة، بعد ما ينهي المنتهية مهلتها.
    لو الصوت مش متاح (فحص بكاش 10 دقايق) بيتخطى بصمت — مفيش توليد ولا نداء LLM على الفاضي."""
    try:
        expired = expire_due_holds(chat_id=chat_id, notify_fn=lambda _txt: notify(_txt, chat_id=chat_id or CHAT_ID, silent=False))
        if expired:
            print(f"[voice_hold] expired={len(expired)}")
    except Exception as exc:  # noqa: BLE001
        log_warning("main", "expire_due_holds", exc)
    probe = probe_tts_available()
    if not probe.get("available"):
        print(f"[voice_hold] tts unavailable — skip silently ({probe.get('detail') or 'no detail'})")
        return []
    due = get_due_holds(limit=max(1, int(max_per_run)))
    results = []
    for item in due:
        pid = str(item.get("pkg_id") or "")
        if not pid:
            continue
        try:
            r = await resume_pending_voice_reel(pid, is_manual_resume=False, defer_buttons=defer_buttons, chat_id=chat_id)
            results.append(r)
        except Exception as exc:
            log_warning("main", f"process_due_voice_reels({pid})", exc)
            results.append({"ok": False, "pkg_id": pid, "status": "error", "error": redact_secrets(str(exc))[:180]})
    return results


async def rephrase_package(pkg_id: str, *, defer_buttons: bool = True, chat_id: str = "",
                           theme_pref: str = "auto") -> dict:
    """
    V4.55 (بند 2): «أعد صياغة نفس الفكرة».
    - الحزمة القديمة تتشال من الطابور ومعاينتها بتتلغي.
    - الفكرة **تفضل حية** (مش مرفوضة) في سجل الأفكار.
    - رقم الحلقة يترجع زي الرفض بالظبط.
    - التوليد الجديد بنفس الفكرة بزاوية/صياغة مختلفة، ومعفى من فحص التكرار ضد الحزمة الأصلية بس.
    """
    clean = re.sub(r"[^a-zA-Z0-9_-]", "", pkg_id or "")
    if not clean:
        return {"ok": False, "status": "missing_pkg_id", "reason": "معرّف الحزمة فاضي"}
    try:
        pkg = load_package(clean)
    except FileNotFoundError:
        return {"ok": False, "status": "not_found", "pkg_id": clean, "reason": "الحزمة مش موجودة في الطابور"}
    if pkg.get("published_state") or pkg.get("ig_media_id") or pkg.get("fb_post_id") or pkg.get("tg_message_id"):
        return {"ok": False, "status": "already_published", "pkg_id": clean, "title": pkg.get("title", "")}

    fmt = str(pkg.get("format") or "reel")
    title = str(pkg.get("title") or "")
    concept = str(pkg.get("core_concept") or "")
    pillar = str(pkg.get("pillar") or "")
    ep = int(pkg.get("episode_number") or 0)

    rolled = 0
    if fmt == "reel" and ep > 0 and release_episode_number(ep, pkg_id=clean):
        rolled = ep

    # الفكرة تفضل حية: بنسجلها pending_review بسبب إعادة الصياغة (مش rejected)
    record_idea_status(
        clean, title=title, core_concept=concept, pillar=pillar, fmt=fmt,
        status="pending_review", reason="إعادة صياغة نفس الفكرة بزاوية جديدة",
    )
    try:
        import core.memory as _mem_mod
        (_mem_mod.QUEUE_DIR / f"pkg_{clean}.json").unlink(missing_ok=True)
    except Exception as exc:
        log_warning("main", "rephrase_delete_package", exc)
    append_audit_log({
        "action": "rephrase_same_idea",
        "pkg_id": clean,
        "title": title,
        "rolled_back_episode": rolled,
    })
    notify(
        f"🔁 جاري إعادة صياغة نفس الفكرة «{title}» بزاوية وصياغة مختلفة…\n"
        f"• الفكرة فضلت حية (مش مرفوضة)، ورقم الحلقة اترجع" + (f" (#{rolled})" if rolled else "") + ".",
        chat_id=chat_id or CHAT_ID,
        silent=True,
    )
    topic = (
        f"نفس الفكرة المطلوب إعادة صياغتها: «{title}» — {concept}. "
        f"أعد تقديم نفس المعنى بزاوية وصياغة مختلفتين تماماً: عنوان جديد، افتتاحية جديدة، أمثلة جديدة، "
        f"ونفس القيمة للقارئ. ممنوع نفس العنوان أو نفس الجمل."
    )
    new_pid = await run_generate_one(
        fmt, topic, theme_pref=theme_pref, auto_publish=False, defer_buttons=defer_buttons,
        dry_run=False, rephrase_of=clean, rephrase_title=title,
    )
    return {"ok": bool(new_pid), "status": "rephrased" if new_pid else "generation_skipped",
            "original_pkg_id": clean, "new_pkg_id": new_pid or "", "rolled_back_episode": rolled}


def _quarantine_unverified_packages(chat_id: str = "") -> dict:
    """V4.65: مود تصحيحي بيعلم publish_blocked على أي حزمة قديمة اقتباسها/مصدرها غير متحقق.

    الحزم اللي اتولدت من المسودة المحلية قبل ما المنع يتضاف كانت publish_blocked = null،
    وrepair_buttons كان بيرجّع لها أزرار نشر. المود ده بيشتغل مرة مع الكرون الساعي، صامت،
    وبيرسم كيبورد المنع على أي حزمة ليها رسالة تحكم.
    """
    scanned = quarantined = 0
    ids: list[str] = []
    failed: list[str] = []
    try:
        q_dir = Path(getattr(memory, "QUEUE_DIR", None) or QUEUE_DIR)
    except Exception:
        return {"scanned": 0, "quarantined": 0, "failed": [], "reason": "no_queue_dir"}
    if not q_dir.exists():
        return {"scanned": 0, "quarantined": 0, "failed": [], "reason": "queue_dir_missing"}
    for p_path in sorted(q_dir.glob("pkg_*.json")):
        scanned += 1
        try:
            pkg = load_package(p_path.stem.replace("pkg_", "", 1))
            if not isinstance(pkg, dict) or not pkg:
                continue
            if is_local_fixture_package(pkg):
                continue  # V4.71 (بند ١): حزمة اختبار محلي — بتتمسح في الترميج، مش بتتقفل هنا
            # V4.72 (بند ٢-التنظيف): الحزم المؤرشفة/المهجورة مبتتعادش كل تشغيل.
            if str(pkg.get("lifecycle_status") or "") in ("archived", "abandoned"):
                continue
            reason = unverified_source_reason(pkg)
            if not reason:
                continue
            if not (pkg.get("publish_blocked") and str(pkg.get("publish_block_reason") or "") == reason):
                pkg["publish_blocked"] = True
                pkg["publish_block_reason"] = reason
                save_package(pkg)
            quarantined += 1
            ids.append(str(pkg.get("pkg_id") or p_path.stem))
            if pkg.get("control_message_id"):
                activate_package_buttons(pkg)
        except Exception as exc:  # noqa: BLE001
            failed.append(p_path.name)
            log_warning("main", f"quarantine_unverified({p_path.name})", exc)
    if quarantined or failed:
        append_audit_log({
            "action": "unverified_packages_quarantined",
            "scanned": scanned,
            "quarantined": quarantined,
            "pkg_ids": ids[:20],
            "failed": failed[:10],
            "chat_id": chat_id,
        })
    return {"scanned": scanned, "quarantined": quarantined, "pkg_ids": ids,
            "failed": failed, "reason": "ok"}


def _repair_stuck_buttons(chat_id: str = "") -> dict:
    """V4.63 (إصلاح ٥): إصلاح أي حزمة معلّقة بأزرار مش متفعّلة.

    بيشتغل على queue/*.json مباشرة — مش على .last_batch_pkg_ids.json (ملف gitignored مش موجود
    في تشغيل جديد). أي حزمة published_state فاضي ومعاها control_message_id بترجّع أزرارها،
    فالكيبورد المؤقت «⏳ جاري حفظ الحزمة...» ميفضلش معلّق للأبد.
    """
    scanned = repaired = blocked = resent = rebuilt = dropped = corrected = 0
    failed: list[str] = []
    decisions: list[dict] = []
    try:
        # المسار بيتقرأ من memory وقت النداء (مش من config وقت الاستيراد) عشان أي عزل/تغيير يشتغل.
        q_dir = Path(getattr(memory, "QUEUE_DIR", None) or QUEUE_DIR)
    except Exception:
        return {"scanned": 0, "repaired": 0, "failed": [], "reason": "no_queue_dir"}
    if not q_dir.exists():
        return {"scanned": 0, "repaired": 0, "failed": [], "reason": "queue_dir_missing"}
    for p_path in sorted(q_dir.glob("pkg_*.json")):
        scanned += 1
        try:
            pkg = load_package(p_path.stem.replace("pkg_", "", 1))
            if not isinstance(pkg, dict) or not pkg:
                continue
            if is_local_fixture_package(pkg):
                continue  # V4.71 (بند ١): حزمة اختبار محلي — ممنوع ترجع لها أزرار نشر
            if str(pkg.get("published_state") or "").strip():
                continue
            # V4.68 (بند ٦): كل الحزم غير المنشورة بتتغطى — مش آخر دفعة بس، ومش بس اللي عندها
            # control_message_id. القرار بيتاخد من preview_recovery قبل أي إرسال.
            _plan = _preview_recovery.plan_package_recovery(pkg)
            if _plan.get("action") == "blocked":
                # مقفولة نهائياً: ممنوع تتبعت لها معاينة — بنرجّع كيبورد المنع بس لو الرسالة موجودة.
                _unv_b = unverified_source_reason(pkg)
                if _unv_b and not pkg.get("publish_blocked"):
                    pkg["publish_blocked"] = True
                    pkg["publish_block_reason"] = _unv_b
                    save_package(pkg)
                _st_b = activate_package_buttons(pkg)
                blocked += 1
                decisions.append({"pkg_id": pkg.get("pkg_id"), "decision": "blocked", "reasons": _plan.get("reasons") or []})
                if _st_b == "failed":
                    failed.append(p_path.name)
                continue
            if _plan.get("action") in ("rebuild", "drop"):
                _ret = _preview_recovery.retire_package(pkg, _plan)
                if _ret.get("decision") == "rebuild":
                    rebuilt += 1
                    decisions.append({"pkg_id": _ret.get("pkg_id"), "decision": "rebuilt", "reasons": _plan.get("reasons") or []})
                else:
                    dropped += 1
                    decisions.append({"pkg_id": _ret.get("pkg_id"), "decision": "dropped", "reasons": _plan.get("reasons") or []})
                continue
            # V4.65: حزمة اقتباسها/مصدرها غير متحقق ممنوع ترجّع أزرار نشر — بنثبّت المنع
            # على الحزمة القديمة (فلاجها كان null) وبنرسم كيبورد المنع بدل النشر.
            _unv = unverified_source_reason(pkg)
            if _unv and not pkg.get("publish_blocked"):
                pkg["publish_blocked"] = True
                pkg["publish_block_reason"] = _unv
                save_package(pkg)
            if _unv:
                # مصدر/اقتباس غير متحقق: الأزرار تبقى منع بس — مش «مصلّحة» ولا معاينة جديدة.
                _st_u = activate_package_buttons(pkg)
                blocked += 1
                decisions.append({"pkg_id": pkg.get("pkg_id"), "decision": "blocked",
                                  "reasons": [f"unverified_source:{_unv}"][:1]})
                if _st_u == "failed":
                    failed.append(p_path.name)
                continue
            if _plan.get("corrections"):
                corrected += 1
                pkg["recovery_corrections"] = (_plan.get("corrections") or [])[:20]
                pkg["recovery_corrected_at"] = int(time.time())
                save_package(pkg)
            _st = activate_package_buttons(pkg)
            if not isinstance(_st, str):
                _st = "ok"   # دالة مستبدلة (اختبار/غلاف) — تعديل عادي
            if _st == "skipped_recent":
                # V4.69 (عيب ١): معاينة اتبعتت في آخر ساعة — مفيش إرسال تاني ولا فشل.
                decisions.append({"pkg_id": pkg.get("pkg_id"), "decision": "skipped_recent"})
                repaired += 1
                continue
            if _st == "resent":
                resent += 1
                decisions.append({"pkg_id": pkg.get("pkg_id"), "decision": "resent",
                                  "reasons": _plan.get("reasons") or [], "corrections": _plan.get("corrections") or []})
            elif _st in ("ok", "blocked"):
                repaired += 1
                decisions.append({"pkg_id": pkg.get("pkg_id"), "decision": "repaired",
                                  "corrections": _plan.get("corrections") or []})
            else:
                failed.append(p_path.name)
                decisions.append({"pkg_id": pkg.get("pkg_id"), "decision": "failed"})
        except Exception as exc:  # noqa: BLE001
            failed.append(p_path.name)
            log_warning("main", f"repair_buttons({p_path.name})", exc)
    _summary = _preview_recovery.summarize(decisions)
    if repaired or failed or resent or rebuilt or dropped:
        append_audit_log({
            "action": "publish_buttons_repaired",
            "scanned": scanned,
            "repaired": repaired,
            "resent": resent,
            "rebuilt": rebuilt,
            "dropped": dropped,
            "corrected": corrected,
            "blocked": blocked,
            "failed": failed[:10],
            "chat_id": chat_id,
        })
    return {"scanned": scanned, "repaired": repaired, "resent": resent, "rebuilt": rebuilt,
            "dropped": dropped, "corrected": corrected, "blocked": blocked, "skipped_recent": 0,
            "failed": failed, "summary": _summary, "decisions": decisions, "reason": "ok"}


def _reactivate_batch_buttons(chat_id: str = "") -> int:
    """
    V4.58 (بند 3): بعد الاستئناف، أزرار النشر بترجع تلقائياً لكل حزم آخر دفعة اللي لسه مستنية الموافقة.
    (قبل كده: قاطع التوقف كان بيشيل الأزرار، والاستئناف ماكانش بيرجّعها، فالحزم تقعد معلّقة بلا زرار.)
    """
    activated = 0
    for pid in [p for p in load_batch_pkg_ids() if p]:
        try:
            pkg = load_package(pid)
            if not pkg:
                continue
            if str(pkg.get("published_state") or "").strip():
                continue  # اتنشرت خلاص — مفيش داعي نرجّع أزرارها
            if not pkg.get("control_message_id"):
                continue
            activate_package_buttons(pkg)
            activated += 1
        except Exception as exc:
            log_warning("main", f"reactivate_batch_buttons({pid})", exc)
    if activated:
        append_audit_log({"action": "publish_buttons_reactivated", "count": activated, "chat_id": chat_id})
    return activated


# ==================== V4.78 (بند ٢٢): وضع الأونلاين الجاف ====================
# local_test العادي بيشغّل fixture محلي ومبيدخلش أي مزوّد، فمكانش فيه طريق نقيس بيه زمن المزوّدين
# الحقيقي. الوضع ده بيعمل توليد حقيقي (مزوّدين + TTS + رندر + QA) وبيمنع كل أثر جانبي من بابه.
ONLINE_DRYRUN_ACTIVE: bool = False
ONLINE_DRYRUN_REFUSALS: list[str] = []


class OnlineDryRunRefused(RuntimeError):
    """محاولة أثر جانبي (نشر/رسالة/رفع/كتابة حالة) جوه وضع الأونلاين الجاف."""


def _online_dryrun_blocked(name: str, *, ret=None, raise_it: bool = False):
    """بديل بيرفض الأثر الجانبي ويسجّله بدل ما ينفّذه."""
    def _stub(*_a, **_k):
        ONLINE_DRYRUN_REFUSALS.append(name)
        print(f"ONLINE_DRYRUN_REFUSED: {name}", flush=True)
        if raise_it:
            raise OnlineDryRunRefused(
                f"{name} ممنوع في وضع الأونلاين الجاف — الوضع ده بيولّد ويعرض بس، مش بينشر ولا بيبعت ولا بيرفع."
            )
        return dict(ret) if isinstance(ret, dict) else ret
    return _stub


def install_online_dryrun_guards() -> list[str]:
    """بيقفل كل باب أثر جانبي في العملية الحالية: تليجرام، نشر، رفع (درايف/ريلز)، وكتابة حالة.

    بيشتغل على مستوى الموديول نفسه، فأي مسار بينادي `notify` أو `execute_publish_package`
    أو `upload_master_*` بيقابل الرفض حتى لو شرط `isolated_local` اتفوّت بالغلط.
    """
    import core.publisher as _pub
    import core.storage as _st
    import core.telegram_ui as _tg

    me = sys.modules[__name__]
    # V4.78 (بند ٩١): في وضع الأونلاين الجاف التنبيه المرفوض بيتسجل ويتخطى — الرد "ok" عشان
    # المستدعي ما يعتبرهوش فشل ويوقّع الرن بـexit 1 (اللي كان بيفجّر alert_failure كمان).
    tg_refuse = _online_dryrun_blocked("telegram.notify", ret={"ok": True, "refused": True, "dryrun": True})
    pub_refuse = _online_dryrun_blocked("publish.execute_publish_package", raise_it=True)
    drive_refuse = _online_dryrun_blocked("drive.upload_master_auto", ret={})
    targets = [
        (_tg, "notify", tg_refuse),
        (me, "notify", tg_refuse),
        (_tg, "tg_call", _online_dryrun_blocked("telegram.tg_call", ret={"ok": False, "refused": True})),
        (_pub, "execute_publish_package", pub_refuse),
        (me, "execute_publish_package", pub_refuse),
        (_st, "upload_master_auto", drive_refuse),
        (_st, "upload_master_to_gdrive", _online_dryrun_blocked("drive.upload_master_to_gdrive", ret="")),
        (_st, "upload_master_to_github_release", _online_dryrun_blocked("drive.upload_master_to_github_release", ret="")),
    ]
    guarded: list[str] = []
    for mod, attr, stub in targets:
        setattr(mod, attr, stub)
        guarded.append(attr)
    return guarded


def assert_online_dryrun_isolation(*, local_run_dir=None, isolated_local: bool = False,
                                   auto_publish: bool = False, dry_run: bool = False) -> dict:
    """فحص fail-closed: لو أي باب أثر جانبي مفتوح، التشغيلة بتفشل قبل أي شغل."""
    problems: list[str] = []
    if not isolated_local:
        problems.append("المسار مش معزول (isolated_local=False)")
    if not dry_run:
        problems.append("dry_run مش مفعّل")
    if auto_publish:
        problems.append("auto_publish مفعّل")
    try:
        mem_dir = Path(memory.MEMORY_DIR).resolve()
        q_dir = Path(memory.QUEUE_DIR).resolve()
    except Exception as exc:  # noqa: BLE001
        problems.append(f"تعذر قراءة مسارات الحالة: {exc}")
        mem_dir = q_dir = None
    if local_run_dir is not None and mem_dir is not None:
        run_root = Path(local_run_dir).resolve()
        for label, d in (("memory", mem_dir), ("queue", q_dir)):
            try:
                d.relative_to(run_root)
            except ValueError:
                problems.append(f"مسار {label} بره مجلد التشغيلة: {d}")
    if problems:
        raise OnlineDryRunRefused("وضع الأونلاين الجاف مش معزول:\n• " + "\n• ".join(problems))
    return {"memory_dir": str(mem_dir), "queue_dir": str(q_dir)}


def format_online_dryrun_report(pkg: dict, build_report: dict, wall_s: float) -> str:
    """تقرير بناء مختصر في اللوج: مشاهد، كويري كل مشهد، الكليبات، المدد، بوابة الجودة، الزمن الكلي."""
    pkg = pkg or {}
    build_report = build_report or {}
    scenes = [sc for sc in (build_report.get("scenes") or []) if isinstance(sc, dict)]
    lines = ["ONLINE_DRYRUN_BUILD_REPORT:"]
    lines.append(f"  pkg={pkg.get('pkg_id', '')} format={pkg.get('format', '')} "
                 f"theme={pkg.get('theme', '')} wall={round(float(wall_s), 1)}s")
    lines.append(f"  scenes={len(scenes)}")
    for sc in scenes:
        lines.append(
            f"  scene {sc.get('scene', '?')}: query=\"{sc.get('query', '')}\" "
            f"clip={sc.get('clip_id', '')} source={sc.get('source', '')} "
            f"kind={sc.get('media_kind', '')} dur={sc.get('video_dur_s', '')}s "
            f"audio={sc.get('trimmed_audio_dur_s', '')}s"
        )
    clip_ids = build_report.get("clip_ids") or []
    lines.append(f"  clip_ids={len(clip_ids)}")
    lines.append(f"  duration={build_report.get('duration_s')}s "
                 f"voice={build_report.get('voice_name', '')} "
                 f"provider={build_report.get('voice_provider', '')}")
    checks = build_report.get("checks") or {}
    failed = [k for k, v in checks.items() if not v]
    lines.append(f"  qa={'pass' if not failed else 'fail'} "
                 f"failed_checks={failed} checks_total={len(checks)}")
    try:
        lines.append("  qa_metrics=" + json.dumps(build_report.get("qa_metrics") or {}, ensure_ascii=False))
    except Exception:  # noqa: BLE001
        lines.append("  qa_metrics=<unserializable>")
    lines.append(f"  side_effects_refused={ONLINE_DRYRUN_REFUSALS}")
    return "\n".join(lines)


def _release_library_item_if_unpublished(reason: str) -> None:
    """V4.91 (بند ٢٣٥): ترجيع عنصر المكتبة لو الحزمة فشلت قبل النشر.

    `take_next` بيحرق العنصر وقت الاختيار؛ فشل واحد بعد كده كان بيخسره نهائيًا
    (تشغيل واحد حرق ٩ عناصر). العنصر مينفعش يتحرق إلا لو الحزمة اتنشرت.
    """
    try:
        from core import brain as _br
        item_id = str((getattr(_br, "_LIB_FALLBACK_MARK", {}) or {}).get("id") or "")
        # V4.92 (بند ٢٣٨): سطر دخول/خروج — كان مفيش أي أثر للدالة في اللوج فمش عارفين
        # بتتنادى أصلاً ولا لأ.
        print(f"LIBRARY_RELEASE_ENTER: reason={reason} item={item_id or '-'}", flush=True)
        if not item_id:
            print("LIBRARY_RELEASE_EXIT: no_library_item", flush=True)
            return
        from core import library as _lib
        _rep = _lib.release_item(item_id, reason=reason)
        print(f"LIBRARY_RELEASE_EXIT: item={item_id} released={bool((_rep or {}).get('released'))}", flush=True)
        try:
            _br._LIB_FALLBACK_MARK.clear()
        except Exception:  # noqa: BLE001
            pass
    except Exception as _rel_exc:  # noqa: BLE001 - الترجيع مش حرج للنشر
        log_warning("main", "library_release_failed", _rel_exc)


async def main():
    parser = argparse.ArgumentParser(description=f"HekayaX | حكاية X V{APP_VERSION} — Audited Editorial Platform")
    parser.add_argument(
        "--mode",
        choices=[
            "preflight", "plan", "local_test", "generate", "activate_batch", "repair_buttons", "occasion_check", "occasion_cancel", "quarantine_unverified", "publish", "package_status", "resolve_uncertain", "resume_voice_reel", "process_voice_queue", "approve_package", "reject",
            "evolve", "archive_published", "sync_analytics", "check_tokens", "status_report", "smoke_test",
            "pause", "resume", "retry_pending", "reembed_history", "calibrate_thresholds", "daily_summary",
            "purge_masters", "monthly_harvest", "rephrase", "sweep_dead_packages", "deps_check",
            "resend_preview", "pending_previews",
            "model_check", "approve_version", "provider_check", "style_preview",
        ],
        required=False,
        default="",
    )
    parser.add_argument("--format", default=env_str("CONTENT_FORMAT", "reel"))
    parser.add_argument("--topic", default=env_str("TOPIC", ""))
    parser.add_argument("--theme", default=env_str("THEME", "auto"))
    parser.add_argument("--pkg-id", default=env_str("PKG_ID", ""))
    parser.add_argument("--target", default=env_str("PUBLISH_TARGET", "both"))
    parser.add_argument("--count", type=int, default=int(env_str("BATCH_COUNT", "1") or "1"))
    parser.add_argument("--scheduled-slot", default="")
    parser.add_argument("--auto-publish", action="store_true")
    parser.add_argument("--defer-buttons", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--local-out-dir", default=env_str("LOCAL_OUT_DIR", ""))
    parser.add_argument("--manual-approve", action="store_true")
    parser.add_argument("--force-providers", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--style-out-dir", default="")
    parser.add_argument("--motion", default="", choices=["", "word_by_word", "block"])
    parser.add_argument("--platform", default="", choices=["", "ig", "fb", "tg"])
    parser.add_argument("--outcome", default="", choices=["", "published", "not_published"])
    parser.add_argument("--media-id", default="")
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--alert-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--notify-summary", action="store_true")
    parser.add_argument("--part2-of", default=env_str("PART2_OF_PKG", ""))
    parser.add_argument("--idem-status", default="", metavar="PKG_ID")
    parser.add_argument("--idem-clear", default="", metavar="PKG_ID")
    parser.add_argument("--idem-audit", dest="idem_audit", action="store_true")
    parser.add_argument("--idem-migrate", dest="idem_migrate", action="store_true")
    parser.add_argument("--all-platforms", dest="all_platforms", action="store_true")
    parser.add_argument("--confirm", "--yes", dest="confirm", action="store_true")
    args = parser.parse_args()

    if getattr(args, "force_providers", False):
        # V4.78 (بند ٨٧): في مود الاختبار المحلي بنتجاهل أي علامة degraded/quota محفوظة.
        os.environ["HEKAYAX_FORCE_PROVIDERS"] = "1"
        try:
            from core import brain as _brain_force
            _brain_force.FORCE_PROVIDERS = True
        except Exception:
            pass
        print("LLM_FORCE_PROVIDERS: on (--force-providers) — كل المزوّدين هيتجربوا", flush=True)

    if not args.mode and not args.idem_status and not args.idem_clear and not args.idem_audit and not args.idem_migrate:
        parser.error("يجب تحديد --mode أو --idem-status أو --idem-clear أو --idem-audit أو --idem-migrate.")

    auto_pub = args.auto_publish or (env_str("AUTO_PUBLISH", "false").lower() == "true")
    dry_run = args.dry_run or (env_str("DRY_RUN", "false").lower() == "true")
    # V5.01 (بند ٢٦٧): حزمة واحدة في التشغيل (إلا لو الطلب الصريح عايز أكتر والتشغيل مش إنتاجي).
    count = max(1, min(3, args.count))
    if bool(getattr(_cfg_mod, "SINGLE_PACKAGE_PER_RUN", True)) and not bool(getattr(args, "local_test", False)):
        if count != 1:
            print(f"SINGLE_PACKAGE_CAPPED: requested={count} → 1 (قرار المالك: حزمة واحدة في التشغيل)", flush=True)
        count = 1
    # V4.71 (بند ٨): occasion_check وoccasion_cancel بيقروا isolated_local، وكانت متعرّفة جوّه دالة
    # التوليد بس — فكل تشغيلة occasion_check كانت بتقع بـNameError (exit 1) في جوب control_and_check.
    isolated_local = bool(dry_run or args.mode == "local_test")

    # V4.53 (بند 2): --offline (أو --mode local_test بدون --online) بيفعّل وضع الأوفلاين
    # من إعدادات المشروع نفسها قبل أي شغل، فمفيش أي مسار يقدر يعمل نداء شبكة بالغلط.
    if bool(getattr(args, "offline", False)) or (args.mode == "local_test" and not bool(getattr(args, "online", False))):
        _cfg_mod.set_offline_mode(True)

    # V4.78 (بند ٢٢): وضع الأونلاين الجاف = توليد حقيقي بمزوّدين حقيقيين، وكل الأبواب الجانبية مقفولة.
    global ONLINE_DRYRUN_ACTIVE
    ONLINE_DRYRUN_ACTIVE = bool(args.mode == "local_test" and bool(getattr(args, "online", False))
                                and not bool(getattr(args, "offline", False)))
    if ONLINE_DRYRUN_ACTIVE:
        _guarded = install_online_dryrun_guards()
        print(f"ONLINE_DRYRUN: mode=local_test providers=real isolation=on "
              f"guards={','.join(_guarded)}", flush=True)

    # V4.72 (بند ٢-التنظيف): قفل الـbacklog المعلّق (preview_sent/failed قديمة) قبل أي شغل،
    # بدل ما يفضل يعايد كل تشغيل. صامت تماماً — بيسجل تقرير واحد بس.
    if not bool(getattr(args, "offline", False)) and args.mode != "local_test":
        try:
            _bl = _lifecycle_mod.cleanup_stale_backlog()
            if _bl.get("abandoned") or _bl.get("archived") or _bl.get("marked_published"):
                print(f"STALE_BACKLOG_CLEANED: abandoned={len(_bl.get('abandoned') or [])} "
                      f"archived={len(_bl.get('archived') or [])} "
                      f"marked_published={len(_bl.get('marked_published') or [])} "
                      f"files_removed={_bl.get('files_removed', 0)}")
        except Exception as _bl_exc:  # noqa: BLE001
            print(f"STALE_BACKLOG_SKIPPED: {type(_bl_exc).__name__}: {str(_bl_exc)[:160]}")

    # V4.77 (بند ١٢): سقف طابور الإعادة + إرجاع الأفكار المرفوضة — مرة واحدة، وصامت لو مفيش حاجة.
    # (154 مدخل متراكم كان بيضرب المزوّدين المجانيين على مؤقت ويمنع التعافي.)
    if not bool(getattr(args, "offline", False)) and args.mode != "local_test":
        try:
            _trim = trim_generation_retry_queue()
            if _trim.get("changed"):
                print(f"RETRY_QUEUE_TRIMMED: before={_trim['before']} after={_trim['after']} "
                      f"removed={_trim['removed']} age={_trim['dropped_age']} "
                      f"cap={_trim['dropped_cap']} duplicate={_trim['dropped_duplicate']}")
        except Exception as _trim_exc:  # noqa: BLE001
            print(f"RETRY_QUEUE_TRIM_SKIPPED: {type(_trim_exc).__name__}: {str(_trim_exc)[:160]}")
        try:
            _ideas = restore_rejected_ideas()
            if _ideas.get("changed"):
                print(f"IDEA_REJECTIONS_CLEARED: count={_ideas['cleared']}")
        except Exception as _ideas_exc:  # noqa: BLE001
            print(f"IDEA_REJECTIONS_CLEAR_SKIPPED: {type(_ideas_exc).__name__}: {str(_ideas_exc)[:160]}")
        # V4.78 (بند ١٥٦): مين ضغط الزرار في تليجرام — في اللوج وفي الـaudit.
        _actor_id = os.environ.get("ACTOR_ID", "").strip()
        if _actor_id:
            _actor_user = os.environ.get("ACTOR_USERNAME", "").strip()
            print(f"TRIGGER_ACTOR: id={_actor_id} username={_actor_user or '-'} mode={args.mode}",
                  flush=True)
            try:
                append_audit_log({"action": "trigger_actor", "actor_id": _actor_id,
                                  "actor_username": _actor_user, "mode": args.mode})
            except Exception as _actor_exc:  # noqa: BLE001
                log_warning("main", "trigger_actor_audit_failed", _actor_exc)
        # V4.78 (بند ١٥١): تصحيح سجل النشر — أي «منشورة» بلا معرّف منصة ترجع pending وتتعاد.
        # بيشتغل في وضع التوليد بس (بداية التشغيل) — مش في أوضاع الفحص/النشر اللي بتقرا السجل.
        try:
            # بيتشغّل في الإنتاج بس (الوركفلو بيحط REPAIR_UNCONFIRMED_PUBLISHED=1) وفي وضع التوليد —
            # عشان أوضاع الفحص/النشر والاختبارات ماتلمسش السجل.
            _repair_on = os.environ.get("REPAIR_UNCONFIRMED_PUBLISHED", "").strip().lower()
            if args.mode != "generate" or _repair_on not in ("1", "true", "yes", "on"):
                raise StopIteration
            _rep = repair_unconfirmed_published()
            if _rep.get("repaired"):
                print(f"PUBLISHED_UNCONFIRMED_REPAIRED: n={_rep['repaired']} "
                      f"ids={','.join(_rep['ids'])}")
            # V4.78 (بند ١٧٣): بعد التصحيح بنحاول نجيب المعرّفات الناقصة من الدفتر المحلي
            # أو من آخر بوستات الصفحة/الحساب — عشان التحليلات ماتفضلش صفر للأبد.
            try:
                from core.publish_ids import repair_missing_ids as _repair_ids
                _id_rep = _repair_ids()
                if _id_rep.get("fixed") or _id_rep.get("recovered_from_journal"):
                    print(f"NEEDS_ID_REPAIR_RUN: fixed={len(_id_rep.get('fixed') or [])} "
                          f"journal={_id_rep.get('recovered_from_journal', 0)} open={_id_rep.get('open', 0)}")
            except Exception as _idr_exc:  # noqa: BLE001
                print(f"NEEDS_ID_REPAIR_SKIPPED: {type(_idr_exc).__name__}: {str(_idr_exc)[:160]}")
        except StopIteration:
            pass
        except Exception as _rep_exc:  # noqa: BLE001
            print(f"PUBLISHED_REPAIR_SKIPPED: {type(_rep_exc).__name__}: {str(_rep_exc)[:160]}")

    # V4.71 (بند ١): ترميج — أي حزمة اختبار محلي اتسرّبت للطابور الحقيقي بتتمسح قبل أي وضع تشغيل.
    if not bool(getattr(args, "offline", False)) and args.mode != "local_test":
        try:
            _purged = purge_local_fixture_packages()
            if _purged.get("removed"):
                print(f"LOCAL_FIXTURE_PURGED: count={len(_purged['removed'])} ids={','.join(_purged['removed'][:10])}")
        except Exception as _purge_exc:  # noqa: BLE001
            print(f"LOCAL_FIXTURE_PURGE_SKIPPED: {type(_purge_exc).__name__}: {str(_purge_exc)[:160]}")

    try:
        if args.idem_audit:
            known_ids = collect_local_known_pkg_ids([args.pkg_id] if args.pkg_id else None)
            aud_res = idem_audit(known_ids)
            inv_cnt = int(aud_res.get("invalid_count") or len(aud_res.get("invalid_entries") or []))
            scanned_cnt = int(aud_res.get("total_scanned") or 0)
            print(f"IDEM_AUDIT_SUMMARY: scanned={scanned_cnt} invalid_count={inv_cnt}")
            print("IDEM_AUDIT:", json.dumps(aud_res, ensure_ascii=False))
            if not aud_res.get("ok") or inv_cnt > 0:
                raise SystemExit(2)
            return

        if args.idem_migrate:
            if not args.confirm:
                print(
                    "IDEM_MIGRATE_CONFIRM_REQUIRED: مطلوب تأكيد صريح قبل تحويل مفاتيح Idempotency ذات المعرّفات النصية/غير الرقمية إلى uncertain "
                    "(أضف --confirm)."
                )
                raise SystemExit(2)
            known_ids = collect_local_known_pkg_ids([args.pkg_id] if args.pkg_id else None)
            mig_res = idem_migrate(known_ids)
            append_audit_log({
                "action": "idem_manual_migrate",
                "ok": bool(mig_res.get("ok")),
                "migrated_count": int(mig_res.get("migrated_count") or 0),
                "migrated_entries": mig_res.get("migrated_entries") or [],
            })
            print("IDEM_MIGRATED:", json.dumps(mig_res, ensure_ascii=False))
            if not mig_res.get("ok"):
                raise SystemExit(2)
            return

        if args.idem_status:
            st_res = idem_get(args.idem_status, platform=args.platform)
            print("IDEM_STATUS:", json.dumps(st_res, ensure_ascii=False))
            if not st_res.get("ok"):
                raise SystemExit(2)
            return

        if args.idem_clear:
            if not args.platform and not args.all_platforms:
                print(
                    f"IDEM_CLEAR_PLATFORM_REQUIRED: يجب تحديد --platform (fb|ig|tg) عند استخدام --idem-clear للحزمة #{args.idem_clear}، "
                    f"أو استخدام الاستثناء الصريح --all-platforms --confirm."
                )
                raise SystemExit(2)
            if args.all_platforms and not args.confirm:
                print(
                    f"IDEM_CLEAR_CONFIRM_REQUIRED: الاستثناء --all-platforms للحزمة #{args.idem_clear} يتطلب --confirm صراحةً."
                )
                raise SystemExit(2)
            confirmed = bool(args.confirm or args.force)
            if not confirmed and sys.stdin and sys.stdin.isatty():
                ans = input(f"تأكيد مسح حالة idempotency للحزمة {args.idem_clear} ({args.platform})؟ اكتب نعم/yes: ").strip().lower()
                confirmed = ans in ("yes", "y", "نعم")
            if not confirmed:
                print(
                    f"IDEM_CLEAR_CONFIRM_REQUIRED: مطلوب تأكيد صريح قبل مسح حالة idempotency للحزمة #{args.idem_clear} "
                    f"(أضف --confirm أو --yes)."
                )
                raise SystemExit(2)
            target_plat = "" if args.all_platforms else args.platform
            clr_res = idem_clear(args.idem_clear, platform=target_plat)
            append_audit_log({
                "action": "idem_manual_clear",
                "pkg_id": args.idem_clear,
                "platform": target_plat or "all",
                "ok": bool(clr_res.get("ok")),
                "cleared": bool(clr_res.get("cleared")),
            })
            print("IDEM_CLEARED:", json.dumps(clr_res, ensure_ascii=False))
            if not clr_res.get("ok"):
                raise SystemExit(2)
            return

        if args.mode == "preflight":
            rep = run_preflight_checks(
                require_telegram=False,
                require_fonts=True,
                require_media=(args.format in ("reel", "episode_zero", "response_episode")),
                # V4.71: `--mode preflight` بيفحص اتصال Drive فعلياً ويقول الطريقة والإيميل
                check_gdrive=True,
            )
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            if not rep["ok"]:
                err_pf_msg = "فشل Preflight:\n• " + "\n• ".join(rep["errors"])
                print("PREFLIGHT_FAILED:", err_pf_msg)
                raise SystemExit(2)

        elif args.mode == "plan":
            rep = await run_plan_only(args.format, args.topic)
            if CHAT_ID and TELEGRAM_BOT_TOKEN:
                est = rep.get("media_request_estimate") or {}
                est_line = f"\n📡 تقدير طلبات الميديا: {est.get('estimated_fresh_requests', 0)} جديد | {est.get('estimated_cache_hits', 0)} من الكاش" if est else ""
                notify(
                    f"🗺️ خطة تجريبية قبل الرندر (Plan Mode — V{APP_VERSION}):\n"
                    f"📌 الفكرة: «{rep.get('title')}» ({rep.get('format')} / {rep.get('pillar')})\n"
                    f"📚 المصدر: {rep.get('source_reference')}\n"
                    f"🎬 المشاهد: {rep.get('scenes_count', '-')}{est_line}",
                    chat_id=CHAT_ID,
                    silent=True,
                )

        elif args.mode == "local_test":
            out_dir_p = Path(args.local_out_dir) if args.local_out_dir else None
            use_offline = (not args.online) or bool(args.offline)
            pid = await run_generate_one(
                args.format, args.topic, args.theme,
                auto_publish=False, defer_buttons=False, dry_run=True,
                local_test=True, local_out_dir=out_dir_p, offline_fixture=use_offline,
                # V4.53 (بند 2): --online هو الاستثناء الصريح الوحيد لوضع الأوفلاين في local_test.
                allow_network=bool(args.online),
            )
            print("LOCAL_TEST_PKG_ID:", pid)

        elif args.mode == "approve_version":
            # V4.70: موافقة بضغطة على النسخة الحالية (بعد تعديل الكابشن/النص) — بترجّع أزرار النشر فوراً.
            _apv = memory.approve_current_version(args.pkg_id, approved_by=f"telegram:{CHAT_ID or 'owner'}")
            try:
                activate_package_buttons(_apv)
            except Exception as _btn_exc:  # noqa: BLE001
                log_warning("main", "approve_version_buttons", _btn_exc)
            notify(
                f"✅ تم تسجيل موافقتك على النسخة الحالية للحزمة #{args.pkg_id} «{_apv.get('title', '')}».\n"
                "أزرار النشر رجعت — اضغط «نشر» متى شئت.",
                chat_id=CHAT_ID, silent=False,
            )
            print("APPROVED_CURRENT_VERSION:", args.pkg_id)

        elif args.mode == "approve_package":
            approved_pkg = record_explicit_manual_approval(args.pkg_id, approved_by=f"cli:{CHAT_ID or 'owner'}")
            print("MANUAL_APPROVED:", approved_pkg["pkg_id"], approved_pkg["content_version_hash"])

        elif args.mode == "generate":
            cairo_now = now_cairo()
            active_slot_cfg = None
            resolved_slot_name = args.scheduled_slot
            if args.scheduled_slot == "daily_auto":
                # V5.28 (بند ٣٤٣): فتحات النهاردة اللي عدّت ولسه مااتعملتش — بتتطبع كطابور تعويض
                # عشان التشغيل الجاي يعرف يعوّضها بدل ما تضيع في صمت.
                try:
                    _missed = missed_slots_today(cairo_now)
                    if _missed:
                        _names = ",".join(str(c.get("slot")) for c in _missed)
                        print(f"SLOT_COMPENSATION_QUEUE: n={len(_missed)} slots={_names}", flush=True)
                        append_audit_log({"action": "slot_compensation_queue",
                                          "date": cairo_now.date().isoformat(),
                                          "slots": [str(c.get("slot")) for c in _missed]})
                except Exception as _ms_exc:  # noqa: BLE001
                    log_warning("main", "missed_slots_today", _ms_exc)
                active_slot_cfg, slot_reason = resolve_active_daily_slot(cairo_now)
                if active_slot_cfg is None:
                    print(f"Daily 8-slot scheduler skipped cleanly ({slot_reason}, Cairo={cairo_now.strftime('%Y-%m-%d %H:%M')}).")
                    return
                if "grace" in str(slot_reason):
                    print(f"SLOT_GRACE_WINDOW: slot={active_slot_cfg['slot']} {slot_reason} "
                          f"cairo={cairo_now.strftime('%H:%M')}", flush=True)
                resolved_slot_name = active_slot_cfg["slot"]
            elif args.scheduled_slot:
                should_run, reason = should_run_scheduled_slot(args.scheduled_slot, cairo_now)
                if not should_run:
                    print(f"Scheduled slot '{args.scheduled_slot}' skipped cleanly ({reason}, Cairo={cairo_now.strftime('%Y-%m-%d %H:%M')}).")
                    return

            # V4.49 (بند 2): «حصاد الشهر» تقرير على تليجرام (مش منشور) + تنبيه أجزاء السلسلة المتأخرة.
            if not dry_run:
                maybe_send_monthly_harvest(CHAT_ID)
                send_series_overdue_alerts(CHAT_ID)

            resolved_topic = args.topic
            if args.part2_of and not resolved_topic:
                resolved_topic = resolve_part2_topic(args.part2_of)

            # V4.62 (بند 1): فحص الصحة الحقيقي قبل أي توليد — ده اللي كان هيكشف سلسلة المزوّدين الفاضية.
            if not dry_run and os.environ.get("GITHUB_ACTIONS", "").lower() == "true":
                try:
                    _health = run_health_preflight()
                    if not _health.get("ok"):
                        # V5.28 (بند ٣٥٧): كان بيطبع تحذير ويكمّل — فالحزمة تتحرق في المكتبة
                        # أو تفشل بلا سبب واضح. دلوقتي بنقول للمالك بالاسم وبنوقف التوليد
                        # في التشغيل ده بدل ما نحرق حصة وحزمة على بيئة ناقصة.
                        _verdict, _probs = health_preflight_verdict(_health)
                        if _verdict != "block":
                            print(f"HEALTH_PREFLIGHT_WARN: {_probs} — التوليد بيكمّل", flush=True)
                            try:
                                notify(f"⚠️ فحص الصحة فيه ملاحظات (مش موقفة للتوليد):\n• {_probs}",
                                       chat_id=CHAT_ID, silent=True)
                            except Exception:  # noqa: BLE001
                                pass
                            raise _HealthWarnOnly()
                        print(f"HEALTH_PREFLIGHT_BLOCK: {_probs}", flush=True)
                        try:
                            append_audit_log({"action": "health_preflight_block",
                                              "problems": (_health.get('problems') or [])[:8]})
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            notify(f"⛔ التوليد اتوقف قبل ما يبدأ: فحص الصحة فشل.\n• {_probs}\n"
                                   "صلّح المفاتيح/الإعدادات وأعد التشغيل — مفيش حزمة اتحرقت.",
                                   chat_id=CHAT_ID, silent=False)
                        except Exception as _nfh_exc:  # noqa: BLE001
                            log_warning("main", "notify(health_preflight_block)", _nfh_exc)
                        raise SystemExit(3)
                except _HealthWarnOnly:
                    pass
                except SystemExit:
                    raise
                except Exception as health_exc:  # noqa: BLE001
                    log_warning("main", "health_preflight_failed", health_exc)

            generated_ids: list[str] = await _run_generate_batch(
                count,
                content_format=args.format,
                topic=resolved_topic,
                theme_pref=args.theme,
                auto_publish=auto_pub,
                defer_buttons=args.defer_buttons,
                dry_run=dry_run,
                is_scheduled=(args.scheduled or bool(args.scheduled_slot)),
                scheduled_slot_name=resolved_slot_name,
                active_slot_cfg=active_slot_cfg,
                local_out_dir=args.local_out_dir,
            )

            # V4.62: بعد الدفعة بنجرّب الحزم اللي فشلت من طابور الإعادة (5د → 15د → 30د).
            try:
                _recovered = await _drain_generation_retries(
                    content_format=args.format, theme_pref=args.theme, auto_publish=auto_pub,
                    defer_buttons=args.defer_buttons, dry_run=dry_run,
                    is_scheduled=(args.scheduled or bool(args.scheduled_slot)),
                    scheduled_slot_name=resolved_slot_name, active_slot_cfg=active_slot_cfg,
                    local_out_dir=args.local_out_dir,
                )
                if _recovered:
                    generated_ids = list(generated_ids) + list(_recovered)
                    _RUN_BATCH_STATS["succeeded"] = int(_RUN_BATCH_STATS.get("succeeded") or 0) + len(_recovered)
            except Exception as drain_exc:  # noqa: BLE001
                log_warning("main", "generation_retry_drain_failed", drain_exc)

            if generated_ids and not dry_run:
                record_batch_pkg_ids(generated_ids)
                if resolved_slot_name:
                    mark_scheduled_slot_done(resolved_slot_name, cairo_now.date().isoformat())
            _raise_if_unexpected_package_exceptions()

        elif args.mode == "occasion_check":
            # V4.65: فحص نص الليل (00:00) وبعد المغرب — يقرأ إعلان دار الإفتاء عن بكرة،
            # يثبّت المناسبة أو يلغيها، فالصبح يكون جاهز. مفيش إعلان واضح = مفيش نشر على شك.
            from core import occasions as _occ

            _ann_raw = env_str("OCCASION_ANNOUNCEMENTS", "").strip()
            _ann = {}
            if _ann_raw:
                try:
                    _ann = json.loads(_ann_raw)
                except Exception:
                    _ann = {}
            # V5.29 (بند ٥٠٤): الكرون كل ساعة ⇒ نفس (اليوم القاهري + النافذة) مايتفحصش مرتين.
            from core import daily_once as _once
            _win_now = _occ.check_window()
            _go, _why = (False, "outside_window") if not _win_now else _once.once_per_day(
                "occasion_check", window=_win_now)
            if not _go:
                print(f"OCCASION_CHECK_SKIPPED: {_why} window={_win_now or '-'} "
                      f"day={_once.cairo_today()}", flush=True)
                _rep = {"window": _win_now, "action": _why, "confirmed": False}
            else:
                _rep = _occ.apply_check(announcements=_ann)
            print("OCCASION_CHECK:", json.dumps(_rep, ensure_ascii=False))
            append_audit_log({"action": "occasion_check", **_rep})
            # V4.65: المصدر واحد (أم القرى). المغرب = رسالة واحدة فيها يوم بكرة وزرار إلغاء.
            # نص الليل = تثبيت صامت، ومبيتكلمش إلا لو إجابة التقويم اتغيّرت بين الفحصين.
            _win = str(_rep.get("window") or "")
            _action = str(_rep.get("action") or "")
            _occ_key = str(_rep.get("occasion") or "")
            _occ_date = str(_rep.get("date") or "")
            _hijri = str(_rep.get("hijri") or "")
            if not isolated_local and _occ_date:
                if _action == "confirmed":
                    _changed = _occ.calendar_changed(_occ_date, _hijri)
                    if _win == "maghrib":
                        _occ.record_calendar_snapshot(_occ_date, _hijri, _occ_key)
                        notify(
                            f"🌙 بكرة «{_occ_key}» ({_occ_date}) — الشغل جاهز والتقويم مؤكّد "
                            f"(أم القرى {_hijri}).\nلو دار الإفتاء قالت غير كده اضغط الإلغاء.",
                            chat_id=CHAT_ID, silent=False,
                            reply_markup={"inline_keyboard": [[{
                                "text": "❌ إلغاء مناسبة بكرة",
                                "callback_data": f"occ_cancel:{_occ_date}",
                            }]]},
                        )
                    elif _win == "midnight" and _changed:
                        notify(
                            f"⚠️ تقويم أم القرى اتغيّر بين المغرب ونص الليل: بكرة «{_occ_key}» "
                            f"({_occ_date}) بقى {_hijri}. راجع قبل ما ينشر.",
                            chat_id=CHAT_ID, silent=False,
                        )
                elif _action == "cancelled":
                    if _win == "maghrib":
                        _occ.record_calendar_snapshot(_occ_date, _hijri, _occ_key)
                    notify(
                        f"⚠️ تقويم أم القرى بيقول بكرة «{_occ_key}» ({_occ_date}) مش يوم المناسبة "
                        f"(التقويم: {_hijri or 'غير متاح'}) — مفيش نشر عليها.",
                        chat_id=CHAT_ID, silent=False,
                    )
                elif _action == "unverified":
                    notify(
                        f"❓ فحص المناسبات ({_win or 'يدوي'}): بكرة «{_occ_key}» ({_occ_date}) "
                        f"بس تقويم أم القرى مش راجع إجابة مفهومة ({_rep.get('reason') or 'غير معروف'}) — "
                        "مفيش نشر على المناسبة لحد ما يتأكد.",
                        chat_id=CHAT_ID, silent=False,
                    )

        elif args.mode == "occasion_cancel":
            # V4.65: زرار «إلغاء مناسبة بكرة» في رسالة فحص المغرب.
            from core import occasions as _occ

            _occ_date = env_str("OCC_DATE", "").strip()
            _occ_key = env_str("OCC_KEY", "").strip()
            if not _occ_date:
                notify("⚠️ إلغاء المناسبة وصل من غير تاريخ — مفيش حاجة اتلغت.", chat_id=CHAT_ID, silent=False)
            else:
                _res = _occ.cancel_occasion(_occ_date, _occ_key)
                print("OCCASION_CANCEL:", json.dumps(_res, ensure_ascii=False))
                append_audit_log({"action": "occasion_cancel", **_res})
                if _res.get("cancelled") and not isolated_local:
                    notify(
                        f"✅ اتلغت مناسبة {_occ_date} يدوياً — مفيش نشر عليها النهاردة.",
                        chat_id=CHAT_ID, silent=False,
                    )

        elif args.mode == "style_preview":
            # V4.78 (بند ١٦٢): ٣ فريمات PNG من ستايل النص (غامق/فاتح/فيه رقم) للمراجعة بالعين.
            import importlib.util as _ilu
            _sp_path = Path(__file__).resolve().parent / "scripts" / "style_preview.py"
            _spec = _ilu.spec_from_file_location("style_preview_mod", _sp_path)
            _sp = _ilu.module_from_spec(_spec)
            _spec.loader.exec_module(_sp)
            _frames = _sp.render_previews(
                Path(getattr(args, "style_out_dir", "") or "/downloads/style_preview"),
                motion_mode=(getattr(args, "motion", "") or None))
            print(f"STYLE_PREVIEW_DONE: frames={len(_frames)}")

        elif args.mode == "repair_buttons":
            # V4.63 (إصلاح ٥): إصلاح الأزرار المعلّقة من غير الاعتماد على .last_batch_pkg_ids.json.
            _rb = _repair_stuck_buttons(CHAT_ID)
            print(f"REPAIR_BUTTONS: scanned={_rb['scanned']} repaired={_rb['repaired']} failed={len(_rb['failed'])}")

        elif args.mode == "quarantine_unverified":
            # V4.65: تعليم الحزم القديمة اللي اقتباسها/مصدرها غير متحقق (صامت — مفيش رسالة).
            _q = _quarantine_unverified_packages(CHAT_ID)
            print(f"QUARANTINE_UNVERIFIED: scanned={_q['scanned']} quarantined={_q['quarantined']} "
                  f"failed={len(_q['failed'])}")

        elif args.mode == "activate_batch":
            ids = [args.pkg_id] if args.pkg_id else load_batch_pkg_ids()
            for pid in ids:
                if pid:
                    activate_package_buttons(load_package(pid))

        elif args.mode == "publish":
            # V5.16 (بند ٣٠٨): النشر (IG/FB/Telegram + تأكيدات) كان بلا توقيت في اللوج.
            _t_publish = time.monotonic()
            pub_outcome = execute_publish_package(
                pkg_id=args.pkg_id,
                target=args.target,
                override_caption=env_str("OVERRIDE_CAPTION", ""),
                chat_id=CHAT_ID,
                message_id=MESSAGE_ID,
                already_published=env_str("ALREADY_PUBLISHED", ""),
                dry_run=dry_run,
                is_auto=False,
                manual_approved=bool(args.manual_approve or env_str("MANUAL_APPROVE", "false").lower() == "true"),
                propagate_tg_exception=True,
            )
            print(f"STAGE_TIME: name=publish elapsed={round(time.monotonic() - _t_publish, 1)}s "
                  f"outcome={str(pub_outcome or 'no_publish_outcome')}", flush=True)
            eff_outcome = str(pub_outcome or "no_publish_outcome")
            if eff_outcome == "capped" and get_last_daily_limit_detail().get("blocked_by_clock_guard"):
                eff_outcome = "clock_guard_blocked"
            print("PUBLISH_OUTCOME:", eff_outcome)
            gh_out_p = os.environ.get("GITHUB_OUTPUT", "").strip()
            if gh_out_p:
                with open(gh_out_p, "a", encoding="utf-8") as gh_fh:
                    gh_fh.write(f"outcome={eff_outcome}\n")
            non_fault_outcomes = {
                "published",
                "skipped_idempotent",
                "paused",
                "blocked",
                "deferred_same_voice",
                "capped",
                "in_progress",
                "dry_run",
                "skipped_outside_local_slot",
            }
            if not dry_run and eff_outcome not in non_fault_outcomes:
                raise SystemExit(2)

        elif args.mode == "reject":
            info = reject_and_delete_package(args.pkg_id)
            # V5.28 (بند ٣٨١): الحزمة المرفوضة مايتسابش ماسترها على Releases (ريبو عام).
            if not info.get("already_published"):
                try:
                    from core import storage as _st_rej
                    _st_rej.purge_github_master_asset_for(str(args.pkg_id), reason="rejected")
                except Exception as _rej_exc:  # noqa: BLE001
                    print(f"GITHUB_MASTER_PURGE_FAILED: pkg={args.pkg_id} {type(_rej_exc).__name__}", flush=True)
            if info.get("already_published"):
                notify(
                    f"⚠️ لا يمكن رفض أو حذف الحزمة #{args.pkg_id} («{info.get('title', '')}») لأنها نُشرت بالفعل.",
                    chat_id=CHAT_ID,
                    silent=False,
                )
            elif info.get("rolled_back_episode"):
                notify(
                    f"🗑️ تم حذف المعاينة واسترجاع رقم الحلقة ({info['rolled_back_episode']:02d}) تلقائياً.",
                    chat_id=CHAT_ID,
                    silent=True,
                )

        elif args.mode == "rephrase":
            rep_rp = await rephrase_package(args.pkg_id, defer_buttons=args.defer_buttons, chat_id=CHAT_ID)
            print("REPHRASE_RESULT:", json.dumps(rep_rp, ensure_ascii=False))
            if not rep_rp.get("ok"):
                raise SystemExit(2)

        elif args.mode == "sweep_dead_packages":
            # V4.55 (بند 4): أي حزمة بدأت وماخلصتش لازم يطلع لها تنبيه — بيتنادى من خطوة if: always().
            rep_sw = sweep_dead_packages_lifecycle(chat_id=CHAT_ID)
            print("SWEEP_RESULT:", json.dumps({k: v for k, v in rep_sw.items() if k != "alerted"}, ensure_ascii=False))
            # V4.67 (بند ٥): سطر صريح بيفرّق بين «مفيش حزم معلقة» و«فيه حزم اتنبهت».
            if int(rep_sw.get("count") or 0) == 0:
                print("SWEEP_CLEAN: مفيش أي حزمة معلقة — مفيش تنبيه.")
            else:
                print(f"SWEEP_ALERTED: {int(rep_sw.get('count') or 0)} حزمة معلقة اتنبه عنها.")
            for e in rep_sw.get("alerted") or []:
                print(f"  - dead pkg #{e.get('pkg_id')} ({e.get('fmt')}) started {e.get('started_at_cairo')}")

        elif args.mode == "evolve":
            run_weekly_evolution(chat_id=CHAT_ID)
            arch_res = archive_old_published_history()
            if arch_res.get("archived"):
                print("ARCHIVE_PUBLISHED:", json.dumps(arch_res, ensure_ascii=False))

        elif args.mode == "archive_published":
            arch_res = archive_old_published_history()
            print("ARCHIVE_PUBLISHED:", json.dumps(arch_res, ensure_ascii=False))

        elif args.mode == "sync_analytics":
            sync_post_and_account_analytics(chat_id=CHAT_ID, check_viral=True, notify_summary=args.notify_summary)

        elif args.mode == "deps_check":
            # V4.62 (بند 11): فحص أسبوعي للاعتماديات — إصدارات أحدث أو حزم مسحوبة من PyPI.
            sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
            import check_dependencies as _deps  # type: ignore
            _rep = _deps.build_report(Path(__file__).resolve().parent / "requirements.txt")
            _txt = _deps.format_report(_rep)
            print(_txt)
            append_audit_log({"action": "deps_check", "ok": bool(_rep["ok"]),
                              "outdated": [r["name"] for r in _rep.get("outdated") or []],
                              "yanked": [r["name"] for r in _rep.get("yanked") or []]})
            if not _rep["ok"]:
                notify(_txt, chat_id=CHAT_ID, silent=False)

        elif args.mode == "model_check":
            # V4.63 (بند ١٠): فحص الموديلات كل يومين — ممنوع انتقال لموديل بفلوس، وممنوع أي انتقال
            # قبل نداء عربي حقيقي، ورسالة واحدة بس لعبدالله لو فيه تغيير.
            from core import model_health as _mh
            _rep = _mh.run_model_health_check(force=bool(getattr(args, "force", False)))
            print(_mh.format_report(_rep))
            if _rep.get("ran") and _rep.get("notify_text"):
                notify(_rep["notify_text"], chat_id=CHAT_ID, silent=False)

        elif args.mode == "provider_check":
            # V4.78 (بند ١١٩): تقرير مزوّدين حقيقي — ميفشلش الـjob ومابيلمسش state ولا بيبعت تيليجرام.
            from core import provider_check as _pc
            _rep = _pc.run_provider_check()
            print(json.dumps(_rep, ensure_ascii=False, indent=2))

        elif args.mode == "check_tokens":
            check_system_health(chat_id=CHAT_ID, alert_only_if_warning=args.alert_only)

        elif args.mode == "package_status":
            send_package_publish_status(args.pkg_id, chat_id=CHAT_ID)

        elif args.mode == "resolve_uncertain":
            if not args.pkg_id or not args.platform or not args.outcome:
                err_msg = "❌ وضع resolve_uncertain يتطلب --pkg-id و--platform (ig|fb|tg) و--outcome (published|not_published)."
                print("RESOLVE_UNCERTAIN_ERROR:", err_msg)
                notify(err_msg, chat_id=CHAT_ID, silent=False)
                raise SystemExit(2)
            try:
                res_u = resolve_uncertain_platform_outcome(
                    args.pkg_id,
                    args.platform,
                    verified_published=(args.outcome == "published"),
                    media_id=args.media_id,
                    verified_by=f"owner:{CHAT_ID or 'cli'}",
                    chat_id=CHAT_ID,
                )
            except ValueError as val_exc:
                err_msg = f"❌ تعذر حسم النتيجة غير المؤكدة للحزمة #{args.pkg_id}: {val_exc}"
                print("RESOLVE_UNCERTAIN_ERROR:", err_msg)
                notify(err_msg, chat_id=CHAT_ID, silent=False)
                raise SystemExit(2)
            print(json.dumps(res_u, ensure_ascii=False, indent=2))

        elif args.mode == "resend_preview":
            # V4.78 (بند ٦٩): إعادة إرسال معاينة بطلب يدوي — تجاوز حاجز الساعة مرة واحدة لكل حزمة،
            # مع إثبات الإرسال من رد تليجرام نفسه.
            from core.telegram_ui import resend_package_preview, PreviewSendFailed, PreviewMediaMissing
            _rp_pid = str(args.pkg_id or "").strip()
            if not _rp_pid:
                print("RESEND_PREVIEW_ERROR: مطلوب --pkg-id", flush=True)
                raise SystemExit(2)
            _rp_pkg = load_package(_rp_pid)
            if not isinstance(_rp_pkg, dict) or not _rp_pkg:
                print(f"RESEND_PREVIEW_ERROR: الحزمة #{_rp_pid} مش موجودة", flush=True)
                raise SystemExit(2)
            _rp_state = str(_rp_pkg.get("published_state") or "").lower()
            _rp_status = str(_rp_pkg.get("status") or "").lower()
            if _rp_state in ("published", "partial") or _rp_status in ("published", "rejected", "abandoned"):
                print(f"RESEND_PREVIEW_REFUSED: pkg={_rp_pid} state={_rp_state or _rp_status} "
                      "— الحزمة منشورة/مرفوضة، مفيش معاينة تتبعت", flush=True)
                raise SystemExit(3)
            try:
                _rp_res = resend_package_preview(_rp_pkg, manual_request=True, reason="manual_request")
            except (PreviewSendFailed, PreviewMediaMissing) as _rp_exc:
                print(f"RESEND_PREVIEW_FAILED: pkg={_rp_pid} {redact_secrets(str(_rp_exc))[:240]}", flush=True)
                raise SystemExit(4)
            print("RESEND_PREVIEW_OK:", json.dumps(_rp_res, ensure_ascii=False))

        elif args.mode == "pending_previews":
            # V4.78 (بند ٧١): /pending — معاينة جديدة لكل حزمة مستنية (preview_sent)، بحد أقصى ٥ في الطلب.
            from core.telegram_ui import resend_package_preview, PreviewSendFailed, PreviewMediaMissing
            from core import memory as _mem_pp
            _pp_max = 5
            _pp_pkgs: list = []
            try:
                for _pp_path in sorted(_mem_pp.QUEUE_DIR.glob("pkg_*.json")):
                    try:
                        _pp_pkg = json.loads(_pp_path.read_text(encoding="utf-8"))
                    except Exception:  # noqa: BLE001
                        continue
                    if not isinstance(_pp_pkg, dict):
                        continue
                    _st = str(_pp_pkg.get("status") or "").lower()
                    _pub = str(_pp_pkg.get("published_state") or "").lower()
                    if _pub in ("published", "partial"):
                        continue
                    if _st and _st not in ("preview_sent", "preview", "ready"):
                        continue
                    if not _pp_pkg.get("preview_sent_at") and _st != "preview_sent":
                        continue
                    _pp_pkgs.append(_pp_pkg)
            except Exception as _pp_exc:  # noqa: BLE001
                print(f"PENDING_PREVIEWS_ERROR: {redact_secrets(str(_pp_exc))[:200]}", flush=True)
                raise SystemExit(2)
            _pp_pkgs = _pp_pkgs[:_pp_max]
            _pp_ids = [str(p.get("pkg_id") or "") for p in _pp_pkgs]
            print(f"PENDING_PREVIEWS: count={len(_pp_pkgs)} pkg_ids={_pp_ids}", flush=True)
            if not _pp_pkgs:
                notify("📭 مفيش حزم مستنية معاينة دلوقتي — كل حاجة اتبعتت أو اتنشرت.",
                       chat_id=CHAT_ID, silent=False)
                return ""
            _pp_sent, _pp_failed = [], []
            for _pp_pkg in _pp_pkgs:
                try:
                    resend_package_preview(_pp_pkg, manual_request=True, reason="pending_command")
                    _pp_sent.append(str(_pp_pkg.get("pkg_id") or ""))
                except (PreviewSendFailed, PreviewMediaMissing) as _pp_err:
                    _pp_failed.append(str(_pp_pkg.get("pkg_id") or ""))
                    print(f"PENDING_PREVIEWS_SEND_FAILED: pkg={_pp_pkg.get('pkg_id')} "
                          f"{redact_secrets(str(_pp_err))[:200]}", flush=True)
            notify(f"📨 بعتت {len(_pp_sent)} معاينة من الحزم المستنية"
                   + (f" ({len(_pp_failed)} فشلت)" if _pp_failed else "") + ": "
                   + "، ".join(f"#{x}" for x in _pp_sent), chat_id=CHAT_ID, silent=False)
            return ""

        elif args.mode == "status_report":
            send_rich_status_report(chat_id=CHAT_ID)

        elif args.mode == "smoke_test":
            await run_smoke_test()

        elif args.mode == "resume_voice_reel":
            res_v = await resume_pending_voice_reel(args.pkg_id, is_manual_resume=True, defer_buttons=args.defer_buttons, chat_id=CHAT_ID)
            print("RESUME_VOICE_REEL:", json.dumps(res_v, ensure_ascii=False))
            _raise_if_unexpected_package_exceptions()

        elif args.mode == "process_voice_queue":
            res_vq = await process_due_voice_reels(max_per_run=1, defer_buttons=args.defer_buttons, chat_id=CHAT_ID)
            print("PROCESS_VOICE_QUEUE:", json.dumps(res_vq, ensure_ascii=False))
            _raise_if_unexpected_package_exceptions()

        elif args.mode == "retry_pending":
            if dry_run:
                print("RETRY_PENDING: dry_run")
                return
            res = process_due_publish_retries(chat_id=CHAT_ID)
            print("RETRY_PENDING:", res)
            wd_res = check_publish_watchdog(chat_id=CHAT_ID)
            print("PUBLISH_WATCHDOG:", json.dumps(wd_res, ensure_ascii=False))
            for item in res:
                if item.get("status") == "publish_exception":
                    exc = TelegramChannelPublishException(item["error"])
                    exc.hekayax_notified = item["notified"]
                    record_unexpected_package_exception(item["pkg_id"], item["platform"], exc, stage="retry_pending", chat_id=CHAT_ID)
            _raise_if_unexpected_package_exceptions()

        elif args.mode == "daily_summary":
            if dry_run:
                print("DAILY_SUMMARY: dry_run")
                return
            # V5.29 (بند ٥٠٤): الكرون بقى كل ساعة والقرار هنا — مرة واحدة في اليوم القاهري.
            from core import daily_once as _once
            _go, _why = _once.once_per_day("daily_summary")
            if not _go:
                print(f"DAILY_SUMMARY_SKIPPED: {_why} day={_once.cairo_today()}", flush=True)
                return
            summ = send_daily_publish_summary(chat_id=CHAT_ID)
            maybe_send_monthly_harvest(CHAT_ID)
            send_series_overdue_alerts(CHAT_ID)
            print("DAILY_SUMMARY:", json.dumps({k: v for k, v in summ.items() if k != "message"}, ensure_ascii=False))
            print("DAILY_SUMMARY_TEXT:", summ.get("message", ""))
            wd_res = check_publish_watchdog(chat_id=CHAT_ID)
            print("PUBLISH_WATCHDOG:", json.dumps(wd_res, ensure_ascii=False))

        elif args.mode == "monthly_harvest":
            # V4.50 (بند 4): زرار البانل — تقرير الحصاد الشهري فوراً (مش منشور، ومش بيعلّم الدورة لو مش مستحقة).
            harvest_res = maybe_send_monthly_harvest(CHAT_ID, force=True)
            print("MONTHLY_HARVEST:", json.dumps(
                {k: v for k, v in harvest_res.items() if k != "summary"},
                ensure_ascii=False,
            ))
            print("MONTHLY_HARVEST_TEXT:", str((harvest_res.get("summary") or {}).get("text") or ""))

        elif args.mode == "purge_masters":
            # V4.44 (بند 4 + بند 6): سياسة الاحتفاظ بماستر الريل على درايف (أرشيف MASTER_ARCHIVE_DAYS يوم).
            # مفيش وظيفة جديدة في الـworkflow — بيتشغّل بعد الملخص اليومي في نفس الـjob.
            if dry_run:
                print("PURGE_MASTERS: dry_run")
                return
            purge_res = purge_masters()
            print("PURGE_MASTERS:", json.dumps(purge_res, ensure_ascii=False))
            if purge_res.get("deleted"):
                notify(
                    f"🧹 اتمسح {purge_res['deleted']} ماستر ريل من Google Drive بعد {purge_res['days']} يوم أرشيف"
                    f" (فشل {purge_res.get('failed', 0)}، محفوظ {purge_res.get('kept', 0)}).",
                    chat_id=CHAT_ID,
                    silent=True,
                )
            if not purge_res.get("ok"):
                print("PURGE_MASTERS_WARN:", " | ".join(purge_res.get("errors") or []))

        elif args.mode == "reembed_history":
            res = reembed_mismatched_history()
            print("REEMBED RESULT:", res)
            notify(f"🔄 إعادة توليد المتجهات ({res['model']}/{res['dim']}d): محدّث={res['reembedded']} | متوافق={res['already_ok']} | فاشل={res['failed']}", chat_id=CHAT_ID, silent=True)

        elif args.mode == "calibrate_thresholds":
            res = calibrate_semantic_thresholds_from_history(apply=False)
            print("CALIBRATION REPORT:", res)

        elif args.mode == "pause":
            set_system_paused(True, "تم الإيقاف يدوياً من لوحة تليجرام (Kill Switch).")
            notify("🛑 تم تفعيل الإيقاف الطارئ (Kill Switch). لن يُنشر أي منشور حتى تضغط «استئناف التشغيل».", chat_id=CHAT_ID)

        elif args.mode == "resume":
            import time as _time_mod
            raw_srv_ts, _raw_hdr, probe_err = fetch_raw_server_clock_utc(timeout=5.0)
            now_local_ts = float(_time_mod.time())
            clock_mismatch = False
            diff_sec = 0.0
            abs_diff_h = 0.0
            if raw_srv_ts is not None:
                diff_sec = now_local_ts - float(raw_srv_ts)
                abs_diff_h = round(abs(diff_sec) / 3600.0, 2)
                if abs(diff_sec) > HTTP_DATE_JUMP_THRESHOLD_SEC:
                    clock_mismatch = True
            else:
                log_warning("main", "resume_clock_check_unavailable", f"تعذر التحقق من HTTP Date أثناء --mode resume ({probe_err})")

            if clock_mismatch and not args.force:
                rej_msg = (
                    f"⛔ تم رفض استئناف التشغيل: ساعة النظام ما زالت مختلفة عن توقيت الخادم (HTTP Date) "
                    f"بفارق {abs_diff_h} ساعة ({int(diff_sec)}ث > ساعتين). لم يُمسح مرجع الساعة.\n"
                    f"🔧 اضبط ساعة النظام أولاً ثم أعد المحاولة، أو استخدم للاستئناف القسري:\n"
                    f"python main.py --mode resume --force"
                )
                log_warning(
                    "main",
                    "resume_clock_mismatch_rejected",
                    f"رفض --mode resume: فرق الساعة {abs_diff_h} ساعة (diff_sec={int(diff_sec)}, local={int(now_local_ts)}, server={int(raw_srv_ts)})",
                )
                print("RESUME_REJECTED_CLOCK_MISMATCH:", rej_msg)
                notify(rej_msg, chat_id=CHAT_ID, silent=False)
                raise SystemExit(2)

            if args.force:
                force_err = (
                    f"استئناف قسري (--force) لحارس الساعة: diff_hours={abs_diff_h}, diff_sec={int(diff_sec)}, "
                    f"clock_mismatch={clock_mismatch}, local={int(now_local_ts)}, server={int(raw_srv_ts) if raw_srv_ts is not None else 'unavailable'}"
                )
                append_audit_log({
                    "action": "warning",
                    "severity": "HIGH",
                    "component": "main",
                    "context": "clock_guard_force_resume",
                    "error": force_err,
                    "diff_hours": abs_diff_h,
                    "diff_sec": int(diff_sec),
                    "clock_mismatch": bool(clock_mismatch),
                })

            clear_published_corrupt_lock()
            set_system_paused(False)
            clk_res = reset_clock_guard(reason="cli_resume_forced" if args.force else "cli_resume")
            print(
                f"CLOCK_GUARD_RESET: تم تصفير مرجع الساعة المتجمّد "
                f"(anchor_removed={clk_res['anchor_removed']}, ack_hist_ts={clk_res['ack_hist_ts']}, forced={bool(args.force)})."
            )
            strategy = load_strategy()
            strategy["consecutive_transient_failures"] = {"ig": 0, "fb": 0}
            strategy["consecutive_llm_failures"] = 0
            save_strategy(strategy)
            force_note = f"\n⚠️ تحذير عالٍ: تم الاستئناف القسري (--force) رغم فارق ساعة قدره {abs_diff_h} ساعة!" if (args.force and clock_mismatch) else ""
            notify(
                f"▶️ تم استئناف تشغيل منظومة HekayaX V{APP_VERSION} بنجاح وإزالة قفل التلف وتصفير مرجع الساعة وعدادات الأمان.{force_note}",
                chat_id=CHAT_ID,
                silent=True,
            )
            # V4.58 (بند 3): أزرار النشر ترجع تلقائياً بعد الاستئناف
            reactivated_n = _reactivate_batch_buttons(CHAT_ID)
            if reactivated_n:
                notify(
                    f"🔔 رجّعت أزرار النشر لـ {reactivated_n} حزمة من آخر دفعة كانت مستنية الموافقة.",
                    chat_id=CHAT_ID,
                    silent=True,
                )

    except TelegramChannelPublishException as exc:
        record_unexpected_package_exception(args.pkg_id, exc.platform, exc, stage="publish", chat_id=CHAT_ID)
        print("PUBLISH_OUTCOME: publish_exception")
        gh_out_p = os.environ.get("GITHUB_OUTPUT", "").strip()
        if gh_out_p:
            with open(gh_out_p, "a", encoding="utf-8") as gh_fh:
                gh_fh.write("outcome=publish_exception\n")
        _raise_if_unexpected_package_exceptions()
    except Exception as exc:
        if args.mode == "publish":
            gh_out_p = os.environ.get("GITHUB_OUTPUT", "").strip()
            if gh_out_p:
                try:
                    with open(gh_out_p, "a", encoding="utf-8") as gh_fh:
                        gh_fh.write("outcome=error\n")
                except Exception:
                    pass
            print("PUBLISH_OUTCOME: error")
        notify(f"⚠️ حدث خطأ أثناء التشغيل ({args.mode}):\n{redact_secrets(str(exc))}", chat_id=CHAT_ID, silent=False)
        raise


if __name__ == "__main__":
    asyncio.run(main())
