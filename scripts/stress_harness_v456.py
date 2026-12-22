#!/usr/bin/env python3
"""HekayaX V4.56 stress harness (امتداد لهارنس V4.55 + دورات على بندَي V4.56).

كل دورات V4.55 بتشتغل زي ما هي، وبيتضاف عليها:

  1) تحقق فيسبوك من `/posts` فقط: كل دورة تبني صفحة عشوائية (ريل/نص/صورة/ألبوم/نوع مجهول/قديم)
     وتتأكد إن القرار صح، وإن **أي قراءة من `/video_reels` مش بتحصل خالص**، وإن `400` مش بيتحوّل
     لخطأ صلاحيات ولا بيوقف النظام.
  2) توافق فيديو إنستجرام: كل دورة تبني خصائص فيديو عشوائية وتتأكد إن التصنيف (متوافق/محتاج ترميز/
     مش قابل للإصلاح) صح، وإن المدة/الحجم بره حدود ميتا بتوقف قبل إنشاء الحاوية.
  3) رفع إنستجرام: كل دورة تعمل `ProcessingFailedError` في أول محاولة وتتأكد إن المحاولة التانية
     بحاوية جديدة (مش نفس الحاوية)، وإن مفيش رفع مزدوج على نفس الحاوية، وإن رسالة الفشل فيها
     `type`/`fbtrace_id` لما المحاولتين يفشلوا.
  4) تصنيف أخطاء ميتا: `400` عمره ما يبقى `auth_permanent`، و`401/403` دايمًا `auth_permanent`.

بيشتغل بلا شبكة وبلا ffmpeg (منطق القرار فقط). الاستخدام:
    python scripts/stress_harness_v456.py [--cycles 1000]
"""
import argparse
import importlib.util
import json
import random
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config, memory, publisher  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / "scripts" / f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V455 = _load("stress_harness_v455")


class _Resp:
    def __init__(self, code, payload=None):
        self.status_code = code
        self._payload = payload or {}
        self.ok = 200 <= code < 300
        self.text = json.dumps(payload or {})

    def json(self):
        return self._payload


_WORDS = ["الصبر", "الهدوء", "الحكمة", "الوقت", "الكلمة", "الموقف", "التجربة", "النية", "العادة", "الأثر"]


def _caption(rng: random.Random) -> str:
    return f"✨ {rng.choice(_WORDS)} {rng.choice(_WORDS)} في {rng.choice(_WORDS)} — حكاية رقم {rng.randint(1, 9999)}."


def v456_fb_dedup_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "found": 0, "not_found": 0, "unverified": 0, "video_reels_reads": 0, "pauses": 0}
    rng = random.Random(4560)
    import datetime as dt
    now = int(time.time())
    for _ in range(cycles):
        cap = _caption(rng)
        media = rng.choice(["reel", "text_post", "photo", "carousel"])
        status = rng.choice(["match", "other_caption", "old", "unknown_media", "http400", "http403", "empty"])
        iso_now = dt.datetime.fromtimestamp(now - 300, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        iso_old = dt.datetime.fromtimestamp(now - 30 * 3600, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        calls: list[str] = []
        pauses: list = []

        def _get(url, **kw):
            calls.append(url)
            assert "/video_reels" not in url, "قراءة /video_reels ممنوعة"
            if status == "http400":
                return _Resp(400, {"error": {"message": "You can't perform this operation on this endpoint.", "code": 100}})
            if status == "http403":
                return _Resp(403, {"error": {"message": "missing pages_read_engagement"}})
            if status == "empty":
                return _Resp(200, {"data": []})
            item = {"id": "9%d" % rng.randint(10000, 99999), "message": cap,
                    "created_time": iso_old if status == "old" else iso_now}
            if status == "other_caption":
                item["message"] = cap + " (نسخة مختلفة)"
            if media == "reel" and status != "unknown_media":
                item["attachments"] = {"data": [{"media_type": "video"}]}
            elif media == "photo" and status != "unknown_media":
                item["attachments"] = {"data": [{"media_type": "photo"}]}
            elif media == "carousel" and status != "unknown_media":
                item["attachments"] = {"data": [{"media_type": "album", "subattachments": {"data": [{}, {}]}}]}
            elif media == "text_post" and status != "unknown_media":
                item["status_type"] = "mobile_status_update"
            return _Resp(200, {"data": [item]})

        with patch.object(publisher, "FB_PAGE_ID", "12345"), patch.object(publisher, "FB_PAGE_TOKEN", "TOK"), \
             patch.object(publisher.HTTP_GET, "get", side_effect=_get), \
             patch.object(publisher, "set_system_paused", side_effect=lambda *a, **k: pauses.append(a)):
            st, _mid = publisher._verify_recent_duplicate_on_platform("fb", cap, media_format=media)

        if any("/video_reels" in u for u in calls):
            out["video_reels_reads"] += 1
        if pauses:
            out["pauses"] += 1
        if status in ("http400", "http403"):
            assert st == "unverified", (status, st)
            out["unverified"] += 1
        elif status in ("match", "old", "empty"):
            assert st == ("found" if status == "match" else "not_found"), (status, media, st)
            out["found" if st == "found" else "not_found"] += 1
        elif status == "other_caption":
            assert st == "not_found", (status, st)
            out["not_found"] += 1
        else:  # unknown_media
            assert st in ("unverified", "not_found"), (status, media, st)
            out["unverified" if st == "unverified" else "not_found"] += 1
        out["cycles"] += 1
    assert out["video_reels_reads"] == 0 and out["pauses"] == 0, out
    return out


def v456_ig_compat_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "ok": 0, "needs_transcode": 0, "fatal": 0}
    rng = random.Random(4561)
    for _ in range(cycles):
        info = {
            "video_codec": rng.choice(["h264", "h264", "mpeg4", "hevc", "vp9"]),
            "profile": rng.choice(["main", "high", "baseline", "simple"]),
            "pix_fmt": rng.choice(["yuv420p", "yuv444p", "yuv422p"]),
            "has_audio": rng.random() > 0.25,
            "audio_codec": rng.choice(["aac", "mp3", ""]),
            "duration_s": round(rng.uniform(2.0, 130.0), 2),
            "size_mb": round(rng.uniform(1.0, 1200.0), 2),
            "fps": 24.0,
        }
        fatal = publisher.ig_video_fatal_issues(info)
        issues = publisher.ig_video_compat_issues(info)
        expect_fatal = (not (publisher.IG_VIDEO_MIN_SEC <= info["duration_s"] <= publisher.IG_VIDEO_MAX_SEC)) or \
                       info["size_mb"] > publisher.IG_VIDEO_MAX_MB
        assert bool(fatal) == expect_fatal, (info, fatal)
        if expect_fatal:
            out["fatal"] += 1
        else:
            clean = (info["video_codec"] == "h264" and info["pix_fmt"] == "yuv420p" and info["has_audio"]
                     and info["audio_codec"] == "aac" and info["profile"] in ("main", "high", "baseline", "constrained baseline"))
            assert bool(issues) != clean, (info, issues)
            out["ok" if clean else "needs_transcode"] += 1
        out["cycles"] += 1
    return out


def v456_ig_upload_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "retried_new_container": 0, "double_upload_same_container": 0, "detailed_error": 0}
    rng = random.Random(4562)
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "reel.mp4"
        src.write_bytes(b"\x00" * rng.randint(2048, 65536))
        for i in range(cycles):
            fail_all = rng.random() < 0.3
            containers: list[dict] = []
            uploads: list[str] = []

            def _post(url, **kw):
                if url.endswith("/media"):
                    containers.append(dict(kw.get("data") or {}))
                    cid = f"C{len(containers)}-{i}"
                    return _Resp(200, {"id": cid, "uri": f"https://rupload.facebook.com/ig-api-upload/v23.0/{cid}"})
                if "rupload.facebook.com" in url:
                    uploads.append(url.rsplit("/", 1)[-1])
                    if fail_all or len(uploads) == 1:
                        return _Resp(400, {
                            "debug_info": {"retriable": False, "type": "ProcessingFailedError", "message": "Request processing failed"},
                            "error": {"fbtrace_id": f"TRACE{i}"},
                        })
                    return _Resp(200, {"success": True})
                raise AssertionError(url)

            with patch.object(publisher, "IG_USER_ID", "1789"), patch.object(publisher, "IG_ACCESS_TOKEN", "IGTOK"), \
                 patch.object(publisher, "validate_media_before_publish", return_value=(True, [], {})), \
                 patch.object(publisher, "ensure_ig_compatible_video", return_value=(src, {"normalized": False, "reason": "harness"})), \
                 patch.object(publisher.HTTP_POST, "post", side_effect=_post), \
                 patch.object(publisher, "_poll_ig_container", return_value=(True, "", "none")), \
                 patch.object(publisher, "_publish_ig_container", return_value=(True, f"IG{i}", "none")):
                ok, msg, ek = publisher.publish_ig_reel(src, "كابشن", cover_url="https://cdn.example/c.jpg")

            assert len(uploads) == len(set(uploads)), f"رفع مزدوج على نفس الحاوية: {uploads}"
            if fail_all:
                assert ok is False and ek == "payload_invalid", (ok, ek)
                assert "ProcessingFailedError" in msg and f"TRACE{i}" in msg, msg
                assert len(containers) == 2, containers
                out["detailed_error"] += 1
            else:
                assert ok is True, msg
                assert len(containers) == 2, containers
                assert "cover_url" in containers[0] and "cover_url" not in containers[1], containers
                assert "thumb_offset" not in containers[1], containers[1]
                out["retried_new_container"] += 1
            out["cycles"] += 1
    return out


def v456_meta_classify_cycles(cycles: int) -> dict:
    out = {"cycles": 0, "payload_invalid": 0, "auth_permanent": 0, "transient": 0, "uncertain": 0}
    rng = random.Random(4563)
    auth_codes = sorted(publisher.META_PERMANENT_AUTH_CODES)
    for _ in range(cycles):
        kind = rng.choice(["400", "401", "403", "429", "500", "502", "503", "504", "408", "0", "418", "400_authcode"])
        if kind == "400":
            got = publisher.classify_meta_error(400, {"error": {"message": "You can't perform this operation on this endpoint.", "code": 100}})
            assert got == "payload_invalid", got
        elif kind == "400_authcode":
            got = publisher.classify_meta_error(400, {"error": {"code": rng.choice(auth_codes)}})
            assert got == "auth_permanent", got
        elif kind in ("401", "403"):
            got = publisher.classify_meta_error(int(kind), {})
            assert got == "auth_permanent", (kind, got)
        elif kind in ("429", "500", "502", "503", "504"):
            got = publisher.classify_meta_error(int(kind), {})
            assert got == "transient", (kind, got)
        elif kind in ("408", "0"):
            got = publisher.classify_meta_error(int(kind), {})
            assert got == "uncertain", (kind, got)
        else:
            got = publisher.classify_meta_error(int(kind), {})
            assert got == "payload_invalid", (kind, got)
        out[got] = out.get(got, 0) + 1
        out["cycles"] += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1000)
    args = ap.parse_args()
    t0 = time.monotonic()
    # كل دورات V4.55 (وهي بتشغّل V4.54 → V4.51 بدورها) بتشتغل زي ما هي
    old_argv = sys.argv
    sys.argv = ["stress_harness_v455.py", "--cycles", str(args.cycles)]
    try:
        rc455 = V455.main()
    finally:
        sys.argv = old_argv
    assert rc455 == 0, rc455
    fb = v456_fb_dedup_cycles(args.cycles)
    compat = v456_ig_compat_cycles(args.cycles)
    upload = v456_ig_upload_cycles(max(1, args.cycles // 5))
    classify = v456_meta_classify_cycles(max(1, args.cycles // 3))
    dt = time.monotonic() - t0
    print(json.dumps({
        "v455_chain": "OK",
        "v456_fb_dedup_cycles": fb, "v456_ig_compat_cycles": compat,
        "v456_ig_upload_cycles": upload, "v456_meta_classify_cycles": classify,
        "elapsed_s": round(dt, 2),
    }, ensure_ascii=False, indent=2))
    print(
        f"STRESS_HARNESS_V456_OK fb={fb['cycles']} (found={fb['found']} not_found={fb['not_found']} "
        f"unverified={fb['unverified']} video_reels_reads={fb['video_reels_reads']} pauses={fb['pauses']}) "
        f"compat={compat['cycles']} (ok={compat['ok']} transcode={compat['needs_transcode']} fatal={compat['fatal']}) "
        f"upload={upload['cycles']} (retried_new_container={upload['retried_new_container']} "
        f"detailed_error={upload['detailed_error']} double_upload={upload['double_upload_same_container']}) "
        f"classify={classify['cycles']} elapsed={dt:.2f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
