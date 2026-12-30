"""V4.78 (بند ٨٩): مود المكتبة — تأمين لكل مرحلة على حدة.

كل مرحلة ليها ملفها في `memory/library/`:
    ideas.json    أفكار معتمدة (pillar, title, angle, source_note)
    scripts.json  سكريبتات كاملة معتمدة (title, hook, scenes[narration, narration_tts], hashtags)
    audio.json    فهرس صوت مُسبق التسجيل (مسار الملف + المدة + الصوت)
    clips.json    فهرس كاش مقاطع (مسار + مصدر + آخر استخدام)

التصميم بيستحمل ١٠٠٠+ عنصر لكل مرحلة:
- `index.json` لكل مرحلة بيتقرا لوحده (بيانات خفيفة: id/status/batch_id/used_at/title/angle).
  العنصر الكامل بيتجاب منفصل بـ`get_item`.
- كتابة ذرية (temp + rename) ونسخة احتياطية `.bak` قبل كل كتابة.
- الاعتماد بالدفعات بـ`batch_id`، ومنع التكرار داخل المكتبة نفسها.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path

# V4.78 (بند ٩٤): `items` = مرحلة واحدة بحزمة مضمون كاملة (ريل/كاروسيل/بطاقة/ستوري/بوست
# كلهم بيتشتقوا منها). ideas/scripts فضلوا للتوافق وللمراحل الاختيارية.
LIBRARY_STAGES = ("items", "ideas", "scripts", "audio", "clips")
PRIMARY_STAGE = "items"
_STATUSES = ("approved", "pending", "used", "rejected")

# المراحل اللي لسه فاضية بالتصميم (هيكل بس، المحتوى بيتجهّز بعدين).
_STAGE_INDEX_FIELDS = {
    "items": ("id", "pillar", "title", "angle", "status", "batch_id", "used_at"),
    "ideas": ("id", "pillar", "title", "angle", "status", "batch_id", "used_at"),
    "scripts": ("id", "pillar", "title", "hook", "status", "batch_id", "used_at"),
    "audio": ("id", "path", "duration_s", "voice", "status", "batch_id", "used_at"),
    "clips": ("id", "path", "source", "last_used_at", "status", "batch_id", "used_at"),
}

# طبعة واحدة لكل مرحلة في العملية — `LIBRARY_STAGE_EXHAUSTED` ممنوع يتكرر كل دورة.
_EXHAUSTED_PRINTED: set = set()


def _root() -> Path:
    """مجلد المكتبة — من `config.MEMORY_DIR` عشان الاختبارات تعزله."""
    try:
        from core import config as _cfg
        base = Path(getattr(_cfg, "MEMORY_DIR"))
    except Exception:  # noqa: BLE001
        base = Path("memory")
    return base / "library"


def stage_path(stage: str) -> Path:
    return _root() / f"{stage}.json"


def index_path(stage: str) -> Path:
    return _root() / f"{stage}_index.json"


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _atomic_write(path: Path, data) -> None:
    """كتابة ذرية: ملف مؤقت في نفس المجلد + rename، ونسخة `.bak` قبل الكتابة."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            path.with_suffix(path.suffix + ".bak").write_bytes(path.read_bytes())
        except Exception:  # noqa: BLE001
            pass
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:  # noqa: BLE001
            pass


def _norm(text: str) -> str:
    t = str(text or "").lower()
    t = re.sub(r"[\u064b-\u065f\u0670]", "", t)  # تشكيل
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _similar(a: str, b: str) -> float:
    """تشابه بسيط بلا مكتبات: نسبة تقاطع الكلمات (Jaccard) + احتواء العنوان."""
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return 0.0
    if na == nb or na in nb or nb in na:
        return 1.0
    sa, sb = set(na.split()), set(nb.split())
    return len(sa & sb) / max(1, len(sa | sb))


def load_index(stage: str) -> list:
    """فهرس المرحلة (خفيف). لو مش موجود بيرجع []."""
    data = _read_json(index_path(stage), [])
    return data if isinstance(data, list) else []


def items(stage: str) -> list:
    """العناصر الكاملة للمرحلة — للاستخدام عند التوليد/الاعتماد بس، مش لكل دورة."""
    data = _read_json(stage_path(stage), [])
    return data if isinstance(data, list) else []


def get_item(stage: str, item_id: str):
    for it in items(stage):
        if str(it.get("id")) == str(item_id):
            return it
    return None


def _rebuild_index(stage: str, full: list) -> None:
    fields = _STAGE_INDEX_FIELDS.get(stage, ("id", "status", "batch_id", "used_at"))
    idx = [{k: it.get(k) for k in fields if k in it} for it in full]
    _atomic_write(index_path(stage), idx)


def counts(stage: str) -> dict:
    """عدد المعتمد/المستني/المستخدم/المرفوض — من الفهرس بس (بلا تحميل العناصر)."""
    out = {s: 0 for s in _STATUSES}
    for it in load_index(stage):
        st = str(it.get("status") or "")
        if st in out:
            out[st] += 1
    out["total"] = sum(out.values())
    return out


def last_batch(stage: str) -> str:
    seen = [str(it.get("batch_id") or "") for it in load_index(stage)]
    seen = [b for b in seen if b]
    return seen[-1] if seen else ""


def is_duplicate(stage: str, candidate: dict, threshold: float = 0.6) -> bool:
    """V4.78 (بند ٨٩): منع التكرار جوه المكتبة نفسها — تشابه عنوان/زاوية مع أي عنصر غير مرفوض."""
    cand_title = str(candidate.get("title") or "")
    cand_angle = str(candidate.get("angle") or candidate.get("hook") or "")
    for it in load_index(stage):
        if str(it.get("status") or "") == "rejected":
            continue
        if _similar(cand_title, str(it.get("title") or "")) >= threshold:
            return True
        if cand_angle and _similar(cand_angle, str(it.get("angle") or it.get("hook") or "")) >= threshold:
            return True
    return False


def add_items(stage: str, new_items: list, batch_id: str = "") -> dict:
    """إضافة دفعة للمكتبة: بترفض المتشابه، وبتكتب ذرياً + فهرس. بيرجّع إحصائية الدفعة."""
    full = items(stage)
    by_id = {str(it.get("id")): it for it in full}
    added, skipped = 0, 0
    for raw in new_items or []:
        it = dict(raw)
        it["id"] = str(it.get("id") or f"{stage}-{int(time.time() * 1000)}-{added}")
        it.setdefault("status", "pending")
        if str(it.get("status")) not in _STATUSES:
            it["status"] = "pending"
        it["batch_id"] = str(batch_id or it.get("batch_id") or "")
        it.setdefault("used_at", None)
        if it["id"] in by_id or is_duplicate(stage, it):
            skipped += 1
            continue
        full.append(it)
        by_id[it["id"]] = it
        added += 1
    if added:
        _atomic_write(stage_path(stage), full)
        _rebuild_index(stage, full)
    return {"added": added, "skipped": skipped, "total": len(full)}


def approve_batch(stage: str, batch_id: str) -> int:
    """اعتماد كل عناصر دفعة واحدة (pending ⇒ approved)."""
    full = items(stage)
    n = 0
    for it in full:
        if str(it.get("batch_id") or "") == str(batch_id) and str(it.get("status")) == "pending":
            it["status"] = "approved"
            n += 1
    if n:
        _atomic_write(stage_path(stage), full)
        _rebuild_index(stage, full)
    return n


def reject_item(stage: str, item_id: str) -> bool:
    full = items(stage)
    for it in full:
        if str(it.get("id")) == str(item_id):
            it["status"] = "rejected"
            _atomic_write(stage_path(stage), full)
            _rebuild_index(stage, full)
            return True
    return False


def _mark_used(stage: str, item_id: str) -> None:
    full = items(stage)
    for it in full:
        if str(it.get("id")) == str(item_id):
            it["status"] = "used"
            it["used_at"] = int(time.time())
            _atomic_write(stage_path(stage), full)
            _rebuild_index(stage, full)
            return


def take_approved(stage: str):
    """أقدم عنصر approved وغير مستخدم ⇒ يترجع ويتسجّل used. مفيش ⇒ None."""
    full = items(stage)
    for it in full:
        if str(it.get("status")) == "approved" and not it.get("used_at"):
            _taken_id = str(it.get("id"))
            _mark_used(stage, _taken_id)
            # العدّ من قراءة جديدة بعد التسجيل — العنصر المأخوذ بقى used
            remaining = sum(1 for x in items(stage)
                            if str(x.get("status")) == "approved" and not x.get("used_at")
                            and str(x.get("id")) != _taken_id)
            return {"item": it, "remaining": remaining}
    return None


def first_pending(stage: str):
    for it in items(stage):
        if str(it.get("status")) == "pending":
            return it
    return None


def stage_fallback(stage: str, aliases: tuple = ()):
    """سقوط مرحلة: عنصر معتمد جاهز، وإلا معاينة pending، وإلا إعلان النفاد مرة واحدة.

    بيرجّع dict فيه `mode`: approved | pending | exhausted، و`item` لو فيه.
    """
    got = take_approved(stage)
    if not got:
        for _alt in aliases:
            got = take_approved(_alt)
            if got:
                stage = _alt
                break
    if got:
        print(f"LIBRARY_STAGE_FALLBACK: stage={stage} item={got['item'].get('id')} "
              f"remaining={got['remaining']}", flush=True)
        return {"mode": "approved", "item": got["item"], "remaining": got["remaining"]}
    # V4.78 (بند ٩٤): المعاينة كمان بتلف على المراحل البديلة قبل إعلان النفاد.
    pend = first_pending(stage)
    for _alt in aliases:
        if pend is not None:
            break
        pend = first_pending(_alt)
        if pend is not None:
            stage = _alt
    if pend is not None:
        print(f"LIBRARY_APPROVAL_REQUESTED: stage={stage} item={pend.get('id')} "
              f"batch={pend.get('batch_id') or '-'}", flush=True)
        return {"mode": "pending", "item": pend, "remaining": 0}
    if stage not in _EXHAUSTED_PRINTED:
        _EXHAUSTED_PRINTED.add(stage)
        print(f"LIBRARY_STAGE_EXHAUSTED: stage={stage} count=0", flush=True)
    return {"mode": "exhausted", "item": None, "remaining": 0}


# ==================== اشتقاق الفورمات (صفر AI) ====================
LIBRARY_FORMATS = ("reel", "carousel", "card", "story", "post")


def _scenes_text(item: dict) -> list:
    out = []
    for sc in item.get("scenes") or []:
        out.append(str(sc.get("narration") if isinstance(sc, dict) else sc).strip())
    return [x for x in out if x]


def _body_paragraphs(item: dict) -> list:
    body = item.get("body")
    if isinstance(body, str):
        return [p.strip() for p in body.split("\n") if p.strip()]
    return [str(p).strip() for p in (body or []) if str(p).strip()]


def derive_format(item: dict, fmt: str) -> dict:
    """V4.78 (بند ٩٤): نص كل فورمة من نفس عنصر المكتبة بقوالب محلية — مفيش أي نداء AI.

    reel ⇒ scenes · carousel ⇒ title + body مقسّمة + closing_question · card ⇒ title + جملة
    · story ⇒ title + جملة · post ⇒ title + body + closing_question
    """
    fmt = str(fmt or "").strip().lower()
    title = str(item.get("title") or "").strip()
    body = _body_paragraphs(item)
    scenes = _scenes_text(item)
    closing = str(item.get("closing_question") or "").strip()
    hashtags = [str(h) for h in (item.get("hashtags") or [])]
    if fmt == "reel":
        text = " ".join(scenes)
        parts = {"scenes": scenes}
    elif fmt == "carousel":
        slides = ([title] if title else []) + body
        if closing:
            slides.append(closing)
        text = " ".join(slides)
        parts = {"slides": slides}
    elif fmt == "card":
        sentence = body[0] if body else (scenes[0] if scenes else "")
        text = f"{title} — {sentence}".strip(" —") if sentence else title
        parts = {"headline": title, "line": sentence}
    elif fmt == "story":
        sentence = body[0] if body else (scenes[0] if scenes else "")
        text = f"{title}\n{sentence}".strip()
        parts = {"headline": title, "line": sentence}
    elif fmt == "post":
        text = "\n\n".join([x for x in ([title] + body + ([closing] if closing else [])) if x])
        parts = {"title": title, "body": body, "closing_question": closing}
    else:
        raise ValueError(f"فورمة مش معروفة: {fmt}")
    if hashtags and fmt in ("post", "carousel"):
        text = text + "\n\n" + " ".join(hashtags)
    parts.update({"format": fmt, "text": text, "chars": len(text)})
    print(f"LIBRARY_FORMAT_DERIVED: item={item.get('id')} format={fmt} chars={len(text)}", flush=True)
    return parts


def reset_for_tests() -> None:
    _EXHAUSTED_PRINTED.clear()


def ensure_layout() -> None:
    """ينشئ ملفات المراحل الأربعة (فاضية) لو مش موجودة."""
    for stage in LIBRARY_STAGES:
        if not stage_path(stage).exists():
            _atomic_write(stage_path(stage), [])
        if not index_path(stage).exists():
            _atomic_write(index_path(stage), [])
