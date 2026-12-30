"""V4.78 (بند ١٦٨): مكتبة رسمات بالكود — خط بسيط، بلا حروف، بلا شبكة.

كل مشهد بيختار رسمة من **معنى** جملته عن طريق نفس استخراج الكلمات المفتاحية اللي في
`core/stock_keywords.py`. الرسمات بتترسم بـPillow على نفس بالِت البراند (نافي #0F141E،
أيفوري #F5F0E6، دهبي #D4A359) وبترجع فوراً — فمشهد بـ٧ رسمات مابقاش مشكلة.

Pollinations فضل مسار احتياطي اختياري بس (لو الرسمة مش موجودة)، وبيتفلتر قبل القبول:
أي صورة فيها حروف أو blur زايد بترفض ونرجع للخلفية السادة.
"""
from __future__ import annotations

import math
from pathlib import Path

NAVY = (15, 20, 30)
IVORY = (245, 240, 230)
GOLD = (212, 163, 89)
LINE = 12          # سماكة الخط الأساسي (على كانفس ٢× ثم بنصغّر)
PRIMARY = NAVY     # لون الخط الأساسي — بيتغيّر حسب خلفية المشهد (كحلي -> أيفوري)

# الكلمة المفتاحية العربية -> مفهوم الرسمة. الترتيب مهم: الأخص الأول.
CONCEPT_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("warning", ("خطر", "تحذير", "احترس", "فخ", "غلط", "خطأ", "مشكلة", "تهديد")),
    ("time_passed", ("مضى", "مضت", "فات", "فاتت", "انقضى", "مرّت", "مرت", "سنين", "سنوات",
                     "عقود", "راح", "اللي فات", "عدّى")),
    ("count", ("أنواع", "نوع", "عدة", "مجموعة", "عدد", "كم", "ثلاث", "أربع", "خمس", "ست")),
    ("compare2", ("مقارنة بين", "الاتنين", "الاثنين", "أفضل من", "أقل من", "أكتر من",
                  "أكثر من", "الفرق بين", "مين فيهم")),
    ("sun", ("شمس", "ضوء", "نهار", "فجر", "غروب", "صيف", "حرارة", "أبو سمبل", "تعامد", "ظل")),
    ("clock", ("وقت", "ساعة", "دقيقة", "ثانية", "لحظة", "عمر", "توقيت", "ينتظر", "انتظار",
               "يوم", "يوما", "أيام", "شهر", "شهور", "عام", "أعوام", "سنة")),
    ("wisdom", ("حكمة", "مصباح", "عبرة", "درس", "مثل", "تجربة حياتية", "نصيحة")),
    ("science", ("تجربة", "مختبر", "معمل", "كيمياء", "فيزياء", "قياس دقيق", "فرضية")),
    ("communication", ("كلام", "حوار", "اتصال", "رسالة", "صوت", "تواصل", "حديث", "سمع", "قال")),
    ("travel", ("سفر", "مطار", "طيارة", "حقيبة", "مسافر", "غربة", "هجرة", "تذكرة")),
    ("building", ("بناء", "مبنى", "برج", "أساس", "هرم", "معبد", "عمارة", "أعمدة")),
    ("nature", ("جبل", "بحر", "نهر", "صحراء", "غابة", "مطر", "رياح", "طبيعة", "موج")),
    ("question", ("سؤال", "ليه", "إزاي", "هل", "ماذا", "لماذا", "حيرة", "اختيار", "قرار")),
    ("map", ("مكان", "خريطة", "مدينة", "بلد", "رحلة", "حدود", "موقع", "وصل")),
    ("scale", ("ميزان", "توازن", "قوة", "أثقل", "أخف", "وزن", "نسبة")),
    ("book", ("كتاب", "علم", "دراسة", "بحث", "قراءة", "معرفة", "معلومة", "مصدر", "مرجع", "تاريخ")),
    ("human", ("إنسان", "ناس", "شخص", "قلب", "مشاعر", "خوف", "حب", "حياة", "أنا", "نفس")),
    ("money", ("فلوس", "مال", "سعر", "توفير", "استثمار", "راتب", "دين", "اقتصاد", "قيمة", "تكلفة")),
    ("road", ("مسار", "هدف", "بداية", "نهاية", "خطوة", "مستقبل", "تغيير", "يمشي", "طريق")),
    ("number", ("رقم", "أرقام")),
    ("moon", ("ليل", "نوم", "حلم", "قمر", "ظلام", "سكون", "نجوم")),
    ("plant", ("بذرة", "زرع", "نمو", "شجرة", "ثمرة", "سناجب", "نشر")),
]
DEFAULT_CONCEPT = "spark"

CONCEPTS: tuple[str, ...] = tuple([c for c, _ in CONCEPT_KEYWORDS] + [DEFAULT_CONCEPT])

SCALE = 2          # الرسم على الضعف ثم تصغير (نعومة الحواف)
SIZE = 900


def concept_for(sentence: str, *, keywords: list[str] | None = None) -> str:
    """مفهوم الرسمة من معنى الجملة — بالكلمات المفتاحية العربية، وأولوية للأخص."""
    text = str(sentence or "")
    if keywords:
        text = f"{text} " + " ".join(str(k) for k in keywords)
    words_in_text = [w.strip("،,.؟!:؛\u064B-\u0652") for w in text.split()]
    joined = " " + " ".join(words_in_text) + " "
    for concept, words in CONCEPT_KEYWORDS:
        for w in words:
            if not w:
                continue
            if len(w) <= 3:          # كلمة قصيرة: كلمة كاملة (مرت ≠ مرتين) أو مع «ال»
                if f" {w} " in joined or f" ال{w} " in joined:
                    return concept
            elif w in text:
                return concept
    return DEFAULT_CONCEPT


def set_palette(*, dark_bg: bool) -> None:
    """على الخلفية الكحلية الخطوط لازم تبقى أيفوري، وعلى الفاتحة نافي — الدهبي ثابت."""
    global PRIMARY
    PRIMARY = IVORY if dark_bg else NAVY


def _canvas():
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (SIZE * SCALE, SIZE * SCALE), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def _s(v: float) -> int:
    return int(round(v * SCALE))


def _finish(img, out_path: Path):
    from PIL import Image
    img = img.resize((SIZE, SIZE), Image.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")
    return out_path


def _draw_clock(d) -> None:
    cx = cy = 450
    r = 300
    d.ellipse([_s(cx - r), _s(cy - r), _s(cx + r), _s(cy + r)], outline=PRIMARY, width=_s(LINE))
    for i in range(12):
        a = math.radians(i * 30)
        x1, y1 = cx + math.sin(a) * (r - 34), cy - math.cos(a) * (r - 34)
        x2, y2 = cx + math.sin(a) * (r - 12), cy - math.cos(a) * (r - 12)
        d.line([_s(x1), _s(y1), _s(x2), _s(y2)], fill=PRIMARY, width=_s(LINE // 2))
    d.line([_s(cx), _s(cy), _s(cx + 150), _s(cy - 90)], fill=GOLD, width=_s(LINE + 4))
    d.line([_s(cx), _s(cy), _s(cx), _s(cy - 210)], fill=PRIMARY, width=_s(LINE + 2))
    d.ellipse([_s(cx - 18), _s(cy - 18), _s(cx + 18), _s(cy + 18)], fill=GOLD)


def _draw_map(d) -> None:
    d.rounded_rectangle([_s(120), _s(150), _s(780), _s(750)], radius=_s(60), outline=PRIMARY, width=_s(LINE))
    pts = [(190, 640), (300, 470), (450, 520), (600, 330), (700, 400)]
    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        steps = 14
        for k in range(steps):
            if k % 2:
                continue
            t1, t2 = k / steps, (k + 1) / steps
            d.line([_s(x1 + (x2 - x1) * t1), _s(y1 + (y2 - y1) * t1),
                    _s(x1 + (x2 - x1) * t2), _s(y1 + (y2 - y1) * t2)], fill=GOLD, width=_s(8))
    px, py = pts[-1]
    d.ellipse([_s(px - 46), _s(py - 96), _s(px + 46), _s(py - 4)], outline=PRIMARY, width=_s(LINE))
    d.polygon([(_s(px - 40), _s(py - 30)), (_s(px + 40), _s(py - 30)), (_s(px), _s(py + 40))],
              fill=PRIMARY)
    d.ellipse([_s(px - 16), _s(py - 66), _s(px + 16), _s(py - 34)], fill=GOLD)


def _draw_scale(d) -> None:
    d.line([_s(450), _s(230), _s(450), _s(690)], fill=PRIMARY, width=_s(LINE))
    d.line([_s(300), _s(700), _s(600), _s(700)], fill=PRIMARY, width=_s(LINE))
    d.line([_s(200), _s(300), _s(700), _s(300)], fill=PRIMARY, width=_s(LINE))
    d.ellipse([_s(430), _s(280), _s(470), _s(320)], fill=GOLD)
    for x in (240, 660):
        d.line([_s(x), _s(300), _s(x - 70), _s(450)], fill=PRIMARY, width=_s(8))
        d.line([_s(x), _s(300), _s(x + 70), _s(450)], fill=PRIMARY, width=_s(8))
        d.arc([_s(x - 90), _s(420), _s(x + 90), _s(560)], start=0, end=180, fill=GOLD, width=_s(LINE))


def _draw_sun(d) -> None:
    cx, cy, r = 450, 330, 130
    horizon = 700
    d.ellipse([_s(cx - r), _s(cy - r), _s(cx + r), _s(cy + r)], outline=GOLD, width=_s(LINE + 4))
    for i in range(12):
        a = math.radians(i * 30)
        x1, y1 = cx + math.sin(a) * (r + 30), cy - math.cos(a) * (r + 30)
        x2, y2 = cx + math.sin(a) * (r + 95), cy - math.cos(a) * (r + 95)
        if y2 > horizon - 24:      # مفيش شعاع بيعدّي الأفق
            continue
        d.line([_s(x1), _s(y1), _s(x2), _s(y2)], fill=PRIMARY, width=_s(LINE // 2))
    d.line([_s(110), _s(horizon), _s(790), _s(horizon)], fill=PRIMARY, width=_s(LINE))
    d.arc([_s(210), _s(horizon - 30), _s(690), _s(horizon + 230)], start=180, end=360,
          fill=PRIMARY, width=_s(LINE))


def _draw_book(d) -> None:
    d.line([_s(450), _s(260), _s(450), _s(680)], fill=PRIMARY, width=_s(LINE))
    d.polygon([(_s(450), _s(280)), (_s(170), _s(330)), (_s(170), _s(650)), (_s(450), _s(620))],
              outline=PRIMARY, width=_s(LINE))
    d.polygon([(_s(450), _s(280)), (_s(730), _s(330)), (_s(730), _s(650)), (_s(450), _s(620))],
              outline=PRIMARY, width=_s(LINE))
    for k in range(4):
        y = 400 + k * 55
        d.line([_s(210), _s(y), _s(410), _s(y - 10)], fill=GOLD, width=_s(6))
        d.line([_s(490), _s(y - 10), _s(690), _s(y)], fill=GOLD, width=_s(6))


def _draw_human(d) -> None:
    d.ellipse([_s(340), _s(180), _s(560), _s(400)], outline=PRIMARY, width=_s(LINE))
    d.arc([_s(210), _s(380), _s(690), _s(900)], start=180, end=360, fill=PRIMARY, width=_s(LINE))
    d.ellipse([_s(420), _s(255), _s(480), _s(315)], fill=GOLD)


def _draw_money(d) -> None:
    for k in range(3):
        y = 620 - k * 90
        d.rounded_rectangle([_s(240), _s(y - 60), _s(660), _s(y)], radius=_s(18), outline=PRIMARY, width=_s(LINE))
    cx, cy, r = 450, 330, 130
    d.ellipse([_s(cx - r), _s(cy - r), _s(cx + r), _s(cy + r)], outline=GOLD, width=_s(LINE + 4))
    d.line([_s(cx), _s(cy - 70), _s(cx), _s(cy + 70)], fill=GOLD, width=_s(LINE))


def _draw_question(d) -> None:
    d.rounded_rectangle([_s(170), _s(200), _s(730), _s(560)], radius=_s(90), outline=PRIMARY, width=_s(LINE))
    d.polygon([(_s(380), _s(555)), (_s(470), _s(555)), (_s(400), _s(680))], fill=PRIMARY)
    for k in range(3):
        cx = 330 + k * 120
        d.ellipse([_s(cx - 26), _s(355), _s(cx + 26), _s(407)], fill=GOLD)


def _draw_road(d) -> None:
    d.line([_s(120), _s(760), _s(780), _s(760)], fill=PRIMARY, width=_s(LINE))
    d.line([_s(430), _s(300), _s(200), _s(760)], fill=PRIMARY, width=_s(LINE))
    d.line([_s(470), _s(300), _s(700), _s(760)], fill=PRIMARY, width=_s(LINE))
    for k in range(5):
        t = k / 5.0
        y1 = 760 - t * 420
        y2 = 760 - (t + 0.08) * 420
        x1 = 450 + (t - 0.5) * 40
        d.line([_s(x1), _s(y1), _s(450 + ((t + 0.08) - 0.5) * 40), _s(y2)], fill=GOLD, width=_s(10))
    d.ellipse([_s(390), _s(220), _s(510), _s(340)], outline=GOLD, width=_s(LINE))


def _draw_number(d) -> None:
    for k, h in enumerate((140, 240, 340, 440)):
        x = 220 + k * 130
        d.rounded_rectangle([_s(x), _s(700 - h), _s(x + 90), _s(700)], radius=_s(12),
                            outline=PRIMARY, width=_s(LINE))
        if k == 3:
            d.rounded_rectangle([_s(x), _s(700 - h), _s(x + 90), _s(700)], radius=_s(12), fill=GOLD)
    d.line([_s(180), _s(720), _s(720), _s(720)], fill=PRIMARY, width=_s(LINE))


def _draw_moon(d) -> None:
    d.ellipse([_s(250), _s(180), _s(650), _s(580)], outline=GOLD, width=_s(LINE + 4))
    d.ellipse([_s(360), _s(150), _s(760), _s(550)], fill=(0, 0, 0, 0), outline=None)
    for (x, y, r) in ((700, 260, 16), (760, 380, 10), (660, 640, 12)):
        d.ellipse([_s(x - r), _s(y - r), _s(x + r), _s(y + r)], fill=IVORY)


def _draw_plant(d) -> None:
    d.line([_s(450), _s(740), _s(450), _s(380)], fill=PRIMARY, width=_s(LINE))
    d.arc([_s(250), _s(330), _s(460), _s(540)], start=270, end=90, fill=GOLD, width=_s(LINE))
    d.arc([_s(440), _s(250), _s(650), _s(460)], start=90, end=270, fill=GOLD, width=_s(LINE))
    d.arc([_s(280), _s(650), _s(620), _s(820)], start=180, end=360, fill=PRIMARY, width=_s(LINE))


def _draw_count(d) -> None:
    """عدّ/أنواع: تلات أشكال في صف جوه إطار — بلا أي حروف."""
    d.rounded_rectangle([_s(150), _s(330), _s(750), _s(590)], radius=_s(60), outline=PRIMARY, width=_s(LINE))
    for k in range(3):
        cx = 300 + k * 150
        if k == 1:
            d.ellipse([_s(cx - 44), _s(430), _s(cx + 44), _s(518)], fill=GOLD)
        else:
            d.ellipse([_s(cx - 44), _s(430), _s(cx + 44), _s(518)], outline=PRIMARY, width=_s(LINE))


def _draw_time_passed(d) -> None:
    """الوقت اللي فات: سهم دائري (عقارب راجعة)."""
    d.arc([_s(230), _s(230), _s(670), _s(670)], start=40, end=320, fill=PRIMARY, width=_s(LINE))
    tip = (0.76 * 220 + 450, -0.65 * 220 + 450)
    d.polygon([(_s(tip[0] - 40), _s(tip[1] - 10)), (_s(tip[0] + 30), _s(tip[1] - 40)),
               (_s(tip[0] + 10), _s(tip[1] + 45))], fill=GOLD)
    d.ellipse([_s(420), _s(420), _s(480), _s(480)], fill=PRIMARY)


def _draw_compare2(d) -> None:
    """مقارنة بين اتنين: عمودين مختلفين الطول وفاصل دهبي."""
    d.rounded_rectangle([_s(250), _s(400), _s(370), _s(700)], radius=_s(16), outline=PRIMARY, width=_s(LINE))
    d.rounded_rectangle([_s(530), _s(250), _s(650), _s(700)], radius=_s(16), outline=GOLD, width=_s(LINE + 2))
    d.line([_s(450), _s(220), _s(450), _s(730)], fill=PRIMARY, width=_s(6))
    d.line([_s(190), _s(730), _s(710), _s(730)], fill=PRIMARY, width=_s(LINE))


def _draw_warning(d) -> None:
    """خطر/تحذير: مثلث بحد دهبي ونقطة جواه."""
    d.polygon([(_s(450), _s(220)), (_s(730), _s(700)), (_s(170), _s(700))], outline=GOLD, width=_s(LINE + 2))
    d.ellipse([_s(424), _s(430), _s(476), _s(482)], fill=PRIMARY)
    d.line([_s(450), _s(520), _s(450), _s(620)], fill=PRIMARY, width=_s(LINE))


def _draw_science(d) -> None:
    """عِلم/تجربة: دورق مخروطي + فقاعات."""
    d.line([_s(390), _s(250), _s(390), _s(430)], fill=PRIMARY, width=_s(LINE))
    d.line([_s(510), _s(250), _s(510), _s(430)], fill=PRIMARY, width=_s(LINE))
    d.line([_s(360), _s(250), _s(540), _s(250)], fill=PRIMARY, width=_s(LINE))
    d.polygon([(_s(390), _s(430)), (_s(510), _s(430)), (_s(650), _s(720)), (_s(250), _s(720))],
              outline=PRIMARY, width=_s(LINE))
    d.line([_s(300), _s(660), _s(600), _s(660)], fill=GOLD, width=_s(LINE))
    for (x, y, r) in ((450, 600, 16), (500, 540, 10), (400, 520, 8)):
        d.ellipse([_s(x - r), _s(y - r), _s(x + r), _s(y + r)], outline=GOLD, width=_s(6))


def _draw_communication(d) -> None:
    """اتصال/كلام: بالونتين كلام + تلات نقط جوه."""
    d.rounded_rectangle([_s(150), _s(220), _s(620), _s(470)], radius=_s(70), outline=PRIMARY, width=_s(LINE))
    d.polygon([(_s(250), _s(465)), (_s(340), _s(465)), (_s(280), _s(560))], fill=PRIMARY)
    for k in range(3):
        cx = 280 + k * 100
        d.ellipse([_s(cx - 20), _s(325), _s(cx + 20), _s(365)], fill=GOLD)
    d.rounded_rectangle([_s(470), _s(520), _s(760), _s(700)], radius=_s(60), outline=GOLD, width=_s(LINE))
    d.polygon([(_s(640), _s(695)), (_s(720), _s(695)), (_s(700), _s(780))], fill=GOLD)


def _draw_wisdom(d) -> None:
    """حكمة/مصباح: مصباح بفتيلة وأشعة."""
    d.arc([_s(250), _s(430), _s(650), _s(720)], start=0, end=180, fill=PRIMARY, width=_s(LINE))
    d.line([_s(250), _s(575), _s(650), _s(575)], fill=PRIMARY, width=_s(LINE))
    d.line([_s(450), _s(430), _s(450), _s(380)], fill=PRIMARY, width=_s(LINE))
    d.ellipse([_s(430), _s(340), _s(470), _s(380)], fill=GOLD)
    for k, (dx, dy) in enumerate(((-70, -60), (0, -90), (70, -60))):
        d.line([_s(450 + dx * 0.7), _s(340 + dy * 0.5), _s(450 + dx), _s(340 + dy)], fill=GOLD, width=_s(8))
    d.line([_s(340), _s(720), _s(560), _s(720)], fill=PRIMARY, width=_s(LINE))


def _draw_travel(d) -> None:
    """سفر: حقيبة بمقبض وعجلات."""
    d.rounded_rectangle([_s(260), _s(330), _s(640), _s(700)], radius=_s(28), outline=PRIMARY, width=_s(LINE))
    d.arc([_s(380), _s(250), _s(520), _s(400)], start=180, end=360, fill=GOLD, width=_s(LINE))
    d.line([_s(450), _s(400), _s(450), _s(700)], fill=PRIMARY, width=_s(6))
    d.line([_s(260), _s(470), _s(640), _s(470)], fill=GOLD, width=_s(6))
    for x in (330, 570):
        d.ellipse([_s(x - 28), _s(690), _s(x + 28), _s(746)], outline=PRIMARY, width=_s(8))


def _draw_building(d) -> None:
    """بناء: تلات مباني بأطوال مختلفة ونوافذ."""
    for k, (x, top) in enumerate(((170, 430), (430, 300), (690, 500))):
        d.rectangle([_s(x), _s(top), _s(x + 160), _s(720)], outline=PRIMARY, width=_s(LINE))
        for r in range(2):
            d.rectangle([_s(x + 35), _s(top + 50 + r * 90), _s(x + 80), _s(top + 100 + r * 90)],
                        fill=GOLD if k == 1 else None, outline=None if k == 1 else PRIMARY, width=_s(4))
    d.line([_s(120), _s(724), _s(900), _s(724)], fill=PRIMARY, width=_s(LINE))


def _draw_nature(d) -> None:
    """طبيعة: جبلين وخط أرض."""
    d.polygon([(_s(200), _s(700)), (_s(430), _s(320)), (_s(660), _s(700))], outline=PRIMARY, width=_s(LINE))
    d.polygon([(_s(520), _s(700)), (_s(690), _s(440)), (_s(860), _s(700))], outline=GOLD, width=_s(LINE))
    d.line([_s(120), _s(704), _s(900), _s(704)], fill=PRIMARY, width=_s(LINE))


def _draw_spark(d) -> None:
    for i, r in enumerate((110, 190, 270)):
        d.arc([_s(450 - r), _s(450 - r), _s(450 + r), _s(450 + r)],
              start=200 + i * 20, end=340 + i * 20, fill=GOLD if i == 0 else PRIMARY, width=_s(LINE))
    d.ellipse([_s(430), _s(430), _s(470), _s(470)], fill=GOLD)


_DRAWERS = {
    "clock": _draw_clock, "map": _draw_map, "scale": _draw_scale, "sun": _draw_sun,
    "book": _draw_book, "human": _draw_human, "money": _draw_money, "question": _draw_question,
    "road": _draw_road, "number": _draw_number, "moon": _draw_moon, "plant": _draw_plant,
    "count": _draw_count, "time_passed": _draw_time_passed, "compare2": _draw_compare2,
    "warning": _draw_warning, "science": _draw_science, "communication": _draw_communication,
    "wisdom": _draw_wisdom, "travel": _draw_travel, "building": _draw_building,
    "nature": _draw_nature,
    "spark": _draw_spark,
}


def render_concept(concept: str, out_path: Path, *, dark_bg: bool = False) -> Path:
    """يرسم مفهوم واحد كخط بسيط بلا أي حروف. المفهوم المجهول -> spark."""
    set_palette(dark_bg=dark_bg)
    img, d = _canvas()
    _DRAWERS.get(str(concept or ""), _draw_spark)(d)
    return _finish(img, Path(str(out_path)))


def render_for_sentence(sentence: str, out_path: Path, *, keywords: list[str] | None = None,
                        dark_bg: bool = False) -> tuple[str, Path]:
    concept = concept_for(sentence, keywords=keywords)
    return concept, render_concept(concept, out_path, dark_bg=dark_bg)
