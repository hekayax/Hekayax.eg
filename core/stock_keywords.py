"""V4.78 (بند ١٥٧): استعلام المشهد من **معنى** جملته العربية، مش قالب فيه رقم المشهد.

المشكلة اللي اتصلحت: كل الاستعلامات كانت `f"{visual_family} scene {N}"` — نص عام + رقم،
فالريل اللي عن الوقت والفشل طلع فيه بحر وقمر ومركب. هنا بنحوّل كلمات الجملة العربية
لمفاهيم إنجليزية، والنتيجة مفيهاش أي رقم ولا كلمة `scene`.

الاستخدام:
    from core.stock_keywords import scene_query_from_narration
    scene_query_from_narration("وقف الرجل عند باب المحكمة يسأل عن حقه", "cinematic calm")
    -> "court man door justice"
"""
from __future__ import annotations

import re

# قاموس المفاهيم: كلمة عربية (بعد إزالة التشكيل وتوحيد الهمزات) ⟵ كلمة إنجليزية واحدة.
# الترتيب مهم: الأطول أولاً في المطابقة (بنطابق على الجذع مش الكلمة الكاملة).
AR_TO_EN: dict[str, str] = {
    # ===== V5.28 (بند ٣٥١): أفعال وتركيبات — القاموس كان أسماء/أماكن بس (~٤٠٠ مدخل)،
    # فجملة زي «وقف قدام المرآة» كانت بتطلع كويري عام. الأفعال هنا بتوصف الفعل اللي
    # بيتشاف في الكادر مش الحالة النفسية.
    "يقف": "standing", "وقف": "standing", "واقف": "standing", "يقعد": "sitting",
    "جلس": "sitting", "يجري": "running", "جرى": "running", "يمشي": "walking",
    "مشى": "walking", "يمسك": "holding", "مسك": "holding", "يفتح": "opening",
    "فتح": "opening", "يغلق": "closing", "أغلق": "closing", "يكتب": "writing",
    "كتب": "writing", "يقرأ": "reading", "قرأ": "reading", "يصلي": "praying",
    "صلى": "praying", "يبكي": "crying", "بكى": "crying", "يضحك": "laughing",
    "ضحك": "laughing", "ينظر": "looking", "نظر": "looking", "يسمع": "listening",
    "سمع": "listening", "يعمل": "working", "عمل": "working", "يبني": "building",
    "بنى": "building", "يحفر": "digging", "حفر": "digging", "يسقي": "watering",
    "سقى": "watering", "يطبخ": "cooking", "طبخ": "cooking", "يأكل": "eating",
    "أكل": "eating", "يشرب": "drinking", "شرب": "drinking", "ينام": "sleeping",
    "نام": "sleeping", "يستيقظ": "waking up", "سافر": "traveling", "يسافر": "traveling",
    "يركب": "riding", "ركب": "riding", "يقود": "driving", "قاد": "driving",
    "يطير": "flying", "طار": "flying", "يسبح": "swimming", "سبح": "swimming",
    "يرسم": "painting", "رسم": "painting", "يعزف": "playing music", "عزف": "playing music",
    "يبيع": "selling", "باع": "selling", "يشتري": "buying", "اشترى": "buying",
    "يصلح": "repairing", "أصلح": "repairing", "ينظف": "cleaning", "نظف": "cleaning",
    "يزرع": "planting", "زرع": "planting", "يحصد": "harvesting", "حصد": "harvesting",
    # ===== تركيبات مكانية =====
    "مرآة": "mirror", "شباك مفتوح": "open window", "باب مفتوح": "open door",
    "شارع فاضي": "empty street", "غرفة فاضية": "empty room", "مكتبة قديمة": "old library",
    "مقهى شعبي": "local cafe", "سوق قديم": "old market", "بيت طيني": "mud house",
    "سطح البيت": "rooftop", "درج": "staircase", "سلم": "stairs", "رصيف": "sidewalk",
    "محطة قطار": "train station", "قطار": "train", "أتوبيس": "bus", "سيارة": "car",
    "دراجة": "bicycle", "مصنع": "factory", "ورشة": "workshop", "مستشفى": "hospital",
    "مدرسة": "school", "فصل": "classroom", "ملعب": "playground", "حديقة": "garden",
    "مزرعة": "farm", "حقل": "field", "نخيل": "palm trees", "شجرة": "tree",
    # ===== أشياء ملموسة =====
    "كتاب": "book", "كتب": "books", "قلم": "pen", "ورقة": "paper", "دفتر": "notebook",
    "ساعة": "clock", "هاتف": "phone", "مفتاح": "key", "باب": "door", "كرسي": "chair",
    "طاولة": "table", "سرير": "bed", "سجادة": "carpet", "فنجان": "cup", "كوب": "glass",
    "شاي": "tea", "قهوة": "coffee", "خبز": "bread", "ماء": "water glass", "زجاجة": "bottle",
    "شمعة": "candle", "مصباح": "lamp", "ضوء": "light beam", "ظل": "shadow",
    # ===== ناس بأدوار =====
    "أب": "father", "أم": "mother", "ابن": "son", "ابنة": "daughter", "طفل": "child",
    "أطفال": "children", "شاب": "young man", "فتاة": "young woman", "رجل عجوز": "old man",
    "امرأة عجوز": "old woman", "عامل": "worker", "فلاح": "farmer", "صياد": "fisherman",
    "تاجر": "merchant", "معلم": "teacher", "طالب": "student", "طبيب": "doctor",
    "جندي": "soldier", "خطاط": "calligrapher", "نجار": "carpenter", "خباز": "baker",
    # ===== أماكن =====
    "بحر": "sea", "بحار": "sea", "محيط": "ocean", "شاطئ": "beach", "ساحل": "coast",
    "مركب": "boat", "قارب": "boat", "سفينة": "ship", "نهر": "river", "مطر": "rain",
    "مطرية": "rain", "سحاب": "clouds", "سحابة": "clouds", "سماء": "sky", "نجوم": "stars",
    "نجم": "star", "قمر": "moon", "شمس": "sun", "غروب": "sunset", "شروق": "sunrise",
    "صحراء": "desert", "رمل": "sand", "جبل": "mountain", "جبال": "mountains", "وادي": "valley",
    "غابة": "forest", "شجر": "trees", "شجرة": "tree", "نبات": "plants", "زرع": "farm",
    "مدينة": "city", "شارع": "street", "طريق": "road", "بيت": "house", "منزل": "home",
    "غرفة": "room", "باب": "door", "شباك": "window", "نافذة": "window", "سوق": "market",
    "مسجد": "mosque", "كنيسة": "church", "مدرسة": "school", "جامعة": "university",
    "مكتبة": "library", "مكتب": "office", "محكمة": "court", "مستشفى": "hospital",
    "مطعم": "restaurant", "مقهى": "cafe", "فندق": "hotel", "مصنع": "factory",
    "ميناء": "harbor", "مطار": "airport", "قصر": "palace", "قلعة": "castle",
    "أهرام": "pyramids", "هرم": "pyramid", "معبد": "temple", "مقبرة": "cemetery",
    "سجن": "prison", "ملعب": "stadium", "جسر": "bridge", "نفق": "tunnel",
    # ===== وقت =====
    "وقت": "time", "زمن": "time", "ساعة": "clock", "دقيقة": "minute", "لحظة": "moment",
    "يوم": "day", "ليلة": "night", "ليل": "night", "صباح": "morning", "مساء": "evening",
    "ظهر": "noon", "أسبوع": "week", "شهر": "month", "سنة": "year", "سنين": "years",
    "ماضي": "past", "مستقبل": "future", "تاريخ": "history",
    "قديم": "old", "جديد": "new", "أول": "first", "آخر": "last", "بداية": "beginning",
    "نهاية": "ending", "انتظار": "waiting", "تأجيل": "delay", "موعد": "appointment",
    # ===== أشخاص =====
    "رجل": "man", "امرأة": "woman", "طفل": "child", "أطفال": "children", "شاب": "young man",
    "شيخ": "elder", "أب": "father", "أم": "mother", "ابن": "son", "بنت": "girl",
    "أخ": "brother", "أخت": "sister", "صديق": "friend", "أصدقاء": "friends",
    "ناس": "people", "الناس": "people", "جيش": "army", "ملك": "king", "قائد": "leader",
    "طبيب": "doctor", "معلم": "teacher", "تاجر": "merchant", "فلاح": "farmer",
    "عامل": "worker", "طالب": "student", "كاتب": "writer", "شاعر": "poet",
    "عالم": "scientist", "مهندس": "engineer", "قاض": "judge", "شرطي": "police",
    # ===== مشاعر وأفعال =====
    "خوف": "fear", "قلق": "anxiety", "غضب": "anger", "حزن": "sadness", "فرح": "joy",
    "أمل": "hope", "يأس": "despair", "صبر": "patience", "تعب": "exhaustion",
    "راحة": "rest", "هدوء": "calm", "صمت": "silence", "كلام": "speech", "حديث": "talking",
    "سؤال": "question", "جواب": "answer", "قرار": "decision", "اختيار": "choice",
    "فشل": "failure", "نجاح": "success", "خطأ": "mistake", "حق": "right", "ظلم": "injustice",
    "عدل": "justice", "حكمة": "wisdom", "عقل": "mind", "قلب": "heart", "نفس": "soul",
    "ذكرى": "memory", "حلم": "dream", "فكرة": "idea", "علم": "knowledge", "جهل": "ignorance",
    "صدق": "truth", "كذب": "lie", "ثقة": "trust", "خيانة": "betrayal", "حب": "love",
    "كراهية": "hate", "وحدة": "loneliness", "انتظار": "waiting",
    # ===== أشياء ورموز =====
    "كتاب": "book", "كتب": "books", "ورقة": "paper", "قلم": "pen", "رسالة": "letter",
    "هاتف": "phone", "مفتاح": "key", "باب": "door", "نافذة": "window", "كرسي": "chair",
    "طاولة": "table", "مرآة": "mirror", "شمعة": "candle", "نار": "fire", "دخان": "smoke",
    "ماء": "water", "طعام": "food", "خبز": "bread", "شاي": "tea", "قهوة": "coffee",
    "مال": "money", "ذهب": "gold", "حجر": "stone", "صخر": "rock", "تراب": "dust",
    "زهرة": "flower", "ورد": "roses", "عطر": "perfume", "ثوب": "robe", "حذاء": "shoes",
    "سيف": "sword", "سلاح": "weapon", "حبل": "rope", "سلم": "ladder", "قفل": "lock",
    "خريطة": "map", "بوصلة": "compass", "مركب": "boat", "عربة": "cart", "سيارة": "car",
    "قطار": "train", "طائرة": "plane", "دراجة": "bicycle", "حصان": "horse", "جمل": "camel",
    # ===== علوم وطبيعة =====
    "ميكروب": "microbes", "ميكروبات": "microbes", "بكتيريا": "bacteria", "خلية": "cell",
    "خلايا": "cells", "جسم": "body", "دم": "blood", "عظم": "bone", "عين": "eye",
    "عيون": "eyes", "يد": "hand", "وجه": "face", "رأس": "head", "صوت": "voice",
    "ضوء": "light", "ظلام": "darkness", "ظل": "shadow", "حرارة": "heat", "برد": "cold",
    "ريح": "wind", "هواء": "air", "أرض": "earth", "تربة": "soil", "بذرة": "seed",
    "جذر": "root", "ثمرة": "fruit", "نحل": "bees", "طير": "bird", "طيور": "birds",
    "سمك": "fish", "أسد": "lion", "ذئب": "wolf", "قطة": "cat", "كلب": "dog",
    "بومة": "owl", "فراشة": "butterfly", "نمل": "ants", "عنكبوت": "spider",
    # ===== جغرافيا ومجتمع =====
    "خريطة": "map", "حدود": "borders", "بلد": "country", "وطن": "homeland",
    "قرية": "village", "حي": "neighborhood", "سكان": "residents", "مجتمع": "society",
    "عائلة": "family", "أسرة": "family", "عمل": "work", "وظيفة": "job", "مال": "money",
    "تجارة": "trade", "اقتصاد": "economy", "سياسة": "politics", "حكومة": "government",
    "جريدة": "newspaper", "خبر": "news", "صورة": "photo", "رسم": "drawing",
}

# كلمات وظيفية عربية مالهاش قيمة بصرية — بتتشال قبل المطابقة.
AR_STOPWORDS = {
    "في", "من", "على", "إلى", "الى", "عن", "أن", "ان", "إن", "كان", "كانت", "يكون",
    "هو", "هي", "هم", "هما", "أنا", "انت", "أنت", "نحن", "ما", "ماذا", "لماذا", "كيف",
    "متى", "أين", "اين", "هل", "لا", "لم", "لن", "قد", "كل", "بعض", "أي", "اي",
    "هذا", "هذه", "ذلك", "تلك", "التي", "الذي", "الذين", "ثم", "أو", "او", "و",
    "بعد", "قبل", "بين", "حتى", "إذا", "اذا", "كما", "لكن", "لأن", "لان", "عندما",
    "فيه", "فيها", "منه", "منها", "عليه", "عليها", "له", "لها", "به", "بها",
    "كانوا", "أصبح", "اصبح", "ظل", "ليس", "ليست", "معه", "معها", "نفسه", "نفسها",
    "شيء", "شىء", "أكثر", "اكثر", "أقل", "اقل", "جدا", "جداً", "فقط", "أيضا", "ايضا",
    "دائماً", "أحياناً", "احيانا", "أمام", "خلف", "فوق", "تحت", "داخل", "خارج",
}

# قالب عام ممنوع يحتوي رقم أو كلمة scene — بنستبدله بمفاهيم.
_FORBIDDEN_TOKENS = {"scene", "scenes", "shot", "frame"}


def _normalize_ar(word: str) -> str:
    w = str(word or "").strip()
    w = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", w)  # تشكيل وتطويل
    w = re.sub(r"[إأآا]", "ا", w)
    w = re.sub(r"[ىي]", "ي", w)
    w = re.sub(r"ة$", "ه", w)
    # V5.09: علامات الترقيم العربية (؟ ، ؛ ۔ ٪) جوه نطاق 0600-06FF فكانت بتلزق بالكلمة،
    # و«تعطس؟» ماكانتش بتطابق «تعطس» — أسئلة الكابشن كلها كانت بتفقد كلماتها الملموسة.
    w = re.sub(r"[؟،؛۔٪ـ«»\u061F\u060C\u061B]", "", w)
    w = re.sub(r"[^\w\u0600-\u06FF]", "", w)
    return w


# فهرس مطبّع للمفاتيح (المحكمة ⟵ محكمه) عشان المطابقة تشتغل مع ة/ى/الهمزات.
_AR_INDEX: dict[str, str] = {}


def _build_index() -> None:
    for _k, _v in AR_TO_EN.items():
        _AR_INDEX[_normalize_ar(_k)] = _v


def _strip_prefix(word: str) -> str:
    """ال التعريف و«بـ/لـ/كـ/فـ/و» البادئة — واحدة بس، مش الاتنين ورا بعض."""
    w = word
    if w.startswith("ال") and len(w) > 4:
        return w[2:]
    for _p in ("بال", "كال", "فال", "لل", "وب", "ول", "ب", "ل", "ك", "ف", "و"):
        if w.startswith(_p) and len(w) > len(_p) + 3:
            return w[len(_p):]
    return w


def _strip_suffix(word: str) -> str:
    """لواحق الملكية والجمع: ك/ه/ها/هم/نا/ي/ات/ين."""
    for _s in ("ها", "هم", "هن", "نا", "كم", "كن", "ات", "ين", "ون", "ك", "ه", "ي"):
        if word.endswith(_s) and len(word) > len(_s) + 3:
            return word[:-len(_s)]
    return word


def _lookup(word: str) -> str:
    """أقرب مطابقة في القاموس: الكلمة، بعد شيل «ال»، بعد شيل اللاحقة، بعد شيل البادئة."""
    for cand in (word, _strip_prefix(word), _strip_suffix(word),
                 _strip_suffix(_strip_prefix(word)), _strip_prefix(_strip_suffix(word))):
        if cand and cand in _AR_INDEX:
            return _AR_INDEX[cand]
    return ""


# V5.07 (بند ٢٧٥): قاموس ملموس عربي→إنجليزي. السبب: ريل عن القطط طلع ببحر وشمس وجراج،
# لأن `_lookup` مكانش يعرف «القط» ولا «ينام» فالكويري رجع للقالب «cinematic calm arabic interior»
# وده اللي بيتبعت لـPixabay. الأسماء الملموسة أولاً، والقالب ممنوع كـfallback.
_CONCRETE_EN = {
    # حيوانات
    "قط": "cat", "قطة": "cat", "كلب": "dog", "حصان": "horse", "طائر": "bird", "عصفور": "bird",
    "سمك": "fish", "اسد": "lion", "نمر": "tiger", "ذئب": "wolf", "فيل": "elephant",
    "نمل": "ants", "نحلة": "bee", "نحل": "bees", "بقرة": "cow", "خروف": "sheep",
    "عنكبوت": "spider", "فراشة": "butterfly", "سلحفاة": "turtle", "دلفين": "dolphin",
    # طبيعة
    "بحر": "sea", "محيط": "ocean", "جبل": "mountain", "شمس": "sun", "قمر": "moon",
    "نجوم": "stars", "مطر": "rain", "شجر": "trees", "شجرة": "tree", "نهر": "river",
    "صحراء": "desert", "ثلج": "snow", "سحاب": "clouds", "غروب": "sunset", "شاطئ": "beach",
    "ارض": "land", "حقل": "field", "زرع": "plants", "غابة": "forest", "بركان": "volcano",
    # جسم
    "عين": "eye", "يد": "hand", "قلب": "heart", "وجه": "face", "دماغ": "brain",
    "راس": "head", "دم": "blood", "جلد": "skin", "عرق": "sweat", "صوت": "sound",
    # أشياء
    "كتاب": "book", "قلم": "pen", "باب": "door", "نافذة": "window", "سيارة": "car",
    "هاتف": "phone", "شاشة": "screen", "مصباح": "lamp", "مفتاح": "key", "ساعة": "clock",
    "مراة": "mirror", "سيف": "sword", "خبز": "bread", "ماء": "water", "طعام": "food",
    "نار": "fire", "دخان": "smoke", "حجر": "stone", "خشب": "wood", "ذهب": "gold",
    # أماكن
    "مدينة": "city", "سوق": "market", "مدرسة": "school", "مستشفى": "hospital",
    "مسجد": "mosque", "بيت": "house", "شارع": "street", "مزرعة": "farm", "مكتب": "office",
    "محكمة": "courtroom", "ميناء": "harbor", "جسر": "bridge", "طريق": "road",
    # أفعال
    "ينام": "sleeping", "نام": "sleeping", "يطارد": "hunting", "ينقض": "pouncing",
    "يجري": "running", "يمشي": "walking", "ياكل": "eating", "يشرب": "drinking",
    "يقرا": "reading", "يكتب": "writing", "يبني": "building", "يزرع": "planting",
    "يطير": "flying", "يسبح": "swimming", "يقفز": "jumping", "ينتظر": "waiting",
    "يعمل": "working", "يصلي": "praying", "يضحك": "laughing", "يبكي": "crying",
    # V5.09 (بند ٢٧٨): صحة/جسم — ريل العطسة طلع بـ`body`/`air`/`hand` لأن القاموس مكانش يعرف
    # «عطسة» ولا «أنف» ولا «رذاذ»، فالكويري رجع لكلمات عامة.
    "عطس": "sneezing", "عطسه": "sneezing", "يعطس": "sneezing", "تعطس": "sneezing",
    "انف": "nose", "فم": "mouth", "شفايف": "lips", "حلق": "throat", "رئه": "lung",
    "منديل": "tissue", "رذاذ": "droplets", "كحه": "cough", "يكح": "coughing",
    "غبار": "dust", "تنفس": "breathing", "نفس": "breath", "طبيب": "doctor",
    "مهيج": "irritant", "جراثيم": "germs", "فيروس": "virus", "بكتيريا": "bacteria",
    "مناعه": "immunity", "حراره": "fever", "مرض": "illness", "دوا": "medicine",
    "كمامه": "mask", "صابون": "soap", "نظافه": "hygiene",
    # مفاهيم بصرية
    "صبر": "patience desert", "عدل": "justice scales", "حكمة": "wisdom old books",
    "خوف": "fear shadow", "امل": "hope sunrise", "وحدة": "loneliness", "صمت": "silence",
}


# V5.09 (بند ٢٧٨): كلمات عامة ممنوعة ككويري — «sea»، «air»، «body»، «light» بترجّع أي حاجة،
# و«cinematic calm arabic interior» قالب مش وصف. أي كويري لازم فيه كلمة ملموسة على الأقل.
_GENERIC_WORDS = {
    "sea", "light", "air", "body", "hand", "people", "water", "waiting", "moment", "calm",
    "life", "world", "close up", "detail", "cinematic", "interior", "arabic",
    "person", "time", "thing", "place", "scene", "shot", "wide shot", "view",
    "sound", "silence", "hope", "fear", "shadow", "sunrise", "loneliness", "wisdom old books",
    "patience desert", "justice scales",
    # V5.23 (بند ٣١٩): قوالب عامة كانت بترجع زهرة صفراء وسمكة ذهبية لريل عن الجبال والمطر.
    "documentary", "still", "documentary still", "last", "next", "photo", "image", "footage",
    "clip", "video", "background", "abstract", "concept", "shot", "wide", "close", "up",
    "close up", "last close up", "ocean close up", "detail close up",
    # V5.24 (بند ٣٢٦): كلمات الزمن/الأشياء العامة مش أسماء بصرية — «minute indoor» جاب أي كليب.
    "minute", "moment", "hour", "day", "time", "second", "once", "thing", "something",
    "anything", "everything", "nothing", "indoor", "outdoor",
}

# V5.28 (بند ٣٥٢): كلمات زي «man/woman/room/house/day/night» كانت ممنوعة تماماً، فكويري
# «man praying mosque» كان بيبقى «praying mosque» والنتيجة صورة ناس عامة. دي كلمات
# **مساندة**: بتتحسب ضمن الكويري، بس ممنوع تبقى الكلمة الوحيدة (الكويري لازم فيه كلمة
# ملموسة غيرها) — عشان مايرجعش «man» لوحده.
_WEAK_WORDS = {"man", "woman", "people", "room", "home", "house", "day", "night"}


def query_has_concrete(query: str) -> bool:
    """V5.23 (بند ٣١٩): هل الكويري فيه كلمة ملموسة واحدة على الأقل (مش قالب عام)؟"""
    words = [w for w in re.split(r"\s+", str(query or "").lower()) if w]
    return any(_is_concrete(w) for w in words)


def _is_concrete(word: str) -> bool:
    w = str(word or "").strip().lower()
    return bool(w) and w not in _GENERIC_WORDS and w not in _WEAK_WORDS and w not in _FORBIDDEN_TOKENS


def concrete_keywords(narration: str, limit: int = 4) -> list[str]:
    """أسماء/أفعال ملموسة من جملة المشهد — قبل أي قالب أو عائلة بصرية."""
    out: list[str] = []
    for raw_tok in re.split(r"\s+", str(narration or "")):
        tok = _normalize_ar(raw_tok)
        if not tok:
            continue
        en = _CONCRETE_EN.get(tok)
        if not en:
            # «القط» / «وبالقط» / «للقط» — نفس الكلمة ببادئة
            for pre in ("وال", "بال", "كال", "فال", "لل", "ال", "و", "ب", "ل", "ف"):
                if tok.startswith(pre) and len(tok) > len(pre) + 1:
                    if tok[len(pre):] in _CONCRETE_EN:
                        en = _CONCRETE_EN[tok[len(pre):]]
                        break
        if not en:
            for suf in ("ها", "ه", "ات", "ون", "ين", "ان"):
                if tok.endswith(suf) and tok[: -len(suf)] in _CONCRETE_EN:
                    en = _CONCRETE_EN[tok[: -len(suf)]]
                    break
        if en and en not in out:
            out.extend([w for w in en.split() if w not in out])
        if len(out) >= limit:
            break
    return out[:limit]


def english_keywords(narration: str, limit: int = 4) -> list[str]:
    """كلمات إنجليزية من معنى الجملة العربية (بدون أرقام ولا scene)."""
    out: list[str] = []
    for raw_tok in re.split(r"\s+", str(narration or "")):
        tok = _normalize_ar(raw_tok)
        if not tok or tok in AR_STOPWORDS:
            continue
        en = _lookup(tok)
        if en and en not in out:
            out.append(en)
        if len(out) >= limit:
            break
    return out


def _family_words(visual_family: str) -> list[str]:
    words = [w for w in re.findall(r"[a-zA-Z]+", str(visual_family or "").lower())
             if w not in _FORBIDDEN_TOKENS]
    return words


# V4.83 (بند ٢٠٩): كلمات وصف بصري بتتضاف للكويري لما المفهوم الملموس ناقص.
# عبدالله: «مشهد الكلام عن شجرة والفيديو شريحة كمبيوتر مكتوب عليها AI» — الكويري كان
# مفهوم مجرد واحد، والمكتبة بترجّع أقرب حاجة للمفهوم مش للحاجة نفسها. الوصف البصري
# (زاوية/مسافة/شكل) بيضيّق النتيجة على لقطة حقيقية بدل رسم/شاشة.
_VISUAL_HINTS = [
    (("شجر", "غابة", "بستان", "زرع", "أرض", "حقل", "مطر", "سماء", "بحر", "جبل", "طريق", "شارع"),
     ("nature", "wide shot")),
    (("وجه", "عين", "يد", "قلب", "دمع", "بكاء", "ابتسام", "صوت", "همس"),
     ("close up", "portrait")),
    (("ليل", "ظلام", "ظل", "وحدة", "صمت", "هدوء", "سكون", "غروب"),
     ("silhouette", "low light")),
    (("مدينة", "ناس", "سوق", "زحام", "جماعة", "مجتمع", "قاعة", "محكمة", "مكتب"),
     ("people", "indoor")),
    (("سفر", "رحلة", "باب", "سكة", "قطار", "مطار", "غربة"),
     ("journey", "wide shot")),
]


def visual_hints_for(narration: str, limit: int = 2) -> list[str]:
    """كلمات وصف بصري من جملة المشهد (إنجليزي، زي stock_query بالتصميم)."""
    text = str(narration or "")
    out: list[str] = []
    for keys, hints in _VISUAL_HINTS:
        if any(k in text for k in keys):
            for h in hints:
                if h not in out:
                    out.append(h)
        if len(out) >= limit:
            break
    return out[:limit]


def is_valid_stock_query(query: str) -> bool:
    """V5.28 (بند ٣٤٢): هل الكويري اللي الموديل كتبه صالح كاستعلام بحث بصري؟

    صالح = إنجليزي/ASCII، ٢–٤ كلمات، بلا أرقام ولا كلمة scene/shot، وفيه كلمة ملموسة
    واحدة على الأقل. أي حاجة تانية بترجع False والنظام بيبني الكويري من القاموس بدالها.
    """
    q = re.sub(r"\s+", " ", str(query or "")).strip().lower()
    if not q or len(q) > 60:
        return False
    if re.search(r"[^a-z ]", q):
        return False
    if re.search(r"\bscene\b|\bshot\b|\bphoto\b|\bimage\b|\bvideo\b", q):
        return False
    words = [w for w in q.split(" ") if w]
    if not (2 <= len(words) <= 4):
        return False
    return query_has_concrete(q)


def scene_query_from_narration(narration: str, visual_family: str = "",
                               limit: int = 4, previous_query: str = "", avoid: str = "") -> str:
    """استعلام المشهد: مفاهيم الجملة أولاً، وبعدها كلمات العائلة البصرية للتكميل.

    ممنوع أي رقم أو كلمة scene في الناتج، وممنوع يرجع فاضي (أقل حاجة كلمة واحدة).
    """
    # V5.07: الملموس أولاً (قاموس الأسماء/الأفعال)، وبعده معجم المشروع، وبعدهم العائلة البصرية.
    # V5.28 (بند ٣٥٣): التنويع كان بيعيد نداء نفس الدالة بنفس المدخلات فبيرجّع نفس الكويري.
    # دلوقتي بنستبعد كلمات `avoid` (كويري المشهد السابق) الأول، ونرجّعها بس لو مفيش بديل
    # ملموس — يعني كادر مختلف فعلاً بدل تكرار.
    _avoid = {w for w in re.split(r"\s+", str(avoid or "").lower()) if w}
    kws = concrete_keywords(narration, limit=limit * 2)
    _kept = [k for k in kws if k.lower() not in _avoid]
    kws = (_kept or kws)[:limit]
    for _kw in english_keywords(narration, limit=limit * 2):
        if len(kws) >= limit:
            break
        if _kw in kws:
            continue
        if _avoid and _kw.lower() in _avoid:
            continue
        kws.append(_kw)
    kws = kws[:limit]
    # V5.07: عائلة بصرية **بس** لما مفيش أي كلمة ملموسة — مش بتتضاف للكويري الملموس.
    if not kws:
        for w in _family_words(visual_family):
            if w not in kws:
                kws.append(w)
            if len(kws) >= limit:
                break
    kws = [k for k in kws if k and not any(ch.isdigit() for ch in k)
           and k.lower() not in _FORBIDDEN_TOKENS]
    if not kws:
        # V5.07: القالب «cinematic calm arabic interior» اتشال نهائيًا — لقطة تفصيلية محايدة
        # أحسن من قالب بيجيب بحر لريل عن القطط.
        kws = ["detail", "close up"]
    # V4.83 (بند ٢٠٩): لو المفهوم الملموس قليل، نضيّق بالوصف البصري بدل ما نسيبها كلمة مجردة.
    if len(kws) < limit:
        for hint in visual_hints_for(narration, limit=2):
            if len(kws) >= limit:
                break
            if hint not in kws:
                kws.append(hint)
    # V5.09 (بند ٢٧٨): كلمة عامة واحدة مش كويري. لازم كلمة ملموسة واحدة على الأقل،
    # وبنكمّل بكلمة ملموسة تانية من نفس الجملة أو من كلمات الوصف البصري.
    _concrete = [w for w in kws if _is_concrete(w)]
    if not _concrete:
        for hint in visual_hints_for(narration, limit=3):
            if _is_concrete(hint):
                _concrete.append(hint)
    if not _concrete and previous_query:
        # V5.09: جملة مجرّدة ملهاش اسم ملموس ⇒ نكرّر كادر المشهد اللي قبله (استمرارية بصرية)
        # بدل كويري عام زي «documentary still».
        _prev = [w for w in str(previous_query).split() if _is_concrete(w)]
        if _prev:
            # V5.28: كلمة واحدة مش كويري — بنكمّلها «close up» زي باقي المسارات
            if len(_prev) == 1:
                return " ".join([_prev[0], "close up"][:limit])
            return " ".join(_prev[:limit])
    if not _concrete:
        _concrete = ["detail", "close up"]
    elif len(_concrete) == 1:
        for hint in visual_hints_for(narration, limit=3):
            if hint != _concrete[0]:
                _concrete.append(hint)
                break
    # V5.28 (بند ٣٥٢): الكلمات المساندة (_WEAK_WORDS) بتفضل في الكويري لما فيه كلمة ملموسة
    # معاها — «man praying mosque» أوضح بصرياً من «praying mosque» ونتيجته أدق.
    _weak = [w for w in kws if w.lower() in _WEAK_WORDS and w.lower() not in _avoid]
    _out = _concrete[:limit]
    # V5.28: الوصف البصري (nature/close up/silhouette) أهم من الكلمة المساندة — بيتاخد الأول
    if len(_out) < limit:
        for _h in visual_hints_for(narration, limit=2):
            if len(_out) >= limit:
                break
            if _h not in _out:
                _out.append(_h)
    if _weak and len(_out) < limit:
        _out = [_weak[0]] + _out
    _out = _out[:limit]
    if len(_out) == 1:
        _out = _out + ["close up"]
    print(f"STOCK_QUERY_BUILT: query={' '.join(_out)!r} concrete={_concrete[:limit]} "
          f"generic_dropped={[w for w in kws if w not in _concrete][:3]}", flush=True)
    return " ".join(_out).strip()


_build_index()
