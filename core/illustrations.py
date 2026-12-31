"""V4.78 (بند ١٦٣): رسمة لكل مشهد/بطاقة من **معنى** جملتها — Pollinations (مجاني بلا مفتاح).

الخلفية السادة (كحلي/أبيض) هي الأساس، والرسمة بتتحط فوقها. لو التوليد فشل أو الحد المجاني
وقفنا، بنرجع للخلفية السادة بس وبنطبع `ILLUSTRATION_FALLBACK` — الحزمة مابتقفش أبداً.

Pollinations بيسمح بصورة واحدة كل ٤٥ ثانية لكل شبكة (بلا مفتاح)، فالكاش بالـhash ضروري،
وفيه ميزانية وقت لكل حزمة عشان الرندر مايتأخرش.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core import style_sheet as _ss
from core.stock_keywords import english_keywords

POLLINATIONS_URL = "https://image.pollinations.ai/prompt/{prompt}"
DEFAULT_CFG = {
    "enabled": True,
    "model": "flux",
    "width": 1080,
    "height": 1920,
    "nologo": True,
    "style_prefix": "simple flat illustration",
    "style_suffix": ("minimal line art, navy #0F141E and ivory #F5F0E6 and gold #D4A359 palette, "
                     "no text, no letters, centered, vertical 9:16"),
    "min_gap_s": 45.0,
    "max_wait_s": 60.0,
    "max_package_budget_s": 210.0,
    "cache_dir": "memory/illustrations",
    "timeout_s": 90.0,
    # V4.78 (بند ١٦٨): المكتبة المرسومة بالكود هي المسار الأساسي (فورية، بلا شبكة، بلا حدود).
    "library_first": True,
    "allow_pollinations": False,
}

_STATE: dict = {"last_call_at": 0.0, "spent_s": 0.0}


def cfg() -> dict:
    st = _ss.load_style(quiet=True)
    user = _ss.get("illustration", style=st, default={}) or {}
    out = dict(DEFAULT_CFG)
    out.update({k: v for k, v in user.items() if v is not None})
    return out


def reset_for_tests() -> None:
    _STATE["last_call_at"] = 0.0
    _STATE["spent_s"] = 0.0


def illustration_prompt(sentence: str, *, extra: str = "") -> str:
    """برومبت الرسمة من معنى الجملة — نفس مفاهيم `scene_query_from_narration` بس أوضح."""
    c = cfg()
    concepts = english_keywords(sentence, limit=4)
    core = ", ".join(concepts) if concepts else "abstract idea, calm scene"
    if extra:
        core = f"{core}, {extra}"
    return f"{c['style_prefix']}, {core}, {c['style_suffix']}".strip(", ")


def prompt_hash(prompt: str) -> str:
    return hashlib.sha256(str(prompt or "").encode("utf-8")).hexdigest()[:24]


def _cache_dir() -> Path:
    from core.config import MEMORY_DIR
    d = Path(cfg().get("cache_dir") or "memory/illustrations")
    if not d.is_absolute():
        d = Path(MEMORY_DIR) / d.name
    return d


def cached_path(prompt: str) -> Path | None:
    p = _cache_dir() / f"{prompt_hash(prompt)}.png"
    return p if p.exists() and p.stat().st_size > 1000 else None


def _url_for(prompt: str) -> str:
    c = cfg()
    q = urllib.parse.urlencode({
        "width": int(c["width"]), "height": int(c["height"]),
        "nologo": "true" if c["nologo"] else "false", "model": str(c["model"]),
    })
    return POLLINATIONS_URL.format(prompt=urllib.parse.quote(str(prompt), safe="")) + "?" + q


def _retry_after_s(body: str) -> float | None:
    m = re.search(r"Retry after\s+(\d+)\s*s", str(body or ""), re.IGNORECASE)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+)\s*seconds", str(body or ""), re.IGNORECASE)
    return float(m.group(1)) if m else None


def fetch_illustration(sentence: str, *, scene_index: int = 1, extra: str = "",
                       allow_wait: bool = True, max_wait_s: float | None = None,
                       dark_bg: bool = True) -> dict:
    """بيرجّع {ok, path, prompt, url, source, reason}.

    الكاش أولاً (بلا نداء)، وبعدها Pollinations مع احترام فاصل الـ٤٥ ثانية وميزانية الحزمة.
    """
    if not illustration_enabled():
        print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason=illustrations_disabled", flush=True)
        return {"ok": False, "path": None, "prompt": "", "url": "", "source": "disabled",
                "reason": "illustrations_disabled"}
    c = cfg()
    if max_wait_s is not None:
        c = dict(c, max_wait_s=float(max_wait_s))
    prompt = illustration_prompt(sentence, extra=extra)
    info = {"ok": False, "path": None, "prompt": prompt, "url": _url_for(prompt),
            "source": "pollinations", "reason": ""}
    if not c.get("enabled", True):
        info["reason"] = "disabled"
        print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason=disabled", flush=True)
        return info

    # V4.78 (بند ١٦٨): المكتبة المرسومة بالكود الأول — فورية وبلا شبكة وبلا حروف.
    if c.get("library_first", True):
        try:
            from core import illustration_library as _lib
            concept = _lib.concept_for(sentence, keywords=None)
            dest = _cache_dir() / f"lib_{'dark' if dark_bg else 'light'}_{concept}.png"
            if not dest.exists():
                _lib.render_concept(concept, dest, dark_bg=dark_bg)
            info.update({"ok": True, "path": str(dest), "source": "library", "concept": concept})
            print(f"ILLUSTRATION_LIBRARY: scene={scene_index} concept={concept}", flush=True)
            return info
        except Exception as exc:  # noqa: BLE001
            info["reason"] = f"library_error({type(exc).__name__})"
            print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
            return info

    if not c.get("allow_pollinations", False):
        info["reason"] = "pollinations_disabled"
        print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
        return info

    hit = cached_path(prompt)
    if hit:
        info.update({"ok": True, "path": str(hit), "source": "cache"})
        print(f"ILLUSTRATION_CACHE_HIT: scene={scene_index} hash={prompt_hash(prompt)}", flush=True)
        return info

    budget = float(c.get("max_package_budget_s", 210.0))
    if _STATE["spent_s"] >= budget:
        info["reason"] = f"package_budget_exhausted({_STATE['spent_s']:.0f}s>={budget:.0f}s)"
        print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
        return info

    gap = float(c.get("min_gap_s", 45.0))
    waited = 0.0
    for attempt in (1, 2):
        since = time.monotonic() - float(_STATE["last_call_at"] or 0.0)
        if since < gap:
            need = gap - since
            if not allow_wait or waited + need > float(c.get("max_wait_s", 60.0)):
                info["reason"] = f"free_limit_gap({need:.0f}s)"
                print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
                return info
            time.sleep(need)
            waited += need
        _STATE["last_call_at"] = time.monotonic()
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(info["url"], headers={"User-Agent": "HekayaX-Illustration/1.0"})
            with urllib.request.urlopen(req, timeout=float(c.get("timeout_s", 90.0))) as resp:
                ctype = str(resp.headers.get("Content-Type") or "")
                body = resp.read()
            _STATE["spent_s"] += time.monotonic() - t0
            if "image" not in ctype.lower() or len(body) < 1000:
                reason = "non_image_response"
                try:
                    reason = f"http_body: {json.loads(body.decode('utf-8', 'ignore')).get('error', {}).get('code', '')}"
                except Exception:  # noqa: BLE001
                    pass
                if attempt == 1 and _retry_after_s(body.decode("utf-8", "ignore")):
                    wait2 = min(float(c.get("max_wait_s", 60.0)), (_retry_after_s(body.decode("utf-8", "ignore")) or 0) + 1)
                    time.sleep(max(1.0, wait2))
                    continue
                info["reason"] = reason
                print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
                return info
            dest = _cache_dir() / f"{prompt_hash(prompt)}.png"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
            # V4.78 (بند ١٦٨): فلتر الحروف/الـblur قبل قبول أي صورة مولّدة.
            _reject = reject_generated_image(dest)
            if _reject:
                try:
                    dest.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
                info["reason"] = f"rejected({_reject})"
                print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
                return info
            info.update({"ok": True, "path": str(dest)})
            print(f"ILLUSTRATION_OK: scene={scene_index} bytes={len(body)} hash={prompt_hash(prompt)}",
                  flush=True)
            return info
        except urllib.error.HTTPError as exc:  # 402 = حد الصور المجاني لكل شبكة
            _STATE["spent_s"] += time.monotonic() - t0
            body_txt = ""
            try:
                body_txt = exc.read().decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                body_txt = ""
            _wait = _retry_after_s(body_txt)
            if attempt == 1 and exc.code == 402 and _wait is not None:
                _sleep_for = min(float(c.get("max_wait_s", 60.0)), max(1.0, _wait + 1.0))
                print(f"ILLUSTRATION_RATE_LIMITED: scene={scene_index} retry_after={_wait:.0f}s "
                      f"waiting={_sleep_for:.0f}s", flush=True)
                time.sleep(_sleep_for)
                waited += _sleep_for
                continue
            info["reason"] = f"http_{exc.code}" + (f"_retry_after_{_wait:.0f}s" if _wait else "")
            print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
            return info
        except Exception as exc:  # noqa: BLE001
            _STATE["spent_s"] += time.monotonic() - t0
            info["reason"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            print(f"ILLUSTRATION_FALLBACK: scene={scene_index} reason={info['reason']}", flush=True)
            return info
    return info


def _ink_and_edges(im) -> tuple[float, int, int]:
    """كثافة الحبر ونسبة حواف أفقية — تقدير بسيط من غير OCR."""
    from PIL import ImageFilter
    g = im.convert("L")
    edges = g.filter(ImageFilter.FIND_EDGES)
    px = list(edges.getdata())
    strong = sum(1 for v in px if v > 60)
    return strong / float(max(1, len(px))), strong, len(px)


def reject_generated_image(path) -> str:
    """V4.78 (بند ١٦٨): فلتر أي صورة مولّدة قبل قبولها: حروف أو blur زايد = رفض.

    الكشف تقريبي (بلا OCR): بنقيس حِدّة الحواف (blur) وبنعدّ شرائح أفقية ضيقة عالية الحواف
    متكرّرة (علامة سطور نص). مش مثالي، بس بيمنع الحالات اللي شوفناها فعلاً.
    """
    from PIL import Image
    try:
        with Image.open(path) as im:
            im = im.convert("L")
            w, h = im.size
            density, strong, total = _ink_and_edges(im)
            if density < 0.0012:
                return f"blurred(edge_density={density:.4f})"
            # شرائح النص: صفوف فيها حواف قوية متجاورة على ارتفاع صغير ومتكرّرة
            bands = 0
            y = 0
            while y < h:
                row = im.crop((0, y, w, min(h, y + 4)))
                d_row, strong_row, total_row = _ink_and_edges(row)
                if d_row > 0.10:
                    bands += 1
                    y += 6
                    continue
                y += 6
            if bands >= 3:
                return f"letters_like_bands({bands})"
    except Exception as exc:  # noqa: BLE001
        return f"unreadable({type(exc).__name__})"
    return ""


def composite_over_background(illustration: Path, background_rgb: tuple[int, int, int],
                              out_path: Path, *, size: tuple[int, int] | None = None) -> Path:
    """الرسمة فوق الخلفية السادة (مش بدلها) — والخلفية بتفضل حوالين الرسمة."""
    from PIL import Image
    from core.config import REEL_H, REEL_W
    w, h = size or (REEL_W, REEL_H)
    base = Image.new("RGB", (w, h), tuple(background_rgb))
    with Image.open(illustration) as im:
        art = im.convert("RGBA")
        # V4.78 (بند ١٦٧): كادر الرسمة جوه الخلفية — الخلفية السادة تفضل باينة حوالينها،
        # وبالحد الأدنى بنشيل شريط التوقيع اللي بيتولد في آخر الصورة.
        cw, ch = art.width, art.height
        crop = art.crop((0, int(ch * 0.035), cw, int(ch * 0.93)))
        box_w, box_h = int(w * 0.66), int(h * 0.42)
        scale = min(box_w / crop.width, box_h / crop.height)
        new = (max(1, int(crop.width * scale)), max(1, int(crop.height * scale)))
        crop = crop.resize(new, Image.LANCZOS)
        top = int(h * 0.20) + (box_h - new[1]) // 2
        base.paste(crop, ((w - new[0]) // 2, max(0, top)), crop)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    base.save(out_path, "PNG")
    return out_path


def illustration_enabled() -> bool:
    """V4.80 (بند ١٨٢): الرسومات مطفية افتراضياً — الخلفية السادة هي الأساس.

    بترجع True بس لو الفلاج العام شغال (`ILLUSTRATIONS_ENABLED=1`) ومفيش تعطيل صريح.
    """
    try:
        from core import config as _cfg
        if not bool(getattr(_cfg, "ILLUSTRATIONS_ENABLED", False)):
            return False
    except Exception:  # noqa: BLE001
        return False
    if os.environ.get("HEKAYAX_NO_ILLUSTRATION", "") == "1":
        return False
    return bool(cfg().get("enabled", True))
