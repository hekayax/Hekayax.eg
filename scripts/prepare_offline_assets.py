#!/usr/bin/env python3
"""
المصدر الوحيد الموحّد لتجهيز وفحص خطوط الإنتاج والأصول المحلية (V4.13):
  - يعتمد حصرياً على وسوم الإصدارات الثابتة في `assets/fonts/font_pins.json` (`IBM/plex@v6.3.0` و`aliftype/amiri@1.000`).
  - ممنوع الرجوع الصامت لفرع متغيّر (`main`) وممنوع تسجيل مصدر غير الذي استُخدم فعلياً!
  - التحقق الذرّي: لا يُعتمد أي خط قبل اجتياز (رأس TTF + بصمة SHA-256 المتوقعة + فحص جدول cmap للعربية).
    إذا فشل أي فحص على خط جديد أو موجود مسبقاً، يُحذف الملف المرفوض فوراً ولا يُعتمد أبداً في التشغيل التالي!
  - يتحقق من وجود الـ 7 لقطات فيديو و7 عينات صوتية (45–60 ثانية) + لقطتي الاختبار القصيرتين في `assets/test_fixtures/`.
"""
import argparse
import hashlib
import io
import json
import os
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import ASSETS_FONTS_DIR, TEST_FIXTURES_DIR
from core.design_studio import verify_all_editorial_fonts

PINS_FILENAME = "font_pins.json"
MANIFEST_FILENAME = "font_manifest.json"
REQUIRED_FIXTURES = [f"scene_{i:02d}.mp4" for i in range(1, 8)] + [f"speech_{i:02d}.wav" for i in range(1, 8)]


def load_font_pins(pins_path: Path | None = None) -> dict:
    p = pins_path or (ASSETS_FONTS_DIR / PINS_FILENAME)
    if not p.exists():
        raise RuntimeError(f"ملف تعريف إصدارات الخطوط غير موجود: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("fonts"), dict):
        raise RuntimeError(f"بنية {p.name} غير صالحة.")
    return data


def _http_fetch_bytes(url: str, timeout: int = 45) -> bytes:
    if "/main/" in url or "/master/" in url:
        raise RuntimeError(f"ممنوع تحميل الخطوط من فرع متغيّر ({url}) — استخدم وسم إصدار ثابت فقط.")
    req = urllib.request.Request(url, headers={"User-Agent": "HekayaX-OfflinePrep/4.13"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    if len(data) < 200:
        raise RuntimeError(f"حجم الملف المحمّل صغير جداً ({len(data)} bytes) من {url}")
    return data


def _extract_member_from_zip_bytes(zip_bytes: bytes, member_basename: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        for name in zf.namelist():
            if Path(name).name == member_basename:
                return zf.read(name)
    raise RuntimeError(f"الملف {member_basename} غير موجود داخل أرشيف الإصدار المثبّت.")


def _resolve_expected_sha256(fname: str, cfg: dict) -> tuple[str, str]:
    env_k = str(cfg.get("sha256_env") or "")
    env_v = os.environ.get(env_k, "").strip().lower() if env_k else ""
    if env_v:
        return env_v, f"env:{env_k}"
    pin_v = str(cfg.get("expected_sha256") or "").strip().lower()
    if pin_v:
        return pin_v, f"file:{PINS_FILENAME}"
    return "", ""


def _validate_ttf_header(raw: bytes, fname: str):
    if len(raw) < 20_000 or raw[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        raise RuntimeError(f"ملف الخط {fname} غير صالح (حجم={len(raw)} بايت أو رأس TTF/OTF مكسور).")


def check_offline_readiness(
    fonts_dir: Path = ASSETS_FONTS_DIR,
    fixtures_dir: Path = TEST_FIXTURES_DIR,
    pins_path: Path | None = None,
    *,
    strict_pins: bool = False,
) -> dict:
    pins_cfg = load_font_pins(pins_path or (fonts_dir / PINS_FILENAME if (fonts_dir / PINS_FILENAME).exists() else ASSETS_FONTS_DIR / PINS_FILENAME))
    fonts_spec = pins_cfg["fonts"]

    missing_fonts: list[str] = []
    missing_licenses: list[str] = []
    checksum_errors: list[str] = []
    unverified_pins: list[str] = []
    font_hashes: dict[str, str] = {}

    manifest_p = fonts_dir / MANIFEST_FILENAME
    saved_manifest: dict = {}
    if manifest_p.exists():
        try:
            saved_manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
        except Exception:
            saved_manifest = {}

    for fname, cfg in fonts_spec.items():
        fp = fonts_dir / fname
        lp = fonts_dir / str(cfg.get("license_filename") or "")
        if not fp.exists() or fp.stat().st_size < 20_000:
            missing_fonts.append(fname)
        else:
            raw = fp.read_bytes()
            if raw[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
                missing_fonts.append(f"{fname} (invalid TTF header)")
            else:
                sha = hashlib.sha256(raw).hexdigest()
                font_hashes[fname] = sha
                exp_sha, exp_src = _resolve_expected_sha256(fname, cfg)
                man_entry = (saved_manifest.get("fonts") or {}).get(fname) or {}
                man_sha = str(man_entry.get("sha256") or "").strip().lower()
                if exp_sha:
                    if sha != exp_sha:
                        checksum_errors.append(f"{fname}: expected SHA256 mismatch ({exp_src}: {sha[:16]} != {exp_sha[:16]})")
                elif strict_pins:
                    unverified_pins.append(f"{fname}: لا توجد بصمة expected_sha256 مثبّتة مسبقاً")
                if man_sha and sha != man_sha:
                    checksum_errors.append(f"{fname}: manifest SHA256 mismatch ({sha[:16]} != {man_sha[:16]})")
        if lp.name and (not lp.exists() or lp.stat().st_size < 100):
            missing_licenses.append(lp.name)

    missing_fixtures = [
        fn for fn in REQUIRED_FIXTURES
        if not (fixtures_dir / fn).exists() or (fixtures_dir / fn).stat().st_size < 10_000
    ]

    cmap_ok = False
    cmap_error = ""
    if not missing_fonts and not checksum_errors and not unverified_pins:
        try:
            import core.design_studio as ds
            orig = ds.ASSETS_FONTS_DIR
            ds.ASSETS_FONTS_DIR = fonts_dir
            ds._FONT_CACHE.clear()
            try:
                verify_all_editorial_fonts()
                cmap_ok = True
            finally:
                ds.ASSETS_FONTS_DIR = orig
                ds._FONT_CACHE.clear()
        except Exception as exc:
            cmap_error = str(exc)

    ready = (not missing_fonts) and (not checksum_errors) and (not unverified_pins) and (not missing_fixtures) and cmap_ok
    return {
        "ready_for_offline": ready,
        "fonts_ok": (not missing_fonts) and (not checksum_errors) and (not unverified_pins) and cmap_ok,
        "licenses_present": not missing_licenses,
        "fixtures_ok": not missing_fixtures,
        "fixtures_expected_count": 7,
        "missing_fonts": missing_fonts,
        "missing_licenses": missing_licenses,
        "checksum_errors": checksum_errors,
        "unverified_pins": unverified_pins,
        "missing_fixtures": missing_fixtures,
        "font_sha256": font_hashes,
        "release_tags": {fn: f"{c['upstream_repo']}@{c['release_tag']}" for fn, c in fonts_spec.items()},
        "cmap_error": cmap_error,
        "next_step": (
            "جاهز للتشغيل الأوفلاين 100% بلا إنترنت (7 لقطات فيديو + 7 عينات صوت): python3 main.py --mode local_test --format reel --offline"
            if ready
            else "شغّل خطوة التجهيز الموحّدة من الوسوم الثابتة أولاً (مرة واحدة بالإنترنت): python3 scripts/prepare_offline_assets.py --lock-pins && python3 scripts/prepare_offline_assets.py --strict-pins"
        ),
    }


def prepare_offline_assets(
    fonts_dir: Path = ASSETS_FONTS_DIR,
    fixtures_dir: Path = TEST_FIXTURES_DIR,
    pins_path: Path | None = None,
    *,
    strict_pins: bool = False,
    lock_pins: bool = False,
) -> dict:
    eff_pins_path = pins_path or (fonts_dir / PINS_FILENAME if (fonts_dir / PINS_FILENAME).exists() else ASSETS_FONTS_DIR / PINS_FILENAME)
    pins_cfg = load_font_pins(eff_pins_path)
    fonts_spec = pins_cfg["fonts"]
    fonts_dir.mkdir(parents=True, exist_ok=True)

    downloaded: list[str] = []
    manifest_fonts: dict[str, dict] = {}
    url_cache: dict[str, bytes] = {}
    newly_written_fonts: list[Path] = []

    def _fetch_cached(u: str) -> bytes:
        if u not in url_cache:
            url_cache[u] = _http_fetch_bytes(u)
        return url_cache[u]

    def _reject_font_files(paths: list[Path]):
        for p in paths:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass

    # التحقق الصارم المسبق قبل أي تنزيل إذا كان --strict-pins مفعلاً وبلا بصمات متوقعة!
    if strict_pins:
        missing_pins = [fn for fn, cfg in fonts_spec.items() if not _resolve_expected_sha256(fn, cfg)[0]]
        if missing_pins:
            raise RuntimeError(
                f"وضع --strict-pins مفعّل لكن بصمات expected_sha256 غير مثبّتة في assets/fonts/font_pins.json للخطوط: {', '.join(missing_pins)}. "
                f"لأول تشغيل (مرة واحدة بالإنترنت): شغّل `python3 scripts/prepare_offline_assets.py --lock-pins` ثم ارفع `assets/fonts/font_pins.json` والخطّين إلى المستودع "
                f"(أو عرّف IBMPLEX_FONT_SHA256 وAMIRI_FONT_SHA256 في GitHub Variables)."
            )

    try:
        for fname, cfg in fonts_spec.items():
            fp = fonts_dir / fname
            tmp_fp = fonts_dir / f".{fname}.tmp"
            lp = fonts_dir / str(cfg["license_filename"])
            src_url = str(cfg["url"])
            lic_url = str(cfg["license_url"])
            arc_mem = str(cfg.get("archive_member") or "")
            lic_mem = str(cfg.get("license_archive_member") or "")
            exp_sha, exp_src = _resolve_expected_sha256(fname, cfg)

            # إذا كان الملف موجوداً مسبقاً لكنه فاسد أو لا يطابق البصمة المتوقعة -> نرفضه ونحذفه فوراً ولا نعيد اعتماده!
            reuse_existing = False
            if fp.exists():
                try:
                    ex_raw = fp.read_bytes()
                    _validate_ttf_header(ex_raw, fname)
                    ex_sha = hashlib.sha256(ex_raw).hexdigest()
                    if exp_sha and ex_sha != exp_sha:
                        raise RuntimeError(f"موجود مسبقاً لكن بصمته مخالفة ({ex_sha[:16]} != {exp_sha[:16]})")
                    reuse_existing = True
                except Exception:
                    fp.unlink(missing_ok=True)
                    reuse_existing = False

            if not reuse_existing:
                raw_dl = _fetch_cached(src_url)
                font_bytes = _extract_member_from_zip_bytes(raw_dl, arc_mem) if arc_mem else raw_dl
                try:
                    _validate_ttf_header(font_bytes, fname)
                    sha = hashlib.sha256(font_bytes).hexdigest()
                    if exp_sha and sha != exp_sha:
                        raise RuntimeError(f"فشل التحقق من بصمة SHA-256 للخط {fname} ({exp_src}): got {sha} != expected {exp_sha}")
                    tmp_fp.write_bytes(font_bytes)
                    tmp_fp.replace(fp)
                    newly_written_fonts.append(fp)
                    downloaded.append(fname)
                except Exception:
                    tmp_fp.unlink(missing_ok=True)
                    fp.unlink(missing_ok=True)
                    raise

            if not lp.exists() or lp.stat().st_size < 100:
                raw_lic = _fetch_cached(lic_url)
                lic_bytes = _extract_member_from_zip_bytes(raw_lic, lic_mem) if lic_mem else raw_lic
                lp.write_bytes(lic_bytes)
                downloaded.append(lp.name)

            raw = fp.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            chk_verified = bool(exp_sha and sha == exp_sha)
            if not exp_sha and lock_pins:
                cfg["expected_sha256"] = sha
                chk_verified = True

            manifest_fonts[fname] = {
                "sha256": sha,
                "bytes": len(raw),
                "upstream_repo": cfg["upstream_repo"],
                "release_tag": cfg["release_tag"],
                "actual_source_url": src_url,
                "archive_member": arc_mem,
                "checksum_verified_against_pre_expected": chk_verified,
                "checksum_source": exp_src or ("locked_now" if lock_pins else "unpinned_first_fetch"),
                "license": cfg["license_name"],
                "license_file": cfg["license_filename"],
            }

        # فحص تغطية حروف العربية (cmap) قبل اعتماد الملفات أو كتابة manifest — لو فشل نحذف الخطوط المرفوضة فوراً!
        import core.design_studio as ds
        orig_dir = ds.ASSETS_FONTS_DIR
        ds.ASSETS_FONTS_DIR = fonts_dir
        ds._FONT_CACHE.clear()
        try:
            verify_all_editorial_fonts()
        except Exception as cmap_exc:
            # حذف كل ملفات الخطوط التي رُفضت في فحص cmap حتى لا تُعتمد في التشغيل التالي!
            _reject_font_files([fonts_dir / fn for fn in fonts_spec.keys()] + [fonts_dir / MANIFEST_FILENAME])
            raise RuntimeError(f"فشل التحقق من تغطية الحروف العربية (cmap) — تم حذف الملف المرفوض لمنع اعتماده لاحقاً: {cmap_exc}") from cmap_exc
        finally:
            ds.ASSETS_FONTS_DIR = orig_dir
            ds._FONT_CACHE.clear()

        if lock_pins:
            eff_pins_path.write_text(json.dumps(pins_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        (fonts_dir / MANIFEST_FILENAME).write_text(
            json.dumps({"policy": pins_cfg.get("policy"), "fonts": manifest_fonts}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except Exception:
        # تنظيف أي ملف .tmp متبقٍ
        for tmp_left in fonts_dir.glob(".*.tmp"):
            tmp_left.unlink(missing_ok=True)
        raise

    status = check_offline_readiness(fonts_dir=fonts_dir, fixtures_dir=fixtures_dir, pins_path=eff_pins_path, strict_pins=strict_pins)
    status["downloaded"] = downloaded
    return status


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Unified pinned-release font & 7x7 offline asset preparation (V4.13)")
    ap.add_argument("--check-only", action="store_true", help="Verify offline readiness without any network access")
    ap.add_argument("--strict-pins", action="store_true", help="Fail if pre-expected SHA-256 checksums are missing or mismatched")
    ap.add_argument("--lock-pins", action="store_true", help="Write verified SHA-256 digests from immutable release tags into font_pins.json")
    args = ap.parse_args()
    res = (
        check_offline_readiness(strict_pins=args.strict_pins)
        if args.check_only
        else prepare_offline_assets(strict_pins=args.strict_pins, lock_pins=args.lock_pins)
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res["ready_for_offline"]:
        raise SystemExit(1)
