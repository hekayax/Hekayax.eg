import statistics
import time

from core.config import (
    APP_VERSION,
    CAIRO_TZ,
    FB_PAGE_TOKEN,
    GRAPH_API_VERSION,
    HOOK_STYLES,
    HTTP_GET,
    IG_ACCESS_TOKEN,
    IG_USER_ID,
    META_RATE_LIMIT_CODES,
    PILLARS,
    RIYADH_TZ,
    now_cairo,
    now_utc,
)
from core.memory import (
    add_learned_hook,
    load_hook_bank,
    record_hook_reach,
    append_analytics_snapshot,
    load_analytics_history,
    load_published_history,
    load_real_revenue_summary,
    load_strategy,
    multiplier_source_gap,
    normalize_pillar_key,
    log_warning,
    save_analytics_history,
    save_published_history,
    save_strategy,
)
from core.telegram_ui import notify

META_PERMISSION_CODES = {10, 190, 200}



def _is_rate_limit_error(resp) -> bool:
    if resp is None:
        return False
    if resp.status_code == 429:
        return True
    try:
        err = (resp.json() or {}).get("error") or {}
        code = err.get("code")
        subcode = err.get("error_subcode")
        msg = str(err.get("message") or "").lower()
        if code in META_RATE_LIMIT_CODES or subcode in META_RATE_LIMIT_CODES:
            return True
        if "too many calls" in msg or "rate limit" in msg or "request limit reached" in msg:
            return True
    except Exception:
        pass
    return False


def _is_permission_error(resp) -> bool:
    if resp is None:
        return False
    if resp.status_code in (401, 403):
        return True
    try:
        err = (resp.json() or {}).get("error") or {}
        code = err.get("code")
        msg = str(err.get("message") or "").lower()
        if code in META_PERMISSION_CODES or "permission" in msg or "instagram_manage_insights" in msg:
            return True
    except Exception:
        pass
    return False


def _fetch_ig_account_followers(stats_ctx: dict) -> int | None:
    """يسحب عدد المتابعين الحالي من Instagram Graph API مع احتساب النداء وتتبع الأخطاء."""
    if not IG_USER_ID or not IG_ACCESS_TOKEN or stats_ctx.get("rate_limited"):
        return None
    try:
        stats_ctx["api_calls"] += 1
        r = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{IG_USER_ID}",
            params={"fields": "followers_count,media_count", "access_token": IG_ACCESS_TOKEN},
            timeout=15,
        )
        if _is_rate_limit_error(r):
            stats_ctx["rate_limited"] = True
            log_warning("evolver", "IG followers 429 rate-limited", r.text[:160])
            return None
        if _is_permission_error(r):
            stats_ctx["permission_missing"] = True
            log_warning("evolver", "IG followers permission error", r.text[:160])
            return None
        if r.ok:
            val = r.json().get("followers_count")
            if val is not None:
                return int(val)
    except Exception as exc:
        stats_ctx["network_errors"] += 1
        log_warning("evolver", "IG account followers_count", exc)
    return None


def _fetch_ig_metrics(ig_media_id: str, media_format: str = "reel", stats_ctx: dict | None = None) -> dict:
    """
    يسحب إحصائيات إنستجرام في ندائين فقط لكل منشور (بدلاً من 5):
      1. نداء أساسي لـ like_count,comments_count
      2. نداء واحد مجمّع لـ /insights بجميع المقاييس دفعة واحدة (مع fallback فردي فقط عند 400 غير مصادقة)
    ويتوقف بأدب عند HTTP 429 ويميز أخطاء الصلاحيات والشبكة بوضوح.
    """
    if not ig_media_id or not IG_ACCESS_TOKEN:
        return {}
    if stats_ctx is None:
        stats_ctx = {"api_calls": 0, "rate_limited": False, "permission_missing": False, "network_errors": 0}
    if stats_ctx.get("rate_limited"):
        return {}

    metrics = {"views": 0, "reach": 0, "saved": 0, "shares": 0, "comments": 0, "likes": 0}
    basic_ok = False
    ins_ok = False

    # 1. النداء الأساسي
    try:
        stats_ctx["api_calls"] += 1
        r_basic = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_media_id}",
            params={"fields": "like_count,comments_count", "access_token": IG_ACCESS_TOKEN},
            timeout=15,
        )
        if _is_rate_limit_error(r_basic):
            stats_ctx["rate_limited"] = True
            log_warning("evolver", f"IG basic throttled ({ig_media_id})", r_basic.text[:160])
            return {}
        if _is_permission_error(r_basic):
            stats_ctx["permission_missing"] = True
        elif r_basic.ok:
            basic_ok = True
            bd = r_basic.json()
            metrics["likes"] = int(bd.get("like_count") or 0)
            metrics["comments"] = int(bd.get("comments_count") or 0)
    except Exception as exc:
        stats_ctx["network_errors"] += 1
        log_warning("evolver", f"IG basic ({ig_media_id})", exc)
        return {}

    if stats_ctx.get("rate_limited"):
        return metrics

    # 2. نداء واحد مجمّع لـ /insights (يوفّر 60% من نداءات API!)
    metric_names = ["reach", "saved", "shares"] if media_format == "carousel" else ["views", "reach", "saved", "shares"]
    batched_param = ",".join(metric_names)
    try:
        stats_ctx["api_calls"] += 1
        r_ins = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_media_id}/insights",
            params={"metric": batched_param, "access_token": IG_ACCESS_TOKEN},
            timeout=15,
        )
        if _is_rate_limit_error(r_ins):
            stats_ctx["rate_limited"] = True
            log_warning("evolver", f"IG insights throttled ({ig_media_id})", r_ins.text[:160])
            return {}
        if _is_permission_error(r_ins):
            stats_ctx["permission_missing"] = True
            log_warning("evolver", f"IG insights permission missing ({ig_media_id})", r_ins.text[:160])
            return {}
        if r_ins.ok:
            ins_ok = True
            for row in (r_ins.json().get("data") or []):
                name = row.get("name")
                vals = row.get("values") or []
                if name in metrics and vals:
                    metrics[name] = int(vals[0].get("value") or 0)
            return metrics
        # فقط إذا رفضت ميتا مقياساً واحداً من المجموعة بـ 400 (وليس خطأ صلاحية): نسحب فردياً
        if r_ins.status_code == 400 and not _is_rate_limit_error(r_ins):
            for m_name in metric_names:
                if stats_ctx.get("rate_limited"):
                    return {}
                stats_ctx["api_calls"] += 1
                r_one = HTTP_GET.get(
                    f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ig_media_id}/insights",
                    params={"metric": m_name, "access_token": IG_ACCESS_TOKEN},
                    timeout=15,
                )
                if _is_rate_limit_error(r_one):
                    stats_ctx["rate_limited"] = True
                    break
                if _is_permission_error(r_one):
                    stats_ctx["permission_missing"] = True
                    break
                if r_one.ok:
                    data = r_one.json().get("data") or []
                    if data and data[0].get("values"):
                        ins_ok = True
                        metrics[m_name] = int(data[0]["values"][0].get("value") or 0)
    except Exception as exc:
        stats_ctx["network_errors"] += 1
        log_warning("evolver", f"IG insights batch ({ig_media_id})", exc)
        return {}
    return metrics if (basic_ok and ins_ok) else {}


def _fetch_fb_metrics(fb_post_id: str, stats_ctx: dict | None = None) -> dict:
    if not fb_post_id or not FB_PAGE_TOKEN:
        return {}
    if stats_ctx is None:
        stats_ctx = {"api_calls": 0, "rate_limited": False, "permission_missing": False, "network_errors": 0}
    if stats_ctx.get("rate_limited"):
        return {}

    metrics = {"views": 0, "reactions": 0, "comments": 0, "shares": 0}
    try:
        stats_ctx["api_calls"] += 1
        r = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{fb_post_id}",
            params={"fields": "reactions.summary(true),comments.summary(true),shares", "access_token": FB_PAGE_TOKEN},
            timeout=15,
        )
        if _is_rate_limit_error(r):
            stats_ctx["rate_limited"] = True
            return {}
        if _is_permission_error(r):
            stats_ctx["permission_missing"] = True
        elif r.ok:
            d = r.json()
            metrics["reactions"] = int(((d.get("reactions") or {}).get("summary") or {}).get("total_count") or 0)
            metrics["comments"] = int(((d.get("comments") or {}).get("summary") or {}).get("total_count") or 0)
            metrics["shares"] = int((d.get("shares") or {}).get("count") or 0)
    except Exception as exc:
        stats_ctx["network_errors"] += 1
        log_warning("evolver", f"FB basic ({fb_post_id})", exc)
        return {}

    if stats_ctx.get("rate_limited"):
        return metrics

    try:
        stats_ctx["api_calls"] += 1
        r2 = HTTP_GET.get(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{fb_post_id}/insights",
            params={"metric": "post_media_view", "access_token": FB_PAGE_TOKEN},
            timeout=15,
        )
        if _is_rate_limit_error(r2):
            stats_ctx["rate_limited"] = True
            return {}
        if _is_permission_error(r2):
            stats_ctx["permission_missing"] = True
        elif r2.ok:
            data = r2.json().get("data") or []
            if data and data[0].get("values"):
                metrics["views"] = int(data[0]["values"][0].get("value") or 0)
    except Exception as exc:
        stats_ctx["network_errors"] += 1
        log_warning("evolver", f"FB views ({fb_post_id})", exc)
        return {}
    return metrics if (r.ok and not stats_ctx.get("permission_missing")) else {}


def compute_engagement_score(ig_m: dict, fb_m: dict, media_format: str = "reel") -> float:
    saved = float(ig_m.get("saved", 0))
    shares = float(ig_m.get("shares", 0)) + float(fb_m.get("shares", 0))
    comments = float(ig_m.get("comments", 0)) + float(fb_m.get("comments", 0))
    likes = float(ig_m.get("likes", 0)) + float(fb_m.get("reactions", 0))
    views = float(ig_m.get("views", 0)) + float(fb_m.get("views", 0))
    reach = float(ig_m.get("reach", 0))

    if media_format in ("carousel", "card", "story_photo"):
        return round(saved * 6.0 + shares * 5.0 + comments * 3.5 + likes * 0.8 + reach / 80.0, 2)
    return round(saved * 5.0 + shares * 4.0 + comments * 3.0 + likes * 0.6 + views / 100.0, 2)


def _post_total_views(item: dict) -> int:
    m = item.get("metrics") or {}
    ig = m.get("ig") or {}
    fb = m.get("fb") or {}
    return int(ig.get("views", 0)) + int(fb.get("views", 0)) or int(ig.get("reach", 0))


def detect_viral_posts(items: list[dict], alerted_ids: list[str] | set[str]) -> tuple[list[dict], float]:
    view_counts = [_post_total_views(it) for it in items if _post_total_views(it) > 0]
    if len(view_counts) < 3:
        return [], 0.0
    median_views = float(statistics.median(view_counts))
    if median_views <= 0:
        return [], 0.0

    threshold = 3.0 * median_views
    alerted_set = set(alerted_ids or [])
    winners = []
    for it in items:
        pid = str(it.get("pkg_id") or "")
        v = _post_total_views(it)
        if pid and pid not in alerted_set and v >= threshold:
            winners.append({
                "pkg_id": pid,
                "title": str(it.get("title") or "منشور ناجح"),
                "views": v,
                "ratio": round(v / median_views, 1),
                "median": int(round(median_views)),
            })
    winners.sort(key=lambda x: x["views"], reverse=True)
    return winners, median_views


def _build_sync_warning_banner(stats_ctx: dict) -> str:
    warns = []
    if stats_ctx.get("permission_missing"):
        warns.append("⚠️ نقص صلاحية `instagram_manage_insights` أو `read_insights` (أو انتهاء التوكن) — الأصفار الظاهرة غير مقاسة وليست أرقاماً حقيقية!")
    if stats_ctx.get("rate_limited"):
        warns.append("⚠️ تم الوصول لحد طلبات ميتا (HTTP 429) وأُوقف السحب حمايةً للحساب — الأرقام جزئية.")
    if stats_ctx.get("network_errors", 0) > 0:
        warns.append(f"⚠️ فشل الاتصال بالشبكة أثناء سحب التحليلات ({stats_ctx['network_errors']} أخطاء) — الأصفار لا تعكس الأداء الفعلي.")
    return ("\n".join(warns) + "\n\n") if warns else ""


def sync_post_and_account_analytics(chat_id: str = "", check_viral: bool = True, notify_summary: bool = False) -> dict:
    history = load_published_history()
    cutoff = int(time.time()) - 30 * 86400
    recent = [it for it in history if int(it.get("published_at") or 0) >= cutoff]

    stats_ctx = {"api_calls": 0, "rate_limited": False, "permission_missing": False, "network_errors": 0}
    totals = {"views": 0, "reach": 0, "likes": 0, "comments": 0, "shares": 0, "saved": 0}

    unmatched = []
    recovered_ids = []
    for it in recent:
        if stats_ctx["rate_limited"]:
            break
        fmt = it.get("format", "reel")
        # V4.78 (بند ١٧٣): لو المعرّف ناقص، بنحاول نلاقيه من آخر بوستات الحساب/الصفحة
        # (بالكابشن أو الوقت) بدل ما نسجّل صفر مشاهدات وهو مش صفر.
        try:
            from core import publish_ids as _pids
            for _plat, _key, _ts_key in (("ig", "ig_media_id", "ig_published_at"),
                                         ("fb", "fb_post_id", "fb_published_at")):
                if str(it.get(_key) or "").strip():
                    continue
                _hit = _pids.match_post(
                    _plat, caption=str(it.get("title") or it.get("caption") or ""),
                    published_at=int(it.get(_ts_key) or it.get("published_at") or 0))
                if _hit.get("id"):
                    it[_key] = _hit["id"]
                    it.setdefault("id_repair", {})[_plat] = {
                        "matched_by": _hit.get("matched_by"), "score": _hit.get("score")}
                    recovered_ids.append(f"{it.get('pkg_id')}:{_plat}")
                    print(f"ANALYTICS_ID_RECOVERED: pkg={it.get('pkg_id')} platform={_plat} "
                          f"id={_hit['id']} by={_hit.get('matched_by')}", flush=True)
        except Exception as _rid_exc:  # noqa: BLE001
            log_warning("evolver", "analytics_id_recovery", _rid_exc)
        ig_m = _fetch_ig_metrics(it.get("ig_media_id", ""), media_format=fmt, stats_ctx=stats_ctx)
        fb_m = _fetch_fb_metrics(it.get("fb_post_id", ""), stats_ctx=stats_ctx)
        if not ig_m and not fb_m and not (str(it.get("ig_media_id") or "").strip()
                                          or str(it.get("fb_post_id") or "").strip()):
            # مفيش معرّف ولا أرقام — بنعلّمها كـ«غير مقيسة» بدل صفر مضلّل.
            it["metrics_missing"] = True
            unmatched.append(str(it.get("pkg_id") or ""))
        if (ig_m or fb_m) and not stats_ctx["rate_limited"]:
            prev_m = it.get("metrics") or {}
            merged_ig = ig_m if ig_m else (prev_m.get("ig") or {})
            merged_fb = fb_m if fb_m else (prev_m.get("fb") or {})
            it["last_score"] = compute_engagement_score(merged_ig, merged_fb, media_format=fmt)
            it["metrics"] = {"ig": merged_ig, "fb": merged_fb}
            stats_ctx["updated_posts"] = int(stats_ctx.get("updated_posts") or 0) + 1
        totals["views"] += int(ig_m.get("views", 0)) + int(fb_m.get("views", 0))
        totals["reach"] += int(ig_m.get("reach", 0))
        totals["likes"] += int(ig_m.get("likes", 0)) + int(fb_m.get("reactions", 0))
        totals["comments"] += int(ig_m.get("comments", 0)) + int(fb_m.get("comments", 0))
        totals["shares"] += int(ig_m.get("shares", 0)) + int(fb_m.get("shares", 0))
        totals["saved"] += int(ig_m.get("saved", 0))

    # V4.78 (بند ١٧٣): المعرّفات المسترجعة بتتحفظ حتى لو مفيش إحصائيات لسه.
    if recent and (int(stats_ctx.get("updated_posts") or 0) > 0 or recovered_ids) and not stats_ctx["rate_limited"] and not stats_ctx["permission_missing"]:
        save_published_history(history)

    followers = _fetch_ig_account_followers(stats_ctx)
    snapshot = {
        "ts": int(time.time()),
        "date_cairo": now_cairo().strftime("%Y-%m-%d %H:%M"),
        "followers": followers,
        "posts_measured": len(recent),
        "api_calls": stats_ctx["api_calls"],
        "rate_limited": stats_ctx["rate_limited"],
        "permission_missing": stats_ctx["permission_missing"],
        "network_errors": stats_ctx["network_errors"],
        "totals": totals,
        # V4.78 (بند ١٧٣): بوستات مفيش لها معرّف ولا مطابقة — مش صفر مشاهدات.
        "ids_recovered": len(recovered_ids),
        "posts_unmatched": len(unmatched),
        "unmatched_pkg_ids": unmatched[:50],
    }
    append_analytics_snapshot(snapshot)

    viral_sent = []
    if check_viral and recent:
        ah = load_analytics_history()
        alerted = ah.get("viral_alerted_ids") or []
        winners, _ = detect_viral_posts(recent, alerted)
        for w in winners:
            part2_cmd = f"ريلز: الجزء الثاني من «{w['title']}» بزاوية أعمق وتصاعد جديد"
            notify(
                f"🚀 تنبيه انتشار فوري (3× وسيط المشاهدات)!\n\n"
                f"🔥 المنشور: «{w['title']}»\n"
                f"👁️ المشاهدات: {w['views']:,} ({w['ratio']}× وسيط صفحتك البالغ {w['median']:,})\n\n"
                f"💡 اقتراح فوري: أنتج جزءاً ثانياً الآن للاستفادة من موجة الاهتمام!\n"
                f"انسخ وأرسل للبوت:\n{part2_cmd}",
                chat_id=chat_id,
                reply_markup={"inline_keyboard": [[{"text": "🎬 إنتاج جزء ثانٍ الآن", "callback_data": f"part2:{w['pkg_id']}"}]]},
                silent=False,
            )
            alerted.append(w["pkg_id"])
            viral_sent.append(w)
        if viral_sent:
            ah["viral_alerted_ids"] = alerted
            save_analytics_history(ah)

    if notify_summary:
        banner = _build_sync_warning_banner(stats_ctx)
        f_line = f"👥 المتابعون الحاليون: {followers:,}\n" if followers is not None else ""
        notify(
            f"📊 تم تحديث التحليلات وحفظها في الذاكرة (V{APP_VERSION}):\n\n"
            f"{banner}"
            f"{f_line}"
            f"📦 المنشورات المقاسة (آخر 30 يوماً): {len(recent)} | 🔌 نداءات API: {stats_ctx['api_calls']}\n"
            f"👁️ المشاهدات: {totals['views']:,} | 📡 الوصول: {totals['reach']:,}\n"
            f"❤️ الإعجابات: {totals['likes']:,} | 💬 التعليقات: {totals['comments']:,} | 🔁 المشاركات: {totals['shares']:,} | 🔖 الحفظ: {totals['saved']:,}",
            chat_id=chat_id,
            silent=True,
        )

    return {"snapshot": snapshot, "recent": recent, "viral_alerts": viral_sent, "status": stats_ctx}


FYP_AB_MIN_SAMPLE = 3


def _item_has_fyp(item: dict) -> bool:
    if item.get("has_fyp"):
        return True
    return any(str(t).lower() == "#fyp" for t in (item.get("hashtags") or []))


def compute_fyp_ab_readout(scored_items: list[dict]) -> str:
    """
    V4.43 (بند 7): قراية حقيقية لاختبار A/B بتاع #fyp — بتقارن البوستات اللي فيها #fyp باللي من غيره
    بأرقام فعلية من التحليلات: عدد البوستات المقاسة، إجمالي المشاهدات، متوسط المشاهدات للبوست،
    ومتوسط نقاط التفاعل، وتقول أيهما أفضل وبفرق كام في المية. ولو العينة صغيرة بتقول كده صريح.
    """
    def _stats(items: list[dict]) -> dict:
        views = [_post_total_views(it) for it in items]
        measured = [v for v in views if v > 0]
        scores = [float(it.get("last_score") or 0.0) for it in items]
        return {
            "count": len(items),
            "measured": len(measured),
            "views": sum(measured),
            "avg_views": (sum(measured) / len(measured)) if measured else 0.0,
            "avg_score": (sum(scores) / len(scores)) if scores else 0.0,
        }

    yes = _stats([it for it in scored_items if _item_has_fyp(it)])
    no = _stats([it for it in scored_items if not _item_has_fyp(it)])
    if no["count"] == 0:
        # V4.49 (بند 14): #fyp أول هاشتاج دايماً — مفيش مجموعة مقارنة بدون #fyp.
        return (
            f"#fyp أول هاشتاج في كل بوست (ثابت): {yes['count']} بوست، "
            f"{yes['views']:,} مشاهدة، متوسط {yes['avg_views']:.0f} للبوست، نقاط {yes['avg_score']:.1f}."
        )
    if yes["count"] == 0 or no["count"] == 0:
        return (
            f"جاري جمع عينات: {yes['count']} بوست مع #fyp مقابل {no['count']} بدونه."
        )
    if min(yes["measured"], no["measured"]) < FYP_AB_MIN_SAMPLE:
        return (
            f"عينة غير كافية للحكم: مع #fyp {yes['count']} بوست ({yes['measured']} بمشاهدات مقاسة، متوسط {yes['avg_views']:.0f}) "
            f"مقابل {no['count']} بدونه ({no['measured']} مقاسة، متوسط {no['avg_views']:.0f}) — "
            f"محتاج {FYP_AB_MIN_SAMPLE} بوست مقاس على الأقل في كل جانب."
        )
    if yes["avg_views"] > 0 and no["avg_views"] > 0:
        better = "مع #fyp" if yes["avg_views"] >= no["avg_views"] else "بدون #fyp"
        gap = abs(yes["avg_views"] - no["avg_views"]) / max(min(yes["avg_views"], no["avg_views"]), 1.0) * 100.0
        return (
            f"مع #fyp: {yes['count']} بوست، {yes['views']:,} مشاهدة، متوسط {yes['avg_views']:.0f} للبوست، نقاط {yes['avg_score']:.1f} | "
            f"بدون #fyp: {no['count']} بوست، {no['views']:,} مشاهدة، متوسط {no['avg_views']:.0f} للبوست، نقاط {no['avg_score']:.1f} -> "
            f"الأفضل بالبيانات: {better} (فرق {gap:.0f}% في متوسط المشاهدات للبوست)"
        )
    better = "مع #fyp" if yes["avg_score"] >= no["avg_score"] else "بدون #fyp"
    return (
        f"مع #fyp: {yes['count']} بوست، نقاط {yes['avg_score']:.1f} | بدون #fyp: {no['count']} بوست، نقاط {no['avg_score']:.1f} -> "
        f"الأفضل بالبيانات: {better} (مفيش مشاهدات مقاسة كفاية، فالمقارنة على نقاط التفاعل)"
    )


def compute_best_posting_hour_details(scored_items: list[dict]) -> tuple[int | None, str]:
    hour_totals: dict[int, list[float]] = {}
    measured_count = 0
    for it in scored_items:
        sc = float(it.get("last_score") or 0.0)
        if sc > 0 and "published_hour_utc" in it:
            hr = int(it["published_hour_utc"])
            hour_totals.setdefault(hr, []).append(sc)
            measured_count += 1

    if measured_count < 3 or not hour_totals:
        return None, "جاري جمع بيانات كافية (يلزم 3 منشورات مقاسة على الأقل)"

    best_hour_utc = max(hour_totals.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))[0]
    ref_utc = now_utc().replace(hour=best_hour_utc, minute=0, second=0, microsecond=0)
    best_cairo = ref_utc.astimezone(CAIRO_TZ).hour
    best_ksa = ref_utc.astimezone(RIYADH_TZ).hour
    return best_cairo, f"{best_cairo:02d}:00 القاهرة / {best_ksa:02d}:00 السعودية (من بياناتك الفعلية ومفعّل في الجدولة)"


def compute_best_posting_hour_from_data(scored_items: list[dict]) -> str:
    _, label = compute_best_posting_hour_details(scored_items)
    return label


def evolve_strategy_from_scores(strategy: dict, scored_items: list[dict]) -> tuple[dict, dict]:
    if not scored_items:
        return strategy, {"summary": "لا توجد منشورات مقاسة بعد.", "best_format": "reel", "best_hashtag": "#HekayaX", "best_hour_label": "جاري جمع بيانات كافية", "duration_compare": "جاري جمع عينات", "fyp_compare": "جاري جمع عينات"}

    positive_items = [it for it in scored_items if float(it.get("last_score") or 0.0) > 0.0]
    if not positive_items:
        return strategy, {
            "summary": "كل الدرجات صفر حالياً — أُبقيت أوزان المحاور والخطافات كما هي دون تعديل.",
            "best_format": "reel",
            "best_hashtag": "#HekayaX",
            "best_hour_label": "جاري جمع بيانات كافية (يلزم 3 منشورات مقاسة على الأقل)",
            "duration_compare": "جاري جمع عينات المقارنة (25–35ث مقابل 45–60ث)",
            "fyp_compare": "جاري جمع عينات قياس #fyp",
        }

    fmt_max: dict[str, float] = {}
    for it in scored_items:
        fmt = it.get("format", "reel")
        fmt_max[fmt] = max(fmt_max.get(fmt, 1.0), float(it.get("last_score") or 0.0), 1.0)

    pillar_totals = {k: [] for k in PILLARS}
    hook_totals = {k: [] for k in HOOK_STYLES}
    format_totals: dict[str, list[float]] = {}
    hashtag_totals: dict[str, list[float]] = {}

    for it in scored_items:
        raw_sc = float(it.get("last_score") or 0.0)
        fmt = it.get("format", "reel")
        norm_sc = (raw_sc / fmt_max[fmt]) * 100.0
        p = normalize_pillar_key(str(it.get("pillar") or ""))
        h = it.get("hook_style")
        if p in pillar_totals:
            pillar_totals[p].append(norm_sc)
        if h in hook_totals:
            hook_totals[h].append(norm_sc)
        format_totals.setdefault(fmt, []).append(raw_sc)
        for tag in (it.get("hashtags") or []):
            hashtag_totals.setdefault(tag, []).append(norm_sc)

    pillar_avg = {k: (sum(v) / len(v) if v else 0.0) for k, v in pillar_totals.items()}
    ranked_pillars = sorted(pillar_avg.keys(), key=lambda k: pillar_avg[k], reverse=True)
    target_band = [0.24, 0.20, 0.17, 0.15, 0.13, 0.11]
    new_pw = {pk: round(0.60 * target_band[min(i, len(target_band) - 1)] + 0.40 * float(strategy.get("pillar_weights", {}).get(pk, 1.0 / len(ranked_pillars))), 3) for i, pk in enumerate(ranked_pillars)}
    st_sum = sum(new_pw.values()) or 1.0
    strategy["pillar_weights"] = {k: round(v / st_sum, 3) for k, v in new_pw.items()}

    hook_avg = {k: (sum(v) / len(v) if v else 0.0) for k, v in hook_totals.items()}
    ranked_hooks = sorted(hook_avg.keys(), key=lambda k: hook_avg[k], reverse=True)
    h_band = [0.38, 0.28, 0.20, 0.14]
    new_hw = {hk: round(0.60 * h_band[i] + 0.40 * float(strategy.get("hook_weights", {}).get(hk, 0.25)), 3) for i, hk in enumerate(ranked_hooks)}
    hs_sum = sum(new_hw.values()) or 1.0
    strategy["hook_weights"] = {k: round(v / hs_sum, 3) for k, v in new_hw.items()}

    # V4.62 (بند 17): ربط الوصول الحقيقي بالخطاف الفائز — أساس تحيّز اختيار الخطافات الجديدة.
    try:
        _bank = load_hook_bank()
        _winners = {str(w.get("title") or "").strip(): str(w.get("hook") or "").strip()
                    for w in (_bank.get("recent_winning_hooks") or []) if isinstance(w, dict)}
        _recorded = 0
        for _it in scored_items:
            _t = str(_it.get("title") or "").strip()
            _hook = _winners.get(_t) or ""
            _reach = float(_it.get("reach") or _it.get("views") or 0.0)
            if _hook and _reach > 0:
                record_hook_reach(_hook, _reach)
                _recorded += 1
        if _recorded:
            append_audit_log({"action": "hook_reach_recorded", "count": _recorded})
    except Exception as _hr_exc:  # noqa: BLE001
        log_warning("evolver", "record_hook_reach", _hr_exc)

    sorted_all = sorted(scored_items, key=lambda x: float(x.get("last_score") or 0.0), reverse=True)
    for top in sorted_all[:2]:
        if float(top.get("last_score") or 0) > 0:
            add_learned_hook(str(top.get("title") or ""), float(top["last_score"]))

    best_reels = [it for it in sorted_all if it.get("format") == "reel" and not it.get("multiplied") and float(it.get("last_score") or 0) > 0]
    mult_note = ""
    if best_reels:
        w = best_reels[0]
        q = strategy.get("multiplier_queue") or []
        # V4.49 (بند 1): إعادة استخدام فكرة ريل ناجحة مسموحة بس بعد فجوة 40 ريل على الأقل من الأصل،
        # وبعنوان وصياغة جديدين (التحقق النهائي في brain قبل القبول).
        gap_ok, gap_reason, gap_n = multiplier_source_gap(w.get("pkg_id"))
        if not gap_ok:
            mult_note = f"الريل «{w.get('title')}» مش هيتعاد استخدامه الآن ({gap_reason})."
        elif not any(x.get("source_pkg") == w.get("pkg_id") for x in q):
            q.append({
                "source_pkg": w.get("pkg_id"),
                "title": w.get("title"),
                "pillar": w.get("pillar", "story_moral"),
                "target_format": "carousel",
                "source_published_at": int(w.get("published_at") or 0),
                "source_core_concept": w.get("core_concept", ""),
                "reels_since_source": gap_n,
            })
            strategy["multiplier_queue"] = q[-6:]
            w["multiplied"] = True
            mult_note = f"ترشيح الريلز «{w.get('title')}» لإعادة نشر الفكرة بعنوان وصياغة جديدين (بعد {gap_n} ريل من الأصل)."

    best_fmt = max(format_totals.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))[0] if format_totals else "reel"
    best_tag = max(hashtag_totals.items(), key=lambda kv: sum(kv[1]) / len(kv[1]))[0] if hashtag_totals else "#HekayaX"
    best_cairo_hr, best_hour_label = compute_best_posting_hour_details(scored_items)
    if best_cairo_hr is not None:
        strategy["recommended_prime_hour_cairo"] = best_cairo_hr

    # V4.49 (بند 4): مدة واحدة معتمدة 45–60 ثانية — اتشال مقارنة الـ3 مدد.
    std_scores = [float(x.get("last_score") or 0) for x in scored_items if x.get("format") == "reel" and x.get("duration_variant") == "standard"]
    dur_compare = (
        f"المدة المعتمدة 45–60ث فقط: {len(std_scores)} ريل، متوسط {sum(std_scores)/len(std_scores):.1f}"
        if std_scores else "المدة المعتمدة 45–60ث فقط — جاري جمع عينات"
    )

    # V4.43 (بند 7): قراية حقيقية للأرقام بدل مقارنة المتوسط المجرد
    fyp_compare = compute_fyp_ab_readout(scored_items)

    summary = f"أقوى محورين: «{PILLARS[ranked_pillars[0]]['badge_ar']}» ثم «{PILLARS[ranked_pillars[1]]['badge_ar']}»."
    if mult_note:
        summary += f" {mult_note}"
    strategy["weekly_notes"] = summary

    return strategy, {
        "summary": summary,
        "best_format": best_fmt,
        "best_hashtag": best_tag,
        "best_hour_label": best_hour_label,
        "top_pillar_ar": PILLARS[ranked_pillars[0]]["badge_ar"],
        "duration_compare": dur_compare,
        "fyp_compare": fyp_compare,
    }


def _compute_weekly_comparison(history: list[dict], snapshots: list[dict], now_ts: int) -> dict:
    w1_start = now_ts - 7 * 86400
    w2_start = now_ts - 14 * 86400

    this_week = [it for it in history if int(it.get("published_at") or 0) >= w1_start]
    prev_week = [it for it in history if w2_start <= int(it.get("published_at") or 0) < w1_start]

    def _sum_metrics(items: list[dict]) -> dict:
        out = {"views": 0, "reach": 0, "likes": 0, "comments": 0, "shares": 0, "saved": 0}
        for it in items:
            ig = (it.get("metrics") or {}).get("ig") or {}
            fb = (it.get("metrics") or {}).get("fb") or {}
            out["views"] += int(ig.get("views", 0)) + int(fb.get("views", 0))
            out["reach"] += int(ig.get("reach", 0))
            out["likes"] += int(ig.get("likes", 0)) + int(fb.get("reactions", 0))
            out["comments"] += int(ig.get("comments", 0)) + int(fb.get("comments", 0))
            out["shares"] += int(ig.get("shares", 0)) + int(fb.get("shares", 0))
            out["saved"] += int(ig.get("saved", 0))
        return out

    cur_t = _sum_metrics(this_week)
    prev_t = _sum_metrics(prev_week)

    cur_base = cur_t["views"] or cur_t["reach"]
    prev_base = prev_t["views"] or prev_t["reach"]
    if prev_base > 0:
        growth_pct = ((cur_base - prev_base) / float(prev_base)) * 100.0
        growth_str = f"{growth_pct:+.1f}% مقارنة بالأسبوع السابق"
    else:
        growth_str = "غير متاح بعد (لا توجد بيانات أسبوع سابق للمقارنة)"

    f_snaps = [s for s in snapshots if s.get("followers") is not None]
    new_followers_str = "غير متاح"
    if f_snaps:
        latest_f = int(f_snaps[-1]["followers"])
        older = [s for s in f_snaps if int(s.get("ts") or 0) <= w1_start]
        if older:
            delta_f = latest_f - int(older[-1]["followers"])
            new_followers_str = f"{delta_f:+,} (الإجمالي: {latest_f:,})"
        else:
            new_followers_str = f"غير متاح بعد (الإجمالي الحالي: {latest_f:,})"

    return {
        "this_week_items": this_week,
        "totals": cur_t,
        "growth_str": growth_str,
        "new_followers_str": new_followers_str,
    }


def run_weekly_evolution(chat_id: str = ""):
    sync_res = sync_post_and_account_analytics(chat_id=chat_id, check_viral=True, notify_summary=False)
    sync_status = sync_res.get("status") or {}
    warning_banner = _build_sync_warning_banner(sync_status)
    history = load_published_history()
    strategy = load_strategy()
    now_ts = int(time.time())
    recent_21d = [it for it in history if int(it.get("published_at") or 0) >= now_ts - 21 * 86400]

    _, revenue_str = load_real_revenue_summary(days=30)

    if not recent_21d:
        notify(
            f"📈 تقرير الجمعة الأسبوعي — HekayaX | حكاية X (V{APP_VERSION})\n\n"
            f"{warning_banner}"
            f"لا توجد منشورات مقاسة خلال آخر 21 يوماً بعد.\n"
            f"💰 الأرباح الحقيقية (آخر 30 يوماً): {revenue_str}",
            chat_id=chat_id,
        )
        return

    updated_strategy, ins = evolve_strategy_from_scores(strategy, recent_21d)
    # لا نحدّث أوزان الاستراتيجية بأصفار ناتجة عن انقطاع شبكة أو نقص صلاحية!
    if sync_status.get("network_errors", 0) == 0 and not sync_status.get("permission_missing") and not sync_status.get("rate_limited"):
        save_strategy(updated_strategy)
        save_published_history(history)

    ah = load_analytics_history()
    wk = _compute_weekly_comparison(history, ah.get("snapshots") or [], now_ts)
    totals = wk["totals"] if wk["this_week_items"] else sync_res["snapshot"]["totals"]
    period_label = "آخر 7 أيام" if wk["this_week_items"] else "آخر 30 يوماً"

    ranked = sorted(recent_21d, key=lambda x: (float(x.get("last_score") or 0.0), _post_total_views(x)), reverse=True)
    top3 = ranked[:3]
    bottom3 = list(reversed(ranked[-3:])) if len(ranked) >= 4 else []

    top3_lines = "\n".join(
        f"  {i+1}. «{it.get('title')}» ({it.get('format')}) — 👁️ {_post_total_views(it):,} | نقاط: {float(it.get('last_score') or 0):.1f}"
        for i, it in enumerate(top3)
    )
    bottom3_lines = (
        "\n".join(
            f"  {i+1}. «{it.get('title')}» ({it.get('format')}) — 👁️ {_post_total_views(it):,} | نقاط: {float(it.get('last_score') or 0):.1f}"
            for i, it in enumerate(bottom3)
        )
        if bottom3
        else "  (تحتاج 4 منشورات على الأقل لعرض أضعف 3 منشورات)"
    )

    pw_lines = "\n".join(
        f"• {PILLARS[k]['badge_ar']}: {int(round(v * 100))}%"
        for k, v in sorted(updated_strategy["pillar_weights"].items(), key=lambda kv: kv[1], reverse=True)
    )

    report = (
        f"📈 التقرير الأسبوعي — HekayaX | حكاية X (V{APP_VERSION})\n\n"
        f"{warning_banner}"
        f"📊 أرقام ({period_label}) | 🔌 نداءات API: {sync_status.get('api_calls', 0)}:\n"
        f"• المشاهدات: {totals['views']:,} | الوصول: {totals['reach']:,}\n"
        f"• الإعجابات: {totals['likes']:,} | التعليقات: {totals['comments']:,}\n"
        f"• المشاركات: {totals['shares']:,} | الحفظ: {totals['saved']:,}\n"
        f"• المتابعون الجدد: {wk['new_followers_str']}\n"
        f"• معدل النمو: {wk['growth_str']}\n"
        f"• الأرباح الحقيقية (آخر 30 يوماً): {revenue_str}\n\n"
        f"🏆 أفضل 3 منشورات:\n{top3_lines}\n\n"
        f"📉 أضعف 3 منشورات:\n{bottom3_lines}\n\n"
        f"⏰ أفضل وقت نشر (من بياناتك): {ins['best_hour_label']}\n"
        f"⏱️ مقارنة مدة الريلز: {ins['duration_compare']}\n"
        f"#️⃣ قياس أثر #fyp: {ins.get('fyp_compare', 'جاري جمع عينات')}\n"
        f"🥇 أفضل فورمت: {ins['best_format']} | أفضل هاشتاج: {ins['best_hashtag']}\n\n"
        f"🧠 توزيع المحاور للأسبوع القادم:\n{pw_lines}\n\n"
        f"📌 خلاصة التطوير:\n{ins['summary']}"
    )
    notify(report, chat_id=chat_id, silent=False)
