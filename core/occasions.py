"""V4.65: محرك المناسبات.

الفكرة: المناسبة ليها **نوع**، والنوع هو اللي بيحدد عدد البوستات المتأثرة:

  - `religious` (دينية): اليوم كله شغل على المناسبة، ومتنوّع جوّه اليوم
    (تهنئة، حديث/أثر، تاريخ، جغرافيا) — مش نفس الشكل كل مرة.
  - `national` (وطنية/عربية): أول بوست وتاني بوست بس، والباقي شغل عادي.

قواعد ثابتة:
  1. رأس السنة **اتشال خالص** من الكود (قرار عبدالله) — أي إشارة ليه بترجع "normal".
  2. التواريخ مصدرها دار الإفتاء المصرية. المحرك بيقترح تاريخ الحساب الهجري، والتأكيد
     بيجي من فحص نص الليل (00:00) وفحص بعد المغرب اللي بيقرأ إعلان دار الإفتاء/السعودية.
  3. مفيش نشر على مناسبة غير مؤكدة: لو الفحص مش متأكد → المناسبة متلغية وبيتبلّغ المالك.
  4. الشكل بيتغيّر سنة ورا سنة: قالب المناسبة بيتختار من مخزون قوالب بمفتاح (مناسبة+سنة)،
     وممنوع يتكرر نفس القالب سنتين ورا بعض.
  5. عبدالله يقدر يضيف مناسبات بنفسه في memory/occasions.json (نوع + تاريخ + زاوية).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import time
from pathlib import Path

from core import config

# ==================== الأنواع والزوايا ====================
TYPE_RELIGIOUS = "religious"
TYPE_NATIONAL = "national"
OCCASION_TYPES = (TYPE_RELIGIOUS, TYPE_NATIONAL)

# الزوايا اللي بيتنوّع بيها داخل اليوم الديني (مش نفس الشكل كل مرة).
RELIGIOUS_ANGLES = ("تهنئة", "حديث أو أثر", "تاريخ", "جغرافيا")
# الوطني: بوستين بس — تهنئة/تعريف، وزاوية تاريخية أو جغرافية.
NATIONAL_ANGLES = ("تهنئة وطنية", "تاريخ أو جغرافيا")

# كم بوست بيتأثر بالمناسبة حسب نوعها.
POSTS_AFFECTED = {TYPE_RELIGIOUS: "all", TYPE_NATIONAL: 2}

# ==================== الكتالوج المدمج ====================
# المناسبات الدينية الأساسية (تواريخ هجرية). الهجري هنا للاقتراح بس؛ التأكيد من دار الإفتاء.
RELIGIOUS_CATALOG = (
    {"key": "ramadan_start", "name": "أول يوم رمضان", "hijri": (9, 1), "days": 1,
     "note": "أول بوست تهنئة"},
    {"key": "ramadan_night_21", "name": "ليلة ٢١ من رمضان", "hijri": (9, 21), "days": 1},
    {"key": "ramadan_night_23", "name": "ليلة ٢٣ من رمضان", "hijri": (9, 23), "days": 1},
    {"key": "ramadan_night_25", "name": "ليلة ٢٥ من رمضان", "hijri": (9, 25), "days": 1},
    {"key": "ramadan_night_27", "name": "ليلة ٢٧ من رمضان", "hijri": (9, 27), "days": 1},
    {"key": "ramadan_night_29", "name": "ليلة ٢٩ من رمضان", "hijri": (9, 29), "days": 1},
    {"key": "eid_fitr", "name": "عيد الفطر", "hijri": (10, 1), "days": 1},
    {"key": "arafah", "name": "وقفة عرفات", "hijri": (12, 9), "days": 1},
    {"key": "hajj_days", "name": "أيام الحج", "hijri": (12, 8), "days": 4},
    {"key": "eid_adha", "name": "عيد الأضحى", "hijri": (12, 10), "days": 3},
)

# المناسبات الوطنية والعربية (تواريخ ميلادية ثابتة) — أول بوست وتاني بوست بس.
NATIONAL_CATALOG = (
    {"key": "egypt_jan25", "name": "٢٥ يناير", "month": 1, "day": 25},
    {"key": "egypt_jun30", "name": "٣٠ يونيو", "month": 6, "day": 30},
    {"key": "egypt_oct6", "name": "٦ أكتوبر", "month": 10, "day": 6},
    {"key": "ksa_founding", "name": "يوم التأسيس السعودي", "month": 2, "day": 22},
    {"key": "ksa_national", "name": "اليوم الوطني السعودي", "month": 9, "day": 23},
    {"key": "uae_national", "name": "اليوم الوطني الإماراتي", "month": 12, "day": 2},
)

# رأس السنة ممنوع نهائياً — أي مناسبة فيها الكلمات دي بتتشال من الكتالوج.
FORBIDDEN_OCCASION_MARKERS = ("رأس السنة", "راس السنة", "new year", "new_year", "الكريسماس")

# قوالب الشكل — بتتختار بمفتاح (مناسبة+سنة) عشان كل سنة تختلف.
SHAPE_TEMPLATES = (
    "تهنئة_مباشرة_بدعاء_قصير",
    "حكاية_تاريخية_مرتبطة_بالمناسبة",
    "سؤال_وجداني_يفتح_حكاية_شخصية",
    "مشهد_جغرافي_يربط_المكان_بالمناسبة",
    "أثر_أو_حديث_مع_تطبيق_عملي",
    "مفارقة_بين_الماضي_والحاضر",
)


def _now_date() -> datetime.date:
    return datetime.datetime.now(config.CAIRO_TZ).date()


def _confirmed_file() -> Path:
    return Path(config.MEMORY_DIR) / "occasions_confirmed.json"


def _used_templates_file() -> Path:
    return Path(config.MEMORY_DIR) / "occasions_used_templates.json"


def _user_occasions_file() -> Path:
    return Path(config.OCCASIONS_FILE)


def _read_json(path: Path, default):
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data
    except Exception:
        return default


def _write_json(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _is_forbidden(name: str) -> bool:
    low = str(name or "").lower()
    return any(m.lower() in low for m in FORBIDDEN_OCCASION_MARKERS)


# ==================== حساب هجري تقريبي (اقتراح فقط) ====================
def hijri_from_gregorian(g_date: datetime.date) -> tuple[int, int, int]:
    """تحويل ميلادي→هجري (خوارزمية حسابية معروفة، دقة ±يوم).

    ده **اقتراح** للجدولة الداخلية بس. التاريخ المعتمد للجمهور بييجي من فحص دار الإفتاء
    (confirm_occasion)، ومفيش نشر على تاريخ غير مؤكد.
    """
    y, m, d = g_date.year, g_date.month, g_date.day
    if m < 3:
        y -= 1
        m += 12
    a = int(y / 100)
    b = 2 - a + int(a / 4)
    jd = int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524
    l0 = jd - 1948440 + 10632
    n = int((l0 - 1) / 10631)
    l0 = l0 - 10631 * n + 354
    j = int((10985 - l0) / 5316) * int((50 * l0) / 17719) + int(l0 / 5670) * int((43 * l0) / 15238)
    l0 = l0 - int((30 - j) / 15) * int((17719 * j) / 50) - int(j / 16) * int((15238 * j) / 43) + 29
    hm = int(24 * l0 / 709)
    hd = l0 - int(709 * hm / 24)
    hy = 30 * n + j - 30
    return hy, hm, hd


def _catalog() -> list[dict]:
    """الكتالوج الكامل: المدمج + مناسبات عبدالله، بعد استبعاد أي حاجة ممنوعة (رأس السنة)."""
    out: list[dict] = []
    for item in RELIGIOUS_CATALOG:
        out.append({**item, "type": TYPE_RELIGIOUS})
    for item in NATIONAL_CATALOG:
        out.append({**item, "type": TYPE_NATIONAL})
    user_items = _read_json(_user_occasions_file(), [])
    if isinstance(user_items, list):
        for item in user_items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if not name or _is_forbidden(name):
                continue
            occ_type = str(item.get("type") or TYPE_NATIONAL)
            if occ_type not in OCCASION_TYPES:
                occ_type = TYPE_NATIONAL
            entry = {**item, "type": occ_type, "user_added": True}
            if item.get("date"):
                entry["date"] = str(item["date"])
            out.append(entry)
    return [o for o in out if not _is_forbidden(str(o.get("name") or ""))]


def _dates_for_occasion(occ: dict, year: int) -> list[datetime.date]:
    """تواريخ المناسبة في سنة ميلادية معيّنة (ممكن تكون أكتر من يوم)."""
    dates: list[datetime.date] = []
    if occ.get("date"):
        try:
            dates.append(datetime.date.fromisoformat(str(occ["date"])))
        except Exception:
            return []
        return dates
    if occ.get("month") and occ.get("day"):
        for y in (year - 1, year, year + 1):
            try:
                dates.append(datetime.date(y, int(occ["month"]), int(occ["day"])))
            except Exception:
                continue
        return dates
    hijri = occ.get("hijri")
    if hijri:
        # الكتالوج بيخزّن (شهر, يوم) هجري — السنين بتتحدد من المسح.
        hm, hd = int(hijri[-2]), int(hijri[-1])
        # بحث تقريبي: بنمشي على أيام السنة الميلادية وبنطابق الهجري المحسوب.
        start = datetime.date(year, 1, 1) - datetime.timedelta(days=40)
        end = datetime.date(year + 1, 1, 31) + datetime.timedelta(days=40)
        cur = start
        while cur <= end:
            hy, hmm, hdd = hijri_from_gregorian(cur)
            if hmm == hm and hdd == hd:
                dates.append(cur)
            cur += datetime.timedelta(days=1)
    return dates


def _shift_span(occ: dict, dates: list[datetime.date], ref: datetime.date | None = None) -> list[datetime.date]:
    """أيام المناسبة من أقرب تاريخ لليوم المطلوب بطول occ['days'].

    المناسبات الميلادية الثابتة بترجع تواريخ ٣ سنين؛ من غير «أقرب تاريخ» كنا بناخد أقدم سنة.
    """
    days = max(1, int(occ.get("days") or 1))
    if not dates:
        return []
    base = min(dates, key=lambda d: abs((d - ref).days)) if ref else min(dates)
    return [base + datetime.timedelta(days=i) for i in range(days)]


# ==================== التأكيد (دار الإفتاء) ====================
def confirm_occasion(key: str, date_str: str, *, confirmed: bool, source: str = "dar_al_ifta",
                     note: str = "") -> dict:
    """تثبيت أو إلغاء مناسبة لتاريخ معيّن بعد فحص إعلان دار الإفتاء."""
    state = _read_json(_confirmed_file(), {})
    if not isinstance(state, dict):
        state = {}
    state[str(date_str)] = {
        "key": str(key),
        "confirmed": bool(confirmed),
        "source": str(source),
        "note": str(note)[:300],
        "ts": int(time.time()),
    }
    _write_json(_confirmed_file(), state)
    return state[str(date_str)]


def confirmation_for(date_str: str) -> dict | None:
    state = _read_json(_confirmed_file(), {})
    if isinstance(state, dict) and date_str in state:
        entry = state[date_str]
        return entry if isinstance(entry, dict) else None
    return None


def is_confirmed(date_str: str, key: str) -> bool:
    entry = confirmation_for(date_str)
    return bool(entry and entry.get("confirmed") and str(entry.get("key") or "") == str(key))


# ==================== خطة اليوم ====================
def occasions_on(g_date: datetime.date) -> list[dict]:
    """كل المناسبات اللي بتقع في اليوم ده (مؤكدة أو مقترحة)."""
    out: list[dict] = []
    for occ in _catalog():
        try:
            span = _shift_span(occ, _dates_for_occasion(occ, g_date.year), ref=g_date)
        except Exception:
            continue
        if g_date in span:
            out.append({**occ, "day_index": span.index(g_date) + 1, "span_days": len(span)})
    return out


def _shape_for(occ_key: str, year: int) -> str:
    """قالب الشكل: بيتغيّر سنة ورا سنة، وممنوع نفس القالب سنتين ورا بعض."""
    used = _read_json(_used_templates_file(), {})
    if not isinstance(used, dict):
        used = {}
    prev = used.get(str(occ_key)) or {}
    prev_year = int(prev.get("year") or 0)
    prev_tpl = str(prev.get("template") or "")
    idx = int(hashlib.sha256(f"{occ_key}:{year}".encode("utf-8")).hexdigest(), 16) % len(SHAPE_TEMPLATES)
    tpl = SHAPE_TEMPLATES[idx]
    if prev_year == year - 1 and tpl == prev_tpl and len(SHAPE_TEMPLATES) > 1:
        tpl = SHAPE_TEMPLATES[(idx + 1) % len(SHAPE_TEMPLATES)]
    used[str(occ_key)] = {"year": int(year), "template": tpl}
    _write_json(_used_templates_file(), used)
    return tpl


def day_plan(g_date: datetime.date | None = None) -> dict:
    """خطة اليوم: نوع المناسبة، عدد البوستات المتأثرة، الزوايا، وقالب الشكل.

    بيرجّع {"occasion": None} لو اليوم عادي (أو المناسبة متلغية/غير مؤكدة).
    """
    day = g_date or _now_date()
    day_str = day.isoformat()
    found = occasions_on(day)
    if not found:
        return {"date": day_str, "occasion": None, "posts_affected": 0, "angles": [], "shape": ""}
    # الأولوية للديني، وبعده الوطني.
    found.sort(key=lambda o: 0 if o["type"] == TYPE_RELIGIOUS else 1)
    occ = found[0]
    key = str(occ.get("key") or occ.get("name") or "")
    # المناسبة لازم تكون مؤكدة من فحص دار الإفتاء قبل ما تتأثر بيها أي حاجة.
    if not is_confirmed(day_str, key):
        return {"date": day_str, "occasion": occ, "confirmed": False, "posts_affected": 0,
                "angles": [], "shape": "", "reason": "unconfirmed_occasion"}
    occ_type = str(occ.get("type") or TYPE_NATIONAL)
    angles = list(RELIGIOUS_ANGLES) if occ_type == TYPE_RELIGIOUS else list(NATIONAL_ANGLES)
    return {
        "date": day_str,
        "occasion": occ,
        "confirmed": True,
        "type": occ_type,
        "posts_affected": POSTS_AFFECTED[occ_type],
        "angles": angles,
        "shape": _shape_for(key, day.year),
        "day_index": int(occ.get("day_index") or 1),
    }


def angle_for_post(plan: dict, post_index: int) -> str:
    """زاوية البوست رقم post_index (يبدأ من ١) حسب نوع المناسبة.

    الدينية: كل بوستات اليوم بتاخد زاوية مختلفة بالدوران.
    الوطنية: أول بوست وتاني بوست بس.
    """
    if not plan or not plan.get("occasion") or not plan.get("confirmed"):
        return ""
    affected = plan.get("posts_affected")
    if affected != "all" and int(post_index) > int(affected or 0):
        return ""
    angles = plan.get("angles") or []
    if not angles:
        return ""
    return angles[(int(post_index) - 1) % len(angles)]


def seasonal_tone(g_date: datetime.date | None = None) -> str:
    """نبرة الموسم. رأس السنة اتشال خالص — بيرجع "normal" ليها."""
    plan = day_plan(g_date)
    occ = plan.get("occasion")
    if not occ:
        return "normal"
    name = str(occ.get("name") or "")
    if _is_forbidden(name):
        return "normal"
    if "رمضان" in name:
        return "ramadan"
    if str(occ.get("type")) == TYPE_RELIGIOUS:
        return "religious"
    return "national"


def upcoming_hint(g_date: datetime.date | None = None, lead_days: int = 14) -> str:
    """أقرب مناسبة جاية خلال lead_days (لرادار المناسبات في دستور الكتابة)."""
    today = g_date or _now_date()
    best: tuple[int, dict, datetime.date] | None = None
    for occ in _catalog():
        try:
            span = _shift_span(occ, _dates_for_occasion(occ, today.year), ref=today)
        except Exception:
            continue
        for d in span:
            delta = (d - today).days
            if 0 <= delta <= lead_days and (best is None or delta < best[0]):
                best = (delta, occ, d)
    if not best:
        return ""
    delta, occ, d = best
    kind = "دينية" if occ.get("type") == TYPE_RELIGIOUS else "وطنية"
    return f"مناسبة {kind} قريبة بعد {delta} يوماً ({occ.get('name')}) بتاريخ {d.isoformat()}"


# ==================== فحص نص الليل / بعد المغرب ====================
def check_window(now: datetime.datetime | None = None) -> str:
    """نافذة الفحص المطلوبة دلوقتي: "midnight" (00:00)، "maghrib" (بعد المغرب)، أو ""."""
    dt = now or datetime.datetime.now(config.CAIRO_TZ)
    if dt.hour == 0:
        return "midnight"
    # بعد المغرب تقريباً: من 18:30 لـ 21:00 بتوقيت القاهرة (تقدير آمن وموسمي).
    if dt.hour == 18 and dt.minute >= 30:
        return "maghrib"
    if dt.hour in (19, 20):
        return "maghrib"
    return ""


def apply_check(now: datetime.datetime | None = None, announcements: dict | None = None) -> dict:
    """يفحص إعلان دار الإفتاء لبكرة ويثبّت أو يلغي، ويرجّع قرار واضح.

    announcements: {"dar_al_ifta": "first_day"|"second_day"|"none"|"", "saudi": ...}
    لو مفيش إعلان واضح → المناسبة متلغية (مفيش نشر على شك) ورسالة واحدة للمالك.
    """
    dt = now or datetime.datetime.now(config.CAIRO_TZ)
    tomorrow = dt.date() + datetime.timedelta(days=1)
    window = check_window(dt)
    tomorrow_candidates = occasions_on(tomorrow)
    if not tomorrow_candidates:
        return {"window": window, "date": tomorrow.isoformat(), "action": "nothing_due", "confirmed": False}
    occ = tomorrow_candidates[0]
    key = str(occ.get("key") or occ.get("name") or "")
    ann = announcements or {}
    # V4.65: الـoverride اليدوي (OCCASION_ANNOUNCEMENTS) بيتقدم على أي حاجة؛ غيره التأكيد آلي.
    if not ann:
        auto = auto_confirmation(dt)
        auto["window"] = window
        return auto
    votes = [str(v or "").strip().lower() for v in ann.values() if str(v or "").strip()]
    decision = ""
    if votes:
        if all(v == "none" for v in votes):
            decision = "cancel"
        elif any(v in ("first_day", "confirmed", "tomorrow") for v in votes):
            decision = "confirm"
        elif any(v in ("second_day", "not_tomorrow") for v in votes):
            decision = "cancel"
    if decision == "confirm":
        confirm_occasion(key, tomorrow.isoformat(), confirmed=True, source="dar_al_ifta",
                         note=" | ".join(f"{k}={v}" for k, v in ann.items()))
        return {"window": window, "date": tomorrow.isoformat(), "occasion": key,
                "action": "confirmed", "confirmed": True}
    if decision == "cancel":
        confirm_occasion(key, tomorrow.isoformat(), confirmed=False, source="dar_al_ifta",
                         note=" | ".join(f"{k}={v}" for k, v in ann.items()))
        return {"window": window, "date": tomorrow.isoformat(), "occasion": key,
                "action": "cancelled", "confirmed": False}
    return {"window": window, "date": tomorrow.isoformat(), "occasion": key,
            "action": "unverified", "confirmed": False,
            "note": "مفيش إعلان واضح من دار الإفتاء — مفيش نشر على المناسبة لحد التأكيد."}

# ==================== V4.65: تأكيد آلي من تقويم برمجي (Aladhan) ====================
# التوثيق اللي اتقرأ وقت التنفيذ (٢٢ ديسمبر ٢٠٢٦):
#   GET /v1/gToH/{DD-MM-YYYY}?calendarMethod=UAQ  → التاريخ الهجري ليوم ميلادي.
#   GET /v1/islamicCalendar/methods               → UAQ (أم القرى)، HJCoSA (أم القرى معدّلة
#                                                   بتعديلات الرؤية السعودية)، DIYANET (تركيا)،
#                                                   MATHEMATICAL (حسابي). مفيش تقويم مصري مستقل.
#
# المصدر واحد: تقويم أم القرى (UAQ). مفيش مقارنة بين "نسختين" هنا عن قصد — المقارنة القديمة كانت
# gToH مقابل hToG، والاتنين بيقروا نفس التقويم، فكانت مقارنة دائرية بتتفق دايماً ومش بتكشف أي غلط.
# التحقق الحقيقي بدل كده: فحص بعد المغرب بيبعت لعبدالله رسالة واحدة فيها يوم بكرة وزرار إلغاء،
# وفحص نص الليل بيثبّت لوحده، ومبيتكلمش إلا لو التقويم اتغيّر بين الفحصين.
ALADHAN_BASE = "https://api.aladhan.com/v1"
ALADHAN_CALENDAR_METHOD = "UAQ"  # أم القرى — التقويم الوحيد المتاح اللي بيغطي مصر في الـAPI
ALADHAN_TIMEOUT_SEC = 12


def _aladhan_get(path: str) -> dict | None:
    """نداء Aladhan واحد. بيرجّع data أو None لو فشل/الرد مش مفهوم."""
    try:
        r = config.HTTP_GET.get(f"{ALADHAN_BASE}/{path}", timeout=ALADHAN_TIMEOUT_SEC)
        if getattr(r, "status_code", 0) != 200:
            return None
        data = r.json() if callable(getattr(r, "json", None)) else None
        if not isinstance(data, dict) or int(data.get("code") or 0) != 200:
            return None
        return data.get("data") if isinstance(data.get("data"), dict) else None
    except Exception:
        return None


def fetch_hijri(g_date: datetime.date) -> tuple[int, int, int] | None:
    """(سنة, شهر, يوم) هجري لتاريخ ميلادي من تقويم أم القرى."""
    payload = _aladhan_get(
        f"gToH/{g_date.strftime('%d-%m-%Y')}?calendarMethod={ALADHAN_CALENDAR_METHOD}"
    )
    if not payload:
        return None
    try:
        hijri = payload.get("hijri") or {}
        month = hijri.get("month") or {}
        return int(hijri.get("year")), int(month.get("number")), int(hijri.get("day"))
    except Exception:
        return None


def _calendar_file() -> Path:
    return Path(config.MEMORY_DIR) / "occasions_calendar.json"


def calendar_snapshot(date_str: str) -> dict | None:
    """آخر إجابة محفوظة من التقويم لبكرة (بتتكتب في فحص المغرب وتتقارن في نص الليل)."""
    state = _read_json(_calendar_file(), {})
    if isinstance(state, dict):
        entry = state.get(str(date_str))
        return entry if isinstance(entry, dict) else None
    return None


def record_calendar_snapshot(date_str: str, hijri: str, occasion: str = "") -> dict:
    state = _read_json(_calendar_file(), {})
    if not isinstance(state, dict):
        state = {}
    entry = {"date": str(date_str), "hijri": str(hijri or ""), "occasion": str(occasion or ""),
             "ts": int(time.time())}
    state[str(date_str)] = entry
    # بنحتفظ بآخر ٣٠ يوم بس عشان الملف ميكبرش.
    for old in sorted(state)[:-30]:
        state.pop(old, None)
    _write_json(_calendar_file(), state)
    return entry


def calendar_changed(date_str: str, hijri: str) -> bool:
    """هل إجابة التقويم اتغيّرت بين فحص المغرب وفحص نص الليل؟"""
    snap = calendar_snapshot(date_str)
    if not snap:
        return False
    return str(snap.get("hijri") or "") != str(hijri or "")


def auto_confirmation(now: datetime.datetime | None = None) -> dict:
    """قرار آلي لبكرة من تقويم أم القرى (مصدر واحد).

    - التقويم قال إن بكرة هو يوم المناسبة الهجري → confirm.
    - التقويم قال حاجة تانية → cancel (مفيش نشر على يوم مش يوم المناسبة) + رسالة واحدة.
    - النداء فشل أو الرد مش مفهوم → unverified (مفيش نشر) + رسالة واحدة.
    - المناسبات الوطنية (شهر/يوم ميلادي ثابت) → confirm من التاريخ الميلادي نفسه.
    """
    dt = now or datetime.datetime.now(config.CAIRO_TZ)
    tomorrow = dt.date() + datetime.timedelta(days=1)
    candidates = occasions_on(tomorrow)
    base = {"date": tomorrow.isoformat(), "occasion": "", "hijri": None, "target": "",
            "source": "umm_al_qura", "reason": "", "action": "unverified", "confirmed": False}
    if not candidates:
        return {**base, "action": "nothing_due", "reason": "no_occasion_tomorrow"}
    occ = candidates[0]
    key = str(occ.get("key") or occ.get("name") or "")
    base["occasion"] = key
    target = occ.get("hijri")
    if target:
        base["target"] = f"{int(target[-2]):02d}-{int(target[-1]):02d}"
    hijri = fetch_hijri(tomorrow)
    if hijri is None:
        confirm_occasion(key, tomorrow.isoformat(), confirmed=False, source="umm_al_qura",
                         note="نداء التقويم فشل أو رده مش مفهوم")
        return {**base, "reason": "calendar_call_failed"}
    hy, hm, hd = hijri
    base["hijri"] = f"{hd:02d}-{hm:02d}-{hy}"
    if not target:
        confirm_occasion(key, tomorrow.isoformat(), confirmed=True, source="umm_al_qura",
                         note=f"تاريخ ميلادي ثابت | هجري={base['hijri']}")
        return {**base, "action": "confirmed", "confirmed": True, "reason": "fixed_gregorian_date"}
    if hm == int(target[-2]) and hd == int(target[-1]):
        confirm_occasion(key, tomorrow.isoformat(), confirmed=True, source="umm_al_qura",
                         note=f"أم القرى: {base['hijri']}")
        return {**base, "action": "confirmed", "confirmed": True, "reason": "umm_al_qura_matches"}
    confirm_occasion(key, tomorrow.isoformat(), confirmed=False, source="umm_al_qura",
                     note=f"أم القرى: {base['hijri']} — مش يوم المناسبة ({base['target']})")
    return {**base, "action": "cancelled", "confirmed": False, "reason": "calendar_says_other_day"}


def cancel_occasion(date_str: str, key: str = "", note: str = "إلغاء يدوي من عبدالله") -> dict:
    """إلغاء مناسبة بكرة بضغطة زرار من رسالة فحص المغرب.

    المفتاح مش لازم يتبعت مع الزرار (callback_data في تليجرام محدود بـ64 بايت وأسماء المناسبات
    عربية) — بنجيبه من كتالوج اليوم نفسه لو مش موجود.
    """
    resolved = str(key or "").strip()
    if not resolved:
        try:
            day = datetime.date.fromisoformat(str(date_str))
            found = occasions_on(day)
            if found:
                resolved = str(found[0].get("key") or found[0].get("name") or "")
        except Exception:
            resolved = ""
    if not resolved:
        return {"date": str(date_str), "key": "", "confirmed": False, "cancelled": False}
    entry = confirm_occasion(resolved, str(date_str), confirmed=False, source="owner_cancel", note=note)
    return {**entry, "cancelled": True}
