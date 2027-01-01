"""V4.78 (بند ١٦٢): رسم النص كتصميم — الكلام هو البطل، والفيديو خلفية.

كل الأرقام (مقاس الخط، نسبة العرض، الألوان، الحركة، الليبل) بتيجي من `core.style_sheet`
— مفيش رقم ستايل hardcoded هنا.

الوظايف الأساسية:
    pick_keyword(sentence)            ⟵ الكلمة المفتاحية الواحدة لكل مشهد
    number_spans(words)               ⟵ الأرقام اللي بتتكبر كعنصر تصميم
    render_designed_overlay(...)      ⟵ PNG شفاف فيه النص + الليبل
    render_background_overlay(...)    ⟵ PNG تعتيم + تدرج navy فوق الفيديو
"""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw

from core import style_sheet as _ss
from core.config import REEL_H, REEL_W
from core.design_studio import (
    COLORS,
    draw_rtl_text,
    load_font,
    subtitle_style_for_luma,
    text_size,
)

_NUMBER_RE = re.compile(r"[0-9\u0660-\u0669]+(?:[.,\u066B\u066C][0-9\u0660-\u0669]+)?%?")
_AR_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")

# كلمات وظيفية عربية — مش صالحة تبقى «الكلمة المفتاحية».
_STOP = {
    "في", "من", "على", "إلى", "الى", "عن", "أن", "ان", "إن", "كان", "كانت", "يكون",
    "هو", "هي", "هم", "هما", "أنا", "انت", "أنت", "نحن", "ما", "ماذا", "لماذا", "كيف",
    "متى", "أين", "اين", "هل", "لا", "لم", "لن", "قد", "كل", "بعض", "أي", "اي",
    "هذا", "هذه", "ذلك", "تلك", "التي", "الذي", "الذين", "ثم", "أو", "او", "و",
    "بعد", "قبل", "بين", "حتى", "إذا", "اذا", "كما", "لكن", "لأن", "لان", "عندما",
    "فيه", "فيها", "منه", "منها", "عليه", "عليها", "له", "لها", "به", "بها", "مع",
    "ليس", "ليست", "ثم", "أيضا", "ايضا", "فقط", "جدا", "جداً", "كانوا",
}


def _clean_token(tok: str) -> str:
    return _AR_DIACRITICS_RE.sub("", str(tok or "")).strip(" «»\"'()[]{}،,.؟!:؛—–-…")


def pick_keyword(sentence: str) -> str:
    """الكلمة المفتاحية: أول كلمة دالّة (مش وظيفية) بطول ٣+ حروف، وإلا أطول كلمة.

    بيرجّع الكلمة زي ما هي في الجملة (بلا تشكيل) عشان الرسم يلاقيها.
    """
    tokens = [_clean_token(t) for t in str(sentence or "").split()]
    candidates = [t for t in tokens if t and t not in _STOP and len(t) >= 3]
    if not candidates:
        candidates = [t for t in tokens if t and t not in _STOP]
    if not candidates:
        return ""
    for tok in candidates:
        if not _NUMBER_RE.fullmatch(tok):
            return tok
    return candidates[0]


_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def display_digits(tok: str, *, style: str | None = None) -> str:
    """V4.78 (بند ١٧١): عرض الرقم حسب `numbers.digit_style` في الستايل شيت.

    الافتراضي `latin` (الأرقام العربية الهندية بتطلع في خط العرض كأنها حروف، والمتعددة
    كانت بتتقلب ٤٥ ← ٥٤ بسبب RTL). و`arabic_indic` متاح كخيار، وبيترسم LTR كمان عشان
    الترتيب يفضل صح.
    """
    mode = style
    if mode is None:
        try:
            mode = str(_ss.get("numbers.digit_style", default="latin") or "latin")
        except Exception:  # noqa: BLE001
            mode = "latin"
    txt = str(tok or "")
    if str(mode) == "arabic_indic":
        return txt
    return txt.translate(_AR_DIGITS)


def text_palette(bg_luma: float | None, text_rgb, stroke_w: int, shadow_alpha: int):
    """V4.78 (بند ١٧٠): على الخلفية الفاتحة النص نافي والحد أرفع وبلون الخلفية."""
    if bg_luma is not None and float(bg_luma) >= 0.5:
        return (_ss.hex_to_rgb("#0F141E"), (250, 246, 238, 235), max(2, int(stroke_w) - 2),
                min(int(shadow_alpha), 60))
    return (text_rgb, (0, 0, 0, 240), int(stroke_w), int(shadow_alpha))


def gold_flags(words: list[str], keyword: str) -> list[bool]:
    """V4.78 (بند ١٧٠): كلمة دهبي واحدة بس في الجملة — والرقم أبيض إلا لو هو الكلمة المفتاحية."""
    kw_norm = _clean_token(keyword)
    flags = [_clean_token(w) == kw_norm for w in words]
    if sum(1 for f in flags if f) > 1:
        first = flags.index(True)
        flags = [f and i == first for i, f in enumerate(flags)]
    return flags


def is_number_token(tok: str) -> bool:
    return bool(_NUMBER_RE.fullmatch(_clean_token(tok)))


def number_spans(words: list[str]) -> list[int]:
    return [i for i, w in enumerate(words) if is_number_token(w)]


def _word_gap(font_size: int, style: dict | None = None) -> int:
    """مسافة بين الكلمات — مسافة الخط نفسه بتتقاس صفر مع raqm، فبنشتقها من المقاس."""
    ratio = float(_ss.get("text.word_gap_ratio", style=style, default=0.30) or 0.30)
    return max(6, int(round(font_size * ratio)))


def _wrap(draw, words, font, max_w, rtl=True, gap: int | None = None):
    """تقسيم النص على أسطر بعرض الكادر.

    V5.14 (بند ٣٠٣): الجشع لوحده كان بيسيب **كلمة واحدة** في آخر سطر (وكان بيطلع سطرين
    غير متوازنين في #1437). بعد التقسيم بنعيد الموازنة: ممنوع كلمة مفردة في سطر، ولو السطرين
    الاتنين ممكن نختار التقسيمة الأقرب لتساوي العرض.
    """
    space = gap if gap is not None else text_size(draw, " ", font, rtl=rtl)[0]
    _wcache: dict[int, int] = {}

    def _w(idx: int) -> int:
        if idx not in _wcache:
            _wcache[idx] = text_size(draw, words[idx], font, rtl=rtl)[0]
        return _wcache[idx]

    def _line_w(ids: list[int]) -> int:
        return sum(_w(i) for i in ids) + space * max(0, len(ids) - 1)

    lines, cur, cur_w = [], [], 0
    for idx, w in enumerate(words):
        ww = _w(idx)
        need = ww if not cur else cur_w + space + ww
        if cur and need > max_w:
            lines.append(cur)
            cur, cur_w = [idx], ww
        else:
            cur.append(idx)
            cur_w = need
    if cur:
        lines.append(cur)

    # (١) ممنوع كلمة واحدة في سطر لوحدها — بنسحب كلمة من السطر اللي قبله
    if len(lines) >= 2 and len(lines[-1]) == 1 and len(lines[-2]) >= 2:
        lines[-1].insert(0, lines[-2].pop())

    # (٢) سطرين: اختار التقسيمة الأقرب لتساوي العرض (لو الاتنين جوه العرض المسموح)
    if len(lines) == 2 and len(words) >= 4:
        _best = None
        for _cut in range(2, len(words) - 1):
            _a, _b = list(range(_cut)), list(range(_cut, len(words)))
            _wa, _wb = _line_w(_a), _line_w(_b)
            if _wa > max_w or _wb > max_w:
                continue
            _diff = abs(_wa - _wb)
            if _best is None or _diff < _best[0]:
                _best = (_diff, _a, _b)
        if _best is not None:
            lines = [_best[1], _best[2]]
    return lines


def render_designed_overlay(
    sentence: str,
    output_path: Path,
    *,
    spoken_count: int | None = None,
    style: dict | None = None,
    bg_luma: float | None = None,
    rise_px: float = 0.0,
    label: str = "",
    keyword: str | None = None,
    motion_mode: str | None = None,
    active_index: int | None = None,
) -> Path:
    """PNG شفاف: الجملة كتصميم + الليبل الصغير فوق.

    `spoken_count=None` معناها الوضع `block` (الجملة كلها). غير كده `word_by_word`:
    الكلمات بتظهر بالتدريج مع الصوت، والكلمة الجديدة بتدخل بـfade.
    """
    st = style if style is not None else _ss.load_style(quiet=True)
    mode = str(motion_mode or _ss.get("motion.mode", style=st, default="word_by_word")).lower()
    text_cfg = _ss.get("text", style=st, default={}) or {}
    kw_cfg = _ss.get("keyword", style=st, default={}) or {}
    num_cfg = _ss.get("numbers", style=st, default={}) or {}
    lbl_cfg = _ss.get("label", style=st, default={}) or {}
    safe = _ss.get("safe_area", style=st, default={}) or {}

    ovl = Image.new("RGBA", (REEL_W, REEL_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ovl)

    # الليبل: صغير، دهبي، مطفي — من غير خلفية.
    if label:
        lf = load_font("cairo", int(lbl_cfg.get("font_size", 23)))
        lx = int(safe.get("side_margin", 56))
        ly = int(safe.get("top_y", 235))
        lw, _lh = text_size(draw, label, lf, rtl=True)
        draw_rtl_text(draw, (lx + 2, ly + 8), label, lf, fill=(0, 0, 0, 110), rtl=True)
        draw_rtl_text(draw, (lx, ly + 6), label, lf,
                      fill=(*_ss.hex_to_rgb(lbl_cfg.get("color", "#D4A359")),
                            int(lbl_cfg.get("alpha", 190))), rtl=True,
                      stroke_width=3, stroke_fill=(0, 0, 0, 220))

    words = [w for w in str(sentence or "").split() if w.strip()]
    if not words:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        ovl.save(output_path, "PNG")
        return output_path

    visible = len(words) if (mode == "block" or spoken_count is None) else max(0, int(spoken_count))
    if visible <= 0:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        ovl.save(output_path, "PNG")
        return output_path

    font_size = int(text_cfg.get("font_size", 58))
    base_font = load_font("sans", font_size)
    max_w = int(REEL_W * float(text_cfg.get("width_ratio", 0.66)))
    kw_word = pick_keyword(sentence) if keyword is None else str(keyword)
    kw_norm = _clean_token(kw_word)

    # سطوع الخلفية بيحدد الحد والظل (بند ١٦١) — والستايل بيحط الأساس.
    contrast = subtitle_style_for_luma(bg_luma)
    stroke_w = max(int(text_cfg.get("stroke_width", 5)), int(contrast["stroke_width"]) - 1)
    shadow_alpha = max(int(text_cfg.get("shadow_alpha", 120)), int(contrast["shadow_alpha"]) - 40)

    line_h = int(round(font_size * float(text_cfg.get("line_spacing", 1.2))))
    gap = _word_gap(font_size, style=st)
    lines = _wrap(draw, words[:visible], base_font, max_w, rtl=True, gap=gap)
    block_h = line_h * len(lines)
    bottom = int(text_cfg.get("bottom_y", 1340))
    top_y = max(int(safe.get("top_y", 235)) + 120, bottom - block_h)
    top_y = int(round(top_y - float(rise_px)))

    gold = _ss.hex_to_rgb(kw_cfg.get("color", "#D4A359"))
    num_gold = _ss.hex_to_rgb(num_cfg.get("color", "#D4A359"))
    _base_text = _ss.hex_to_rgb(text_cfg.get("color", "#FFFFFF"))
    # V4.78 (بند ١٧٠): ألوان النص/الحد/الظل من دالة واحدة حسب سطوع الخلفية.
    white, _stroke_col, _stroke_w, _shadow_a = text_palette(
        bg_luma, _base_text,
        max(int(text_cfg.get("stroke_width", 5)), int(contrast["stroke_width"]) - 1),
        max(int(text_cfg.get("shadow_alpha", 120)), int(contrast["shadow_alpha"]) - 40),
    )
    # V4.99 (بند ٢٦٤): كاريوكي حقيقي — الكلمة اللي بتتنطق دلوقتي هي الدهبي، والخط تحتها بيتحرك
    # معاها. قبل كده كانت كلمة مفتاحية واحدة ثابتة الجملة كلها، فالمشاهد شافها «كلمة واحدة مظللة».
    _karaoke = (mode != "block" and active_index is not None
                and 0 <= int(active_index) < len(words))
    if _karaoke:
        _gold_flags = [bool(i == int(active_index)) for i in range(len(words))]
    else:
        _gold_flags = gold_flags(words, kw_word)
    space_w = gap
    side = int(safe.get("side_margin", 56))
    right_edge = REEL_W - side

    kw_font = load_font("sans", int(round(font_size * float(kw_cfg.get("scale", 1.15)))))
    num_font = load_font("sans", int(round(font_size * float(num_cfg.get("scale", 1.8)))))

    cur_y = top_y
    newest = visible - 1
    underlines: list[tuple[int, int, int]] = []
    for line in lines:
        widths = []
        for wi in line:
            w = words[wi]
            _isnum = is_number_token(w)
            f = num_font if _isnum else (kw_font if _gold_flags[wi] else base_font)
            widths.append(text_size(draw, display_digits(w) if _isnum else w, f, rtl=not _isnum)[0])
        row_w = sum(widths) + space_w * max(0, len(line) - 1)
        # السطر بيتوسّط في العرض الآمن، والرسم من اليمين للشمال.
        x = min(right_edge, (REEL_W + row_w) // 2)
        for wi, ww in zip(line, widths):
            w = words[wi]
            is_num = is_number_token(w)
            is_kw = _gold_flags[wi]
            f = num_font if is_num else (kw_font if is_kw else base_font)
            # V4.78 (بند ١٧٠): كلمة دهبي واحدة بس في الجملة — الرقم بيكبر ١.٨×
            # لكنه أبيض إلا لو هو نفسه الكلمة المفتاحية.
            col = num_gold if (_gold_flags[wi] and is_num) else (gold if _gold_flags[wi] else white)
            # fade للكلمة الجديدة في وضع الكلمة بكلمة
            alpha = 255
            # التعتيم للكلمة اللي لسه بتظهر بس — مش لكل جملة ظاهرة كاملة.
            if (mode != "block" and wi == newest and visible < len(words)
                    and int(_ss.get("motion.fade_ms", style=st, default=180)) > 0):
                alpha = 200
            tx = x - ww
            _disp = display_digits(w) if is_num else w
            _rtl = not is_num          # الأرقام بتترسم LTR عشان الترتيب مايتقلبش
            draw_rtl_text(draw, (tx + int(contrast["shadow_dx"]), cur_y + int(contrast["shadow_dy"])),
                          _disp, f, fill=(0, 0, 0, _shadow_a), rtl=_rtl)
            draw_rtl_text(draw, (tx, cur_y), _disp, f, fill=(*col, alpha), rtl=_rtl,
                          stroke_width=_stroke_w, stroke_fill=_stroke_col)
            if is_kw:
                _wh = text_size(draw, w, f, rtl=True)[1]
                # الخط تحت الكلمة المفتاحية و**جوه** صندوق سطرها — مش فوق السطر اللي بعده.
                _uy = min(cur_y + _wh + int(kw_cfg.get("underline_gap_px", 6)),
                          cur_y + line_h - 3)
                underlines.append((tx, _uy, ww))
            x = tx - space_w
        cur_y += line_h

    # خط الكلمة المفتاحية بيترسم في الآخر عشان مايتغطاش بسطر تحته.
    _th = max(1, int(kw_cfg.get("underline_thickness_px", 2)))
    for ux, uy, uw in underlines:
        draw.rectangle([ux, uy, ux + uw, uy + _th], fill=(*gold, 240))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    ovl.save(output_path, "PNG")
    return output_path


def render_background_overlay(output_path: Path, *, style: dict | None = None) -> Path:
    """تعتيم + تدرج navy من تحت لفوق (بلا أي مستطيل للنص)."""
    st = style if style is not None else _ss.load_style(quiet=True)
    cfg = _ss.get("overlay", style=st, default={}) or {}
    navy = _ss.hex_to_rgb(cfg.get("gradient_color", "#0F141E"))
    darken = float(cfg.get("darken_alpha", 0.65))
    bottom_a = float(cfg.get("gradient_bottom_alpha", 0.92))
    top_a = float(cfg.get("gradient_top_alpha", 0.0))
    start_ratio = float(cfg.get("gradient_start_ratio", 0.28))

    img = Image.new("RGBA", (REEL_W, REEL_H), (*navy, int(round(255 * darken))))
    px = img.load()
    start_y = int(REEL_H * start_ratio)
    for y in range(start_y, REEL_H):
        t = (y - start_y) / max(1, (REEL_H - start_y))
        a = top_a + (bottom_a - top_a) * t
        base = darken + (1.0 - darken) * t
        alpha = int(round(255 * max(darken, min(1.0, base))))
        alpha = max(alpha, int(round(255 * a)))
        row_col = (*navy, min(255, alpha))
        for x in range(REEL_W):
            px[x, y] = row_col
    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, "PNG")
    return output_path
