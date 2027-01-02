"""V4.70: حاجز الكابشن — أي نص بيتنشر لازم يكون كابشن المحتوى، مش نص واجهة البوت.

العيب اللي حصل فعلاً: بوست #47103b95 اتنشر على إنستجرام وكابشنه بيبدأ بـ
«♻️ معاينة جديدة — #47103b95 (الرسالة القديمة مش موجودة في الشات)» وبعده الكابشن الحقيقي.

المسار بالدليل:
  worker.js  ~1478  const liveCaption = cb.message.caption || cb.message.text || ""
  worker.js  ~1490  override_caption: liveCaption.slice(0, 3800)
  workflow   ~470   OVERRIDE_CAPTION: ${{ github.event.client_payload.override_caption }}
  main.py    ~2400  override_caption=env_str("OVERRIDE_CAPTION", "")
  publisher  ~4217  override_clean = override_caption.strip()  ->  caption = override_clean
  telegram_ui (V4.68) resend_package_preview: text = "♻️ معاينة جديدة — #pkg (…)\\n\\n" + caption

فالرسالة اللي بيقراها worker كانت بتحتوي سطر واجهة، والـoverride وصّله للنشر. الطبقة هنا بتشيل
كل سطور واجهة البوت قبل أي نداء نشر، وبترجّع الكابشن الحقيقي لو النص كله واجهة.
"""
from __future__ import annotations

import re

# سطور/عبارات واجهة البوت اللي ممنوع تظهر في أي كابشن منشور.
META_MARKERS = (
    "معاينة جديدة",
    "الرسالة القديمة مش موجودة",
    "النص الكامل محفوظ للنشر",
    "لتعديل الوصف",
    "اعمل Reply",
    "جاري حفظ الحزمة",
    "جاري النشر",
    "جاهزة للمعاينة",
    "جاهز للمعاينة",
    "غلاف الريلز المنفصل",
    "حكاية تُسمع",
    "بطاقة حكمة",
    "حكاية في صورة",
    "ريلز جديد اجتاز بوابة الجودة",
)

# رموز تبدأ بها سطور الواجهة (مش سطور المحتوى).
META_PREFIX_SYMBOLS = ("♻️", "🖼️", "🎬", "🎥", "🎧", "☁️", "💾", "⏳", "🚀", "🗑️", "✏️", "📖", "📝", "🔊", "🎞️", "🔇", "🎚️", "🧭", "⚠️ تنبيه كاريوكي")

# سطر بيبدأ بـ# وكود الحزمة: «#47103b95 (…)» — مش هاشتاج محتوى.
_PKG_LINE_RE = re.compile(r"^#\s*[0-9a-f]{6,12}\b", re.IGNORECASE)
_HASHTAG_RE = re.compile(r"#[\w\u0600-\u06FF]+")


def _is_meta_line(line: str) -> bool:
    raw = (line or "").strip()
    if not raw:
        return False
    if _PKG_LINE_RE.match(raw):
        return True
    if raw.startswith(META_PREFIX_SYMBOLS):
        return True
    # «#fyp #وعي ...» = سطر هاشتاجات محتوى حقيقي، مش واجهة.
    stripped = _HASHTAG_RE.sub("", raw).strip()
    if not stripped and raw.startswith("#"):
        return False
    low = raw.lower()
    return any(marker in low for marker in META_MARKERS)


def sanitize_publish_caption(text: str, fallback: str = "") -> tuple[str, list[str]]:
    """يرجّع (الكابشن النضيف، السطور اللي اتشالت).

    بيمشي على السطور: أي سطر واجهة بيتشال، وأي سطر فاضي زايد في الأول بيتشال.
    لو الناتج فاضي (النص كله واجهة) بيرجع `fallback` لو موجود.
    """
    body = str(text or "")
    removed: list[str] = []
    kept: list[str] = []
    for line in body.split("\n"):
        if _is_meta_line(line):
            removed.append(line.strip())
            continue
        kept.append(line)
    clean = "\n".join(kept).strip()
    # سطور فاصلة زيادة في الأول بعد الحذف
    while clean.startswith("\n"):
        clean = clean.lstrip("\n")
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    if not clean:
        fb = str(fallback or "").strip()
        if fb and fb != body.strip():
            return sanitize_publish_caption(fb)
        return "", removed
    return clean, removed


def starts_with_meta(text: str) -> bool:
    """هل أول سطر في الكابشن سطر واجهة؟"""
    first = str(text or "").strip().split("\n")[0]
    return bool(first) and _is_meta_line(first)


def guard_caption(text: str, fallback: str = "") -> dict:
    """نتيجة كاملة للتسجيل: الكابشن النهائي، اللي اتشال، وهل كان فيه تلوّث."""
    clean, removed = sanitize_publish_caption(text, fallback=fallback)
    return {"caption": clean, "removed": removed, "changed": bool(removed), "starts_with_meta": starts_with_meta(clean)}
