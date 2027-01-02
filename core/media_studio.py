"""
محرك الميديا الاحترافي (V4.1):
- Pexels عبر /v1/videos/search و/v1/search، وPixabay بـ per_page=200.
- كاش 7 أيام للنجاح فقط (لا يُخزّن أي فشل HTTP أو نتيجة فارغة — إصلاح Bug #6).
- سقف 24 طلب/ريل، 120/ساعة، 600/يوم، وتوزيع 70/30، مع التقاط MediaRateLimitError بسلاسة بين المصادر (إصلاح Bug #10).
- عند 429: توقف كامل فوري للمصدر (صفر retry عشوائي).
- لا تُسجَّل اللقطات في used_clips.json إلا بعد نجاح بيلد الريل واجتياز بوابة الجودة (commit_clips=False — إصلاح Bug #12).
- ممنوع الخلفية السادة نهائياً؛ المشهد 1 فيديو حقيقي إلزاماً.
"""
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np

from core.config import (
    SCENE_DARK_MEAN_MAX,
    MEDIA_MIN_SHARPNESS,
    MEDIA_MAX_SHAKE,
    ALLOW_SOLID_BG,
    CLIP_COOLDOWN_REELS,
    MEDIA_GENERIC_FALLBACK_QUERIES,
    HTTP_GET,
    MEDIA_BRIGHTNESS_PROBE_FPS,
    MEDIA_BRIGHTNESS_PROBE_H,
    MEDIA_BRIGHTNESS_PROBE_W,
    MEDIA_CACHE_FILE,
    MEDIA_CACHE_TTL_DAYS,
    MEDIA_MAX_REQS_PER_DAY,
    MEDIA_MAX_REQS_PER_HOUR,
    MEDIA_MAX_REQS_PER_REEL,
    MEDIA_MIN_CLIP_BRIGHTNESS,
    MEDIA_PEXELS_RATIO,
    MEDIA_QUOTA_FILE,
    PEXELS_API_KEY,
    PIXABAY_API_KEY,
    COVERR_API_KEY,
    MEDIA_SOURCE_WEIGHTS,
    MEDIA_FIRST_SCENE_MIN_HEIGHT,
    MEDIA_MIN_SOURCE_WIDTH,
    COVERR_ATTRIBUTION,
    COVERR_ENABLED,
    MEDIA_SOURCE_CAPS,
    USED_CLIPS_FILE,
)
from core.errors import MediaSceneEmptyError, MediaSourceOutageError
from core.memory import MEMORY_DIR, _read_json, _write_json, log_warning

assert ALLOW_SOLID_BG is False, "Solid fallback backgrounds are permanently banned in HekayaX."


class MediaRateLimitError(RuntimeError):
    """يُرفع فوراً عند 429 أو بلوغ سقف النداءات لإيقاف الاستنزاف تماماً."""


class MediaUnavailableError(RuntimeError):
    """يُرفع عند غياب مفاتيح الميديا أو استحالة جلب لقطة حقيقية (ممنوع الخلفية السادة)."""


def _load_quota_state() -> dict:
    st = _read_json(MEDIA_QUOTA_FILE, None, critical=False)
    if not isinstance(st, dict):
        st = {"request_timestamps": [], "pexels_count": 0, "pixabay_count": 0, "blocked_until": {}}
    st.setdefault("request_timestamps", [])
    st.setdefault("pexels_count", 0)
    st.setdefault("pixabay_count", 0)
    if not isinstance(st.get("blocked_until"), dict):
        st["blocked_until"] = {}
    return st


def _save_quota_state(st: dict):
    now = int(time.time())
    st["request_timestamps"] = [int(t) for t in (st.get("request_timestamps") or []) if now - int(t) < 86400]
    _write_json(MEDIA_QUOTA_FILE, st)


def get_media_budget_status() -> dict:
    now = int(time.time())
    st = _load_quota_state()
    ts_list = [int(t) for t in (st.get("request_timestamps") or []) if now - int(t) < 86400]
    used_hour = sum(1 for t in ts_list if now - t < 3600)
    used_day = len(ts_list)
    blocked = {k: v - now for k, v in (st.get("blocked_until") or {}).items() if int(v or 0) > now}
    return {
        "has_pexels": bool(PEXELS_API_KEY),
        "has_pixabay": bool(PIXABAY_API_KEY),
        "has_coverr": bool(COVERR_API_KEY),
        "used_hour": used_hour,
        "remaining_hour": max(0, MEDIA_MAX_REQS_PER_HOUR - used_hour),
        "used_day": used_day,
        "remaining_day": max(0, MEDIA_MAX_REQS_PER_DAY - used_day),
        "blocked_sources_sec": blocked,
        "ok": bool(PEXELS_API_KEY or PIXABAY_API_KEY or COVERR_API_KEY) and used_hour < MEDIA_MAX_REQS_PER_HOUR and used_day < MEDIA_MAX_REQS_PER_DAY,
    }


def _check_and_consume_quota(source: str, reel_req_counter: dict):
    now = int(time.time())
    st = _load_quota_state()

    blocked_until = int((st.get("blocked_until") or {}).get(source) or 0)
    if blocked_until > now:
        mins_left = max(1, (blocked_until - now) // 60)
        raise MediaRateLimitError(f"المصدر {source} موقوف مؤقتاً بعد 429 لمدة {mins_left} دقيقة إضافية (صفر retry عشوائي).")

    if reel_req_counter["count"] >= MEDIA_MAX_REQS_PER_REEL:
        raise MediaRateLimitError(f"بلغ الريل سقفه الأقصى ({MEDIA_MAX_REQS_PER_REEL} طلباً) — أُوقف الجلب لحماية الحصة.")

    # V4.64 (بند ١): سقف لكل مصدر على حدة فوق السقف العام.
    _cap = (MEDIA_SOURCE_CAPS.get(source) or {}).get("per_hour")
    if _cap:
        _src_ts = [int(t) for t in ((st.get("source_hits") or {}).get(source) or []) if now - int(t) < 3600]
        if len(_src_ts) >= int(_cap):
            raise MediaRateLimitError(
                f"المصدر {source} وصل سقفه الخاص ({_cap}/ساعة) — الطلب اتحوّل لمصدر تاني بدل ما نعدّي الحد."
            )
    ts_list = [int(t) for t in (st.get("request_timestamps") or []) if now - int(t) < 86400]
    last_hour = sum(1 for t in ts_list if now - t < 3600)
    if last_hour >= MEDIA_MAX_REQS_PER_HOUR:
        raise MediaRateLimitError(f"تم بلوغ سقف الميديا الساعي ({MEDIA_MAX_REQS_PER_HOUR}/ساعة) — توقف لحين عودة الحد.")
    if len(ts_list) >= MEDIA_MAX_REQS_PER_DAY:
        raise MediaRateLimitError(f"تم بلوغ سقف الميديا اليومي ({MEDIA_MAX_REQS_PER_DAY}/يوم) — توقف لحين عودة الحد.")

    ts_list.append(now)
    st["request_timestamps"] = ts_list
    _hits = st.get("source_hits")
    if not isinstance(_hits, dict):
        _hits = {}
    _hits[source] = [int(t) for t in (_hits.get(source) or []) if now - int(t) < 3600] + [now]
    st["source_hits"] = _hits
    if source == "pexels":
        st["pexels_count"] = int(st.get("pexels_count") or 0) + 1
    elif source == "pixabay":
        st["pixabay_count"] = int(st.get("pixabay_count") or 0) + 1
    elif source == "coverr":
        st["coverr_count"] = int(st.get("coverr_count") or 0) + 1
    _save_quota_state(st)
    reel_req_counter["count"] += 1


def _trip_429_hard_stop(source: str, retry_after_header: str = ""):
    now = int(time.time())
    cooldown_s = 3600
    try:
        if retry_after_header and retry_after_header.strip().isdigit():
            cooldown_s = max(60, min(86400, int(retry_after_header.strip())))
    except Exception:
        pass
    st = _load_quota_state()
    st["blocked_until"][source] = now + cooldown_s
    _save_quota_state(st)
    raise MediaRateLimitError(f"استجاب {source} بكود 429 — تم تفعيل توقف كامل لمدة {cooldown_s // 60} دقيقة بدون retry عشوائي.")


def _load_media_cache() -> dict:
    raw = _read_json(MEDIA_CACHE_FILE, {}, critical=False)
    if not isinstance(raw, dict):
        return {}
    now = int(time.time())
    ttl = MEDIA_CACHE_TTL_DAYS * 86400
    return {
        k: v
        for k, v in raw.items()
        if isinstance(v, dict)
        and (now - int(v.get("cached_at") or 0)) < ttl
        and isinstance(v.get("items"), list)
        and len(v["items"]) > 0
    }


def _save_media_cache(cache: dict):
    if len(cache) > 160:
        keys = sorted(cache.keys(), key=lambda k: int(cache[k].get("cached_at") or 0))
        for old_k in keys[: len(cache) - 160]:
            cache.pop(old_k, None)
    _write_json(MEDIA_CACHE_FILE, cache)


def load_clip_history() -> list[dict]:
    raw = _read_json(USED_CLIPS_FILE, {}, critical=False)
    if isinstance(raw, dict) and isinstance(raw.get("clips"), list):
        return raw["clips"]
    out = []
    if isinstance(raw, dict):
        for cid in (raw.get("recent_ids") or []):
            src = cid.split(":", 1)[0] if ":" in str(cid) else "pexels"
            out.append({"clip_id": str(cid), "reel_number": 0, "source": src, "topic": "", "ts": 0})
    elif isinstance(raw, list):
        for cid in raw:
            src = cid.split(":", 1)[0] if ":" in str(cid) else "pexels"
            out.append({"clip_id": str(cid), "reel_number": 0, "source": src, "topic": "", "ts": 0})
    return out


def save_clip_history(records: list[dict]):
    recent_ids = [r["clip_id"] for r in records[-400:] if r.get("clip_id")]
    by_topic: dict[str, list[str]] = {}
    for r in records[-400:]:
        t = str(r.get("topic") or "").strip().lower()[:30]
        if t:
            lst = by_topic.setdefault(t, [])
            if r["clip_id"] not in lst:
                lst.append(r["clip_id"])
                by_topic[t] = lst[-20:]
    _write_json(USED_CLIPS_FILE, {"clips": records[-600:], "recent_ids": recent_ids, "by_topic": by_topic})


def get_clip_last_reel_map(records: list[dict]) -> dict[str, int]:
    last_map: dict[str, int] = {}
    for r in records:
        cid = str(r.get("clip_id") or "")
        if cid:
            last_map[cid] = max(last_map.get(cid, -1), int(r.get("reel_number") or 0))
    return last_map


# V4.78 (بند ١٤٤): المقطع لازم يكون فيديو حقيقي — مش صورة، ومش رسمة/أنميشن/كوميك.
_ILLUSTRATION_MARKERS = (
    "illustration", "illustrated", "illustrator", "animation", "animated", "cartoon",
    "anime", "manga", "drawing", "drawn", "clipart", "clip-art", "clip art", "vector",
    "graphic", "comic", "painting", "sketch", "watercolor", "3d render", "render",
)


def scene_frame_richness(media_path: Path, is_video: bool = True,
                         samples: tuple[float, ...] = (0.0, 0.5, 1.5)) -> dict:
    """V4.80 (بند ١٨٤): هل خلفية المشهد شبه سادة؟ (قاعدة عبدالله ١٢ ديسمبر: ممنوع فريم فاضي
    أو خلفية سادة بين المشاهد.)

    V4.83 (بند ٢١٠): كان بيقيس إطار واحد عند ٠.٥ث. عبدالله شاف «أول فريم رمادي شبه فاضي» في
    ريل الفضاء — وده بيفلت من القياس لو الكليب فيه fade-in (أول ثانية سادة والباقي مليان)،
    وكمان لو استخراج الإطار فشل كان بيرجع `measured=False` ويمرّ بصمت. دلوقتي: بناخد **أغنى**
    إطار من عيّنات (٠.٠ / ٠.٥ / ١.٥ث)، ولو مفيش عيّنة اتقاست بنطبع `SCENE_RICHNESS_UNMEASURED`.
    """
    try:
        from PIL import Image as _Img
        import subprocess as _sp
        src_path = Path(str(media_path))
        measured: list[dict] = []
        _used: list[float] = []

        def _measure(open_path: Path) -> dict | None:
            try:
                with _Img.open(open_path) as im:
                    g = im.convert("L").resize((160, 284))
                    px = list(g.getdata())
                    mean = sum(px) / float(len(px))
                    std = (sum((v - mean) ** 2 for v in px) / float(len(px))) ** 0.5
                    w, h = g.size
                    edges = 0
                    for y in range(0, h - 1, 2):
                        row = y * w
                        for x in range(0, w - 1, 2):
                            if abs(px[row + x] - px[row + x + 1]) > 12 or abs(px[row + x] - px[row + x + w]) > 12:
                                edges += 1
                    total = float(((h // 2) * (w // 2)) or 1)
                    # V5.12 (بند ٢٩٢): حِدّة = متوسط الفرق الثاني (لابلاس تقريبي) على صورة
                    # مصغّرة، وبصمة ٢٨×٥٠ للكشف عن الرعشة بين العيّنات.
                    lap = 0.0
                    cnt = 0
                    for y in range(1, h - 1, 2):
                        row = y * w
                        for x in range(1, w - 1, 2):
                            lap += abs(2 * px[row + x] - px[row + x - 1] - px[row + x + 1])
                            cnt += 1
                    sharp = round(lap / float(max(1, cnt)), 2)
                    thumb = [px[(y * w + x)] for y in range(0, h, max(1, h // 28))
                             for x in range(0, w, max(1, w // 50))]
                    return {"std": round(std, 2), "edges": round(edges / total, 3),
                            "mean": round(mean, 1), "sharpness": sharp, "thumb": thumb}
            except Exception:  # noqa: BLE001
                return None

        if is_video:
            for _t in samples:
                tmp = Path(str(src_path) + f".rich_{str(_t).replace('.', '_')}.png")
                try:
                    _sp.run(["ffmpeg", "-y", "-v", "error", "-ss", str(_t), "-i", str(src_path),
                             "-frames:v", "1", str(tmp)], capture_output=True, timeout=30, check=False)
                    if tmp.exists() and tmp.stat().st_size > 0:
                        _m = _measure(tmp)
                        if _m:
                            measured.append(_m)
                            _used.append(_t)
                finally:
                    try:
                        tmp.unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        pass
        else:
            _m = _measure(src_path)
            if _m:
                measured.append(_m)
                _used.append(0.0)

        if not measured:
            print(f"SCENE_RICHNESS_UNMEASURED: path={src_path.name} — مفيش إطار اتقاس", flush=True)
            return {"plain": False, "std": 0.0, "edges": 0.0, "measured": False, "samples": []}

        # أغنى عيّنة هي الحكم: fade-in مش معناه خلفية سادة، لكن كليب سادة في كل العيّنات سادة.
        best = max(measured, key=lambda m: (m["std"], m["edges"]))
        plain = (best["std"] < 12.0 and best["edges"] < 0.06)
        # V5.10 (بند ٢٨٤): فريم غامق (متوسط سطوع قريب من الأسود) مشاهدته مستحيلة زي الفريم السادة
        # بالظبط، وكان بيفلت لأن الفحص كان بيبص على التباين بس.
        _mean_best = float(best.get("mean") or 0.0)
        _dark = bool(_mean_best and _mean_best < float(SCENE_DARK_MEAN_MAX))
        # V5.12 (بند ٢٩٢): ضبابي (حِدّة منخفضة) أو مرتجف (فرق كبير بين العيّنات).
        _sharp = float(best.get("sharpness") or 0.0)
        # حِدّة صفر = فريم ساده أصلاً (بيترفض من plain) — مانخلطش الحالتين
        _blurry = bool(0 < _sharp < float(MEDIA_MIN_SHARPNESS))
        _motion = 0.0
        if len(measured) >= 2:
            _t0 = measured[0].get("thumb") or []
            _t1 = measured[1].get("thumb") or []
            if _t0 and len(_t0) == len(_t1):
                _motion = sum(abs(float(a) - float(b)) for a, b in zip(_t0, _t1)) / float(len(_t0))
        _shaky = bool(_motion and _motion > float(MEDIA_MAX_SHAKE))
        return {"plain": bool(plain), "dark": _dark, "mean": _mean_best,
                "std": best["std"], "edges": best["edges"],
                "sharpness": _sharp, "blurry": _blurry, "motion": round(_motion, 2),
                "shaky": _shaky, "measured": True, "samples": _used}
    except Exception as exc:  # noqa: BLE001
        log_warning("media_studio", "scene_frame_richness_failed", exc)
        return {"plain": False, "std": 0.0, "edges": 0.0, "measured": False, "samples": []}


def probe_band_luma(media_path: Path, is_video: bool = True, band=(1150, 1400)) -> float | None:
    """V4.78 (بند ١٦١): متوسط سطوع الشريط اللي بيقع تحته نص الترجمة (0..1).

    بيستخدم أول إطار في الفيديو (أو الصورة نفسها) — رقم واحد لكل مشهد يكفي لتكييف الحد والظل.
    """
    try:
        from PIL import Image as _Img
        if is_video:
            tmp = Path(str(media_path) + ".luma.png")
            cmd = ["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", str(media_path),
                   "-frames:v", "1", str(tmp)]
            subprocess.run(cmd, capture_output=True, timeout=30, check=False)
            if not Path(tmp).exists():
                cmd[3:5] = ["-ss", "0"]
                subprocess.run(cmd, capture_output=True, timeout=30, check=False)
            if not Path(tmp).exists():
                return None
            with _Img.open(tmp) as im:
                src = im.convert("L")
            try:
                Path(tmp).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        else:
            with _Img.open(media_path) as im:
                src = im.convert("L")
        w, h = src.size
        top = max(0, min(h - 1, int(band[0] * h / 1920)))
        bot = max(top + 1, min(h, int(band[1] * h / 1920)))
        crop = src.crop((0, top, w, bot))
        small = crop.resize((32, 8))
        px = list(small.getdata())
        return round(sum(px) / (255.0 * len(px)), 3) if px else None
    except Exception as exc:  # noqa: BLE001
        log_warning("media_studio", "probe_band_luma_failed", exc)
        return None


def is_illustration_like(cand: dict) -> bool:
    txt = f"{cand.get('tags') or ''} {cand.get('url') or ''} {cand.get('alt') or ''}".lower()
    return any(m in txt for m in _ILLUSTRATION_MARKERS)


def is_real_video_candidate(cand: dict) -> bool:
    """فيديو حقيقي فقط: نوع الفيديو + مش illustrated/animated."""
    if str(cand.get("media_kind") or "") != "video":
        return False
    return not is_illustration_like(cand)


def is_clip_in_cooldown(clip_id: str, current_reel_number: int, last_reel_map: dict[str, int]) -> bool:
    if clip_id not in last_reel_map:
        return False
    return (int(current_reel_number) - int(last_reel_map[clip_id])) < CLIP_COOLDOWN_REELS


def record_reel_clips(clip_entries: list[dict], reel_number: int):
    if not clip_entries:
        return
    records = load_clip_history()
    now = int(time.time())
    for ent in clip_entries:
        records.append({
            "clip_id": ent["clip_id"],
            "reel_number": int(reel_number),
            "source": ent.get("source", "pexels"),
            "media_kind": ent.get("media_kind", "video"),
            "topic": ent.get("topic", ""),
            "ts": now,
        })
    save_clip_history(records)


# ==================== V4.62 (بند 16): بصمة بصرية للكليب ====================
# نفس اللقطة كانت بترجع تاني باسم/مصدر مختلف لأن التتبّع كان بالـclip_id بس. البصمة هنا من
# أول فريم للفيديو (أو الصورة نفسها) بـimagehash.phash، والمقارنة بمسافة هامنغ.
FINGERPRINT_FILE_NAME = "media_fingerprints.json"
FINGERPRINT_KEEP = 400
FINGERPRINT_MAX_DISTANCE = 6


def _fingerprint_path() -> Path:
    return Path(MEMORY_DIR) / FINGERPRINT_FILE_NAME


def load_clip_fingerprints() -> list[dict]:
    data = _read_json(_fingerprint_path(), [], critical=False)
    return data if isinstance(data, list) else []


def save_clip_fingerprints(records: list[dict]) -> None:
    try:
        _write_json(_fingerprint_path(), records[-FINGERPRINT_KEEP:])
    except Exception as exc:  # noqa: BLE001
        log_warning("media_studio", "save_clip_fingerprints", exc)


def clip_visual_fingerprint(path: Path, *, is_video: bool = True) -> str:
    """
    بصمة بصرية hex (phash) لأول فريم. أي فشل (مفيش ffmpeg/ملف تالف/مكتبة ناقصة) بيرجّع "" —
    الفحص بيعدّي ويسجّل، وممنوع الفحص ده يوقف الرندر.
    """
    try:
        import imagehash
        from PIL import Image
    except Exception as exc:  # noqa: BLE001
        log_warning("media_studio", "imagehash unavailable", exc)
        return ""
    try:
        if is_video:
            frame = path.with_suffix(".fp.jpg")
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-frames:v", "1", "-vf", "scale=256:-1", str(frame)]
            subprocess.run(cmd, capture_output=True, timeout=30, check=False)
            if not frame.exists():
                return ""
            with Image.open(frame) as im:
                h = str(imagehash.phash(im.convert("RGB")))
            frame.unlink(missing_ok=True)
            return h
        with Image.open(path) as im:
            return str(imagehash.phash(im.convert("RGB")))
    except Exception as exc:  # noqa: BLE001
        log_warning("media_studio", "clip_visual_fingerprint", exc)
        return ""


def fingerprint_distance(fp_a: str, fp_b: str) -> int:
    """مسافة هامنغ بين بصمتين hex — 999 لو أي واحدة مش صالحة."""
    try:
        import imagehash

        return int(imagehash.hex_to_hash(fp_a) - imagehash.hex_to_hash(fp_b))
    except Exception:  # noqa: BLE001
        return 999


def is_duplicate_footage(fp: str, known: list[str], *, max_distance: int = FINGERPRINT_MAX_DISTANCE) -> bool:
    """نفس اللقطة؟ (بصمة قريبة جداً من أي بصمة معروفة)"""
    if not fp:
        return False
    return any(fingerprint_distance(fp, other) <= int(max_distance) for other in known if other)


def _api_search_pexels(query: str, media_kind: str, reel_req_counter: dict) -> tuple[list[dict], bool]:
    if not PEXELS_API_KEY:
        return [], False
    _check_and_consume_quota("pexels", reel_req_counter)
    if media_kind == "video":
        url = "https://api.pexels.com/v1/videos/search"
        params = {"query": query, "per_page": 40, "orientation": "portrait"}
    else:
        url = "https://api.pexels.com/v1/search"
        params = {"query": query, "per_page": 40, "orientation": "portrait"}

    try:
        r = HTTP_GET.get(url, headers={"Authorization": PEXELS_API_KEY}, params=params, timeout=25)
    except Exception as exc:
        log_warning("media_studio", f"Pexels {media_kind} network error ({query})", exc)
        return [], False

    if r.status_code == 429:
        _trip_429_hard_stop("pexels", r.headers.get("Retry-After", ""))
    if r.status_code != 200:
        log_warning("media_studio", f"Pexels {media_kind} HTTP {r.status_code} ({query})", r.text[:160])
        return [], False

    items: list[dict] = []
    data = r.json() if r.text else {}
    if media_kind == "video":
        for vid in (data.get("videos") or []):
            best = None
            for f in (vid.get("video_files") or []):
                if f.get("file_type") != "video/mp4" or not f.get("link"):
                    continue
                w, h = int(f.get("width") or 0), int(f.get("height") or 0)
                if max(w, h) < 720 or max(w, h) > 2200:
                    continue
                if best is None or (h > w and best[1] <= best[0]) or (max(w, h) > max(best[0], best[1])):
                    best = (w, h, f["link"])
            if best:
                items.append({
                    "clip_id": f"pexels:v:{vid.get('id')}",
                    "source": "pexels",
                    "media_kind": "video",
                    "width": best[0],
                    "height": best[1],
                    "duration": float(vid.get("duration") or 5.0),
                    "url": best[2],
                    "tags": str(vid.get("url") or "").lower(),
                })
    else:
        for ph in (data.get("photos") or []):
            src = ph.get("src") or {}
            link = src.get("large2x") or src.get("portrait") or src.get("original")
            if link:
                items.append({
                    "clip_id": f"pexels:p:{ph.get('id')}",
                    "source": "pexels",
                    "media_kind": "photo",
                    "width": int(ph.get("width") or 1080),
                    "height": int(ph.get("height") or 1920),
                    "duration": 0.0,
                    "url": link,
                    "tags": str(ph.get("alt") or "").lower(),
                })
    return items, True


def _api_search_pixabay(query: str, media_kind: str, reel_req_counter: dict) -> tuple[list[dict], bool]:
    if not PIXABAY_API_KEY:
        return [], False
    _check_and_consume_quota("pixabay", reel_req_counter)
    url = "https://pixabay.com/api/videos/" if media_kind == "video" else "https://pixabay.com/api/"
    # V5.10 (بند ٢٨٦): ٣٠ نتيجة كفاية للاختيار — ٢٠٠ كانت بتاخد وقت تحميل وفهرسة بلا فايدة.
    params = {"key": PIXABAY_API_KEY, "q": query, "per_page": 30, "safesearch": "true"}
    if media_kind == "photo":
        params["orientation"] = "vertical"

    try:
        r = HTTP_GET.get(url, params=params, timeout=25)
    except Exception as exc:
        log_warning("media_studio", f"Pixabay {media_kind} network error ({query})", exc)
        return [], False

    if r.status_code == 429:
        _trip_429_hard_stop("pixabay", r.headers.get("Retry-After", ""))
    if r.status_code != 200:
        log_warning("media_studio", f"Pixabay {media_kind} HTTP {r.status_code} ({query})", r.text[:160])
        return [], False

    items: list[dict] = []
    data = r.json() if r.text else {}
    for hit in (data.get("hits") or []):
        if media_kind == "video":
            vids = hit.get("videos") or {}
            cand = vids.get("medium") or vids.get("large") or vids.get("small")
            if cand and cand.get("url"):
                items.append({
                    "clip_id": f"pixabay:v:{hit.get('id')}",
                    "source": "pixabay",
                    "media_kind": "video",
                    "width": int(cand.get("width") or 1080),
                    "height": int(cand.get("height") or 1920),
                    "duration": float(hit.get("duration") or 5.0),
                    "url": cand["url"],
                    "tags": str(hit.get("tags") or "").lower(),
                })
        else:
            link = hit.get("largeImageURL") or hit.get("webformatURL")
            if link:
                items.append({
                    "clip_id": f"pixabay:p:{hit.get('id')}",
                    "source": "pixabay",
                    "media_kind": "photo",
                    "width": int(hit.get("imageWidth") or 1080),
                    "height": int(hit.get("imageHeight") or 1920),
                    "duration": 0.0,
                    "url": link,
                    "tags": str(hit.get("tags") or "").lower(),
                })
    return items, True


# V4.64: فشل نداء المصدر ≠ صفر نتايج — بنسجّل وقت آخر فشل لكل مصدر عشان acquire_reel_media_assets
# تفرّق بين «انقطاع مصادر» (هولد) و«مفيش نتايج» (مشهد فاضي = فشل حزمة عادي).
_SOURCE_CALL_FAILED_AT: dict[str, float] = {}


def _search_cached(source: str, media_kind: str, query: str, cache: dict, reel_req_counter: dict, *, cache_only: bool = False) -> list[dict]:
    norm_q = " ".join((query or "").lower().split())[:60]
    cache_key = f"{source}:{media_kind}:{norm_q}"
    if cache_key in cache and cache[cache_key].get("items"):
        return list(cache[cache_key]["items"])
    if cache_only:
        return []

    if source == "pexels":
        items, ok = _api_search_pexels(norm_q, media_kind, reel_req_counter)
    elif source == "coverr":
        items, ok = _api_search_coverr(norm_q, media_kind, reel_req_counter)
    else:
        items, ok = _api_search_pixabay(norm_q, media_kind, reel_req_counter)
    if ok and items:
        cache[cache_key] = {"cached_at": int(time.time()), "items": items[:60]}
        _save_media_cache(cache)
    if not ok:
        _SOURCE_CALL_FAILED_AT[source] = time.time()
        return []
    return items


def _api_search_coverr(query: str, media_kind: str, reel_req_counter: dict) -> tuple[list[dict], bool]:
    """V4.64 (بند ١): Coverr مصدر تالت للفيديو — توثيق Coverr: GET https://api.coverr.co/videos
    بهيدر x-api-key، وفلتر is_vertical:true مع استبعاد is_ai_generated، وurls=true لروابط mp4.
    الترخيص التجاري مجاني بشرط إسناد واحد في كابشن المنشور: «Videos by Coverr (coverr.co)».
    """
    if not COVERR_API_KEY or media_kind != "video":
        return [], False
    _check_and_consume_quota("coverr", reel_req_counter)
    params = {
        "query": query,
        "page_size": 20,
        "sort": "popular",
        "urls": "true",
        "filter": "is_vertical:true,is_ai_generated:false,is_premium:false",
    }
    try:
        r = HTTP_GET.get(
            "https://api.coverr.co/videos",
            headers={"x-api-key": COVERR_API_KEY},
            params=params,
            timeout=25,
        )
    except Exception as exc:
        log_warning("media_studio", f"Coverr network error ({query})", exc)
        return [], False
    if r.status_code == 429:
        _trip_429_hard_stop("coverr", r.headers.get("Retry-After", ""))
    if r.status_code != 200:
        log_warning("media_studio", f"Coverr HTTP {r.status_code} ({query})", r.text[:160])
        return [], False
    items: list[dict] = []
    data = r.json() if r.text else {}
    for hit in (data.get("hits") or []):
        urls = hit.get("urls") or {}
        link = urls.get("mp4_download") or urls.get("mp4") or ""
        if not link:
            continue
        tags = " ".join(
            [str(hit.get("title") or ""), str(hit.get("description") or "")]
            + [str(t) for t in (hit.get("tags") or [])]
        ).lower()
        items.append({
            "clip_id": f"coverr:v:{hit.get('id')}",
            "source": "coverr",
            "media_kind": "video",
            "width": int(hit.get("max_width") or 1080),
            "height": int(hit.get("max_height") or 1920),
            "duration": float(hit.get("duration") or 6.0),
            "url": link,
            "tags": tags,
            "attribution": COVERR_ATTRIBUTION,
        })
    return items, True


def ensure_coverr_credit(caption: str, sources_sequence: list[str] | None = None) -> str:
    """V4.64 (بند ١): إسناد Coverr مرة واحدة في كابشن المنشور (شرط الفئة المجانية).

    الترخيص بيطلب Credit واحد لكل منشور — مش لكل كليب — و«Videos by Coverr (coverr.co)» بالنص.
    """
    # V4.81 (بند ١٨٦): الإسناد شرط ترخيص للـAPI المجاني. طالما Coverr مقفول مفيش كليب منه
    # فأكيد مفيش إسناد. ولو الفلاج اتفتح، الإسناد بيرجع للكابشن تلقائياً.
    cap = str(caption or "")
    if not COVERR_ENABLED:
        return cap
    if "coverr" not in [str(x or "").lower() for x in (sources_sequence or [])]:
        return cap
    if COVERR_ATTRIBUTION.lower() in cap.lower():
        return cap
    return (cap.rstrip() + "\n\n" + COVERR_ATTRIBUTION).strip()


def reel_needs_coverr_attribution(clips: list[dict]) -> bool:
    """V4.64 (بند ١): هل الريل فيه أي كليب من Coverr؟ لو أيوه الكابشن لازم يحمل الإسناد مرة واحدة."""
    for clip in clips or []:
        if isinstance(clip, dict) and str(clip.get("source") or "") == "coverr":
            return True
    return False


# V4.87 (بند ٢٢٦): المقاطع المرفوضة في نفس الحزمة كانت بترجع تاني في المحاولة الجاية
# (`dark clip rejected before render` لنفس ٤ مقاطع كل محاولة) — كل محاولة بتضيّع وقت في نفس الرفض.
_PACKAGE_REJECTED: set = set()


def reset_package_rejections() -> None:
    _PACKAGE_REJECTED.clear()


def record_package_rejection(clip_id: str) -> None:
    key = clip_asset_key(clip_id)
    if key:
        _PACKAGE_REJECTED.add(key)


def package_rejected_clips() -> set:
    return set(_PACKAGE_REJECTED)


def clip_asset_key(clip_id: str) -> str:
    """V4.83 (بند ٢٠٥): مفتاح الأصل نفسه بغض النظر عن نوع الملف.

    عبدالله شاف نفس المقطع مرتين في نفس الريل (مشهد الشجرتين، ومشهد الفصل). السبب إن
    التتبّع كان بالـ`clip_id` كامل، ونفس الأصل بيرجع أحياناً كـ`pexels:v:123` (فيديو)
    وأحياناً كـ`pexels:p:123` (صورة) أو بمصدر تاني — فالتكرار بيفلت. المفتاح هنا
    (المصدر + رقم الأصل) عشان أي شكل لنفس الأصل يتحسب واحد.
    """
    raw = str(clip_id or "").strip()
    if not raw:
        return ""
    parts = raw.split(":")
    if len(parts) >= 3 and parts[1] in ("v", "p", "video", "photo", "img"):
        return f"{parts[0]}:{parts[2]}"
    return raw


def apply_local_cache_filters(
    candidates: list[dict],
    *,
    query: str,
    visual_family: str,
    used_in_reel: set[str],
    last_reel_map: dict[str, int],
    current_reel_number: int,
    allow_relaxed_cooldown: bool = False,
    min_height: int = 0,
    min_width: int = 0,
) -> list[dict]:
    q_words = {w.lower() for w in (query or "").split() if len(w) >= 3}
    fam_words = {w.lower() for w in (visual_family or "").split() if len(w) >= 3}

    filtered = []
    for c in candidates:
        cid = c.get("clip_id") or ""
        _akey = clip_asset_key(cid)
        if not cid or cid in used_in_reel or (_akey and _akey in used_in_reel):
            continue
        if _akey and _akey in _PACKAGE_REJECTED:
            continue
        # V4.64 (بند ١): المشهد الأول لازم 1080p على الأقل — الكليب الأصغر بيتخطى هناك بس.
        if int(min_height or 0) > 0 and int(c.get("height") or 0) < int(min_height):
            continue
        # V4.66: كل مشهد لازم يكون بعرض 1080 على الأقل. الكليب الأقل بيترفض من الاختيار خالص —
        # ممنوع نكبّره 1.5× ونسميه 1080p (ده اللي خلى ٥ من ٩ مشاهد في الريل المنشور تبان سيئة).
        if int(min_width or 0) > 0 and int(c.get("width") or 0) < int(min_width):
            continue
        in_cd = is_clip_in_cooldown(cid, current_reel_number, last_reel_map)
        if in_cd and not allow_relaxed_cooldown:
            continue

        w, h = int(c.get("width") or 0), int(c.get("height") or 0)
        dur = float(c.get("duration") or 0.0)
        tags = str(c.get("tags") or "").lower()

        score = 0
        if h > w:
            score += 30
        elif h == w:
            score += 10
        if max(w, h) >= 1080:
            score += 20
        if c.get("media_kind") == "video" and dur >= 3.0:
            score += 15
        if q_words and any(qw in tags for qw in q_words):
            score += 15
        if fam_words and any(fw in tags for fw in fam_words):
            score += 10
        if cid not in last_reel_map:
            score += 25
        elif allow_relaxed_cooldown:
            score += min(20, max(0, int(current_reel_number) - int(last_reel_map[cid])))

        filtered.append((score, last_reel_map.get(cid, -999999), c))

    filtered.sort(key=lambda tup: (tup[0], -tup[1]), reverse=True)
    return [tup[2] for tup in filtered]


def _weighted_source_order(prev_source: str, counts: dict[str, int]) -> list[str]:
    """V4.64 (بند ١): التوزيع الوزني 45/35/20 بين المتاح فعلاً، مع الدوران."""
    sources = list(available_media_sources())
    if not sources:
        return []
    total = sum(int(counts.get(s) or 0) for s in sources)

    def _deficit(src: str) -> float:
        weight = float(MEDIA_SOURCE_WEIGHTS.get(src) or 0)
        if total <= 0:
            return -weight
        actual = int(counts.get(src) or 0) / float(total)
        return actual - (weight / 100.0)

    ordered = sorted(sources, key=lambda src: (_deficit(src), -float(MEDIA_SOURCE_WEIGHTS.get(src) or 0)))
    if prev_source in ordered and len(ordered) > 1 and ordered[0] == prev_source:
        ordered = ordered[1:] + [prev_source]
    return ordered


def choose_source_order(prev_source: str, scene_idx: int) -> list[str]:
    """
    ترتيب المصادر للمشهد.

    V4.50 (بند 5): لو مفتاح واحد بس موجود، التوزيع بيبقى 100% منه (مثال: Pexels مش مضبوط =>
    100% Pixabay) — التوزيع 70/30 بيتطبق فقط لما المفتاحين موجودين فعلاً.
    """
    sources = available_media_sources()
    if not sources:
        raise MediaUnavailableError(
            "مفاتيح الميديا مفقودة (PEXELS_API_KEY وPIXABAY_API_KEY وCOVERR_API_KEY غير مضبوطين). "
            "ممنوع إنتاج ريلز بخلفية سادة — أضف مفتاح واحد منهم على الأقل في GitHub Secrets."
        )
    if len(sources) == 1:
        return [sources[0]]
    st = _load_quota_state()
    counts = {
        "pexels": int(st.get("pexels_count") or 0),
        "pixabay": int(st.get("pixabay_count") or 0),
        "coverr": int(st.get("coverr_count") or 0),
    }
    return _weighted_source_order(prev_source, counts)


def estimate_reel_media_requests(scenes: list[dict], visual_family: str = "") -> dict:
    cache = _load_media_cache()
    budget = get_media_budget_status()
    cached_hits = 0
    fresh_needed = 0
    seen_fresh_keys: set[str] = set()
    scene_estimates = []
    prev_src = ""

    for idx, sc in enumerate(scenes):
        raw_q = " ".join((sc.get("stock_query") or visual_family or "cinematic night city").lower().split())[:60]
        try:
            src = choose_source_order(prev_src, idx)[0]
        except MediaUnavailableError:
            # V4.50 (بند 5): لو المفاتيح مفقودة، التقدير يتبع المصدر المتاح فعلاً بدل اسم ثابت مضلل.
            src = (available_media_sources() or ["pixabay"])[0]
        ck = f"{src}:video:{raw_q}"
        if ck in cache or ck in seen_fresh_keys:
            cached_hits += 1
            hit_type = "cache"
        else:
            seen_fresh_keys.add(ck)
            fresh_needed += 1
            hit_type = "api_request"
        prev_src = src
        scene_estimates.append({"scene": idx + 1, "source": src, "query": raw_q, "fetch_mode": hit_type})

    return {
        "total_scenes": len(scenes),
        "estimated_fresh_requests": fresh_needed,
        "estimated_cache_hits": cached_hits,
        "within_reel_cap": fresh_needed <= MEDIA_MAX_REQS_PER_REEL,
        "budget": budget,
        "scenes": scene_estimates,
    }


def _download_media_file(url: str, out_path: Path) -> bool:
    try:
        resp = HTTP_GET.get(url, timeout=60, stream=True)
        if resp.status_code == 200:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with open(out_path, "wb") as wf:
                for chunk in resp.iter_content(chunk_size=131072):
                    if chunk:
                        wf.write(chunk)
            return out_path.exists() and out_path.stat().st_size > 20000
    except Exception as exc:
        log_warning("media_studio", f"media download failed ({out_path.name})", exc)
    return False


def available_media_sources() -> list[str]:
    """
    V4.50 (بند 5): المصادر المتاحة فعلاً بمفاتيحها.

    لو PEXELS_API_KEY مش موجود، التوزيع بيبقى 100% Pixabay — مفيش أي 70/30 ولا محاولة Pexels.
    """
    out: list[str] = []
    if PEXELS_API_KEY:
        out.append("pexels")
    if PIXABAY_API_KEY:
        out.append("pixabay")
    if COVERR_ENABLED and COVERR_API_KEY:
        out.append("coverr")
    return out


def probe_media_brightness(path: Path, *, is_video: bool) -> dict | None:
    """
    V4.50 (بند 2): يقيس أقل سطوع إطار في كليب الميديا **قبل الرندر**.

    بيفك عيّنات من الكليب بنفس فلتر الرندر (eq contrast/brightness) وبنفس مقياس بوابة الجودة
    (متوسط RGB على 0-255). بيرجع None لو ffmpeg مش متاح أو الملف مش قابل للفك (وقتها الرندر
    هيتعامل معاه كالمعتاد)، وبيرجع dict فيه أقل سطوع عشان الاختيار يستبعد الكليب المظلم.
    """
    probe_w, probe_h = int(MEDIA_BRIGHTNESS_PROBE_W), int(MEDIA_BRIGHTNESS_PROBE_H)
    look = "eq=contrast=1.04:saturation=0.90:brightness=-0.02"
    if is_video:
        vf = f"fps={MEDIA_BRIGHTNESS_PROBE_FPS},scale={probe_w}:{probe_h},{look}"
    else:
        vf = f"scale={probe_w}:{probe_h},{look}"
    cmd = [
        "ffmpeg", "-v", "error", "-i", str(path),
        "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=120)
    except Exception as exc:
        log_warning("media_studio", f"brightness probe unavailable for {Path(path).name}", exc)
        return None
    frame_bytes = probe_w * probe_h * 3
    raw = res.stdout or b""
    n_frames = len(raw) // frame_bytes
    if n_frames <= 0:
        return None
    arr = np.frombuffer(raw[: n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, probe_h, probe_w, 3).astype(np.float32)
    means = arr.mean(axis=(1, 2, 3))
    return {
        "frames": int(n_frames),
        "min_brightness": round(float(means.min()), 2),
        "mean_brightness": round(float(means.mean()), 2),
        "dark_frames": int((means < float(MEDIA_MIN_CLIP_BRIGHTNESS)).sum()),
        "threshold": float(MEDIA_MIN_CLIP_BRIGHTNESS),
    }


def _collect_all_cached_candidates(cache: dict, preferred_sources: list[str], media_kind: str) -> list[dict]:
    out: list[dict] = []
    for src in preferred_sources:
        prefix = f"{src}:{media_kind}:"
        for k, v in cache.items():
            if k.startswith(prefix) and isinstance(v.get("items"), list):
                out.extend(v["items"])
    return out



def _scene_core_tokens(query: str) -> list[str]:
    """V5.11 (بند ٢٨٧): الكلمات الملموسة في كويري المشهد — دي اللي لازم تكون في الكليب.

    الكلمة الأولى هي العنصر الأساسي (الاسم/الفعل الملموس)، والباقي بيكمّل الترتيب.
    """
    from core.stock_keywords import _is_concrete  # noqa: PLC0415 - تجنّب دورة استيراد
    toks = [t.lower() for t in str(query or "").split() if len(t) > 2]
    core = [t for t in toks if _is_concrete(t)]
    if core:
        return core[:3]
    return toks[:1]


def rank_candidates_by_match(items: list[dict], core: list[str]) -> tuple[list[dict], int]:
    """V5.11 (بند ٢٨٧): ترتيب مرشحي الميديا بمطابقة التاجز/العنوان مع العنصر الأساسي للجملة.

    بيرجّع (المرشحين المرتّبين, عدد اللي اترفضوا). اللي مفيهوش أي كلمة من العنصر الأساسي
    بيترفض؛ ولو كلهم اترفضوا بيرجع القايمة الأصلية مرتّبة بالمطابقة الجزئية (مش بنقتل الريل).
    """
    _scored: list[tuple[int, dict]] = []
    _off = 0
    import re as _re_m
    for it in (items or []):
        text = (str(it.get("tags") or "") + " " + str(it.get("title") or "")).lower()
        # V5.13 (بند ٢٩٨): مطابقة **كلمة كاملة** — «cat» كانت بتطابق «caterpillar» و«sea» تطابق
        # «season»، فكليب بره الموضوع بيعدي. الكلمة المفردة أو الجمع/الاشتقاق البسيط بس.
        _words = set(_re_m.findall(r"[a-z]+", text))
        hits = sum(1 for t in core if t and (t in _words or f"{t}s" in _words or f"{t}ing" in _words))
        if core and hits == 0:
            _off += 1
            continue
        _scored.append((hits, it))
    # V5.14 (بند ٣٠٢): **fail-closed**. قبل كده كان بيرجّع كل المرشحين لما مفيش مطابق، فالفلتر
    # ماكانش بيمنع حاجة في مسار الكويري الموسّع — وده اللي خلّى ريل البحر الميت يطلع بكاتربلر.
    _scored.sort(key=lambda p: (-p[0], -float(p[1].get("duration") or 0.0)))
    return [it for _h, it in _scored], _off

def acquire_reel_media_assets(
    scenes: list[dict],
    work_dir: Path,
    *,
    current_reel_number: int,
    visual_family: str = "",
    topic_tag: str = "",
    commit_clips: bool = False,
) -> tuple[list[dict], dict]:
    if not PEXELS_API_KEY and not PIXABAY_API_KEY and not COVERR_API_KEY:
        raise MediaSourceOutageError(
            "لا يوجد PEXELS_API_KEY ولا PIXABAY_API_KEY ولا COVERR_API_KEY — كل مصادر الميديا واقعة (هولد، مش فشل حزمة)."
        )

    work_dir.mkdir(parents=True, exist_ok=True)
    cache = _load_media_cache()
    clip_records = load_clip_history()
    last_reel_map = get_clip_last_reel_map(clip_records)
    used_in_reel: set[str] = set()
    # V4.78 (بند ١٤٣): بصمات الريل بتتجمع على مستوى **الحزمة** مش المشهد — كانت بتتصفّر كل مشهد،
    # فنفس اللقطة (القمر) دخلت مشهدين في نفس الريل والبصمة ماتكشفتش.
    reel_fps: list[str] = []
    reel_req_counter = {"count": 0}
    local_dl_cache: dict[str, Path] = {}
    brightness_cache: dict[str, dict | None] = {}

    acquired: list[dict] = []
    prev_source = ""
    stock_videos_count = 0
    stock_photos_count = 0
    last_rate_limit_err: MediaRateLimitError | None = None

    source_outage: dict[str, str] = {}

    def _safe_search(src: str, kind: str, q: str, *, cache_only: bool = False) -> list[dict]:
        nonlocal last_rate_limit_err
        started_at = time.time()
        try:
            found = _search_cached(src, kind, q, cache, reel_req_counter, cache_only=cache_only)
            # V4.64: لو النداء نفسه فشل (مش صفر نتايج)، ده انقطاع مصدر — بيتسجل عشان الهولد.
            if not found and _SOURCE_CALL_FAILED_AT.get(src, 0.0) >= started_at and not cache_only:
                source_outage[src] = "source_call_failed"
            return found
        except MediaRateLimitError as rl_err:
            last_rate_limit_err = rl_err
            source_outage[src] = f"rate_limit: {str(rl_err)[:80]}"
            log_warning("media_studio", f"rate-limit/cap reached on {src} ({kind})", rl_err)
            return []
        except Exception as src_exc:  # noqa: BLE001
            source_outage[src] = f"{type(src_exc).__name__}: {str(src_exc)[:80]}"
            log_warning("media_studio", f"source error on {src} ({kind})", src_exc)
            return []

    prev_query = ""
    prev_chosen: tuple[dict, Path] | None = None
    # V5.28 (بند ٣٥٠): حالة الفحص البصري لكل ريل — سقف نداءات + ملخّص واحد في الآخر.
    try:
        from core import vision_check as _vision
    except Exception:  # noqa: BLE001
        _vision = None
    vision_state = {"used": 0, "results": [], "replaced": 0, "skip_note": ""}
    for idx, sc in enumerate(scenes):
        is_first_scene = (idx == 0)
        raw_q = (sc.get("stock_query") or visual_family or "cinematic night city").strip()
        # V5.14 (بند ٣٠٠): المشهد الأول هو أول حاجة العين بتشوفها. لو الكويري رجع للقالب
        # العام (`detail close up`)، بنستخدم موضوع الريل نفسه بدل كادر عام.
        if idx == 0 and raw_q in ("detail close up", "detail", "close up") and str(topic_tag or "").strip():
            _topic_q = str(topic_tag).strip()
            print(f"SCENE1_QUERY_FROM_TOPIC: was={raw_q!r} now={_topic_q!r}", flush=True)
            raw_q = _topic_q
        broad_q = (visual_family or " ".join(raw_q.split()[:2]) or "calm cinematic portrait").strip()
        src_order = choose_source_order(prev_source, idx)
        remaining_scenes_after = max(0, len(scenes) - 1 - idx)
        can_spend_extra = (MEDIA_MAX_REQS_PER_REEL - reel_req_counter["count"]) > remaining_scenes_after

        candidate_queue: list[dict] = []
        seen_cids: set[str] = set()
        # V4.78 (بند ٤٠): مرشحين اترفضوا لظلامهم — لو مفيش بديل نقبل أقلهم ظلاماً بتحذير بدل قتل الحزمة.
        dark_rejected: list[dict] = []

        # V4.78 (بند ١٥٩): الكليب لازم يغطي كلام المشهد — تقدير المدة من طول النص،
        # والمرشحين الأطول من المدة بيتقدموا عشان مانحتاجش لفّ أو تكرار.
        _need_s = max(3.0, len(str(sc.get("narration") or "")) / 16.5)

        # V5.11 (بند ٢٨٧): الفوتيج لازم يطابق الجملة — مش أي كليب من نتيجة البحث.
        # العنصر الأساسي (أول كلمة ملموسة في الكويري) لازم يكون موجود في تاجز/عنوان الكليب،
        # والترتيب بمطابقة العنوان/التاجز مش بترتيب الـAPI ولا بالوصف العام.
        _core = _scene_core_tokens(raw_q)

        def _match_score(it: dict) -> int:
            text = (str(it.get("tags") or "") + " " + str(it.get("title") or "")).lower()
            return sum(1 for t in _core if t and t in text)

        # V5.13 (بند ٢٩٨): لو كل نتايج البحث بره الموضوع، ممنوع نقبل كليب غلط:
        # بنوسّع الكويري (نشيل آخر كلمة ملموسة) وندوّر تاني، وبعدها كادر المشهد اللي قبله.
        _widen_q = " ".join(raw_q.split()[:-1]).strip() or raw_q

        def _enqueue(items: list[dict]):
            _ordered, _off = rank_candidates_by_match(items, _core)
            if _off:
                print(f"SCENE_CLIP_MATCH: scene={idx + 1} kept={len(_ordered)} dropped_offtopic={_off} "
                      f"core={'/'.join(_core[:3])}", flush=True)
                for _it in (items or []):
                    _txt = (str(_it.get("tags") or "") + " " + str(_it.get("title") or "")).lower()
                    if _core and not any(t and t in _txt for t in _core):
                        print(f"SCENE_CLIP_OFF_TOPIC: scene={idx + 1} clip={_it.get('clip_id')} "
                              f"tags={str(_it.get('tags') or '')[:50]!r}", flush=True)
            if items and not _ordered:
                # مش بنقبل الغلط: كويري أوسع من نفس الجملة، وبعده كادر المشهد السابق.
                print(f"SCENE_CLIP_WIDEN_QUERY: scene={idx + 1} from={raw_q!r} to={_widen_q!r}", flush=True)
                _wide_items: list[dict] = []
                if _widen_q and _widen_q != raw_q:
                    for _src_w in src_order[:1]:
                        _wide_items = _safe_search(_src_w, "video", _widen_q)
                _wide_core = _scene_core_tokens(_widen_q)
                _ordered2, _off2 = rank_candidates_by_match(_wide_items, _wide_core) if _wide_items else ([], 0)
                if _ordered2:
                    print(f"SCENE_CLIP_WIDENED_OK: scene={idx + 1} kept={len(_ordered2)} "
                          f"dropped_offtopic={_off2} q={_widen_q!r}", flush=True)
                    _ordered = _ordered2
                elif prev_query:
                    print(f"SCENE_CLIP_USE_PREV_FRAME: scene={idx + 1} prev_q={prev_query!r}", flush=True)
                    for _src_w in src_order[:1]:
                        _prev_items = _safe_search(_src_w, "video", prev_query)
                        _prev_core = _scene_core_tokens(prev_query)
                        _ordered3, _off3 = rank_candidates_by_match(_prev_items, _prev_core) if _prev_items else ([], 0)
                        if _ordered3:
                            _ordered = _ordered3
                            break
                if not _ordered and idx == 0 and str(topic_tag or "").strip():
                    # المشهد الأول ومفيش مطابق: كادر محايد من **موضوع الريل** نفسه، مش كليب عشوائي.
                    print(f"SCENE_CLIP_TOPIC_FRAME: scene=1 topic={str(topic_tag)[:40]!r}", flush=True)
                    for _src_t in src_order[:1]:
                        _topic_items = _safe_search(_src_t, "video", str(topic_tag).strip())
                        _topic_core = _scene_core_tokens(str(topic_tag).strip())
                        _ordered4, _off4 = (rank_candidates_by_match(_topic_items, _topic_core)
                                            if _topic_items else ([], 0))
                        if _ordered4:
                            _ordered = _ordered4
                            break
                if not _ordered:
                    # ممنوع كليب بره الموضوع — بنسجّل وبنسيب المشهد لمسار الاستعارة من المشهد السابق.
                    print(f"SCENE_CLIP_NO_ONTOPIC: scene={idx + 1} core={'/'.join(_core[:3])} "
                          f"reason=no_match_after_widen_topic_prev", flush=True)
            _long = [it for it in _ordered if float(it.get("duration") or 0.0) >= _need_s]
            _short = [it for it in _ordered if float(it.get("duration") or 0.0) < _need_s]
            if _long:
                print(f"MEDIA_SCENE_LONG_ENOUGH: scene={idx + 1} need={_need_s:.2f}s "
                      f"candidates={len(_long)}", flush=True)
            for it in (_long + _short):
                c = it.get("clip_id")
                if not c or c in seen_cids or c in used_in_reel:
                    continue
                seen_cids.add(c)
                candidate_queue.append(it)

        # V4.62 (بند 16): بصمات بصرية معروفة (آخر 400 لقطة) + اللي اتقبل في الريل الحالي.
        try:
            known_fps = [str(r.get("fp") or "") for r in load_clip_fingerprints() if isinstance(r, dict)]
        except Exception:  # noqa: BLE001
            known_fps = []

        def _try_download_from_queue() -> tuple[dict | None, Path | None]:
            while candidate_queue:
                cand = candidate_queue.pop(0)
                c_ext = ".mp4" if cand["media_kind"] == "video" else ".jpg"
                c_out = work_dir / f"media_{idx:02d}_{cand['source']}{c_ext}"
                c_id = cand["clip_id"]
                if c_id in local_dl_cache and local_dl_cache[c_id].exists():
                    shutil.copyfile(local_dl_cache[c_id], c_out)
                    return cand, c_out
                if not _download_media_file(cand["url"], c_out):
                    c_out.unlink(missing_ok=True)
                    log_warning("media_studio", f"download failed for clip {c_id} (scene {idx + 1}) — trying fallback clip", cand.get("url", "")[:80])
                    continue
                # V5.28 (بند ٣٥٠): الفحص البصري — الكليب ده بيوصف جملة المشهد فعلاً؟
                # mismatch ⇒ بنلف على المرشح اللي بعده (بسقف نداءات لكل ريل).
                if _vision is not None and vision_state["used"] < int(getattr(_vision, "VISION_MAX_CHECKS_PER_REEL", 6)):
                    try:
                        _vres = _vision.check_scene(c_out, str(sc.get("narration") or ""), tmp_dir=work_dir)
                        if _vres.get("ok"):
                            vision_state["used"] += 1
                            vision_state["results"].append(_vres)
                            print(f"VISION_SCENE: scene={idx + 1} verdict={_vres.get('verdict')} "
                                  f"clip={c_id} why={str(_vres.get('why') or '')[:60]!r}", flush=True)
                            if _vres.get("verdict") == "mismatch":
                                vision_state["replaced"] += 1
                                c_out.unlink(missing_ok=True)
                                try:
                                    append_audit_log({"action": "scene_vision_mismatch", "scene": idx + 1,
                                                      "clip_id": str(c_id), "why": str(_vres.get("why") or "")[:120]})
                                except Exception:  # noqa: BLE001
                                    pass
                                continue
                        elif _vres.get("skipped") and not vision_state["skip_note"]:
                            vision_state["skip_note"] = str(_vres.get("skipped"))
                    except Exception as _v_exc:  # noqa: BLE001
                        log_warning("media_studio", "vision_scene_check", _v_exc)
                # V4.50 (بند 2): استبعاد الكليب المظلم قبل الرندر (مش بعد ما بوابة الجودة ترفض الريل).
                if c_id not in brightness_cache:
                    brightness_cache[c_id] = probe_media_brightness(c_out, is_video=(cand["media_kind"] == "video"))
                probe = brightness_cache[c_id]
                if isinstance(probe, dict) and float(probe.get("min_brightness", 999.0)) < float(MEDIA_MIN_CLIP_BRIGHTNESS):
                    log_warning(
                        "media_studio",
                        f"dark clip rejected before render: {c_id} (scene {idx + 1}, min={probe.get('min_brightness')} < {MEDIA_MIN_CLIP_BRIGHTNESS}) — trying fallback clip",
                        {"clip_id": c_id, "source": cand.get("source"), "probe": probe},
                    )
                    c_out.unlink(missing_ok=True)
                    dark_rejected.append({"cand": dict(cand), "probe": dict(probe)})
                    record_package_rejection(c_id)
                    continue
                # V5.12 (بند ٢٩٢): فلتر جودة على الكليب نفسه — ضبابي أو مرتجف بيترفض
                # وبيجرّب اللي بعده، مش بس الوصف اللي بيتقاس.
                try:
                    from core.media_studio import scene_frame_richness as _rich_q
                    _q = _rich_q(c_out, bool(cand["media_kind"] == "video"))
                except Exception:  # noqa: BLE001
                    _q = {}
                if _q.get("measured") and (_q.get("blurry") or _q.get("shaky")):
                    _why = "blurry" if _q.get("blurry") else "shaky"
                    print(f"SCENE_CLIP_{_why.upper()}: scene={idx + 1} clip={c_id} "
                          f"sharpness={_q.get('sharpness')} motion={_q.get('motion')} — trying fallback clip",
                          flush=True)
                    try:
                        append_audit_log({"action": f"clip_rejected_{_why}", "clip_id": c_id,
                                          "scene": idx + 1, "sharpness": _q.get("sharpness"),
                                          "motion": _q.get("motion")})
                    except Exception:  # noqa: BLE001
                        pass
                    c_out.unlink(missing_ok=True)
                    record_package_rejection(c_id)
                    continue
                # V4.62 (بند 16): نفس اللقطة بترجع تاني باسم/مصدر مختلف — البصمة البصرية هي اللي تكشفها.
                fp = clip_visual_fingerprint(c_out, is_video=(cand["media_kind"] == "video"))
                if is_duplicate_footage(fp, reel_fps + known_fps):
                    log_warning(
                        "media_studio",
                        f"duplicate footage rejected by visual fingerprint: {c_id} (scene {idx + 1}) — trying fallback clip",
                        {"clip_id": c_id, "source": cand.get("source"), "fp": fp},
                    )
                    c_out.unlink(missing_ok=True)
                    record_package_rejection(c_id)
                    continue
                if fp:
                    reel_fps.append(fp)
                local_dl_cache[c_id] = c_out
                if isinstance(probe, dict):
                    cand = dict(cand)
                    cand["brightness_probe"] = probe
                cand = dict(cand)
                cand["visual_fingerprint"] = fp
                return cand, c_out
            return None, None

        chosen, out_path = None, None
        # V4.83 (بند ٢٠٦): بنسجّل **المرحلة** اللي جابت الكليب (raw/broad/cached/photo/generated)
        # عشان تقرير الحزمة يقول الحقيقة: الكويري الضيق ولا الموسّع ولا المكتبة.
        _stage = "raw"

        for s_pos, src in enumerate(src_order):
            use_cache_only = (s_pos > 0 and not can_spend_extra)
            pool = _safe_search(src, "video", raw_q, cache_only=use_cache_only)
            # V5.06 (بند ٢٧٤): الـquery اللي بيتبعت فعلًا + أول ٣ نتايج + اللي اتختار.
            # من غير السطور دي إحنا بنخمّن: الكويري الصح ولا اختيار النتيجة الغلط.
            print(f"MEDIA_QUERY_SENT: scene={idx + 1} source={src} kind=video query={raw_q!r} "
                  f"pool={len(pool or [])}", flush=True)
            for _r_i, _r in enumerate((pool or [])[:3], 1):
                print(f"MEDIA_RESULT: scene={idx + 1} n={_r_i} id={(_r or {}).get('clip_id') or '-'} "
                      f"title={str((_r or {}).get('title') or '')[:60]!r} "
                      f"tags={str((_r or {}).get('tags') or '')[:80]!r} "
                      f"size={(_r or {}).get('width')}x{(_r or {}).get('height')}", flush=True)
            ranked = apply_local_cache_filters(pool, query=raw_q, visual_family=visual_family, used_in_reel=used_in_reel, last_reel_map=last_reel_map, current_reel_number=current_reel_number, allow_relaxed_cooldown=False, min_height=(MEDIA_FIRST_SCENE_MIN_HEIGHT if idx == 0 else 0), min_width=MEDIA_MIN_SOURCE_WIDTH)
            print(f"MEDIA_RANKED: scene={idx + 1} source={src} kept={len(ranked or [])} "
                  f"from={len(pool or [])}", flush=True)
            _enqueue(ranked[:5])
            chosen, out_path = _try_download_from_queue()
            if chosen is not None:
                print(f"MEDIA_PICKED: scene={idx + 1} source={src} clip={(chosen or {}).get('clip_id') or '-'} "
                      f"title={str((chosen or {}).get('title') or '')[:60]!r}", flush=True)
                break

        if chosen is None and broad_q != raw_q:
            _stage = "broad"
            for src in src_order:
                pool = _safe_search(src, "video", broad_q, cache_only=(not can_spend_extra))
                ranked = apply_local_cache_filters(pool, query=broad_q, visual_family=visual_family, used_in_reel=used_in_reel, last_reel_map=last_reel_map, current_reel_number=current_reel_number, allow_relaxed_cooldown=False, min_height=(MEDIA_FIRST_SCENE_MIN_HEIGHT if idx == 0 else 0), min_width=MEDIA_MIN_SOURCE_WIDTH)
                _enqueue(ranked[:5])
                chosen, out_path = _try_download_from_queue()
                if chosen is not None:
                    break

        if chosen is None:
            _stage = "cached"
            cached_vids = _collect_all_cached_candidates(cache, src_order, "video")
            ranked = apply_local_cache_filters(cached_vids, query=raw_q, visual_family=visual_family, used_in_reel=used_in_reel, last_reel_map=last_reel_map, current_reel_number=current_reel_number, allow_relaxed_cooldown=True, min_width=MEDIA_MIN_SOURCE_WIDTH)
            _enqueue(ranked[:6])
            chosen, out_path = _try_download_from_queue()

        if chosen is None and not is_first_scene:
            _stage = "photo"
            for src in src_order:
                photo_pool = _safe_search(src, "photo", raw_q, cache_only=(not can_spend_extra))
                ranked_p = apply_local_cache_filters(photo_pool, query=raw_q, visual_family=visual_family, used_in_reel=used_in_reel, last_reel_map=last_reel_map, current_reel_number=current_reel_number, allow_relaxed_cooldown=True, min_width=MEDIA_MIN_SOURCE_WIDTH)
                _enqueue(ranked_p[:5])
                chosen, out_path = _try_download_from_queue()
                if chosen is not None:
                    break
            if chosen is None:
                cached_photos = _collect_all_cached_candidates(cache, src_order, "photo")
                ranked_cp = apply_local_cache_filters(cached_photos, query=raw_q, visual_family=visual_family, used_in_reel=used_in_reel, last_reel_map=last_reel_map, current_reel_number=current_reel_number, allow_relaxed_cooldown=True, min_width=MEDIA_MIN_SOURCE_WIDTH)
                _enqueue(ranked_cp[:5])
                chosen, out_path = _try_download_from_queue()

        # V4.78 (بند ٤٠): سلّم بدائل الظلام — كويريات المحور العامة، وبعدها قبول أقل كليب ظلاماً بتحذير.
        if chosen is None:
            for gen_q in MEDIA_GENERIC_FALLBACK_QUERIES:
                for src in src_order:
                    pool = _safe_search(src, "video", gen_q, cache_only=(not can_spend_extra))
                    ranked_g = apply_local_cache_filters(
                        pool, query=gen_q, visual_family=visual_family, used_in_reel=used_in_reel,
                        last_reel_map=last_reel_map, current_reel_number=current_reel_number,
                        allow_relaxed_cooldown=True, min_width=MEDIA_MIN_SOURCE_WIDTH)
                    _enqueue(ranked_g[:4])
                    chosen, out_path = _try_download_from_queue()
                    if chosen is not None:
                        break
                if chosen is not None:
                    print(f"MEDIA_GENERIC_QUERY_USED: scene={idx + 1} query={gen_q!r}", flush=True)
                    break

        dark_rejected = [d for d in dark_rejected
                         if str((d.get("cand") or {}).get("clip_id") or "") not in used_in_reel]
        # V5.14 (بند ٣٠٢): مفيش كليب مطابق للموضوع ⇒ كادر المشهد اللي قبله (استمرارية بصرية)،
        # وممنوع كليب عشوائي بره الموضوع. المشهد الأول مالوش سابق، فبيروح لموضوع الريل (فوق).
        if chosen is None and prev_chosen is not None and not is_first_scene:
            try:
                _pc, _pp = prev_chosen
                _suffix = Path(str(_pp)).suffix or ".mp4"
                _reuse = work_dir / f"media_{idx:02d}_prev{_suffix}"
                shutil.copyfile(_pp, _reuse)
                chosen = dict(_pc)
                out_path = _reuse
                print(f"SCENE_CLIP_USE_PREV_FRAME: scene={idx + 1} from_scene={idx} "
                      f"clip={chosen.get('clip_id')}", flush=True)
                try:
                    append_audit_log({"action": "scene_prev_frame_reused", "scene": idx + 1,
                                      "clip_id": str(chosen.get("clip_id") or "")})
                except Exception:  # noqa: BLE001
                    pass
            except Exception as _reuse_exc:  # noqa: BLE001
                log_warning("media_studio", "prev_frame_reuse_failed", _reuse_exc)

        if chosen is None and dark_rejected:
            _stage = "dark_fallback"
            best = min(dark_rejected, key=lambda d: float((d.get("probe") or {}).get("min_brightness") or 0.0) * -1)
            cand = best["cand"]
            c_ext = ".mp4" if cand["media_kind"] == "video" else ".jpg"
            c_out = work_dir / f"media_{idx:02d}_{cand['source']}{c_ext}"
            if _download_media_file(cand["url"], c_out):
                chosen, out_path = cand, c_out
                print(f"MEDIA_DARK_ACCEPTED: scene={idx + 1} clip={cand['clip_id']} "
                      f"min_brightness={(best.get('probe') or {}).get('min_brightness')} "
                      f"(أقل كليب ظلاماً — مفيش بديل مقبول)", flush=True)
                try:
                    append_audit_log({"action": "media_dark_accepted", "scene": idx + 1,
                                      "clip_id": cand["clip_id"], "source": cand.get("source"),
                                      "probe": best.get("probe")})
                except Exception:  # noqa: BLE001
                    pass

        if chosen is None or out_path is None:
            # V4.63 (بند ٤): كل المصادر واقعة → هولد. مشهد فاضي والمصادر شغالة → فشل حزمة عادي.
            if len(source_outage) >= 2 or (last_rate_limit_err is not None and len(source_outage) >= 1):
                raise MediaSourceOutageError(
                    f"كل مصادر الميديا واقعة عند المشهد {idx + 1}: " + " | ".join(f"{k}={v}" for k, v in source_outage.items())
                )
            raise MediaSceneEmptyError(
                f"تعذر العثور على أو تنزيل {'فيديو حقيقي قوي للمشهد الأول' if is_first_scene else f'ميديا حقيقية للمشهد {idx + 1}'} "
                f"(query={raw_q!r}) — الخلفية السادة ممنوعة نهائياً."
            )

        cid = chosen["clip_id"]

        # V4.83 (بند ٢٠٥): بنسجّل الأصل نفسه كمان، مش الـclip_id كامل — عشان نفس الأصل
        # ما يرجعش في مشهد تاني بصيغة تانية (فيديو/صورة/مصدر مختلف).
        used_in_reel.add(cid)
        _asset = clip_asset_key(cid)
        if _asset:
            used_in_reel.add(_asset)
        prev_source = chosen["source"]
        # V5.13 (بند ٢٩٨): كويري المشهد اللي نجح — المشهد المجرّد اللي بعده بياخده ككادر.
        prev_query = raw_q
        try:
            prev_chosen = (dict(chosen), Path(str(out_path)))
        except Exception:  # noqa: BLE001
            prev_chosen = None
        if chosen["media_kind"] == "video":
            stock_videos_count += 1
        else:
            stock_photos_count += 1

        acquired.append({
            "path": out_path,
            "clip_id": cid,
            "source": chosen["source"],
            # V4.83 (بند ٢٠٦): الكويري الفعلي والمرحلة والمصدر — بند مفتوح من ٢٩ ديسمبر.
            "query": raw_q,
            "query_stage": _stage,
            "scene_index": idx + 1,
            "media_kind": chosen["media_kind"],
            "is_video": chosen["media_kind"] == "video",
            "topic": topic_tag,
            "brightness_probe": chosen.get("brightness_probe"),
        })

    if stock_videos_count == 0 or not acquired or not acquired[0]["is_video"]:
        if len(source_outage) >= 2:
            raise MediaSourceOutageError(
                "مفيش أي فيديو حقيقي والمصادر كلها واقعة: " + " | ".join(f"{k}={v}" for k, v in source_outage.items())
            )
        raise MediaSceneEmptyError("فشل شرط اللقطات الحقيقية: stock_clips_used == 0 أو المشهد الأول ليس فيديو حقيقياً.")

    if commit_clips:
        record_reel_clips(acquired, reel_number=current_reel_number)
        # V4.62 (بند 16): نحفظ البصمات عشان أي لقطة متكررة تترفض في الريلز الجاية.
        try:
            _fps = [{"fp": str(c.get("visual_fingerprint") or ""), "clip_id": c.get("clip_id"),
                     "source": c.get("source"), "reel": int(current_reel_number or 0), "ts": int(time.time())}
                    for c in acquired if c.get("visual_fingerprint")]
            if _fps:
                save_clip_fingerprints(load_clip_fingerprints() + _fps)
        except Exception as _fp_exc:  # noqa: BLE001
            log_warning("media_studio", "save fingerprints", _fp_exc)

    # V4.78 (بند ٣٤): صدق في مصدر الميديا — بنقول المزيج الحقيقي، ومفيش ادعاء توزيع 70/30 لما المصدر واحد.
    _mix: dict[str, int] = {}
    for _a in acquired:
        _src = str(_a.get("source") or "?")
        _mix[_src] = _mix.get(_src, 0) + 1
    _single = len(_mix) == 1
    print(f"MEDIA_SOURCE_MIX: {_mix} total={len(acquired)} single_source={_single}"
          + (" (مصدر واحد بس — التوزيع 70/30 مش شغّال)" if _single else ""), flush=True)
    try:
        log_warning("media_studio", "media_source_mix",
                    f"{_mix} single_source={_single} available_keys="
                    f"pexels={bool(PEXELS_API_KEY)} pixabay={bool(PIXABAY_API_KEY)} coverr={bool(COVERR_API_KEY)}")
    except Exception:  # noqa: BLE001
        pass

    stats = {
        "needs_coverr_attribution": any(str(a.get("source") or "") == "coverr" for a in acquired),
        "source_mix": _mix,
        "single_source": _single,
        "stock_clips_used": stock_videos_count + stock_photos_count,
        "stock_videos_used": stock_videos_count,
        "stock_photos_used": stock_photos_count,
        "api_requests_used": reel_req_counter["count"],
        "clip_ids": [a["clip_id"] for a in acquired],
        # V4.83 (بند ٢٠٦): تقرير الحزمة بيقول لكل مشهد: الكويري، المرحلة، الأصل، المصدر، النوع.
        "media_plan": [
            {"scene": a.get("scene_index"), "query": a.get("query"), "stage": a.get("query_stage"),
             "clip_id": a.get("clip_id"), "source": a.get("source"), "kind": a.get("media_kind")}
            for a in acquired
        ],
        "sources_sequence": [a["source"] for a in acquired],
    }
    # V5.28 (بند ٣٥٠): سطر واحد بملخّص الفحص البصري للريل كله.
    try:
        if _vision is not None:
            print(_vision.summary_line(vision_state["results"], replaced=vision_state["replaced"],
                                       skipped=vision_state["skip_note"]), flush=True)
            stats["vision_check"] = {"results": vision_state["results"],
                                     "replaced": vision_state["replaced"],
                                     "skipped": vision_state["skip_note"]}
    except Exception:  # noqa: BLE001
        pass
    return acquired, stats
