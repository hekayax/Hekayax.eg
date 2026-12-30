"""V4.78 (بند ١٦٢): قارئ ستايل التصميم — `assets/style-sheet.md` هو مصدر كل أرقام الستايل.

الكود ممنوع يحط أرقام ستايل hardcoded: أي مقاس/لون/نسبة بيتقرأ من هنا، ولو الملف ناقص
أو البلوك مش JSON صالح بنستخدم نفس القيم كافتراضيات مع سطر واضح في اللوج.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

STYLE_SHEET_PATH = Path(__file__).resolve().parent.parent / "assets" / "style-sheet.md"

# نفس أرقام الملف — دي الافتراضيات لو الملف مش موجود أو البلوك ناقص.
DEFAULT_STYLE: dict = {
    "version": 1,
    "name": "hekayax-quiet-authority",
    "overlay": {
        "darken_alpha": 0.65,
        "gradient_color": "#0F141E",
        "gradient_bottom_alpha": 0.92,
        "gradient_top_alpha": 0.0,
        "gradient_start_ratio": 0.28,
    },
    "ken_burns": {"zoom_from": 1.0, "zoom_to": 1.06},
    "text": {
        "width_ratio": 0.66,
        "font_size": 58,
        "line_spacing": 1.2,
        "color": "#FFFFFF",
        "bottom_y": 1340,
        "stroke_width": 5,
        "shadow_alpha": 120,
    },
    "keyword": {"color": "#D4A359", "scale": 1.15, "underline_thickness_px": 2, "underline_gap_px": 6},
    "numbers": {"color": "#D4A359", "scale": 1.8},
    "motion": {"mode": "word_by_word", "fade_ms": 180, "rise_px": 20,
               "modes_allowed": ["word_by_word", "block"]},
    "label": {"font_size": 23, "color": "#D4A359", "alpha": 190},
    "safe_area": {"top_y": 235, "bottom_limit_y": 1400, "side_margin": 56},
}

_JSON_BLOCK_RE = re.compile(r"```json\s*(?P<body>\{.*?\})\s*```", re.DOTALL)
_CACHE: dict = {"path": "", "mtime": -1.0, "style": None}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def parse_style_markdown(text: str) -> dict | None:
    """يقرا أول بلوك ```json من الملف ويرجّع dict، أو None لو مش صالح."""
    m = _JSON_BLOCK_RE.search(str(text or ""))
    if not m:
        return None
    try:
        data = json.loads(m.group("body"))
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None


def load_style(path: Path | None = None, *, quiet: bool = False) -> dict:
    p = Path(path) if path else STYLE_SHEET_PATH
    try:
        mtime = p.stat().st_mtime
    except Exception:  # noqa: BLE001
        mtime = -1.0
    if _CACHE["style"] is not None and _CACHE["path"] == str(p) and _CACHE["mtime"] == mtime:
        return _CACHE["style"]
    style = DEFAULT_STYLE
    source = "defaults"
    if mtime >= 0:
        try:
            parsed = parse_style_markdown(p.read_text(encoding="utf-8"))
            if parsed:
                style = _deep_merge(DEFAULT_STYLE, parsed)
                source = "file"
        except Exception:  # noqa: BLE001
            source = "defaults"
    _CACHE.update({"path": str(p), "mtime": mtime, "style": style})
    if not quiet:
        mode = str(get("motion.mode", style=style))
        if source == "file":
            print(f"STYLE_SHEET_LOADED: path={p} mode={mode}", flush=True)
        else:
            print(f"STYLE_SHEET_DEFAULTS_USED: path={p} mode={mode}", flush=True)
    return style


def get(key: str, style: dict | None = None, default=None):
    """قيمة بمفتاح نقطي: get('text.font_size')."""
    cur = style if style is not None else load_style(quiet=True)
    for part in str(key).split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def set_motion_mode(mode: str, style: dict | None = None) -> str:
    """يغيّر وضع الحركة لو من الأوضاع المسموحة، ويرجّع الوضع النهائي."""
    st = style if style is not None else load_style(quiet=True)
    allowed = get("motion.modes_allowed", style=st, default=["word_by_word", "block"]) or []
    m = str(mode or "").strip().lower()
    if m not in [str(a).lower() for a in allowed]:
        print(f"STYLE_MOTION_MODE_REJECTED: {mode!r} — المسموح {allowed}", flush=True)
        return str(get("motion.mode", style=st, default="word_by_word"))
    st.setdefault("motion", {})["mode"] = m
    return m


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    v = str(value or "").strip().lstrip("#")
    if len(v) == 3:
        v = "".join(ch * 2 for ch in v)
    if len(v) != 6:
        return (255, 255, 255)
    try:
        return (int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16))
    except ValueError:
        return (255, 255, 255)
