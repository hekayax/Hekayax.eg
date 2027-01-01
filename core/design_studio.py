import hashlib
import json
import os
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, features

from core.config import (
    ASSETS_FONTS_DIR,
    BRAND_NAME_AR,
    BRAND_NAME_EN,
    CARD_H,
    CARD_W,
    COLORS,
    LOGO_HEIGHT_CARD,
    LOGO_HEIGHT_REEL,
    REEL_H,
    REEL_W,
    SAFE_TOP_Y,
    resolve_logo_path,
)
from core.memory import log_warning

try:
    import arabic_reshaper
    from bidi.algorithm import get_display

    HAS_BIDI_FALLBACK = True
    _RESHAPER = arabic_reshaper.ArabicReshaper({"delete_harakat": True})
except ImportError:
    HAS_BIDI_FALLBACK = False
    _RESHAPER = None

HAS_RAQM = features.check("raqm")
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
_LOGO_WARNED = False
_LOGO_CACHE: dict[tuple[str, int, int, int], Image.Image] = {}

UNSAFE_GLYPH_MAP = {
    "•": " - ",
    "←": "",
    "→": "",
    "↓": "",
    "↑": "",
    "★": "",
    "✨": "",
}


def sanitize_render_text(text: str) -> str:
    out = str(text or "")
    for bad, rep in UNSAFE_GLYPH_MAP.items():
        if bad in out:
            out = out.replace(bad, rep)
    return " ".join(out.split()).strip()


def check_arabic_shaping_available() -> str:
    if HAS_RAQM:
        return "raqm"
    if HAS_BIDI_FALLBACK:
        return "arabic_reshaper+bidi"
    raise RuntimeError(
        "محرك تشكيل العربية مفقود (libraqm غير مثبت، وarabic-reshaper/python-bidi غير متوفرين). "
        "تم إيقاف الرسم لمنع ظهور نص عربي مقطوع ومعكوس."
    )


def ensure_shaping_or_fail() -> None:
    """V4.49 (بند 12): محرك تشكيل العربية شرط إجباري — ممنوع نرندر نسخة بدون نص بدل ما نفشل."""
    engine = check_arabic_shaping_available()
    if not engine:
        raise RuntimeError("محرك تشكيل العربية مفقود — تم إيقاف الرسم.")


def prepare_arabic(text: str) -> str:
    clean = sanitize_render_text(text)
    if not clean:
        return ""
    if HAS_RAQM:
        return clean
    if HAS_BIDI_FALLBACK:
        reshaped = _RESHAPER.reshape(clean) if _RESHAPER else arabic_reshaper.reshape(clean)
        return get_display(reshaped)
    check_arabic_shaping_available()
    return clean


class FontVerificationError(RuntimeError):
    """يُرفع فوراً عند نقص ملف الخط المعتمد أو نقص أي حرف/علامة عربية في جدول cmap (ممنوع التحويل الساكت)."""


REQUIRED_ARABIC_GLYPHS = "ابتثجحخدذرزسشصضطظعغفقكلمنهوىةأإآؤئء"
REQUIRED_PUNCT_GLYPHS = "؟،.:-!0123456789"


def _parse_cmap_format_4(data: bytes, offset: int) -> set[int]:
    codepoints: set[int] = set()
    if offset + 14 > len(data):
        return codepoints
    _, length, _, seg_count_x2 = struct.unpack_from(">HHHH", data, offset)
    seg_count = seg_count_x2 // 2
    end_codes_off = offset + 14
    start_codes_off = end_codes_off + seg_count * 2 + 2
    id_deltas_off = start_codes_off + seg_count * 2
    id_range_off = id_deltas_off + seg_count * 2
    if id_range_off + seg_count * 2 > len(data):
        return codepoints

    end_codes = struct.unpack_from(f">{seg_count}H", data, end_codes_off)
    start_codes = struct.unpack_from(f">{seg_count}H", data, start_codes_off)
    id_deltas = struct.unpack_from(f">{seg_count}h", data, id_deltas_off)
    id_range_offsets = struct.unpack_from(f">{seg_count}H", data, id_range_off)

    for i in range(seg_count):
        s_code, e_code = start_codes[i], end_codes[i]
        if s_code == 0xFFFF and e_code == 0xFFFF:
            break
        delta, r_off = id_deltas[i], id_range_offsets[i]
        for cp in range(s_code, e_code + 1):
            if r_off == 0:
                gid = (cp + delta) & 0xFFFF
            else:
                entry_pos = id_range_off + i * 2 + r_off + (cp - s_code) * 2
                if entry_pos + 2 > len(data):
                    continue
                raw_gid = struct.unpack_from(">H", data, entry_pos)[0]
                gid = ((raw_gid + delta) & 0xFFFF) if raw_gid != 0 else 0
            if gid != 0:
                codepoints.add(cp)
    return codepoints


def _parse_cmap_format_12(data: bytes, offset: int) -> set[int]:
    codepoints: set[int] = set()
    if offset + 16 > len(data):
        return codepoints
    _, _, _, _, num_groups = struct.unpack_from(">HHLLL", data, offset)
    pos = offset + 16
    for _ in range(num_groups):
        if pos + 12 > len(data):
            break
        start_char, end_char, start_gid = struct.unpack_from(">LLL", data, pos)
        pos += 12
        if end_char < start_char or (end_char - start_char) > 200000:
            continue
        for idx, cp in enumerate(range(start_char, end_char + 1)):
            if (start_gid + idx) != 0:
                codepoints.add(cp)
    return codepoints


def _parse_cmap_format_6(data: bytes, offset: int) -> set[int]:
    codepoints: set[int] = set()
    if offset + 10 > len(data):
        return codepoints
    _, _, _, first_code, entry_count = struct.unpack_from(">HHHHH", data, offset)
    pos = offset + 10
    for i in range(entry_count):
        if pos + 2 > len(data):
            break
        gid = struct.unpack_from(">H", data, pos)[0]
        pos += 2
        if gid != 0:
            codepoints.add(first_code + i)
    return codepoints


def extract_ttf_cmap_codepoints(font_path: Path) -> set[int]:
    """قارئ مباشر لجدول cmap داخل ملف TTF/OTF يدعم Format 4 وFormat 12 وFormat 6."""
    data = font_path.read_bytes()
    if len(data) < 12:
        raise FontVerificationError(f"ملف الخط '{font_path.name}' قصير جداً أو تالف.")
    sfnt_ver, num_tables = struct.unpack_from(">4sH", data, 0)
    if sfnt_ver not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        raise FontVerificationError(f"ملف الخط '{font_path.name}' ليس ملف TTF/OTF صالحاً.")

    cmap_offset = -1
    for i in range(num_tables):
        rec_off = 12 + i * 16
        if rec_off + 16 > len(data):
            break
        tag, _, tbl_off, _ = struct.unpack_from(">4sLLL", data, rec_off)
        if tag == b"cmap":
            cmap_offset = tbl_off
            break

    if cmap_offset < 0 or cmap_offset + 4 > len(data):
        raise FontVerificationError(f"ملف الخط '{font_path.name}' لا يحتوي على جدول cmap.")

    _, num_subtables = struct.unpack_from(">HH", data, cmap_offset)
    supported: set[int] = set()
    seen_sub_offsets: set[int] = set()

    for i in range(num_subtables):
        rec_off = cmap_offset + 4 + i * 8
        if rec_off + 8 > len(data):
            break
        platform_id, encoding_id, rel_off = struct.unpack_from(">HHL", data, rec_off)
        is_unicode_tbl = (platform_id == 0) or (platform_id == 3 and encoding_id in (1, 10))
        if not is_unicode_tbl:
            continue
        sub_off = cmap_offset + rel_off
        if sub_off in seen_sub_offsets or sub_off + 2 > len(data):
            continue
        seen_sub_offsets.add(sub_off)
        fmt = struct.unpack_from(">H", data, sub_off)[0]
        if fmt == 4:
            supported.update(_parse_cmap_format_4(data, sub_off))
        elif fmt == 12:
            supported.update(_parse_cmap_format_12(data, sub_off))
        elif fmt == 6:
            supported.update(_parse_cmap_format_6(data, sub_off))

    return supported



_FONT_SHA256_ENV_MAP = {
    "IBMPlexSansArabic-Bold.ttf": "IBMPLEX_FONT_SHA256",
    "Amiri-Bold.ttf": "AMIRI_FONT_SHA256",
}


def verify_font_file_sha256(font_path: Path) -> str:
    """
    يتحقق من بصمة SHA-256 لملف الخط وقت التجهيز والرندر معاً (V4.18):
      1. يتحقق مقابل المتغير البيئي (IBMPLEX_FONT_SHA256 / AMIRI_FONT_SHA256) إن وُجد.
      2. يتحقق مقابل `font_pins.json` داخل نفس مجلد الخط (إذا كان `expected_sha256` غير فارغ).
      3. يتحقق مقابل `font_manifest.json` داخل نفس مجلد الخط إن وُجد.
    أي تلاعب أو اختلاف يرفع `FontVerificationError` فوراً قبل الرندر!
    """
    raw = font_path.read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest().lower()
    fname = font_path.name
    fdir = font_path.parent

    env_key = _FONT_SHA256_ENV_MAP.get(fname, "")
    env_expected = os.environ.get(env_key, "").strip().lower() if env_key else ""
    if env_expected and actual_sha != env_expected:
        raise FontVerificationError(
            f"تلاعب أو اختلاف بصمة SHA-256 للخط '{fname}' مقابل {env_key}: "
            f"actual={actual_sha[:16]} != expected={env_expected[:16]}"
        )

    pins_p = fdir / "font_pins.json"
    if pins_p.exists():
        try:
            pins_data = json.loads(pins_p.read_text(encoding="utf-8"))
            pin_sha = str(((pins_data.get("fonts") or {}).get(fname) or {}).get("expected_sha256") or "").strip().lower()
        except Exception as exc:
            raise FontVerificationError(f"تعذر قراءة font_pins.json للتحقق من بصمة '{fname}': {exc}") from exc
        if pin_sha and actual_sha != pin_sha:
            raise FontVerificationError(
                f"تلاعب أو اختلاف بصمة SHA-256 للخط '{fname}' مقابل font_pins.json: "
                f"actual={actual_sha[:16]} != expected={pin_sha[:16]}"
            )

    manifest_p = fdir / "font_manifest.json"
    if manifest_p.exists():
        try:
            man_data = json.loads(manifest_p.read_text(encoding="utf-8"))
            man_sha = str(((man_data.get("fonts") or {}).get(fname) or {}).get("sha256") or "").strip().lower()
        except Exception as exc:
            raise FontVerificationError(f"تعذر قراءة font_manifest.json للتحقق من بصمة '{fname}': {exc}") from exc
        if man_sha and actual_sha != man_sha:
            raise FontVerificationError(
                f"تلاعب أو اختلاف بصمة SHA-256 للخط '{fname}' مقابل font_manifest.json: "
                f"actual={actual_sha[:16]} != expected={man_sha[:16]}"
            )
    return actual_sha


def verify_font_glyph_coverage(font_path: Path, role: str) -> ImageFont.FreeTypeFont:
    if not font_path.exists() or not font_path.is_file():
        raise FontVerificationError(
            f"ملف الخط المعتمد مفقود للدور '{role}': {font_path}. "
            f"ضع IBMPlexSansArabic-Bold.ttf وAmiri-Bold.ttf في assets/fonts/ (ممنوع التحويل الساكت)."
        )
    if font_path.stat().st_size < 20000:
        raise FontVerificationError(f"ملف الخط '{font_path.name}' صغير جداً أو تالف.")

    verify_font_file_sha256(font_path)
    supported_cps = extract_ttf_cmap_codepoints(font_path)
    font = ImageFont.truetype(str(font_path), size=40)
    if role == "latin":
        return font

    missing = [ch for ch in (REQUIRED_ARABIC_GLYPHS + REQUIRED_PUNCT_GLYPHS) if ord(ch) not in supported_cps]
    if missing:
        raise FontVerificationError(
            f"الخط '{font_path.name}' (الدور '{role}') ينقصه {len(missing)} حرف/علامة في جدول cmap: {''.join(missing[:16])}"
        )
    return font


def _resolve_committed_font_path(role: str) -> Path:
    if role == "amiri":
        return ASSETS_FONTS_DIR / "Amiri-Bold.ttf"
    return ASSETS_FONTS_DIR / "IBMPlexSansArabic-Bold.ttf"


def load_font(role: str, size: int) -> ImageFont.FreeTypeFont:
    key = (role, size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]

    font_path = _resolve_committed_font_path(role)
    verify_key = ("__verified__", str(font_path.resolve()), role)
    if verify_key not in _FONT_CACHE:
        verify_font_glyph_coverage(font_path, role)
        _FONT_CACHE[verify_key] = True

    font = ImageFont.truetype(str(font_path), size=size)
    if "variable" in font_path.name.lower() or "[" in font_path.name:
        if hasattr(font, "set_variation_by_axes"):
            try:
                axes = font.get_variation_axes()
                vals = [700 if a.get("name", b"").decode("utf-8", "ignore").lower() == "weight" else a.get("default", 0) for a in axes]
                font.set_variation_by_axes(vals)
            except Exception as var_exc:
                log_warning("design_studio", f"set_variation_by_axes failed ({font_path.name})", var_exc)
    _FONT_CACHE[key] = font
    return font


def verify_all_editorial_fonts() -> dict[str, str]:
    info = {}
    for role in ("sans", "amiri", "cairo", "latin"):
        p = _resolve_committed_font_path(role)
        verify_font_glyph_coverage(p, role)
        info[role] = p.name
    return info


# ==================== تحميل وتركيب اللوجو (logo.png كما هو بدون ظل أو نسخة داكنة) ====================

def load_brand_logo(target_height: int = 72, max_width: int = 230) -> Image.Image | None:
    """
    يحمّل اللوجو مع كاش في الذاكرة (_LOGO_CACHE) مرتبط بمسار الملف ووقت تعديله:
    - يفتح ملف 2048×2048 مرة واحدة فقط طوال التشغيل (< 1ms في كل طبقة لاحقة بدل 207ms × 96 طبقة!).
    - الارتفاع دائماً بين 60 و90 بكسل مع الحفاظ على النسبة الأصلية وبدون ظل أو خلفية داكنة.
    """
    global _LOGO_WARNED
    clamped_h = max(60, min(90, int(target_height)))
    logo_path = resolve_logo_path()
    if logo_path is None:
        if not _LOGO_WARNED:
            log_warning("design_studio", "brand logo missing", "logo.png not found — falling back to HekayaX text")
            _LOGO_WARNED = True
        return None
    try:
        mtime_ns = logo_path.stat().st_mtime_ns
        cache_key = (str(logo_path.resolve()), mtime_ns, clamped_h, int(max_width))
        cached = _LOGO_CACHE.get(cache_key)
        if cached is not None:
            return cached

        with Image.open(logo_path) as raw:
            logo = raw.convert("RGBA")
        orig_w, orig_h = logo.size
        if orig_w <= 0 or orig_h <= 0:
            raise ValueError("Invalid logo dimensions")
        scale = clamped_h / float(orig_h)
        new_w = max(1, int(round(orig_w * scale)))
        new_h = clamped_h
        if new_w > max_width:
            scale = max_width / float(orig_w)
            new_w = max_width
            new_h = max(1, int(round(orig_h * scale)))
        resized = logo.resize((new_w, new_h), Image.Resampling.LANCZOS)
        _LOGO_CACHE[cache_key] = resized
        return resized
    except Exception as exc:
        if not _LOGO_WARNED:
            log_warning("design_studio", f"brand logo load failed ({logo_path.name})", exc)
            _LOGO_WARNED = True
        return None


def composite_brand_logo_top_right(
    canvas: Image.Image,
    *,
    right_margin: int,
    top_y: int,
    target_height: int = 72,
    max_width: int = 230,
    fallback_theme: str = "navy",
) -> bool:
    """
    يركب اللوجو أعلى اليمين داخل المنطقة الآمنة (بدون ظل وبدون خلفية).
    يعيد True إذا تم تركيب اللوجو، وFalse إذا رجع لنص HekayaX الاحتياطي.
    """
    w, _ = canvas.size
    logo = load_brand_logo(target_height=target_height, max_width=max_width)
    if logo is not None:
        # V5.11 (بند ٢٩٠): اللوجو ممنوع يتقص على أي مقاس. لو أعرض من المساحة الآمنة بيتصغّر
        # بنسبته، ولو نازل تحت حد الكانفس بيرتفع — قبل كده `max(right_margin, …)` كان بيحطّه
        # عند الهامش وبيسيب جزء منه بره الكادر في المقاسات الصغيرة.
        _avail_w = max(24, w - 2 * right_margin)
        if logo.width > _avail_w:
            _scale = _avail_w / float(logo.width)
            logo = logo.resize((_avail_w, max(1, int(round(logo.height * _scale)))),
                               Image.Resampling.LANCZOS)
            print(f"BRAND_LOGO_SCALED_TO_FIT: width={logo.width} avail={_avail_w} canvas={w}", flush=True)
        lx = max(0, min(w - logo.width, w - logo.width - right_margin))
        _max_top = max(0, canvas.height - logo.height)
        ly = max(0, min(int(top_y), _max_top))
        if canvas.mode == "RGBA":
            canvas.alpha_composite(logo, dest=(lx, ly))
        else:
            canvas.paste(logo, (lx, ly), logo)
        return True

    # Fallback آمن إلى نص HekayaX في نفس المكان عند غياب logo.png
    draw = ImageDraw.Draw(canvas, "RGBA")
    pal = _theme_palette(fallback_theme)
    bf = load_font("latin", 24)
    bw, bh = text_size(draw, BRAND_NAME_EN, bf, rtl=False)
    bx = w - bw - right_margin
    by = top_y + 7
    # V4.78 (بند ١٤٥): اسم العلامة كمان بلا خلفية — حروف على الصورة بحد خارجي وظل خفيف.
    draw.text((bx + 2, by + 3), BRAND_NAME_EN, font=bf, fill=(0, 0, 0, 120))
    draw.text((bx, by), BRAND_NAME_EN, font=bf, fill=(*pal["primary"], 255),
              stroke_width=3, stroke_fill=(0, 0, 0, 230))
    return False


def measure_line(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, rtl: bool = True) -> tuple[int, int, int]:
    prepared = prepare_arabic(text) if rtl else sanitize_render_text(text)
    if not prepared:
        return 0, 0, 0
    kwargs = {"direction": "rtl"} if (rtl and HAS_RAQM) else {}
    bbox = draw.textbbox((0, 0), prepared, font=font, **kwargs)
    ascent, descent = font.getmetrics()
    width = max(0, bbox[2] - bbox[0])
    ink_bottom = max(ascent + descent, bbox[3])
    line_h = max(ascent + descent, bbox[3] - min(0, bbox[1]))
    return width, line_h, ink_bottom


def text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, rtl: bool = True) -> tuple[int, int]:
    w, lh, _ = measure_line(draw, text, font, rtl=rtl)
    return w, lh


def draw_rtl_text(
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill,
    rtl: bool = True,
    stroke_width: int = 0,
    stroke_fill=None,
) -> int:
    prepared = prepare_arabic(text) if rtl else sanitize_render_text(text)
    if not prepared:
        return xy[1]
    base_kwargs = {"direction": "rtl"} if (rtl and HAS_RAQM) else {}
    draw_kwargs = dict(base_kwargs)
    bbox_kwargs = dict(base_kwargs)
    if stroke_width > 0:
        draw_kwargs["stroke_width"] = stroke_width
        draw_kwargs["stroke_fill"] = stroke_fill
        bbox_kwargs["stroke_width"] = stroke_width
    draw.text(xy, prepared, font=font, fill=fill, **draw_kwargs)
    bbox = draw.textbbox(xy, prepared, font=font, **bbox_kwargs)
    ascent, descent = font.getmetrics()
    return max(xy[1] + ascent + descent, bbox[3])


def wrap_text_rtl(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    words = sanitize_render_text(text).split()
    if not words:
        return []
    lines: list[str] = []
    cur: list[str] = []
    for w in words:
        trial = " ".join(cur + [w])
        tw, _ = text_size(draw, trial, font, rtl=True)
        if cur and tw > max_w:
            lines.append(" ".join(cur))
            cur = [w]
        else:
            cur.append(w)
    if cur:
        lines.append(" ".join(cur))
    return lines


def _draw_vector_dot(draw: ImageDraw.ImageDraw, cx: int, cy: int, radius: int, fill):
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=fill)


def _draw_vector_arrow_left(draw: ImageDraw.ImageDraw, x: int, cy: int, color):
    draw.line([(x + 22, cy), (x, cy)], fill=color, width=3)
    draw.line([(x, cy), (x + 8, cy - 7)], fill=color, width=3)
    draw.line([(x, cy), (x + 8, cy + 7)], fill=color, width=3)


def _draw_vector_arrow_down(draw: ImageDraw.ImageDraw, cx: int, y: int, color):
    draw.line([(cx, y), (cx, y + 18)], fill=color, width=3)
    draw.line([(cx, y + 18), (cx - 7, y + 11)], fill=color, width=3)
    draw.line([(cx, y + 18), (cx + 7, y + 11)], fill=color, width=3)


def _theme_palette(theme: str) -> dict:
    is_navy = theme != "ivory"
    return {
        "is_navy": is_navy,
        "bg": COLORS["navy"] if is_navy else COLORS["ivory"],
        "card": COLORS["navy_card"] if is_navy else COLORS["ivory_card"],
        "accent": COLORS["gold"] if is_navy else COLORS["gold_ivory"],
        "primary": COLORS["white"] if is_navy else COLORS["charcoal"],
        "secondary": COLORS["muted_dark"] if is_navy else COLORS["muted_light"],
    }


def _create_editorial_canvas(width: int, height: int, theme: str = "navy", seed: int = 17) -> Image.Image:
    pal = _theme_palette(theme)
    is_navy = pal["is_navy"]
    base_rgb = np.array(pal["bg"], dtype=np.float32)

    yy = np.linspace(-1.0, 1.0, height, dtype=np.float32)[:, None]
    xx = np.linspace(-1.0, 1.0, width, dtype=np.float32)[None, :]
    radial = np.sqrt(xx * xx * 0.65 + yy * yy * 0.85)
    delta = (0.55 - radial) * (10.0 if is_navy else 7.0)

    rng = np.random.default_rng(seed)
    grain = rng.normal(0.0, 1.6 if is_navy else 1.8, size=(height, width, 1)).astype(np.float32)
    arr = np.clip(base_rgb[None, None, :] + delta[:, :, None] + grain, 0, 255).astype(np.uint8)
    img = Image.fromarray(arr, mode="RGB")

    draw = ImageDraw.Draw(img, "RGBA")
    accent = pal["accent"]
    margin = 44
    draw.rounded_rectangle([margin, margin, width - margin, height - margin], radius=26, outline=(*accent, 95 if is_navy else 120), width=2)
    draw.rounded_rectangle([margin + 12, margin + 12, width - margin - 12, height - margin - 12], radius=20, outline=(*accent, 34), width=1)
    return img


def _draw_header_and_footer(img: Image.Image, badge_ar: str, theme: str, page_indicator: str = ""):
    draw = ImageDraw.Draw(img, "RGBA")
    w, h = img.size
    pal = _theme_palette(theme)
    accent, muted, card = pal["accent"], pal["secondary"], pal["card"]

    # 1. شارة التصنيف في أعلى المنتصف (لا تتصادم مع اللوجو يميناً ولا رقم الشريحة يساراً)
    b_font = load_font("cairo", 28)
    bw, bh = text_size(draw, badge_ar, b_font, rtl=True)
    pill_w, pill_h = bw + 60, bh + 22
    px, py = (w - pill_w) // 2, 84
    draw.rounded_rectangle([px, py, px + pill_w, py + pill_h], radius=pill_h // 2, fill=(*card, 225), outline=(*accent, 195), width=2)
    draw_rtl_text(draw, (px + (pill_w - bw) // 2, py + (pill_h - bh) // 2), badge_ar, b_font, fill=(*accent, 255), rtl=True)

    # 2. رقم الشريحة في أعلى اليسار (مما يفرّغ أعلى اليمين بالكامل للوجو بدون أي تداخل)
    if page_indicator:
        n_font = load_font("latin", 24)
        _, nh = text_size(draw, page_indicator, n_font, rtl=False)
        draw.text((84, py + (pill_h - nh) // 2), page_indicator, font=n_font, fill=(*accent, 225))

    # 3. اللوجو أعلى اليمين داخل الإطار الآمن (ارتفاع 68px ضمن النطاق 60–90px، وأقصى عرض لا يمس شارة المنتصف)
    max_logo_w = max(120, (w - (px + pill_w)) - 96)
    has_logo = composite_brand_logo_top_right(
        img,
        right_margin=76,
        top_y=78,
        target_height=LOGO_HEIGHT_CARD,
        max_width=min(200, max_logo_w),
        fallback_theme=theme,
    )

    # 4. تذييل سفلي هادئ ومتوازن
    foot_y = h - 134
    draw.line([(160, foot_y), (w - 160, foot_y)], fill=(*accent, 110), width=2)

    s_ar = load_font("cairo", 26)
    aw, ah = text_size(draw, BRAND_NAME_AR, s_ar, rtl=True)
    sig_y = foot_y + 26
    if has_logo:
        draw_rtl_text(draw, ((w - aw) // 2, sig_y), BRAND_NAME_AR, s_ar, fill=(*muted, 240), rtl=True)
    else:
        s_en = load_font("latin", 25)
        ew, eh = text_size(draw, BRAND_NAME_EN, s_en, rtl=False)
        dot_gap = 36
        start_x = (w - (ew + dot_gap + aw)) // 2
        draw.text((start_x, sig_y + max(0, (ah - eh) // 2)), BRAND_NAME_EN, font=s_en, fill=(*accent, 245))
        _draw_vector_dot(draw, start_x + ew + dot_gap // 2, sig_y + max(eh, ah) // 2, 4, (*accent, 210))
        draw_rtl_text(draw, (start_x + ew + dot_gap, sig_y), BRAND_NAME_AR, s_ar, fill=(*muted, 240), rtl=True)


def render_wisdom_card(
    badge_ar: str,
    quote: str,
    reflection: str,
    theme: str,
    output_path: Path,
    source_attribution: str = "",
    cover_hook: str = "",
    show_down_arrow: bool = False,
    canvas_size: tuple[int, int] | None = None,
) -> Path:
    # V4.49 (بند 12): بدون محرك تشكيل عربي مفيش رسم خالص (مش رسم بدون نص).
    ensure_shaping_or_fail()
    cw, ch = (int(canvas_size[0]), int(canvas_size[1])) if canvas_size else (CARD_W, CARD_H)
    img = _create_editorial_canvas(cw, ch, theme=theme, seed=len(quote) + 23)
    _draw_header_and_footer(img, badge_ar, theme=theme)

    draw = ImageDraw.Draw(img, "RGBA")
    pal = _theme_palette(theme)
    accent, primary, secondary, card = pal["accent"], pal["primary"], pal["secondary"], pal["card"]

    box_l, box_t, box_r, box_b = 90, 210, cw - 90, ch - 180
    draw.rounded_rectangle([box_l, box_t, box_r, box_b], radius=28, fill=(*card, 170 if pal["is_navy"] else 195), outline=(*accent, 95), width=2)

    inner_max_w = (box_r - box_l) - 104
    avail_h = (box_b - box_t) - 96

    # تقليص مرن حتى 24px + قص آمن بـ «...» للنصوص الشديدة الطول لضمان بقاء كل بكسل داخل المربع الآمن 100%!
    q_size, h_size, r_size = 56, 52, 32
    while q_size >= 24:
        h_font = load_font("cairo", h_size)
        q_font = load_font("amiri", q_size)
        r_font = load_font("sans", r_size)
        s_font = load_font("cairo", 25)

        hook_lines = wrap_text_rtl(draw, cover_hook, h_font, inner_max_w)[:2] if cover_hook else []
        q_lines = wrap_text_rtl(draw, quote, q_font, inner_max_w)
        r_lines = wrap_text_rtl(draw, reflection, r_font, inner_max_w - 20)[:3] if reflection else []
        src_clean = sanitize_render_text(source_attribution)

        hm = [text_size(draw, ln, h_font, rtl=True) for ln in hook_lines]
        qm = [text_size(draw, ln, q_font, rtl=True) for ln in q_lines]
        rm = [text_size(draw, ln, r_font, rtl=True) for ln in r_lines]
        sm = text_size(draw, src_clean, s_font, rtl=True) if src_clean else (0, 0)

        h_gap, q_gap, r_gap = 10, 14, 10
        total_h = (
            (sum(h for _, h in hm) + h_gap * max(0, len(hm) - 1) + 30 if hm else 0)
            + sum(h for _, h in qm) + q_gap * max(0, len(qm) - 1)
            + (22 + sm[1] if src_clean else 0)
            + (62 + sum(h for _, h in rm) + r_gap * max(0, len(rm) - 1) + (28 if show_down_arrow else 0) if rm else 0)
        )
        if total_h <= avail_h:
            break
        q_size -= 4
        h_size = max(32, h_size - 3)
        r_size = max(22, r_size - 2)

    # حماية قصوى لو النص أطول من قدرة الخط 24px أيضاً: تقليم الأسطر الزائدة بأدب بـ «...»
    while total_h > avail_h and len(q_lines) > 2:
        q_lines.pop()
        qm.pop()
        if q_lines:
            q_lines[-1] = q_lines[-1].rstrip(" .،") + "..."
            qm[-1] = text_size(draw, q_lines[-1], q_font, rtl=True)
        total_h = (
            (sum(h for _, h in hm) + h_gap * max(0, len(hm) - 1) + 30 if hm else 0)
            + sum(h for _, h in qm) + q_gap * max(0, len(qm) - 1)
            + (22 + sm[1] if src_clean else 0)
            + (62 + sum(h for _, h in rm) + r_gap * max(0, len(rm) - 1) + (28 if show_down_arrow else 0) if rm else 0)
        )

    cur_y = box_t + max(42, ((box_b - box_t) - total_h) // 2)

    if hook_lines:
        for ln, (lw, lh) in zip(hook_lines, hm):
            bottom_y = draw_rtl_text(draw, ((cw - lw) // 2, cur_y), ln, h_font, fill=(*accent, 255), rtl=True)
            cur_y = max(cur_y + lh, bottom_y) + h_gap
        cur_y += 18

    fit_q: list[tuple[str, int, int]] = []
    sim_y = cur_y
    was_cut = False
    for ln, (lw, lh) in zip(q_lines, qm):
        if sim_y + lh > box_b - 24:
            was_cut = True
            break
        fit_q.append((ln, lw, lh))
        sim_y += lh + q_gap
    if was_cut and fit_q:
        last_ln, _, _ = fit_q[-1]
        if not last_ln.endswith("..."):
            last_ln = last_ln.rstrip(" .،") + "..."
            nlw, nlh = text_size(draw, last_ln, q_font, rtl=True)
            fit_q[-1] = (last_ln, nlw, nlh)
    for ln, lw, lh in fit_q:
        bottom_y = draw_rtl_text(draw, ((cw - lw) // 2, cur_y), ln, q_font, fill=(*primary, 255), rtl=True)
        cur_y = max(cur_y + lh, bottom_y) + q_gap

    if src_clean and (cur_y + sm[1]) < box_b - 24:
        cur_y += 8
        bottom_y = draw_rtl_text(draw, ((cw - sm[0]) // 2, cur_y), src_clean, s_font, fill=(*accent, 245), rtl=True)
        cur_y = max(cur_y + sm[1], bottom_y) + 12

    if r_lines and (cur_y + 44) < box_b - 24:
        div_y = cur_y + 18
        draw.line([(cw // 2 - 75, div_y), (cw // 2 + 75, div_y)], fill=(*accent, 210), width=4)
        cur_y = div_y + 26
        for ln, (lw, lh) in zip(r_lines, rm):
            if cur_y + lh > box_b - 20:
                break
            bottom_y = draw_rtl_text(draw, ((cw - lw) // 2, cur_y), ln, r_font, fill=(*secondary, 250), rtl=True)
            cur_y = max(cur_y + lh, bottom_y) + r_gap
        if show_down_arrow and (cur_y + 22) < box_b - 12:
            _draw_vector_arrow_down(draw, cw // 2, cur_y + 4, (*accent, 235))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, "PNG", compress_level=4)
    return output_path


def render_carousel_slides(content: dict, theme: str, output_dir: Path) -> list[Path]:
    ensure_shaping_or_fail()
    output_dir.mkdir(parents=True, exist_ok=True)
    badge = content["badge_ar"]
    inner_slides = content["slides"]
    total_slides = len(inner_slides) + 2
    pal = _theme_palette(theme)
    accent, primary, card = pal["accent"], pal["primary"], pal["card"]
    paths: list[Path] = []

    # ---- الشريحة 1: الغلاف ----
    cover = _create_editorial_canvas(CARD_W, CARD_H, theme=theme, seed=101)
    _draw_header_and_footer(cover, badge, theme=theme, page_indicator=f"01 / {total_slides:02d}")
    d = ImageDraw.Draw(cover, "RGBA")

    hook_txt = content.get("cover_hook") or content["title"]
    t_font = load_font("cairo", 74)
    t_lines = wrap_text_rtl(d, hook_txt, t_font, max_w=830)
    if len(t_lines) > 2:
        t_font = load_font("cairo", 58)
        t_lines = wrap_text_rtl(d, hook_txt, t_font, max_w=840)

    s_font = load_font("sans", 36)
    s_lines = wrap_text_rtl(d, content.get("cover_subtitle", ""), s_font, max_w=800)

    tm = [text_size(d, ln, t_font, rtl=True) for ln in t_lines]
    sm = [text_size(d, ln, s_font, rtl=True) for ln in s_lines]
    total_h = sum(h for _, h in tm) + 18 * max(0, len(tm) - 1) + 74 + sum(h for _, h in sm) + 14 * max(0, len(sm) - 1)
    cy = max(270, (CARD_H - total_h) // 2 - 45)

    for ln, (lw, lh) in zip(t_lines, tm):
        by = draw_rtl_text(d, ((CARD_W - lw) // 2, cy), ln, t_font, fill=(*accent, 255), rtl=True)
        cy = max(cy + lh, by) + 18

    div_y = cy + 16
    d.line([(CARD_W // 2 - 90, div_y), (CARD_W // 2 + 90, div_y)], fill=(*accent, 200), width=4)
    cy = div_y + 30
    for ln, (lw, lh) in zip(s_lines, sm):
        by = draw_rtl_text(d, ((CARD_W - lw) // 2, cy), ln, s_font, fill=(*primary, 248), rtl=True)
        cy = max(cy + lh, by) + 14

    swipe_txt = "اسحب لليسار لإكمال الفكرة"
    sw_font = load_font("cairo", 26)
    sw_w, sw_h = text_size(d, swipe_txt, sw_font, rtl=True)
    pill_w, pill_h = sw_w + 92, sw_h + 26
    px, py = (CARD_W - pill_w) // 2, CARD_H - 245
    d.rounded_rectangle([px, py, px + pill_w, py + pill_h], radius=pill_h // 2, outline=(*accent, 165), width=2)
    _draw_vector_arrow_left(d, px + 26, py + pill_h // 2, (*accent, 245))
    draw_rtl_text(d, (px + 62, py + (pill_h - sw_h) // 2), swipe_txt, sw_font, fill=(*accent, 250), rtl=True)

    p_cover = output_dir / "slide_01_cover.png"
    cover.save(p_cover, "PNG", compress_level=4)
    paths.append(p_cover)

    # ---- الشرائح الداخلية (متمركزة عمودياً بذكاء لمنع الفراغ الكبير في الأسفل عند قِصر النص) ----
    for idx, sl in enumerate(inner_slides, start=2):
        slide = _create_editorial_canvas(CARD_W, CARD_H, theme=theme, seed=100 + idx)
        _draw_header_and_footer(slide, badge, theme=theme, page_indicator=f"{idx:02d} / {total_slides:02d}")
        ds = ImageDraw.Draw(slide, "RGBA")

        num_str = f"{idx - 1:02d}"
        num_font = load_font("latin", 86)
        nw, nh = text_size(ds, num_str, num_font, rtl=False)

        h_font = load_font("cairo", 52)
        h_lines = wrap_text_rtl(ds, sl["heading"], h_font, max_w=830)
        hm = [text_size(ds, ln, h_font, rtl=True) for ln in h_lines]

        avail_zone_top, avail_zone_bot = 215, CARD_H - 180
        avail_zone_h = avail_zone_bot - avail_zone_top

        b_size = 38
        while b_size >= 26:
            b_font = load_font("sans", b_size)
            b_lines = wrap_text_rtl(ds, sl["body"], b_font, max_w=820)
            bm = [text_size(ds, ln, b_font, rtl=True) for ln in b_lines]
            block_h = nh + 28 + sum(h + 14 for _, h in hm) + 46 + sum(h + 16 for _, h in bm)
            if block_h <= avail_zone_h - 40:
                break
            b_size -= 2

        cy = avail_zone_top + max(24, (avail_zone_h - block_h) // 2)
        ds.text(((CARD_W - nw) // 2, cy), num_str, font=num_font, fill=(*accent, 115))
        cy += nh + 28

        for ln, (lw, lh) in zip(h_lines, hm):
            by = draw_rtl_text(ds, ((CARD_W - lw) // 2, cy), ln, h_font, fill=(*accent, 255), rtl=True)
            cy = max(cy + lh, by) + 14

        div_y = cy + 16
        ds.line([(CARD_W // 2 - 70, div_y), (CARD_W // 2 + 70, div_y)], fill=(*accent, 185), width=3)
        cy = div_y + 30
        for ln, (lw, lh) in zip(b_lines, bm):
            by = draw_rtl_text(ds, ((CARD_W - lw) // 2, cy), ln, b_font, fill=(*primary, 250), rtl=True)
            cy = max(cy + lh, by) + 16

        p_sl = output_dir / f"slide_{idx:02d}.png"
        slide.save(p_sl, "PNG", compress_level=4)
        paths.append(p_sl)

    # ---- الشريحة الأخيرة (متمركزة عمودياً) ----
    closing = _create_editorial_canvas(CARD_W, CARD_H, theme=theme, seed=199)
    _draw_header_and_footer(closing, "خلاصة الفكرة", theme=theme, page_indicator=f"{total_slides:02d} / {total_slides:02d}")
    dc = ImageDraw.Draw(closing, "RGBA")

    tk_font = load_font("amiri", 50)
    tk_lines = wrap_text_rtl(dc, content.get("closing_takeaway") or "", tk_font, max_w=820)  # V5.19: خلاصة مكررة = مش موجودة
    qs_font = load_font("cairo", 34)
    qs_lines = wrap_text_rtl(dc, content["closing_question"], qs_font, max_w=770)

    tkm = [text_size(dc, ln, tk_font, rtl=True) for ln in tk_lines]
    qsm = [text_size(dc, ln, qs_font, rtl=True) for ln in qs_lines]
    q_block_h = sum(h for _, h in qsm) + 14 * max(0, len(qsm) - 1)
    close_total_h = sum(h + 16 for _, h in tkm) + 64 + q_block_h + 52
    cy = 220 + max(30, ((CARD_H - 400) - close_total_h) // 2)

    for ln, (lw, lh) in zip(tk_lines, tkm):
        by = draw_rtl_text(dc, ((CARD_W - lw) // 2, cy), ln, tk_font, fill=(*primary, 255), rtl=True)
        cy = max(cy + lh, by) + 16

    div_y = cy + 20
    dc.line([(CARD_W // 2 - 85, div_y), (CARD_W // 2 + 85, div_y)], fill=(*accent, 215), width=4)
    cy = div_y + 42

    dc.rounded_rectangle([100, cy - 24, CARD_W - 100, cy + q_block_h + 28], radius=22, fill=(*card, 230), outline=(*accent, 175), width=2)
    for ln, (lw, lh) in zip(qs_lines, qsm):
        by = draw_rtl_text(dc, ((CARD_W - lw) // 2, cy), ln, qs_font, fill=(*accent, 255), rtl=True)
        cy = max(cy + lh, by) + 14

    p_close = output_dir / f"slide_{total_slides:02d}_closing.png"
    closing.save(p_close, "PNG", compress_level=4)
    paths.append(p_close)
    return paths


def render_reel_standalone_cover(
    badge_ar: str,
    cover_hook: str,
    cover_subtitle: str,
    output_path: Path,
    episode_label: str = "",
    theme: str = "navy",
) -> Path:
    """غلاف ريلز منفصل اختياري (للاستخدام عبر cover_url وقت النشر فقط — لا يُحرق في الفيديو أبداً!)."""
    bg = _create_editorial_canvas(REEL_W, REEL_H, theme=theme, seed=len(cover_hook) + 41).convert("RGBA")
    ovl_tmp = output_path.with_suffix(".ovl.png")
    render_reel_cover_overlay(badge_ar, cover_hook, cover_subtitle, ovl_tmp, episode_label=episode_label)
    with Image.open(ovl_tmp) as ovl_im:
        bg.alpha_composite(ovl_im)
    ovl_tmp.unlink(missing_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bg.convert("RGB").save(output_path, "PNG", compress_level=4)
    return output_path


def _draw_reel_top_badges(ovl: Image.Image, draw: ImageDraw.ImageDraw, badge_ar: str, episode_label: str = ""):
    """
    شارات الريلز العلوية داخل المنطقة الآمنة (y >= SAFE_TOP_Y = 235):
    - أعلى اليمين: اللوجو (بارتفاع 74px بدون ظل وبدون خلفية، أو HekayaX نصاً لو الملف غير موجود)
    - أعلى اليسار: رقم الحلقة/التصنيف
    """
    gold = COLORS["gold"]
    composite_brand_logo_top_right(
        ovl,
        right_margin=52,
        top_y=SAFE_TOP_Y,
        target_height=LOGO_HEIGHT_REEL,
        max_width=230,
        fallback_theme="navy",
    )

    left_txt = sanitize_render_text(episode_label or badge_ar)
    if left_txt:
        pf = load_font("cairo", 23)
        pw, ph = text_size(draw, left_txt, pf, rtl=True)
        px = 52
        pill_top = SAFE_TOP_Y  # موحّد تماماً عند y=235 مع اللوجو أعلى اليمين
        # V4.78 (بند ١٤٥): مفيش خلفية مستطيلة للتصنيف — حروف على الصورة بحد خارجي وظل خفيف.
        draw_rtl_text(draw, (px + 2, pill_top + 9), left_txt, pf, fill=(0, 0, 0, 120), rtl=True)
        draw_rtl_text(draw, (px, pill_top + 7), left_txt, pf, fill=(*gold, 255), rtl=True,
                      stroke_width=4, stroke_fill=(0, 0, 0, 235))


def render_reel_cover_overlay(
    badge_ar: str,
    cover_hook: str,
    cover_subtitle: str,
    output_path: Path,
    episode_label: str = "",
) -> Path:
    ovl = Image.new("RGBA", (REEL_W, REEL_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ovl)
    gold, white = COLORS["gold"], COLORS["white"]

    box_t, box_b = 580, 1230
    draw.rounded_rectangle([68, box_t, REEL_W - 68, box_b], radius=30, fill=(12, 16, 24, 198), outline=(*gold, 200), width=3)

    b_font = load_font("cairo", 28)
    bw, bh = text_size(draw, badge_ar, b_font, rtl=True)
    bx, by = (REEL_W - bw) // 2, box_t + 44
    draw.rounded_rectangle([bx - 28, by - 10, bx + bw + 28, by + bh + 12], radius=20, fill=(15, 20, 30, 230), outline=(*gold, 210), width=2)
    cy = draw_rtl_text(draw, (bx, by), badge_ar, b_font, fill=(*gold, 255), rtl=True) + 36

    t_font = load_font("cairo", 78)
    t_lines = wrap_text_rtl(draw, cover_hook, t_font, max_w=820)
    if len(t_lines) > 2:
        t_font = load_font("cairo", 60)
        t_lines = wrap_text_rtl(draw, cover_hook, t_font, max_w=830)

    for ln in t_lines[:2]:
        lw, lh = text_size(draw, ln, t_font, rtl=True)
        end_y = draw_rtl_text(draw, ((REEL_W - lw) // 2, cy), ln, t_font, fill=(*gold, 255), rtl=True, stroke_width=4, stroke_fill=(0, 0, 0, 225))
        cy = max(cy + lh, end_y) + 14

    if cover_subtitle:
        div_y = cy + 16
        draw.line([(REEL_W // 2 - 80, div_y), (REEL_W // 2 + 80, div_y)], fill=(*gold, 200), width=3)
        cy = div_y + 24
        s_font = load_font("sans", 34)
        for ln in wrap_text_rtl(draw, cover_subtitle, s_font, max_w=800)[:2]:
            lw, lh = text_size(draw, ln, s_font, rtl=True)
            end_y = draw_rtl_text(draw, ((REEL_W - lw) // 2, cy), ln, s_font, fill=(*white, 248), rtl=True)
            cy = max(cy + lh, end_y) + 10

    _draw_reel_top_badges(ovl, draw, badge_ar, episode_label=episode_label)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ovl.save(output_path, "PNG")
    return output_path


def subtitle_style_for_luma(bg_luma: float | None) -> dict:
    """V4.78 (بند ١٦١): حد وظل **تكيفي** حسب سطوع الخلفية تحت النص.

    الخلفية الفاتحة (سحاب/سما) كانت بتخلي الحروف البيضا مش واضحة. كل ما السطوع يعلى،
    الحد الخارجي يتخن والظل يبقى أقوى؛ والخلفية الغامقة تفضل خفيفة. مفيش مستطيل خلف النص.
    """
    luma = None if bg_luma is None else max(0.0, min(1.0, float(bg_luma)))
    if luma is None or luma < 0.55:
        return {"stroke_width": 6, "shadow_alpha": 130, "shadow_dx": 3, "shadow_dy": 4,
                "strong": False, "luma": luma}
    if luma < 0.70:
        return {"stroke_width": 8, "shadow_alpha": 170, "shadow_dx": 4, "shadow_dy": 5,
                "strong": True, "luma": luma}
    return {"stroke_width": 10, "shadow_alpha": 210, "shadow_dx": 5, "shadow_dy": 6,
            "strong": True, "luma": luma}


def render_reel_subtitle_overlay(
    words: list[str],
    active_word_idx: int,
    badge_ar: str,
    output_path: Path,
    episode_label: str = "",
    highlight_all_gold: bool = False,
    interactive_ending: bool = False,
    bg_luma: float | None = None,
) -> Path:
    ovl = Image.new("RGBA", (REEL_W, REEL_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ovl)
    _draw_reel_top_badges(ovl, draw, badge_ar, episode_label=episode_label)

    words = [sanitize_render_text(w) for w in words if sanitize_render_text(w)]
    if not words:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        ovl.save(output_path, "PNG")
        return output_path

    full_phrase = " ".join(words)
    sub_font = load_font("sans", 52)
    full_w, _ = text_size(draw, full_phrase, sub_font, rtl=True)
    if full_w > 830:
        sub_font = load_font("sans", 44)
        full_w, _ = text_size(draw, full_phrase, sub_font, rtl=True)
    if full_w > 840:
        sub_font = load_font("sans", 38)
        full_w, _ = text_size(draw, full_phrase, sub_font, rtl=True)

    lines_words = [words[: len(words) // 2], words[len(words) // 2 :]] if (full_w > 840 and len(words) > 2) else [words]

    line_gap = 14
    line_heights = [text_size(draw, " ".join(lw), sub_font, rtl=True)[1] for lw in lines_words]
    line_widths = [text_size(draw, " ".join(lw), sub_font, rtl=True)[0] for lw in lines_words]
    total_h = sum(line_heights) + line_gap * max(0, len(lines_words) - 1)
    max_lw = max(line_widths)

    safe_center_x = 515
    top_y = min(1240 - total_h // 2, 1358 - total_h)

    # V4.78 (بند ١٤٥): «مش عاوز الكلام في مستطيل» — صندوق الترجمة اتشال خالص. الحروف على
    # الصورة مباشرة، وباينة على الخلفيات الفاتحة بحد خارجي أسود (stroke) وظل خفيف تحتها.
    bar_t = top_y

    # شارة النهاية التفاعلية في آخر 3 ثوانٍ (آمنة تماماً أعلى صندوق الترجمة وفوق y=1400)
    if interactive_ending:
        cta_txt = "شاركنا رأيك في التعليقات"
        cta_font = load_font("cairo", 24)
        cw, ch = text_size(draw, cta_txt, cta_font, rtl=True)
        cp_w, cp_h = cw, ch
        cp_x = max(44, safe_center_x - cp_w // 2)
        cp_y = max(SAFE_TOP_Y + 110, bar_t - cp_h - 14)
        # V4.78 (بند ١٤٥): سطر «شاركنا رأيك» بلا خلفية برضه — حد خارجي وظل بس.
        draw_rtl_text(draw, (cp_x + 2, cp_y + 8), cta_txt, cta_font, fill=(0, 0, 0, 120), rtl=True)
        draw_rtl_text(draw, (cp_x, cp_y + 6), cta_txt, cta_font, fill=(*COLORS["gold"], 255), rtl=True,
                      stroke_width=4, stroke_fill=(0, 0, 0, 235))

    _style = subtitle_style_for_luma(bg_luma)
    if _style["strong"]:
        print(f"SUBTITLE_CONTRAST_ADAPTIVE: luma={_style['luma']:.2f} "
              f"stroke={_style['stroke_width']} shadow={_style['shadow_alpha']}", flush=True)
    space_w = max(12, text_size(draw, " ", sub_font, rtl=True)[0])
    gold, white, stroke_col = (*COLORS["gold"], 255), (255, 255, 255, 255), (0, 0, 0, 245)

    cur_y = top_y
    word_cursor = 0
    for lw_list, lh in zip(lines_words, line_heights):
        w_sizes = [text_size(draw, w, sub_font, rtl=True)[0] for w in lw_list]
        row_w = sum(w_sizes) + space_w * max(0, len(lw_list) - 1)
        right_edge = min(REEL_W - 60, safe_center_x + row_w // 2)
        for w, ww in zip(lw_list, w_sizes):
            is_active = highlight_all_gold or (word_cursor == active_word_idx)
            tx = max(56, right_edge - ww)
            # ظل + حد خارجي بمقاسات تكيفية حسب سطوع الخلفية (بند ١٦١).
            draw_rtl_text(draw, (tx + _style["shadow_dx"], cur_y + _style["shadow_dy"]), w, sub_font,
                          fill=(0, 0, 0, _style["shadow_alpha"]), rtl=True)
            draw_rtl_text(draw, (tx, cur_y), w, sub_font, fill=gold if is_active else white, rtl=True,
                          stroke_width=_style["stroke_width"], stroke_fill=stroke_col)
            right_edge = tx - space_w
            word_cursor += 1
        cur_y += lh + line_gap

    output_path.parent.mkdir(parents=True, exist_ok=True)
    ovl.save(output_path, "PNG")
    return output_path
