"""V4.78 (بند ١٦٢): `--mode style_preview` — ٣ فريمات PNG من ستايل النص، بلا رندر ريل كامل.

بيعمل تلات صور في مجلد واحد:
  style_preview_dark.png    مشهد غامق
  style_preview_light.png   مشهد فاتح (اختبار التباين)
  style_preview_number.png  مشهد فيه رقم (الرقم بيتكبر كعنصر تصميم)

كل الأرقام من `assets/style-sheet.md` عبر `core.style_sheet` — مفيش رقم ستايل هنا.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image

from core import style_sheet as _ss
from core import text_design as _td
from core.config import REEL_H, REEL_W

DARK_BG = (18, 22, 30)
LIGHT_BG = (245, 240, 230)   # V4.78: أبيض/أيفوري زي طلب صاحب المشروع

# V4.78 (بند ١٦٣): تلات جمل — وقت، مكان، رقم — وكل واحدة ليها رسمة من معناها فوق الخلفية السادة.
SAMPLES = (
    ("style_preview_dark.png", DARK_BG, "الانتظار ليس عيباً إذا كان له موعد واضح تعرفه", 0.22, "حكمة"),
    ("style_preview_light.png", LIGHT_BG, "الشمس تتعامد على أبو سمبل مرتين كل عام", 0.82, "حقائق ومعلومات موثّقة"),
    ("style_preview_number.png", DARK_BG, "فيه ٣ أنواع من الناس والقرار بيفرق بينهم", 0.30, "تاريخ"),
)


def render_previews(out_dir: Path, *, motion_mode: str | None = None, label: str | None = None,
                    illustrations: bool = False, active_index: int | None = None) -> list[Path]:
    # V4.80 (بند ١٨٢): الرسومات مطفية افتراضياً — الخلفية السادة والنص عليها.
    st = _ss.load_style(quiet=True)
    if motion_mode:
        _ss.set_motion_mode(motion_mode, style=st)
    out_dir.mkdir(parents=True, exist_ok=True)
    made: list[Path] = []
    for name, bg, sentence, luma, default_label in SAMPLES:
        base = Image.new("RGBA", (REEL_W, REEL_H), (*bg, 255))
        # V4.78 (بند ١٦٣): الخلفية السادة أساس، وفوقها رسمة من معنى الجملة (لو التوليد نجح).
        _ill = {"ok": False, "reason": "not_requested"}
        if illustrations:
            from core import illustrations as _il
            # المعاينة بتستنى الحد المجاني (صورة كل ٤٥ث) عشان التلاتة يطلعوا برسمة.
            _ill = _il.fetch_illustration(sentence, scene_index=len(made) + 1, max_wait_s=150.0, dark_bg=(luma < 0.5))
            if _ill.get("ok"):
                try:
                    _comp = _il.composite_over_background(Path(_ill["path"]), bg, out_dir / f"_ill_{name}")
                    base = Image.open(_comp).convert("RGBA")
                except Exception as _c_exc:  # noqa: BLE001
                    print(f"ILLUSTRATION_COMPOSITE_FAILED: {name} {type(_c_exc).__name__}", flush=True)
        bg_png = out_dir / f"_bg_{name}"
        _td.render_background_overlay(bg_png, style=st)
        if not _ill.get("ok"):
            base.alpha_composite(Image.open(bg_png).convert("RGBA"))
        txt_png = out_dir / f"_txt_{name}"
        _td.render_designed_overlay(sentence, txt_png, style=st, bg_luma=luma,
                                    label=label if label is not None else default_label,
                                    spoken_count=len(sentence.split()),
                                    active_index=active_index)
        base.alpha_composite(Image.open(txt_png).convert("RGBA"))
        dest = out_dir / name
        base.convert("RGB").save(dest, "PNG")
        made.append(dest)
        print(f"STYLE_PREVIEW_FRAME: {dest} luma={luma:.2f} keyword={_td.pick_keyword(sentence)!r} "
              f"illustration={'ok' if _ill.get('ok') else 'fallback'} "
              f"prompt={_ill.get('prompt', '')[:90]!r}", flush=True)
        for tmp in (bg_png, txt_png):
            try:
                tmp.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
    print(f"STYLE_PREVIEW_OK: frames={len(made)} dir={out_dir}", flush=True)
    return made


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="/downloads/style_preview")
    ap.add_argument("--motion", default="")
    ap.add_argument("--label", default=None)
    ap.add_argument("--no-illustrations", action="store_true")
    # V4.99: معاينة الكاريوكي — فهرس الكلمة اللي بتتنطق دلوقتي.
    ap.add_argument("--active-index", type=int, default=None)
    args = ap.parse_args()
    render_previews(Path(args.out_dir), motion_mode=(args.motion or None), label=args.label,
                    active_index=args.active_index,
                    illustrations=not args.no_illustrations)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
