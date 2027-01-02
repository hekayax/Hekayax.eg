import contextlib
import datetime
import os
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ==================== الهوية الدائمة المقفلة (HekayaX | حكاية X) ====================
APP_VERSION = "5.28"
BRAND_NAME_EN = "HekayaX"
BRAND_NAME_AR = "حكاية X"
BRAND_SIGNATURE = "HekayaX  |  حكاية X"
PSYCHOLOGY_DISCLAIMER = "محتوى توعوي عام — وليس استشارة نفسية متخصصة."

ALLOW_MUSIC = False
ALLOW_SOLID_BG = False

CAIRO_TZ = ZoneInfo("Africa/Cairo")
RIYADH_TZ = ZoneInfo("Asia/Riyadh")
UTC_TZ = datetime.timezone.utc


def now_utc() -> datetime.datetime:
    return datetime.datetime.now(UTC_TZ)


def now_cairo() -> datetime.datetime:
    return datetime.datetime.now(CAIRO_TZ)


def today_cairo() -> datetime.date:
    return now_cairo().date()


COLORS = {
    "navy": (15, 20, 30),
    "navy_card": (22, 29, 43),
    "ivory": (245, 240, 230),
    "ivory_card": (236, 229, 215),
    "gold": (212, 163, 89),
    "gold_ivory": (138, 96, 30),
    "white": (248, 249, 250),
    "charcoal": (27, 31, 39),
    "muted_dark": (178, 185, 198),
    "muted_light": (82, 88, 100),
}

PILLARS = {
    "wisdom": {
        "badge_ar": "ميزان الحكمة",
        "desc_ar": "حكم وأمثال عربية كلاسيكية وعالمية راقية بأصلها ومصدرها الموثّق وشرح عملي معاصر",
    },
    "facts": {
        "badge_ar": "معلومة موثّقة",
        "desc_ar": "حقائق ومعلومات علمية وثقافية واقتصادية مدهشة بمصدرها المرجعي وتطبيقها في الحياة اليومية",
    },
    "geography": {
        "badge_ar": "أطلس وجغرافيا",
        "desc_ar": "ظواهر جغرافية ومدن وممرات مائية وخرائط صنعت مصير الأمم بمعلومات جغرافية موثّقة",
    },
    "history": {
        "badge_ar": "صفحة من التاريخ",
        "desc_ar": "وقائع وأحداث وشخصيات تاريخية حقيقية بمرجعها التاريخي ودروسها المعاصرة",
    },
    "society": {
        "badge_ar": "اجتماعيات ووعي",
        "desc_ar": "علم الاجتماع وفهم النفس والذكاء الاجتماعي والعلاقات الأسرية بدليل علمي أو دراسة موثّقة",
    },
    "story_moral": {
        "badge_ar": "حكاية وعبرة",
        "desc_ar": "قصص واقعية وإنسانية وتراثية موثّقة تحمل موقفاً ذكياً وعبرة عملية واضحة",
    },
}

# V4.77 (بند ١٢): شارة المحور بتتحوّل هاشتاج في كل بوست. أي شارة فيها ادعاء توثيق أو مصدر
# («موثّق/موثقة/مصدر/متحقق») مايصحّش تطلع هاشتاج في حزمة **بلا مصدر متحقق** — ده ادعاء كاذب في
# محتوى عبدالله. الشارة البديلة بلا ادعاء لكل محور، والمفتاح هو اسم المحور.
VERIFICATION_CLAIM_MARKERS = ("موثّق", "موثق", "مصدر", "متحقق")
PILLAR_BADGE_UNVERIFIED_AR = {"facts": "معلومة"}

LEGACY_PILLAR_MAP = {
    "psychology": "society",
    "hope": "wisdom",
}

HOOK_STYLES = ["paradox", "question", "hidden_rule", "real_scene"]

SEASON_NAMES = [
    "بوصلة الوعي",
    "عمق التجربة",
    "ميزان الفكر",
    "بناء الأثر",
    "هدوء القوة",
    "أفق جديد",
]

STRATEGY_70_20_10_DEFINITION = {
    "70_value": "70% محتوى قيمة عميقة متنوعة (حكم، معلومات، جغرافيا، تاريخ، اجتماعيات، قصص)",
    "20_engagement": "20% محتوى تفاعل وحوار (أسئلة ذكية، حكاية في صورة، ومفارقات اجتماعية)",
    "10_experiment": "10% تجارب وتطوير (زوايا تجريبية جديدة تُطبق فعلياً على الريلز والكاروسيل)",
}

# V4.63 (بند ٦): ١٣ موعد يومي بتوقيت القاهرة، والفورمات ثابتة لكل موعد.
# الكرون بقى "7 * * * *" وresolve_active_daily_slot هي اللي تقرر أي موعد دلوقتي (تطابق الساعة بالظبط).
DAILY_SLOTS_SCHEDULE = [
    {"slot": "slot_10_card",     "label_ar": "١٠:٠٠ كارت",      "cairo_start": 10, "cairo_end": 10, "default_format": "card"},
    {"slot": "slot_11_carousel", "label_ar": "١١:٠٠ كاروسيل",   "cairo_start": 11, "cairo_end": 11, "default_format": "carousel"},
    {"slot": "slot_12_reel",     "label_ar": "١٢:٠٠ ريل",       "cairo_start": 12, "cairo_end": 12, "default_format": "reel"},
    {"slot": "slot_13_text",     "label_ar": "١:٠٠ بوست نصي",   "cairo_start": 13, "cairo_end": 13, "default_format": "text_post"},
    {"slot": "slot_14_card",     "label_ar": "٢:٠٠ كارت",       "cairo_start": 14, "cairo_end": 14, "default_format": "card"},
    {"slot": "slot_15_carousel", "label_ar": "٣:٠٠ كاروسيل",    "cairo_start": 15, "cairo_end": 15, "default_format": "carousel"},
    {"slot": "slot_16_reel",     "label_ar": "٤:٠٠ ريل",        "cairo_start": 16, "cairo_end": 16, "default_format": "reel"},
    {"slot": "slot_17_card",     "label_ar": "٥:٠٠ كارت",       "cairo_start": 17, "cairo_end": 17, "default_format": "card"},
    {"slot": "slot_18_reel",     "label_ar": "٦:٠٠ ريل",        "cairo_start": 18, "cairo_end": 18, "default_format": "reel"},
    {"slot": "slot_19_carousel", "label_ar": "٧:٠٠ كاروسيل",    "cairo_start": 19, "cairo_end": 19, "default_format": "carousel"},
    {"slot": "slot_20_reel",     "label_ar": "٨:٠٠ ريل",        "cairo_start": 20, "cairo_end": 20, "default_format": "reel"},
    {"slot": "slot_21_story",    "label_ar": "٩:٠٠ ستوري",      "cairo_start": 21, "cairo_end": 21, "default_format": "story_photo"},
    {"slot": "slot_22_reel",     "label_ar": "١٠:٠٠ ريل",       "cairo_start": 22, "cairo_end": 22, "default_format": "reel"},
]
# قرار عبدالله (٢٢ ديسمبر): الستوري مش بوست — الحد الأدنى 12 بوست في الفيد بس،
# والستوري بتتسجل في التقرير لوحدها ومش بتأثر على نجاح اليوم.
DAILY_MIN_POSTS = 12
STORY_FORMATS = ("story", "story_photo")
FIRST_POSTS_APPROVAL_GATE = 5
# V4.63 (عيب د): نافذة منع التكرار على ميتا. كانت ساعة، والمواعيد بقت كل ساعة فكانت هتحجب
# السلوت اللي بعده. 25 دقيقة = 60 ناقص أقصى تأخير تشغيل متوقع (7 دقائق) وهامش أمان.
PLATFORM_DEDUP_WINDOW_HOURS = 25 / 60.0

# ==================== ثوابت الصوت والفيديو (V4.2) ====================
GRAPH_API_VERSION = "v27.0"
FPS = 30  # V4.66: إنستجرام بتفضل 30 لـ1080×1920 (كانت 24)
VIDEO_GOP_FRAMES = FPS * 2         # نقطة بداية (IDR Keyframe) كل ثانيتين بالضبط (60 فريم عند 30fps)
MASTER_VIDEO_PROFILE = "main"      # H.264 Main لتوافق كامل مع الموبايلات ومنصات ميتا وتليجرام
MASTER_VIDEO_LEVEL = "4.0"
MASTER_VIDEO_CRF = 18  # V4.66: الماستر اللي بيتنشر لازم أنضف (كان 20)
MASTER_VIDEO_MAXRATE_K = 6000
PREVIEW_VIDEO_PROFILE = "main"
PREVIEW_VIDEO_LEVEL = "4.0"
PREVIEW_VIDEO_CRF = 23
PREVIEW_VIDEO_MAXRATE_K = 2200
REEL_W, REEL_H = 1080, 1920
CARD_W, CARD_H = 1080, 1350
AUDIO_SR = 48000
SAMPLES_PER_FRAME = AUDIO_SR // FPS

# دقة قص وفحص موحّدة (2ms) بعتبة نسبية لمستوى الكلام (28dB تحت مستوى الكلام الفعّال، بحد أدنى -60dBFS)
# تضمن ثبات قياس الوقفات تماماً بغض النظر عن مستوى صوت الميكس (Gain-Invariant!)
AUDIO_SILENCE_REL_DB = 28.0
AUDIO_SILENCE_FLOOR_DB = -72.0
AUDIO_ROOM_NOISE_MAX_DB = -30.0    # سقف اكتشاف ضجيج الغرفة المستقر (-60..-30.0 dBFS يشمل -35 و-40)
AUDIO_NOISE_LIFT_DB = 3.5          # رفع العتبة +3.5 dB فوق أرضية الضجيج (يحفظ هامش وقفة أوسع تحت 130ms)
AUDIO_MEASURE_WIN_MS = 2
PAUSE_TARGET_MS = 120              # مصدر حقيقة واحد للوقفة الداخلية وحدود المشاهد (5760 عيّنة @ 48kHz)
MAX_PAUSE_MS = PAUSE_TARGET_MS
MAX_BOUNDARY_PAUSE_MS = PAUSE_TARGET_MS
QA_MAX_INTERNAL_PAUSE_MS = 130.0   # الحد المتفق عليه بالضبط (130ms)
QA_MAX_EDGE_SILENCE_MS = 10.0      # الحد المتفق عليه بالضبط (10ms) على الـ WAV (البداية والنهاية)
QA_MAX_LEADING_SILENCE_MS = 10.0   # بداية الـ MP4 النهائي <= 10.0ms بالضبط
QA_MAX_TRAILING_SILENCE_MS = 22.0  # نهاية الـ MP4 بعد AAC فقط: سقف إطار AAC-LC واحد (1024/48000 = 21.33ms)
QA_MAX_TRUE_PEAK_LIN = 0.995       # منع clipping بعد ترميز AAC (< 0.0 dBFS)
QA_MAX_END_DIFF_MS = 60.0          # سقف فارق النهاية بين الفيديو والصوت (إطار فيديو 41.7ms + إطار AAC 21.3ms)
QA_MAX_KEYFRAME_INTERVAL_SEC = 2.05  # أقصى فاصل بين نقاط البداية (IDR Keyframes) <= ثانيتين
LUFS_TARGET = -16.0
LOUDNORM_TP_DB = -2.0              # مصدر حقيقة واحد لـ TP في الماستر والقياس معاً
LUFS_TOLERANCE = 1.0
MAX_AV_DRIFT_SEC = 0.001
KARAOKE_DEV_EDGE_MS = 80
KARAOKE_DEV_EST_MS = 150

MIN_REEL_SCENES = 7
# V4.78 (بند ٥٤): أرضية القصّ بعد النطق ٥ مشاهد (الأول وسؤال الإغلاق محفوظين دايماً) —
# ٥×١٣ث = ٦٥ث خام → ٦٠.٢ث بعد التسريع، يعني السقف قابل للوصول. التوليد لسه بيستهدف ٧+.
REEL_SCENE_FLOOR_HARD = int(os.environ.get("REEL_SCENE_FLOOR_HARD", "5") or "5")
MAX_REEL_SCENES = 12
MIN_SCENE_SEC = 1.25
XFADE_SEC = 0.167                  # ~5 فريمات @ 30fps متناغمة مع وقفة 120ms
REEL_TARGET_MIN_SEC = 45.0
REEL_TARGET_MAX_SEC = 60.0
# V4.49 (بند 4): هامش صغير جداً حول 45–60 فقط (نصف ثانية) — أي ريل خارجه يُرفض في بوابة الجودة.
MIN_REEL_SEC = REEL_TARGET_MIN_SEC - 0.5
MAX_REEL_SEC = REEL_TARGET_MAX_SEC + 0.5
MIN_FRAME_BRIGHTNESS = 14.0

# V4.50 (بند 1): توحيد مرجع الكلام بين المشاهد قبل قص الصمت، وقص الصمت المتبقي من الأطراف.
# العتبة النسبية لكل مقطع بتتظبط على مرجع أعلى مشهد (بدل مرجع المقطع نفسه)، عشان القياس النهائي
# على الملف المتصل مايلاقيش صمت زيادة عند حدود المشاهد. الحد الأدنى يمنع الأكل في الكلام الهادي.
AUDIO_SHARED_REF_REL_DB_MIN = 16.0
# سماحية صغيرة لوقفة الحدود المقاسة على الملف المتصل (2ms دقة قياس + AAC).
AUDIO_BOUNDARY_PAUSE_TOLERANCE_MS = 6.0

# V4.50 (بند 2): فحص سطوع كليب الميديا قبل الرندر — كليب مظلم بيترفض ويتبدل بمرشح تاني.
MEDIA_BRIGHTNESS_PROBE_FPS = 8
MEDIA_BRIGHTNESS_PROBE_W = 48
MEDIA_BRIGHTNESS_PROBE_H = 86
# هامش فوق حد بوابة الجودة لأن فلتر الرندر بينزّل السطوع شوية (eq brightness=-0.02).
MEDIA_MIN_CLIP_BRIGHTNESS = MIN_FRAME_BRIGHTNESS + 2.0

MEDIA_CACHE_TTL_DAYS = 7
MEDIA_MAX_REQS_PER_REEL = 24
MEDIA_MAX_REQS_PER_HOUR = 120
MEDIA_MAX_REQS_PER_DAY = 600
MEDIA_PEXELS_RATIO = 0.70
CLIP_COOLDOWN_REELS = 40
# V4.78 (بند ٤٠): كويريات عامة لمشهد مفيش له كليب مقبول (بعد توسيع كويري المشهد)
MEDIA_GENERIC_FALLBACK_QUERIES = (
    "cinematic calm light", "warm morning window", "quiet street evening",
    "slow nature details", "soft lantern light",
)

MAX_HASHTAGS = 5
MAX_IDEA_RETRIES = 5
# V4.58 (بند 2): 40ث للمحاولة كان بيسمح لمزوّد واحد (Gemini) يحرق 160ث في 4 موديلات
# ويوصل التشغيل للميزانية قبل ما يشوف Groq/OpenRouter. 25ث كافية لتوليد JSON،
# وأي مزوّد محروق بيتقفل بنصيبه (LLM_PROVIDER_SLICE_MIN_SEC) عشان الباقي ياخد فرصة.
LLM_PROVIDER_SLICE_MIN_SEC = 8.0
# وسقف كمان: مفيش مزوّد واحد ياخد أكتر من 60ث، فضمن 180ث فيه فرصة لثلاث مزوّدين على الأقل
LLM_PROVIDER_SLICE_MAX_SEC = 60.0
# V4.72 (بند ٣): لو فضل من ميزانية الحزمة أقل من كده، الريل مايعملش إعادة توليد — بينزل نسخة أقصر
# بدل ما يموت على الميزانية. وبوابة المراجعة التحريرية ليها سقف لوحدها عشان متاكلش ميزانية التوليد.
LLM_GUARD_BUDGET_SEC = 90.0
# V4.72 (بند ٢-النص): ميزانية التوليد النصي محجوزة ومحدودة — الباقي محفوظ لمراحل الصوت والفيديو.
# نداء واحد بطيء ميقدرش ياكل ميزانية الحزمة كلها، وأي نداء ليه سقف أقصر من الأول.
# V4.72 (بند ١-الصوت): edge-tts بيسقط بـclose code 1006 (انقطاع مؤقت). محاولات أكتر بمهلة أطول
# وbackoff تصاعدي، ودورتين على الأصوات الأربعة بالتبادل قبل ما نعتبره انقطاع.
EDGE_TTS_SCENE_TIMEOUT_SEC = 60.0
# V5.12 (بند ٢٩٢): فلتر جودة على الكليب نفسه مش على الوصف — كليب ضبابي أو مرتجف بيترفض.
MEDIA_MIN_SHARPNESS = 3.0
MEDIA_MAX_SHAKE = 26.0

# V5.10 (بند ٢٨٤): حد الفريم الغامق — متوسط سطوع أقل من كده (0..255) = فريم مشاهدته مستحيلة.
SCENE_DARK_MEAN_MAX = 22.0

EDGE_TTS_ATTEMPTS = 3
# V5.10 (بند ٢٨٢): دورة صوت واحدة بدل دورتين على الأصوات الأربعة (كانت ٨ دورات كاملة
# = الريل بيتولّد صوته لحد ٨ مرات و«TTS 18ث» بتتكرر ٤ مرات في اللوج).
EDGE_TTS_ROTATION_ROUNDS = 1
# V5.14 (بند ٣٠١): تزامن توليد صوت المشاهد — نفس الصوت الواحد، والمشاهد بالتوازي.
TTS_SCENE_CONCURRENCY = 3
# V5.15 (بند ٣٠٦): صوت الريل كله في طلب واحد ثم قص بالتوقيتات (بدل طلب لكل مشهد).
TTS_SINGLE_REQUEST_FOR_REEL = True
# V5.17 (بند ٣١٠): أقل نسبة تغطية تشكيل **كلمة بكلمة** في نص الصوت قبل النشر (مش متوسط حروف).
TASHKEEL_MIN_COVERAGE = 0.95  # V5.17 (بند ٣١٠): قابل للتغيير من البيئة عبر TASHKEEL_MIN_COVERAGE في مكان القراءة
EDGE_TTS_ROUND_BACKOFF_SEC = 20.0
# V4.72 (بند ١): إعادة توليد السكريبت (شكل ناقص + مدة بره النطاق) بتتقاسم محاولة واحدة لكل حزمة.
LLM_REEL_REGEN_MAX = 1
# V4.72 (بند ٥): سقف حجم الطلب لكل مزوّد (توكنات إدخال تقديرية) — Groq بيرجّع HTTP 413 «Request too large»
# لما الطلب يعدّي حد الموديل، وده عطل من عندنا مش عطل مزوّد. الفحص قبل الإرسال، مش بعده.
# التقدير: 3 حروف عربية ≈ توكن واحد (تحفّظاً)، والقطع بيحتفظ برأس الطلب وذيله (التعليمات في الآخر).
LLM_CHARS_PER_TOKEN = 3
GROQ_MAX_INPUT_TOKENS = 6000
GEMINI_MAX_INPUT_TOKENS = 24000
OPENROUTER_MAX_INPUT_TOKENS = 12000
CLOUDFLARE_MAX_INPUT_TOKENS = 6000
LLM_INPUT_TOKEN_LIMITS = {
    "groq": GROQ_MAX_INPUT_TOKENS,
    "gemini": GEMINI_MAX_INPUT_TOKENS,
    "openrouter": OPENROUTER_MAX_INPUT_TOKENS,
    "cloudflare": CLOUDFLARE_MAX_INPUT_TOKENS,
}
LLM_MAX_INPUT_TOKENS_DEFAULT = 8000
# V4.72 (بند ٣): «نسخة أقصر» معناها مدة أقل مش مشاهد أقل — الرندر بيطلب MIN_REEL_SCENES–MAX_REEL_SCENES،
# فأي سكربت أقل من 7 مشاهد بيترفض في video_studio. النسخة الأقصر = 7 مشاهد بمدة أقصر.
SHORT_REEL_MIN_SCENES = MIN_REEL_SCENES

SAFE_TOP_Y = 235
SAFE_BOTTOM_LIMIT_Y = 1400
MAX_MASTER_REEL_MB = 95.0
MAX_TELEGRAM_PREVIEW_MB = 18.5
MAX_DAILY_POSTS = 25
MAX_CONSECUTIVE_TRANSIENT_FAILS = 3
# V4.63 (بند ٥د): طابور إعادة النشر بتأخير تصاعدي حقيقي 3600→43200 و5 دورات
# (3×180 ثانية كانت أقصر من أي انقطاع حقيقي فبتخلص قبل ما المزوّد يرجع).
MAX_PUBLISH_RETRY_CYCLES = 5
PUBLISH_RETRY_BASE_SEC = 3600
PUBLISH_RETRY_MAX_SEC = 43200
MAX_PUBLISH_DEFER_CYCLES = 8  # سقف التأجيلات المؤقتة (capped/deferred_same_voice) قبل حذف المدخل وإرسال إشعار أخير

# ==================== V4.49: حدود القواعد الجديدة ====================
# بند 1: إعادة نشر فكرة ريل ناجح مسموحة بعد 40 ريل على الأقل من الأصل، بعنوان وصياغة جديدين.
MULTIPLIER_MIN_REEL_GAP = 40
# بند 2: «حصاد الشهر» تقرير شهري على تليجرام (مش منشور) — كل 30 يوماً فعلياً.
MONTHLY_HARVEST_DAYS = 30
# بند 11: سماحية زمنية (دقائق) بعد نهاية نافذة السلوت المحلي قبل ما نعتبر إن الشغل خرج عن وقته.
CAIRO_SLOT_GRACE_MIN = 25
# بند 9: بعد كام يوم من استحقاق جزء سلسلة غير منشور ننبّه المالك.
SERIES_PART_OVERDUE_DAYS = 2
# بند 3: مقاسات ستوري إنستجرام/فيسبوك 1080×1920.
STORY_W, STORY_H = 1080, 1920

META_RATE_LIMIT_CODES = {4, 17, 32, 613, 80002}
META_TRANSIENT_CODES = {1, 2, 4, 17, 32, 341, 613, 80002, 80004, 2207027}

# ==================== المسارات ====================
BASE_DIR = Path(__file__).resolve().parent.parent
# V5.22 (بند ٣١٨): وضع تست صريح — السويت مايشوفش state المستودع خالص. أي قراءة لـmemory/
# أو queue/ بتروح لمجلد مؤقت فاضي (قيم افتراضية محايدة)، إلا لو التست ظبّط مساره صراحةً.
TEST_MODE = str(os.environ.get("HEKAYAX_TEST_MODE", "") or "").strip() == "1"
if TEST_MODE:
    import tempfile as _tempfile_test_mode
    # المجلد ثابت عبر أي importlib.reload(config) — وإلا كل reload يغيّر المسار
    # وتستات العزل (214/386) تشوف مسارين مختلفين.
    _TEST_STATE_ROOT = Path(os.environ.get("HEKAYAX_TEST_STATE_DIR")
                            or _tempfile_test_mode.mkdtemp(prefix="hekayax_test_state_"))
    MEMORY_DIR = _TEST_STATE_ROOT / "memory"
    QUEUE_DIR = _TEST_STATE_ROOT / "queue"
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
else:
    MEMORY_DIR = BASE_DIR / "memory"
    QUEUE_DIR = BASE_DIR / "queue"
LOCAL_TEST_OUT_DIR = BASE_DIR / "local_test_out"
ASSETS_FONTS_DIR = BASE_DIR / "assets" / "fonts"
TEST_FIXTURES_DIR = BASE_DIR / "assets" / "test_fixtures"
CUSTOM_SFX_DIR = BASE_DIR / "sfx"

STRATEGY_FILE = MEMORY_DIR / "strategy.json"
PUBLISHED_FILE = MEMORY_DIR / "published.json"
PUBLISHED_ARCHIVE_FILE = MEMORY_DIR / "published_archive.json"  # أرشيف المنشورات الأقدم بعد سقف PUBLISHED_ACTIVE_CAP
PUBLISHED_ACTIVE_CAP = 500
PUBLISHED_CORRUPT_LOCK_FILE = MEMORY_DIR / "published_corrupt.lock"
EMBEDDINGS_STORE_FILE = MEMORY_DIR / "embeddings_store.json"
USED_CLIPS_FILE = MEMORY_DIR / "used_clips.json"
MEDIA_CACHE_FILE = MEMORY_DIR / "media_cache.json"
MEDIA_QUOTA_FILE = MEMORY_DIR / "media_quota.json"
SERIES_STATE_FILE = MEMORY_DIR / "series_state.json"
SCHEDULE_STATE_FILE = MEMORY_DIR / "schedule_state.json"
HOOK_BANK_FILE = MEMORY_DIR / "hook_bank.json"
IDEA_REGISTRY_FILE = MEMORY_DIR / "idea_registry.json"  # سجل خفيف للأفكار الحديثة (حتى 500 فكرة: مستنية مراجعة / مرفوضة / منشورة) منفصل عن الميديا
IDEA_ARCHIVE_INDEX_FILE = MEMORY_DIR / "idea_archive_index.json"  # أرشيف فهرسي خفيف للأفكار الأقدم بعد سقف 500 (بلا ميديا) لمنع التكرار طويل المدى
SAFETY_LOG_FILE = MEMORY_DIR / "safety_log.json"
AUDIT_LOG_FILE = MEMORY_DIR / "audit_log.json"
# V4.46 (بند 4): أرشيف مضغوط (JSONL + gzip) لمدخلات audit_log الأقدم المهمة بعد التدوير.
AUDIT_LOG_ARCHIVE_FILE = MEMORY_DIR / "audit_log_archive.jsonl.gz"
# V4.46 (بند 2+5): ملف حالة صغير لكاش فحص حصة إنستجرام + وقت آخر قيد فشل للفحص.
IG_QUOTA_CACHE_FILE = MEMORY_DIR / "ig_quota_cache.json"
ANALYTICS_HISTORY_FILE = MEMORY_DIR / "analytics_history.json"
REVENUE_FILE = MEMORY_DIR / "revenue.json"
PUBLISH_INFLIGHT_FILE = MEMORY_DIR / "publish_inflight.json"
RETRY_QUEUE_FILE = MEMORY_DIR / "retry_queue.json"

PENDING_VOICE_REELS_FILE = MEMORY_DIR / "pending_voice_reels.json"  # ريلز محفوظة بنفس معرّفها بانتظار توفّر صوت مؤهّل
VOICE_ROTATION_STATE_FILE = MEMORY_DIR / "voice_rotation_state.json"  # حالة التدوير بين الأصوات الأربعة وسجل آخر راوٍ منشور فعلياً لكل منصة
STATE_LOCK_FILE = MEMORY_DIR / ".state.lock"
EVERGREEN_FILE = MEMORY_DIR / "evergreen_fallback.json"
OCCASIONS_FILE = MEMORY_DIR / "occasions.json"
PAUSED_FLAG_FILE = MEMORY_DIR / "paused.flag"
LAST_BUILD_REPORT_FILE = MEMORY_DIR / "last_build_report.json"
LAST_BATCH_MARKER = BASE_DIR / ".last_batch_pkg_ids.json"
# V4.45 (بند 3): نسخة الذاكرة الأسبوعية اللي بتتعمل في evolve_job على فرع memory-backup (tar.gz في جذر الريبو).
MEMORY_BACKUP_TAR_FILE = BASE_DIR / "memory_latest.tar.gz"
# V4.45 (بند 3): ملف حالة صغير بيتكتب لحظة إنشاء النسخة الاحتياطية في evolve_job وبيتكوميت على main
# (الملف نفسه موجود على فرع memory-backup بس)، فـcheck_tokens يقدر يقيس النسخة على main من غير ما يشوفها.
MEMORY_BACKUP_STATE_FILE = MEMORY_DIR / "memory_backup_state.json"


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_int(name: str, default: int, min_val: int, max_val: int) -> int:
    raw = env_str(name, "")
    if not raw:
        return max(min_val, min(max_val, int(default)))
    try:
        val = int(raw)
    except (ValueError, TypeError):
        print(f"[config] Invalid integer for {name}={raw!r} — falling back to default {default}")
        val = int(default)
    return max(min_val, min(max_val, val))


def env_float(name: str, default: float, min_val: float, max_val: float) -> float:
    raw = env_str(name, "")
    if not raw:
        return max(min_val, min(max_val, float(default)))
    try:
        val = float(raw)
    except (ValueError, TypeError):
        print(f"[config] Invalid float for {name}={raw!r} — falling back to default {default}")
        val = float(default)
    return max(min_val, min(max_val, val))


# V4.62: طابور إعادة توليد الحزم الفاشلة (5 دقائق → 15 → 30 وبعدها فشل حقيقي)، وسجل المواضيع الفاشلة.
# V4.63: نص عربي فيه كلمة إنجليزية عادي — الحروف الأجنبية (صيني/هندي/سيريلي…) بتتشال،
# والحزمة بتتلغي بس لو نسبتهم من إجمالي الحروف عدّت العتبة (وبحد أدنى عدد حروف) —
# يعني الرد فعلاً جه بلغة غلط.
TEXT_FOREIGN_RATIO_MAX = env_float("TEXT_FOREIGN_RATIO_MAX", 0.05, 0.01, 1.0)
# V4.63 (بند ٤): سقوف لكل مصدر ميديا (من توثيق كل مزوّد، مش تخمين — اتقرأت 21 ديسمبر 2026):
#   Pexels: "rate-limited to 200 requests per hour and 20,000 requests per month" (صفحة توثيق Pexels API).
#   Pixabay: "100 requests per 60 seconds" (صفحة توثيق Pixabay API).
# السقف العام الحالي (MEDIA_MAX_REQS_PER_REEL وحدود الميزانية بالساعة/اليوم) بيفضل شغال فوقهم.
MEDIA_SOURCE_CAPS = {
    "pexels": {"per_hour": 200, "per_month": 20000},
    "pixabay": {"per_60s": 100},
    # V4.64 (بند ١): Coverr على الفئة المجانية 50 طلب/ساعة (صفحة التسعير: "50 API requests / hour").
    "coverr": {"per_hour": 50},
}
# V4.64 (بند ١): التوزيع الوزني بين المصادر التلاتة (نسبة مئوية) — بيتطبق على المتاح فعلاً بس.
MEDIA_SOURCE_WEIGHTS = {"pexels": 45, "pixabay": 35, "coverr": 20}
# المشهد الأول لازم يكون 1080p على الأقل (كليب أقل من كده بيبان مشوّش أول ثانية).
MEDIA_FIRST_SCENE_MIN_HEIGHT = env_int("MEDIA_FIRST_SCENE_MIN_HEIGHT", 1080, 480, 2160)
# V4.66: كل مشهد لازم يكون بعرض 1080 على الأقل — الأقل بيترفض من الاختيار، مش بيتكبّر.
MEDIA_MIN_SOURCE_WIDTH = env_int("MEDIA_MIN_SOURCE_WIDTH", 1080, 480, 2160)
# إسناد Coverr مطلوب مرة واحدة في كابشن المنشور (مش لكل كليب) حسب ترخيص الفئة المجانية.
COVERR_ATTRIBUTION = "Videos by Coverr (coverr.co)"
TEXT_FOREIGN_MIN_LETTERS = env_int("TEXT_FOREIGN_MIN_LETTERS", 3, 1, 100)

GENERATION_RETRY_FILE = MEMORY_DIR / "generation_retry_queue.json"
# V4.77 (بند ١٢): طابور الإعادة محتاج سقف — ١٥٤ حزمة متراكمة كانت بتضرب المزوّدين المجانيين على
# مؤقت، فأول ما كولداون يخلص الحزمة اللي بعدها بترجّع القفل، والطابور نفسه بيمنع التعافي.
RETRY_QUEUE_MAX_ENTRIES = env_int("RETRY_QUEUE_MAX_ENTRIES", 20, 1, 500)
RETRY_QUEUE_MAX_AGE_HOURS = env_int("RETRY_QUEUE_MAX_AGE_HOURS", 24, 1, 720)
FAILED_TOPICS_FILE = MEMORY_DIR / "failed_topics.json"
# 0 في الاختبارات (بلا انتظار حقيقي) — القيم بالثواني زي ما طلب صاحب المشروع.
GENERATION_RETRY_BACKOFF_SEC = tuple(
    int(x) for x in env_str("GENERATION_RETRY_BACKOFF_SEC", "300,900,1800").split(",") if x.strip().isdigit()
) or (300, 900, 1800)
GENERATION_RETRY_MAX_ATTEMPTS = env_int("GENERATION_RETRY_MAX_ATTEMPTS", 3, 1, 5)
FAILED_TOPIC_COOLDOWN_DAYS = env_int("FAILED_TOPIC_COOLDOWN_DAYS", 7, 1, 60)
# V4.62: سقف مخرجات صريح لكل نداء LLM. كان مفيش max_tokens خالص في V4.61، فالموديل كان ممكن
# يقطع الرد (10 خطافات + 12 مشهد + الكابشن) ويطلع «سكريبت أقصر من المطلوب» أو JSON ناقص.
LLM_MAX_OUTPUT_TOKENS = env_int("LLM_MAX_OUTPUT_TOKENS", 8192, 512, 16384)
# ==================== V4.76 (بند ٢): ميزانيات الوقت من البيئة ====================
# كانت مثبتة في الكود (150/240/20/45)، فأي ضبط كان محتاج نسخة جديدة. بقت من متغيرات الريبو،
# والقيم الافتراضية هي نفس أرقام 4.75 بالظبط (مفيش تغيير سلوك غير مقصود).
# V4.78 (بند ٢١): الميزانية الكلية 300ث — التوليد الحقيقي بالموديلات المجانية بياخد 60–150ث،
# و240 كانت بتخلص قبل ما السلسلة توصل لمزوّد بيرد كامل.
# V4.78 (بند ١١٤): 300 → 720 عشان تسيب مجال للتوليد (600) وتحجز الباقي للصوت والفيديو.
LLM_TOTAL_BUDGET_SEC = env_float("LLM_TOTAL_BUDGET_SEC", 720.0, 60.0, 3600.0)
# V4.78 (بند ١١٤): ٢٤٠ث كانت قليلة لحزمة فيها ٧ مشاهد + تصحيح + مساعدات. ٦٠٠ث = نصيب
# المزوّد الأول ٢٤٠ + ٤×٩٠ للباقي.
LLM_GENERATION_BUDGET_SEC = env_float("LLM_GENERATION_BUDGET_SEC", 600.0, 60.0, 3600.0)
# V4.85 (بند ٢١٥): هامش أمان في قص الخطاف — القياس الحقيقي بعد النطق أعلى من التقدير بالكلمة.
HOOK_TRIM_SAFETY_SEC = env_float("HOOK_TRIM_SAFETY_SEC", 0.15, 0.0, 1.0)
# V5.05 (بند ٢٧٣): مهلة المزوّد الواحد (٩٠ث) رقم أمر به المالك في V4.78، فمش بتتغير هنا.
# اللي بيتغير: السقف الكلي لنداء السكريبت بقى ٩٠ ثانية، فسلسلة ٧ مزوّدين مستحيل تاخد ٩ دقايق.
LLM_PER_CALL_TIMEOUT_SEC = env_float("LLM_PER_CALL_TIMEOUT_SEC", 90.0, 5.0, 300.0)
# V4.95 (بند ٢٤٤): المكتبة هي خط الإنتاج والـLLM محاولة إضافية رخيصة فوقها — نداء السكريبت
# كله (سلسلة المزوّدين) لازم يقف عند السقف ده بدل ما ياكل ٢٠ دقيقة ويحرق التشغيل.
LLM_SCRIPT_ATTEMPT_BUDGET_SEC = env_float("LLM_SCRIPT_ATTEMPT_BUDGET_SEC", 90.0, 15.0, 300.0)
# V4.88 (بند ٢٢٨): وقت **محجوز** للتوليد. التشغيل الحقيقي وصل لـ`LLM_BUDGET: total=20s` في مسار
# كتابة السكريبت — لأن المساعدين (تشكيل/مراجعة/نحو) أكلوا الميزانية قبله، فالتوليد مالوش فرصة
# والحزمة نزلت للمكتبة (`generation=0`). المحجوز ده بيمنع أي نداء **اختياري** يلمس آخر دقيقتين.
LLM_GENERATION_TIME_RESERVE_SEC = env_float("LLM_GENERATION_TIME_RESERVE_SEC", 120.0, 0.0, 900.0)
LLM_BUDGET_SHORT_REEL_SEC = env_float("LLM_BUDGET_SHORT_REEL_SEC", 45.0, 5.0, 600.0)
LLM_PROVIDER_SLICE_MIN_SEC = env_float("LLM_PROVIDER_SLICE_MIN_SEC", 8.0, 1.0, 120.0)
# V4.78 (بند ٥٥): backoff على نفس المزوّد قبل تخطّيه (429/503 حدود خطة مجانية).
LLM_PROVIDER_RETRY_BACKOFF_SEC = (2.0, 8.0)
# V4.78 (بند ٦١): خطة groq المجانية بعد 14 ديسمبر 2026 = 10 RPM و100 طلب يومياً للمؤسسة.
LLM_DAILY_CALL_CAP = int(os.environ.get("LLM_DAILY_CALL_CAP", "100") or "100")
LLM_RETRY_AFTER_MAX_SEC = 30.0
LLM_PROVIDER_SLICE_MAX_SEC = env_float("LLM_PROVIDER_SLICE_MAX_SEC", 90.0, 5.0, 600.0)
# V4.78 (بند ٢١): نصيب المزوّد لازم يشيل توليد حقيقي. النداء الحقيقي بالموديلات المجانية 60–150ث،
# فالسقف القديم (12–20ث) كان بيقطع كل مزوّد قبل ما يخلّص: الأول 90ث، وكل اللي بعده 60ث.
# V4.78 (بند ١١٤): المزوّد الأول (groq — الوحيد المُثبت) بياخد نصيب أكبر ٢٤٠ث، والباقي ٩٠ث.
LLM_PROVIDER_SLICE_FIRST_SEC = env_float("LLM_PROVIDER_SLICE_FIRST_SEC", 240.0, 10.0, 600.0)
# V4.78 (بند ٧٧): 90ث لكل مزوّد — 60ث كانت بتقطع gemini قبل ما يخلّص (رد حقيقي 60–150ث).
LLM_PROVIDER_SLICE_LATER_SEC = env_float("LLM_PROVIDER_SLICE_LATER_SEC", 90.0, 10.0, 600.0)
# على نصيب ضيّق (مزوّد بطيء/متأخر في السلسلة) بنطلب مخرجات أصغر عشان الرد يخلص في الوقت —
# ٤٠٩٦ توكن كافية جداً لسكريبت ٧–١٢ مشهد (السكريبت كامل ≈ ١٢٠٠–١٥٠٠ توكن).
LLM_MAX_OUTPUT_TOKENS_SMALL = env_int("LLM_MAX_OUTPUT_TOKENS_SMALL", 4096, 512, 16384)
LLM_SMALL_OUTPUT_SLICE_THRESHOLD_SEC = env_float("LLM_SMALL_OUTPUT_SLICE_THRESHOLD_SEC", 90.0, 5.0, 600.0)
# V4.76 (بند ٣): سقف أقصر لمزوّد gemini تحديداً — نداء بطيء واحد (44.9ث) ماياكلش نصيب الباقي.
LLM_GEMINI_CALL_TIMEOUT_SEC = env_float("LLM_GEMINI_CALL_TIMEOUT_SEC", 90.0, 5.0, 300.0)
# V4.78 (بند ١١٤): سقف groq (المزوّد الأول) 240ث = نصيبه الكامل. النصيب الفعلي = min(سقف, نصيب)
# فلو السقف فضل 90 كان النصيب 240 بيتقص لـ90 ومش بيتنفذ.
LLM_GROQ_CALL_TIMEOUT_SEC = env_float("LLM_GROQ_CALL_TIMEOUT_SEC", 240.0, 5.0, 600.0)
LLM_OPENROUTER_CALL_TIMEOUT_SEC = env_float("LLM_OPENROUTER_CALL_TIMEOUT_SEC", 90.0, 5.0, 300.0)
# V4.74 (بند ١+٣): سقف نداءات الـLLM لكل حزمة — «٣ نداءات بالكتير»: كتابة + مراجعة + إصلاح.
# أي نداء اختياري (تشكيل إضافي/إعادة صياغة كلمة/فحص معنى) بيتخطى بهدوء لما السقف يخلص،
# والفحوص الحتمية (الطول/المدة/اللاتيني/عدد المشاهد/الهاشتاجات/JSON) مابتحتاجش نداء خالص.
# V4.78 (بند ٢٩): السقف 6 مش 3 — التوليد + إعادة المدة + إعادة JSON + تشكيل الخطاف + مراجعة + تصحيح كلمة.
# V4.78 (بند ١٠٧): ٦ → ١٠. النداءات المساعدة بقت على سقف منفصل، والـ١٠ بتسمح
# بنداء التوليد الأول + دورتي تصحيح كاملتين (كل دورة: مشاهد + إعادة محاولة) مع هامش.
# V4.78 (بند ١٢١): sprint mode — عدد ريلز في اليوم وعدد أيام السباقت.
SPRINT_REELS_PER_DAY = env_int("SPRINT_REELS_PER_DAY", 5, 1, 12)
SPRINT_DAYS = env_int("SPRINT_DAYS", 7, 1, 60)


# V5.26 (بند ٣٣٧): أمر المالك — سقف صريح ٥ نداءات لكل حزمة (بما فيها إعادات المحاولة).
LLM_CALLS_PER_PACKAGE_MAX = env_int("LLM_CALLS_PER_PACKAGE_MAX", 5, 1, 16)
# النداءات المحجوزة للخطوات الأساسية — الاختيارية ما تاكلش منها أبداً.
LLM_ESSENTIAL_CALL_RESERVE = env_int("LLM_ESSENTIAL_CALL_RESERVE", 4, 0, 10)
# ميزانية التوكِنز في الدقيقة للمزوّدين المجانيين (بتحدد max_tokens مع حجم البرومبت، مش 8192 دايماً).
LLM_PROVIDER_TPM_TOKENS = {
    "groq": env_int("LLM_TPM_GROQ", 6000, 1000, 200000),
    "gemini": env_int("LLM_TPM_GEMINI", 1000000, 1000, 4000000),
    "openrouter": env_int("LLM_TPM_OPENROUTER", 20000, 1000, 1000000),
    "cloudflare": env_int("LLM_TPM_CLOUDFLARE", 10000, 1000, 1000000),
}
LLM_OUTPUT_TOKENS_MIN = env_int("LLM_OUTPUT_TOKENS_MIN", 1024, 256, 8192)
# V4.78 (بند ٣٠): ميزانية جدار ساعة للحزمة كلها — جوب ٢٠ دقيقة، فبنقف عند ١٣ ونكمّل بمسار متدهور.
# V4.78 (بند ٣٥): مصدر واحد لزوج (مهلة الخطوة، ميزانية الحزمة) — عشان الوركفلو والإعداد ما يتفرّقوش.
# V4.99: الأرقام رجعت للحالة المعروفة-سليمة (خطوة ٢٠ دقيقة، ميزانية حزمة ٧٨٠ ثانية = ١٣ دقيقة،
# هامش ٣ دقايق) بعد ما الوركفلو اتقتل من GitHub بسبب تعديل الـconcurrency. تقليل الميزانية
# (خطوة ٩ / حزمة ٣٦٠) هيرجع في نسخة لوحده مع تعديل الوركفلو، مش هنا.
# V5.01 (بند ٢٦٧): قرار المالك — كل run يبني **حزمة واحدة، بمحاولة واحدة**، ويخرج. تشغيلة
# واحدة بحزمة واحدة أقصر من سقف الوقت، وفشل واحد مايحرقش باقي اليوم، والطابور بيتحرك.
SINGLE_PACKAGE_PER_RUN = env_str("SINGLE_PACKAGE_PER_RUN", "true").lower() == "true"
# V5.05 (بند ٢٧٢): سقف زمني لكل مرحلة — بيتقاس ويُطبع، ولو اتعدّى بيتسجل STAGE_CAP_EXCEEDED
# عشان نعرف المرحلة اللي بتحرق الوقت من الأرقام مش من التخمين.
STAGE_CAP_MEDIA_SEC = env_int("STAGE_CAP_MEDIA_SEC", 90, 10, 900)
STAGE_CAP_TTS_SEC = env_int("STAGE_CAP_TTS_SEC", 60, 10, 900)
STAGE_CAP_RENDER_SEC = env_int("STAGE_CAP_RENDER_SEC", 120, 10, 1800)
# V5.20 (بند ٣١٦): الريل الواحد محتاج ~١٢٠٠ث من أرقام التشغيل الحقيقي — 780ث كانت أصغر من الشغل.
PACKAGE_STEP_TIMEOUT_MIN = env_int("PACKAGE_STEP_TIMEOUT_MIN", 35, 10, 60)
PACKAGE_WALL_BUDGET_SEC = env_int("PACKAGE_WALL_BUDGET_SEC", 1500, 120, 3600)
# V5.15 (بند ٣٠٥): أقل وقت متبقي يسمح ببدء محاولة رندر كاملة (ميديا+صوت+رندر من قياس
# التشغيلات الحقيقية). أقل من كده = بدء شغل مستحيل يخلص، وده اللي قطع #1437 على -78.6ث.
PACKAGE_ATTEMPT_MIN_SEC = env_int("PACKAGE_ATTEMPT_MIN_SEC", 260, 60, 1200)
# أقل هامش مسموح بعد ما الميزانية تضرب (رندر/QA/نشر) — ٣ دقايق.
PACKAGE_WALL_HEADROOM_MIN = env_int("PACKAGE_WALL_HEADROOM_MIN", 3, 1, 15)


def package_timeout_plan() -> dict:
    """V4.78 (بند ٣٥): زوج المهلة/الميزانية + الهامش. `ok=False` يعني تعارض لازم يفشل في preflight."""
    step_sec = int(PACKAGE_STEP_TIMEOUT_MIN) * 60
    budget = int(PACKAGE_WALL_BUDGET_SEC)
    headroom = step_sec - budget
    need = int(PACKAGE_WALL_HEADROOM_MIN) * 60
    return {
        "step_timeout_min": int(PACKAGE_STEP_TIMEOUT_MIN),
        "step_timeout_sec": step_sec,
        "wall_budget_sec": budget,
        "headroom_sec": headroom,
        "headroom_required_sec": need,
        "ok": headroom >= need,
    }
# V4.78 (بند ٣٢): صوت بيفشل مرتين ورا بعض بيتخطى لساعات بدل ما يحرق كل محاولات الحزمة.
# V4.78 (بند ١٢٧): ٣ فشل متتالي قبل التخطي — الفشل الواحد ممكن يكون موجة 1006 مؤقتة،
# وبعد التخطي بيتسجل لبقية اليوم (١٦ ساعة) فمفيش محاولات ضايعة كل حزمة.
VOICE_FAILURES_TO_SKIP = env_int("VOICE_FAILURES_TO_SKIP", 3, 1, 6)
# V4.78 (بند ١٢٧): الراوي المعطّل بيتسجّل لبقية اليوم (١٦ ساعة) — بدل ما يضيّع ٣ محاولات كل حزمة.
VOICE_FAILURE_SKIP_HOURS = env_int("VOICE_FAILURE_SKIP_HOURS", 16, 1, 72)
# مهلة قصيرة قبل إعادة نفس الصوت مرة واحدة (close code 1006 موجة مؤقتة).
EDGE_TTS_QUICK_RETRY_SEC = env_float("EDGE_TTS_QUICK_RETRY_SEC", 2.0, 0.0, 30.0)
# V4.74 (بند ٢): مزوّد بيرجّع JSON مكسور مرتين متتاليتين بيتأجل **مؤقتاً** (مش قفل دائم).
LLM_BAD_JSON_DEFER_THRESHOLD = env_int("LLM_BAD_JSON_DEFER_THRESHOLD", 2, 1, 10)
LLM_BAD_JSON_DEFER_SEC = env_float("LLM_BAD_JSON_DEFER_SEC", 600.0, 30.0, 21600.0)
# V4.74 (بند ٢): إعادة واحدة بتعليمة «JSON بس» — بتتحسب **نفس** النداء مش نداء جديد.
LLM_JSON_RETRY_ENABLED = env_str("LLM_JSON_RETRY_ENABLED", "true").lower() in ("1", "true", "yes", "on")


# ==================== V4.53 (بند 2): وضع الأوفلاين/الاختبار المحلي ====================
# مصدر حقيقة واحد لكل الكود: في الوضع ده ممنوع أي نداء LLM أو شبكة من مسارات التوليد/الفحص.
# بيتفعّل من (أ) المتغير البيئي HEKAYAX_OFFLINE (بيتحط في وظيفة local_test في الوركفلو)،
# (ب) --offline / --mode local_test في main.py، (ج) أي تشغيل معزول عبر offline_mode_ctx.
OFFLINE_MODE = env_str("HEKAYAX_OFFLINE", "false").lower() in ("1", "true", "yes", "on")


def offline_mode() -> bool:
    """هل إحنا في وضع ممنوع فيه أي نداء شبكة/LLM (أوفلاين أو اختبار محلي)؟"""
    return bool(OFFLINE_MODE)


def set_offline_mode(enabled: bool) -> bool:
    """يفعّل/يقفل وضع الأوفلاين ويرجّع القيمة القديمة (للاسترجاع)."""
    global OFFLINE_MODE
    prev = bool(OFFLINE_MODE)
    OFFLINE_MODE = bool(enabled)
    return prev


@contextlib.contextmanager
def offline_mode_ctx(enabled: bool = True):
    """نطاق مؤقت لوضع الأوفلاين — بيرجّع الحالة القديمة بعد الخروج مهما حصل."""
    prev = set_offline_mode(bool(enabled) or bool(OFFLINE_MODE))
    try:
        yield offline_mode()
    finally:
        set_offline_mode(prev)


FFMPEG_RENDER_WORKERS = env_int("FFMPEG_RENDER_WORKERS", 1, 1, 4)

GEMINI_EMBEDDING_MODEL = env_str("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
EMBEDDING_DIM = env_int("EMBEDDING_DIM", 256, 128, 3072)
SEMANTIC_DUP_HIGH = env_float("SEMANTIC_DUP_HIGH", 0.88, 0.50, 0.99)
SEMANTIC_DUP_LOW = env_float("SEMANTIC_DUP_LOW", 0.75, 0.30, 0.95)

LOGO_PATH = env_str("LOGO_PATH", "logo.png")
LOGO_HEIGHT_CARD = env_int("LOGO_HEIGHT_CARD", 76, 60, 90)
LOGO_HEIGHT_REEL = env_int("LOGO_HEIGHT_REEL", 90, 60, 90)


def resolve_logo_path(configured: str | None = None) -> Path | None:
    raw = (configured if configured is not None else LOGO_PATH).strip() or "logo.png"
    p = Path(raw)
    search_bases = [p] if p.is_absolute() else [BASE_DIR / p, BASE_DIR / "assets" / p.name]
    for base_p in search_bases:
        if base_p.exists() and base_p.is_file():
            return base_p
        stem_path = base_p.with_suffix("")
        for ext in (".png", ".webp", ".jpg", ".jpeg", ".PNG", ".WEBP", ".JPG"):
            cand = stem_path.with_suffix(ext)
            if cand.exists() and cand.is_file():
                return cand
    return None


CHAT_ID = env_str("CHAT_ID")
MESSAGE_ID = env_str("MESSAGE_ID")
TELEGRAM_BOT_TOKEN = env_str("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHANNEL_ID = env_str("TELEGRAM_CHANNEL_ID")
AUTO_CROSSPOST_TG = env_str("AUTO_CROSSPOST_TG", "false").lower() == "true"
WORKER_URL = env_str("WORKER_URL")

GROQ_API_KEY = env_str("GROQ_API_KEY")
GEMINI_API_KEY = env_str("GEMINI_API_KEY")
OPENROUTER_API_KEY = env_str("OPENROUTER_API_KEY")
# V4.63: Pollinations اتشال نهائياً (بقى يطلب رصيد مدفوع) — السلسلة Gemini/Groq/OpenRouter بس.
# V4.78 (بند ٨٨): الافتراضي موديل موجود ومجاني وسريع — alias وهمي = مهلة ٩٠ث بلا رد.
PREFERRED_GEMINI_MODEL = env_str("GEMINI_MODEL", "gemini-flash-latest")

# V4.78 (بند ٨١): 20b الأول — أسرع وأخف في التفكير، و120b احتياطي.
GROQ_MODELS = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]

# V4.78 (بند ٨٤): سجل المزوّدين المتوافقين مع OpenAI — إضافة مزوّد جديد = سطر هنا، بلا كود جديد.
# كل مدخل: name, base_url, api_key_env, models, format (json_schema | json_object), enabled.
# cloudflare مجهّز وجاهز بس **مش مفعّل** (enabled=False) لحد ما عبدالله يأكّد.
LLM_OPENAI_COMPATIBLE_PROVIDERS = [
    {"name": "groq", "base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY",
     "models": ["openai/gpt-oss-20b", "openai/gpt-oss-120b"], "format": "json_schema", "enabled": True},
    {"name": "openrouter", "base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY",
     "models": ["google/gemma-4-31b-it:free"], "format": "json_object", "enabled": True},
    # V4.78 (بند ٨٥): مزوّدين إضافيين — الـbase_url والموديل متأكدين من توثيق المزوّد نفسه
    # (source في كل مدخل). لسه مش موصولين بالسلسلة: enabled=False لحد ما الجولة الجاية توصّلهم.
    {"name": "nvidia", "base_url": "https://integrate.api.nvidia.com/v1", "api_key_env": "NVIDIA_API_KEY",
     # V4.78 (بند ١١٣): llama-3.1-8b-instruct مات (410 end of life 2026-08-26) وdeepseek-v4-flash
     # مش في القايمة الحية. الموديلات دي من `GET https://integrate.api.nvidia.com/v1/models`
     # (اتقرت فعلياً ٣٠ ديسمبر ٢٠٢٦): gemma-3-12b-it instruct ١٢b، وبعدها gemma-3-4b-it الأسرع.
     "models": ["google/gemma-3-12b-it", "google/gemma-3-4b-it", "qwen/qwen4-35b-a3b"],
     "format": "json_object", "enabled": True,
     "verified_from": "https://integrate.api.nvidia.com/v1/models"},
    {"name": "zai", "base_url": "https://api.z.ai/api/paas/v4", "api_key_env": "ZAI_API_KEY",
     # V4.78 (بند ١٠٠): مجاني بس — glm-5.3-flash وglm-5.4 مدفوعين ($0.15/$0.50 لكل مليون).
     # المجاني على z.ai: glm-4.7-flash (أساسي) وglm-4.5-flash (بديل).
     "models": ["glm-4.7-flash", "glm-4.5-flash"], "format": "json_object", "enabled": True,
     "verified_from": "https://docs.z.ai/api-reference/llm/chat-completion"},
    # V5.28 (بند ٣٨٠): مطفّي افتراضياً — مزوّد بلا مفتاح وبلا أي التزام: أي حد على الشبكة
    # بيقدر يغيّر مخرجاته، ومفيش عقد خصوصية على نصوصنا. يتشغّل بمفتاح صريح بس.
    {"name": "pollinations", "base_url": "https://text.pollinations.ai/openai", "api_key_env": "",
     "models": ["openai"], "format": "json_object",
     "enabled": (str(os.environ.get("LLM_ENABLE_POLLINATIONS", "") or "").strip().lower()
                 in ("1", "true", "yes", "on")),
     "verified_from": "https://raw.githubusercontent.com/pollinations/pollinations/master/APIDOCS.md"},
    {"name": "cloudflare",
     "base_url": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
     "api_key_env": "CLOUDFLARE_API_TOKEN", "extra_env": ["CLOUDFLARE_ACCOUNT_ID"],
     "models": ["@cf/openai/gpt-oss-20b", "@cf/openai/gpt-oss-120b"], "format": "json_object",
     "enabled": True,
     "verified_from": "https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/"},
]


# V4.78 (بند ٨٦): ترتيب السلسلة المعتمد من الأقوى للأضعف — التنفيذ بيقرأ من هنا.
# V4.78 (بند ٩٩): الترتيب المعتمد — groq شغال فعلاً فالأول، وبعده zai/cloudflare/nvidia،
# وبعدهم gemini/openrouter، وpollinations آخر خط دفاع (بلا مفتاح).
# V4.83 (بند ٢٠٢): **الجودة قبل الحصة**. الحصص الرسمية بتقول إن Groq أصغر حوض (١٠٠ طلب/يوم،
# console.groq.com/docs/rate-limits) مقابل NVIDIA (10,000/يوم) وCloudflare (10,000 Neuron/يوم)،
# لكن Groq هو **الوحيد اللي عندنا دليل حقيقي إنه بيكتب عربي سليم** — كل الريلز اللي عدّت جاية منه،
# والبروب على pollinations طلّع تشكيل ٠.١١ بس. فمينفعش ننزّله لآخر الطابور قبل ما البروب يثبت
# إن مزوّد تاني بنفس الجودة — وإلا نكون بدّلنا مشكلة حصة بمشكلة محتوى أسوأ.
# إعادة الترتيب (NVIDIA/Cloudflare الأول) مستنية نتيجة `scripts/provider_arabic_probe.py` في Actions.
LLM_PROVIDER_ORDER = ["groq", "zai", "cloudflare", "nvidia", "gemini", "openrouter", "pollinations"]


def provider_registry_entry(name: str):
    """V4.78 (بند ٨٤): مدخل المزوّد من السجل، أو None لو مش مسجّل."""
    for _e in LLM_OPENAI_COMPATIBLE_PROVIDERS:
        if str(_e.get("name")) == str(name):
            return _e
    return None


def provider_credentials_present(entry: dict) -> bool:
    """V4.78 (بند ٨٤): كل المفاتيح المطلوبة موجودة؟"""
    try:
        keys = [entry.get("api_key_env")] + list(entry.get("extra_env") or [])
        return all(str(os.environ.get(k) or "").strip() for k in keys if k)
    except Exception:
        return False
# V4.44 (بند 2): اتشال gemma-3-27b-it — صفحته 404 والموديل discontinued ومش موجود في قايمة موديلات Gemini الحالية.
# V4.54 (بند 3): helium الأول (Gemini 4، صدر 18 ديسمبر 2026، مجاني على الفئة المجانية)،
# وبعده 3.8-flash، وبعده flash-lite كاحتياطي أخير. الترتيب هو ترتيب التجربة عند الفشل/الخطأ.
# GEMINI_MODEL لسه override: لو اتحط باسم موديل بيتجرب الأول (الافتراضي "auto" = احترم الترتيب ده).
# V4.78 (بند ٩٠): gemini-helium وgemini-3.8-flash كانوا أسماء مش موجودة في قائمة الحساب —
# الرد كان 404 بعد مهلة ٩٠ث. القائمة بقت أسماء حقيقية موجودة فعلاً.
# V4.78 (بند ٩٦): alias دوّار الأول (بيشاور على موديل شغال دايماً)، وبعده اسم محدّد.
GEMINI_TEXT_MODELS = ["gemini-flash-latest", "gemini-2.5-flash"]
# V4.44 (بند 1): بدائل OpenRouter المجانية. الأسماء القديمة (meta-llama/llama-3.3-70b-instruct:free
# و google/gemma-3-27b-it:free) اتلغت ومش موجودة في قايمة الموديلات المجانية.
# الأسماء دي متحقق منها مباشرة من openrouter.ai/api/v1/models?max_price=0 وكلها بتدعم response_format.
# V4.68 (بند ١): فحص حي على https://openrouter.ai/api/v1/models (488 موديل، 18 مجاني).
# الموديلين القديمين (google/gemma-4-31b-it:free و z-ai/glm-5.3:free) لسه مجانيين في القايمة
# بس عدّاد الـ24 ساعة عندهم 0 نجاح / 5 فشل — يعني مش شغالين فعلياً. البدائل تحت من نفس القايمة
# الحية: pricing = 0 للـprompt والـcompletion، و response_format موجود في supported_parameters
# (الكود بيبعت JSON mode)، وسياق مليون توكن. nvidia/nemotron-3.5-lightning:free اتشال من الاختيار
# لأنه مجاني بس من غير response_format، و openrouter/free راوتر احتياطي لموديل مجاني شغال.
OPENROUTER_TEXT_MODELS = [
    "prime-intellect/intellect-4:free",
    "particle-ai/particle-1:free",
    "openrouter/free",
]

# V4.63: Cloudflare Workers AI كرابع مزوّد — آخر السلسلة بعد OpenRouter.
# مجاني على خطة Workers Free: 10,000 Neurons/يوم (حدود كلاودفلير الرسمية، اتقرأت من صفحة التسعير 21 ديسمبر 2026).
# الـendpoint متوافق مع OpenAI: /client/v4/accounts/{account_id}/ai/v1/chat/completions.
# الموديلات دي من الفئة المجانية وقت التنفيذ (gpt-oss-120b وllama-3.3-70b وqwen3-30b) —
# موديلات glm-5.x/kimi/deepseek-v4 محتاجة Workers Paid فممنوعة هنا. الفحص الدوري في بند (١٠).
CLOUDFLARE_ACCOUNT_ID = env_str("CLOUDFLARE_ACCOUNT_ID")
CLOUDFLARE_API_TOKEN = env_str("CLOUDFLARE_API_TOKEN")
CF_TEXT_MODELS = ["@cf/openai/gpt-oss-120b", "@cf/meta/llama-3.3-70b-instruct-fp8-fast", "@cf/qwen/qwen3-30b-a3b-fp8"]
CF_CALL_TIMEOUT_SEC = env_float("CF_CALL_TIMEOUT_SEC", 20.0, 5.0, 60.0)
# V4.63 (بند ٢): موديلات الصوت الخاصة بجيميني اتشالت — مفيش أي مزوّد صوت بديل في المنظومة.

# V4.49 (بند 4): مدة الريل ثابتة 45–60 ثانية — اتشال ab_test والمدد 25–35 و60–85 نهائياً.
REEL_DURATION_MODE = "standard"
# V4.67: الغلاف المصمم لكل ريل — cover_url هو الافتراضي (كان thumb_offset).
REEL_COVER_MODE = env_str("REEL_COVER_MODE", "cover_url").lower()

# V4.78 (بند ٢٣): الخطاف لازم يخلص جوه أول 3 ثواني (قاعدة عبدالله: «خطاف قوي جداً في أول 3 ثواني»).
# المدة بتتحسب من نفس معدل النطق المستخدم في معايرة المدة (ARABIC_CHARS_PER_SEC).
# V4.80 (بند ١٨٢): قرار عبدالله — الرسومات اتلغت. الخلفيات سادة والنص عليها، والكود
# موجود بس مطفي. أي مسار بيرسم رسمة لازم يتحقق من الفلاج ده قبل ما يشتغل.
ILLUSTRATIONS_ENABLED = env_str("ILLUSTRATIONS_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
# V4.79 (بند ١٧٥): الحد الأدنى الواقعي للنص — أقل من كده يترفض ويتولد تاني بدل ما يكمّل.
# الحد الأدنى ده فلتر سريع للنص الفاضي (Groq رجّع ١٠١ حرف لـ٧ مشاهد = ١٤.٤/مشهد).
# الحارس الحقيقي للطول هو بوابة المدة بعد كده — الهدف هنا نفشل فوراً وبرسالة واضحة.
SCRIPT_MIN_CHARS_PER_SCENE = env_int("SCRIPT_MIN_CHARS_PER_SCENE", 18, 10, 120)
HOOK_MAX_SEC = env_float("HOOK_MAX_SEC", 3.25, 1.0, 10.0)
# V4.78 (بند ١٦٤): تسامح ±٠.٢٥ ث على نافذة الخطاف، ومعدّل الكلام بالكلمات مش بالمدة المقاسة.
HOOK_TOLERANCE_SEC = env_float("HOOK_TOLERANCE_SEC", 0.25, 0.0, 1.0)
HOOK_WORDS_PER_SEC = env_float("HOOK_WORDS_PER_SEC", 2.6, 1.5, 4.5)

# V4.78 (بند ٢٥): المحور الآمن اللي بنرجعله لما مفيش دليل على محور معيّن (حكاية وعبرة = الأعم).
SAFE_PILLAR_FALLBACK = "story_moral"

# V4.78 (بند ٢٦): حارس الخصوصية — القاعدة الأصعب عند عبدالله: «محدش يعرف إني عامل الصفحة».
# القائمة في الإعداد مش في المنطق، فبتتوسّع من غير ما نلمس الكود. المطابقة على نص مُطبّع
# (بدون تشكيل، أ/إ/آ -> ا، لاتيني lowercase، أرقام بدون + أو مسافات).
PERSONAL_IDENTIFIER_TERMS = {
    "name": ("عبدالله", "عبد الله", "عبداللَّه", "البيك", "abdullah", "elbeek", "el-beek"),
    "phone": ("201030485118", "01030485118", "1030485118"),
    "city": ("الإسكندرية", "اسكندرية", "alexandria", "سموحة", "سموحه"),
    "school": ("moe.edu.eg", "northsinai1", "3675751"),
    "job": (),
    "volunteering": ("الهلال الأحمر", "الهلال الاحمر", "بنك الطعام", "red crescent", "food bank"),
    "family": ("خالد محمد", "khaled mohammed"),
    # V4.78 (بند ٢٧): المكان فئة لوحده — مسموح كموضوع (جغرافيا/تاريخ)، ممنوع كإشارة شخصية.
    "place": ("شمال سيناء", "شمال سينا"),
}

# V4.78 (بند ٢٧): صيغ المتكلم اللي بتحوّل المكان لإشارة شخصية (أنا من… / شغلي في… / ساكن…).
PERSONAL_FIRST_PERSON_MARKERS = (
    "أنا", "انا", "عندنا", "مدينتي", "مدينتى", "ساكن", "أسكن", "اسكن", "بيتي", "بيتى",
    "شغلي", "شغلى", "مدرستي", "مدرستى", "أعمل", "اعمل", "مولود", "بلدي", "بلدى",
    "منطقتي", "منطقتى", "جيراني", "جيرانی", "أهلي", "اهلي", "أسرتي", "اسرتي",
)

# V4.67 (بند ٧): ممنوع نشر معاينة تليجرام (crf23) كأنها ماستر. الافتراضي منع تام.
ALLOW_PREVIEW_AS_MASTER = env_str("ALLOW_PREVIEW_AS_MASTER", "false").lower() == "true"
REEL_THUMB_OFFSET_MS = env_int("REEL_THUMB_OFFSET_MS", 500, 0, 5000)
# V4.49 (بند 14): #fyp أول هاشتاج دايماً (اتشال التبادل ab_test).
INCLUDE_FYP_HASHTAG = "true"
# V4.69 (عيب ٣): هاشتاج العلامة كان بيتكتب بأشكال مختلفة (#حكايةX، #حكاية_إكس، #حكاية_X).
# الشكل القانوني واحد هنا، وأي شكل تاني بيتحوّل ليه قبل النشر أو إعادة إرسال المعاينة.
BRAND_HASHTAG_AR = "#حكايةX"
BRAND_HASHTAG_EN = "#HekayaX"
BRAND_HASHTAG_VARIANTS = (
    "#حكاية_إكس", "#حكاية_X", "#حكايه_إكس", "#حكايهX", "#حكايةإكس", "#حكايه_X", "#حكايهإكس",
    "#حكاية_اكس", "#حكايه_اكس", "#حكاية إكس", "#حكاية X",
)
SOURCE_VERIFICATION_ENABLED = env_str("SOURCE_VERIFICATION_ENABLED", "true").lower() == "true"
# V4.52 (بند 1): التحقق الحرفي من الاقتباسات بنداء شبكة حقيقي — الافتراضي شغّال، ولو اتعطّل الاقتباس بيترفض (fail-closed).
QUOTE_VERIFICATION_ENABLED = env_str("QUOTE_VERIFICATION_ENABLED", "true").lower() == "true"
QUOTE_VERIFICATION_TIMEOUT_SEC = env_int("QUOTE_VERIFICATION_TIMEOUT_SEC", 12, 3, 30)

# ==================== V4.52 (بند 3): فحص الكلمات العربية المشوّهة ====================
# كلمة مشوّهة زي «أحدهق» (بدل «أحد») كل حروفها عربية، فحارس الحروف مش بيمسكها. الفحص هنا على
# مستوى الكلمة: قايمة كلمات عربية + تصحيح حتمي ضيق + حكم لغوي من نفس مزوّدي الـAI المجانيين.
# الإيجابية الكاذبة (رفض نص سليم) أغلى من تفويت خطأ، فكل مسار «مش متأكد» بيعدّي النص ويسجّل الحالة.
WORD_INTEGRITY_ENABLED = env_str("WORD_INTEGRITY_ENABLED", "true").lower() == "true"
# V4.69 (عيب ٢): حارس المعنى — كلمة صحيحة إملائياً بس غلط في السياق (التاني/التأني).
# المسح الحتمي شغّال دايماً؛ مراجعة الموديل الرخيصة اختيارية (لو فشلت مفيش حجب بلا دليل).
MEANING_GUARD_ENABLED = env_str("MEANING_GUARD_ENABLED", "true").lower() == "true"
MEANING_LLM_REVIEW_ENABLED = env_str("MEANING_LLM_REVIEW_ENABLED", "true").lower() == "true"
# مهلة نداء مراجعة المعنى — قصيرة عن قصد: ده فحص رخيص مش توليد.
MEANING_REVIEW_TIMEOUT_SEC = env_int("MEANING_REVIEW_TIMEOUT_SEC", 25, 5, 60)
# الحكم اللغوي بالـLLM (مجاني — نفس المزوّدين الموجودين). لو اتقفل أو مفيش مفاتيح، الفحص بيعدّي
# الكلمات المجهولة ويسجلها «غير متحقق منها» (fail-open) بدل ما يرفض نص سليم.
WORD_INTEGRITY_LLM_ENABLED = env_str("WORD_INTEGRITY_LLM_ENABLED", "true").lower() == "true"
WORD_INTEGRITY_TIMEOUT_SEC = env_int("WORD_INTEGRITY_TIMEOUT_SEC", 20, 5, 60)
# أقصى عدد كلمات مجهولة بتتبعت في نداء لغوي واحد لكل حزمة.
WORD_INTEGRITY_MAX_LLM_WORDS = env_int("WORD_INTEGRITY_MAX_LLM_WORDS", 40, 1, 200)
# أكتر من كده تصحيحات في حزمة واحدة = النص كله مشوّه -> إعادة توليد.
WORD_INTEGRITY_MAX_CORRECTIONS = env_int("WORD_INTEGRITY_MAX_CORRECTIONS", 8, 1, 50)
# التصحيح الحتمي (suffix noise) مسموح بس لو الكلمة من غير آخر حرفين ترتيبها في القايمة <= الرقم ده.
WORD_INTEGRITY_AUTOFIX_MAX_RANK = env_int("WORD_INTEGRITY_AUTOFIX_MAX_RANK", 300, 50, 20000)
# ونهاية الكلمة (آخر حرفين) لازم تكون نادرة في القايمة (نسبة ظهور <= النسبة دي).
WORD_INTEGRITY_TAIL_MAX_SHARE = env_float("WORD_INTEGRITY_TAIL_MAX_SHARE", 0.001, 0.00001, 0.05)
# سقف الكلمات المتعلَّمة في memory/word_lexicon.json (الأحدث يفوز).
WORD_INTEGRITY_LEARNED_MAX = env_int("WORD_INTEGRITY_LEARNED_MAX", 4000, 200, 50000)
# قايمة الكلمات العربية (مبنية من FrequencyWords — أعلى 150 ألف كلمة) + القايمة المسموحة اليدوية.
WORD_LEXICON_FILE = BASE_DIR / "assets" / "lexicon" / "ar_words.txt"
WORD_LEXICON_ALLOW_FILE = BASE_DIR / "assets" / "lexicon" / "ar_allow.txt"
# V4.73 (بند ٣): أقصى عدد كلمات «غير معروفة» بتتسجل للمراجعة في حزمة واحدة (تنبيه في التقرير).
WORD_UNKNOWN_REVIEW_MAX = env_int("WORD_UNKNOWN_REVIEW_MAX", 12, 1, 100)
# V4.96 (بند ٢٥٥): كلمة واحدة مش في المعجم مش سبب حجب نشر. الحجب بنسبة الكلمات المجهولة
# (٨٪ افتراضيًا)، والكلمات العربية السليمة اللي عدّت النسبة بتتعلّم في الكاش وبتوسّع القاموس.
WORD_UNKNOWN_MAX_RATIO = env_float("WORD_UNKNOWN_MAX_RATIO", 0.08, 0.01, 0.50)
WORD_UNKNOWN_AUTOLEARN = env_str("WORD_UNKNOWN_AUTOLEARN", "true").lower() == "true"
# الكاش المتعلَّم (كلمات اتأكدت وحكم لغوي وتصحيحات) — بيتكوميت مع memory/ زي باقي الحالة.
WORD_LEXICON_LEARNED_FILE = MEMORY_DIR / "word_lexicon.json"

# ==================== V4.54 (بند 4): الفحص اللغوي (نحو + إملاء) ====================
# فحص قبل الرندر/النشر بيمسك أخطاء المطابقة والهمزات والإملاء الشائعة في الكابشن والشرائح والسرد.
# السياسة: **ما بيرفضش أي حزمة** — بيصحح القاطع بس (الحتمي الأول)، ويسجّل الباقي «غير متحقق منه».
# الإيجابية الكاذبة (رفض/تعديل نص سليم) أغلى من تفويت خطأ، فممنوع نلمس أسلوب الكاتب.
GRAMMAR_GUARD_ENABLED = env_str("GRAMMAR_GUARD_ENABLED", "true").lower() in ("1", "true", "yes", "on")
# الحكم اللغوي بالـLLM (نفس المزوّدين المجانيين). لو اتقفل أو مفيش مفاتيح: الحتمي بس، والباقي يعدي.
GRAMMAR_GUARD_LLM_ENABLED = env_str("GRAMMAR_GUARD_LLM_ENABLED", "true").lower() in ("1", "true", "yes", "on")
GRAMMAR_GUARD_TIMEOUT_SEC = env_int("GRAMMAR_GUARD_TIMEOUT_SEC", 20, 5, 60)
# أقصى عدد حروف بتتبعت في نداء لغوي واحد لكل حزمة (كابشن + شرائح + سرد).
GRAMMAR_GUARD_MAX_LLM_CHARS = env_int("GRAMMAR_GUARD_MAX_LLM_CHARS", 2500, 200, 20000)
# أكتر من كده تصحيحات في حزمة واحدة = النص محتاج مراجعة بشرية (بيتسجل، ومفيش رفض).
GRAMMAR_GUARD_MAX_CORRECTIONS = env_int("GRAMMAR_GUARD_MAX_CORRECTIONS", 12, 1, 200)

# ==================== V4.55 (بند 6): كل ادعاء واقعي لازم مصدر متحقق ====================
# العيب المرصود: ادعاء علمي بلا مصدر عدّى كـ«صياغة أصلية». البوابة هنا بتجيب مصدراً حقيقياً
# (ويكيبيديا ar/en + OpenLibrary/Crossref) وتتحقق إن نصه بيسند الادعاء فعلاً، والمصدر بيظهر
# في الكابشن. الكلام التأملي/النصيحة/الأمثال بيمر بلا مصدر — المطلوب الادعاءات الواقعية بس.
SOURCE_GROUNDING_ENABLED = env_str("SOURCE_GROUNDING_ENABLED", "true").lower() in ("1", "true", "yes", "on")
# نسبة كلمات الادعاء الأساسية اللي لازم تكون موجودة في المصدر (تطابق معنى/مصطلحات مش حرفي).
SOURCE_GROUNDING_MIN_SUPPORT = env_float("SOURCE_GROUNDING_MIN_SUPPORT", 0.60, 0.30, 1.0)

# ==================== إعدادات الصوت المقفلة (V4.16: تدوير 4 أصوات عبر edge-tts فقط) ====================
VOICE_ROTATION_POOL = [
    {"id": "ar-SA-HamedNeural", "name_ar": "حامد"},
    {"id": "ar-BH-AliNeural", "name_ar": "علي"},
    {"id": "ar-QA-MoazNeural", "name_ar": "معاذ"},
    {"id": "ar-EG-ShakirNeural", "name_ar": "شاكر"},
]
VOICE_ROTATION_IDS = [v["id"] for v in VOICE_ROTATION_POOL]
VOICE_LABELS_AR = {v["id"]: v["name_ar"] for v in VOICE_ROTATION_POOL}
NARRATOR_VOICE = VOICE_ROTATION_IDS[0]  # الافتراضي/الأول في التدوير: ar-SA-HamedNeural
# V4.63 (بند ٢): مزوّد صوت واحد بس — edge-tts بالأصوات الأربعة المعتمدة.
# سلسلة البدائل (Gemini TTS / Piper) اتشالت من الكود نهائياً: مفيش أي مزوّد صوت تاني،
# وفشل الأصوات الأربعة معناه الريل يتحفظ وينتظر توفّر الصوت (محرك الهولد — بند ١).
TTS_PROVIDER = "edge"
VOICE_SPEED = env_float("VOICE_SPEED", 1.0, 0.75, 1.80)
# V4.63 (بند ١): محرك الهولد الحقيقي. مفيش سقف محاولات طول ما السبب انقطاع مزوّد؛
# السقف زمني (72 ساعة) وبعده الفكرة ترجع للمخزون. التأخير التصاعدي بيتقفل على 120 دقيقة.
VOICE_HOLD_MAX_HOURS = env_int("VOICE_HOLD_MAX_HOURS", 72, 1, 168)
VOICE_RETRY_BACKOFF_MIN = env_int("VOICE_RETRY_BACKOFF_MIN", 30, 5, 240)
VOICE_RETRY_BACKOFF_MAX_MIN = env_int("VOICE_RETRY_BACKOFF_MAX_MIN", 120, 15, 720)
# فحص توفّر edge-tts: مهلة قصيرة + كاش 10 دقايق (عشان التشغيل المجدول مايستهلكش حصة الـLLM وهو مش هيقدر ينطق).
TTS_PROBE_TIMEOUT_SEC = env_float("TTS_PROBE_TIMEOUT_SEC", 12.0, 3.0, 60.0)
TTS_PROBE_CACHE_SEC = env_int("TTS_PROBE_CACHE_SEC", 600, 60, 7200)
TTS_PROBE_HOST = env_str("TTS_PROBE_HOST", "speech.platform.bing.com")
TTS_PROBE_FILE = MEMORY_DIR / "tts_probe.json"
VOICE_RETRY_MAX_ATTEMPTS = 0  # V4.63: صفر = بلا سقف (بيتسجل للمعلومة فقط)

PEXELS_API_KEY = env_str("PEXELS_API_KEY")
PIXABAY_API_KEY = env_str("PIXABAY_API_KEY")
# V4.64 (بند ١): مفتاح Coverr (بيتبعت في هيدر x-api-key — توثيق Coverr /docs/auth).
COVERR_API_KEY = env_str("COVERR_API_KEY")
# V4.81 (بند ١٨٦): ترخيص Coverr للـAPI المجاني بيلزم إسناد في كابشن كل بوست (راجعه صاحب
# المشروع على coverr.co/license). فبنقفل المصدر افتراضياً، ولو اتفتح الإسناد بيرجع تلقائياً.
COVERR_ENABLED = env_str("COVERR_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")

# V4.44 (بند 9): أقصى مدة انتظار inline لرد 429 من تليجرام قبل ما نسلّم الرد للمُجدوِل.
# أي retry_after أطول من كده بيرجع للمتصل عشان يتحسم في retry_queue (منع تعليق تشغيل Actions لثواني طويلة).
TG_429_MAX_INLINE_WAIT_SEC = env_int("TG_429_MAX_INLINE_WAIT_SEC", 30, 0, 300)

# V4.45 (بند 2): حدود نشر إنستجرام. لو الاستخدام وصل العتبة دي من السقف (quota_usage/quota_total
# أو هيدر X-Business-Use-Case-Usage) بنأجّل الحزمة للدورة اللي بعدها بدل ما النشر يفشل.
IG_QUOTA_DEFER_PERCENT = env_int("IG_QUOTA_DEFER_PERCENT", 80, 1, 100)
IG_QUOTA_DEFER_DELAY_SEC = env_int("IG_QUOTA_DEFER_DELAY_SEC", 1800, 300, 86400)
# مفتاح إيقاف الحماية (افتراضي مفعّل). لما يتقفل: مفيش أي نداء graph للحدود والنشر بيكمل زي V4.44.
IG_QUOTA_GUARD_ENABLED = env_str("IG_QUOTA_GUARD_ENABLED", "true").lower() in ("1", "true", "yes", "on")

# V4.46 (بند 2): كاش قصير لنتيجة الفحص الناجحة (بدون تأجيل) عشان حزمتين ورا بعض في نفس الدورة
# مايضربوش Graph مرتين. بينتهي بالتوقيت، وأي فشل في الفحص ممنوع يتخزّن.
IG_QUOTA_CACHE_TTL_SEC = env_int("IG_QUOTA_CACHE_TTL_SEC", 90, 60, 120)
# V4.46 (بند 3): تأخير إعادة المحاولة بعد تأجيل إنستجرام محسوب من `quota_duration` أو
# `estimated_time_to_regain_access` الراجعين من نداء الحدود، بأرضية وسقف معقولين.
IG_QUOTA_DEFER_DELAY_MIN_SEC = env_int("IG_QUOTA_DEFER_DELAY_MIN_SEC", 300, 60, 3600)
IG_QUOTA_DEFER_DELAY_MAX_SEC = env_int("IG_QUOTA_DEFER_DELAY_MAX_SEC", 21600, 600, 86400)
# V4.46 (بند 5): قيد audit واحد كل الفترة دي عند فشل نداء فحص الحصة نفسه (تتبع معدل الفشل بلا ضجيج).
IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC = env_int("IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC", 3600, 300, 86400)

# V4.46 (بند 4): تدوير audit_log — الملف الحالي بيفضل محدود في الحجم وعدد الصفوف،
# والأقدم المهم (نشر/فشل/قرارات) بيتنقل لأرشيف gzip بدل ما يتشال خالص.
AUDIT_LOG_MAX_ENTRIES = env_int("AUDIT_LOG_MAX_ENTRIES", 500, 100, 5000)
AUDIT_LOG_KEEP_ENTRIES = env_int("AUDIT_LOG_KEEP_ENTRIES", 400, 50, 5000)
AUDIT_LOG_MAX_BYTES = env_int("AUDIT_LOG_MAX_BYTES", 524288, 65536, 20971520)
AUDIT_LOG_ARCHIVE_MAX_ENTRIES = env_int("AUDIT_LOG_ARCHIVE_MAX_ENTRIES", 20000, 500, 200000)

# V4.47 (بند 4): لما الأرشيف يكبر عن العتبة دي، إضافة القيود الجديدة بتبقى append (عضو gzip جديد في آخر
# الملف) بدل إعادة كتابة الأرشيف كله؛ صيغة gzip JSONL المقروءة زي ما هي لأن gzip.open بيقرا كل الأعضاء.
AUDIT_LOG_ARCHIVE_APPEND_MIN_ENTRIES = env_int("AUDIT_LOG_ARCHIVE_APPEND_MIN_ENTRIES", 1000, 100, 200000)
AUDIT_LOG_ARCHIVE_APPEND_MIN_BYTES = env_int("AUDIT_LOG_ARCHIVE_APPEND_MIN_BYTES", 262144, 4096, 20971520)

# V4.45 (بند 3): حدود حجم الريبو. memory/ مجلد JSON فقط (الميديا في درايف/تليجرام) وبعد سقف
# PUBLISHED_ACTIVE_CAP=500 منشور + 500 فكرة الحجم الطبيعي بيفضل في حدود ميجابايتات؛ 25MB معناها
# إن حاجة غريبة (ميديا/لوج) اتنسخت جوه المجلد. النسخة الأسبوعية tar.gz بتتكرر كل جمعة في فرع
# memory-backup، فـ50MB في الأسبوع = حوالي 2.6GB في تاريخ الريبو في السنة.
MEMORY_DIR_WARN_MB = env_int("MEMORY_DIR_WARN_MB", 25, 1, 4096)
MEMORY_BACKUP_TAR_WARN_MB = env_int("MEMORY_BACKUP_TAR_WARN_MB", 50, 1, 4096)

GDRIVE_CLIENT_ID = env_str("GDRIVE_CLIENT_ID")
GDRIVE_CLIENT_SECRET = env_str("GDRIVE_CLIENT_SECRET")
GDRIVE_REFRESH_TOKEN = env_str("GDRIVE_REFRESH_TOKEN")
GDRIVE_FOLDER_ID = env_str("GDRIVE_FOLDER_ID")
# V4.71: Service Account كطريقة مصادقة أولى لـDrive (بديل OAuth اللي بيفشل بـinvalid_grant/unauthorized_client).
# المحتوى الكامل لملف الـJSON في سر واحد؛ لو موجود بياخد الأولوية على client_id/secret/refresh_token.
GDRIVE_SERVICE_ACCOUNT_JSON = env_str("GDRIVE_SERVICE_ACCOUNT_JSON", "")
GDRIVE_SA_SCOPE = env_str("GDRIVE_SA_SCOPE", "https://www.googleapis.com/auth/drive")
GDRIVE_SA_TOKEN_URI = env_str("GDRIVE_SA_TOKEN_URI", "https://oauth2.googleapis.com/token")
# V4.44 (بند 4 + بند 7): سياسة الاحتفاظ بماستر الريل على درايف + عتبة تنبيه المساحة.
MASTER_ARCHIVE_DAYS = env_int("MASTER_ARCHIVE_DAYS", 7, 1, 90)
GDRIVE_QUOTA_ALERT_PERCENT = env_int("GDRIVE_QUOTA_ALERT_PERCENT", 80, 50, 100)

IG_USER_ID = env_str("IG_USER_ID")
IG_ACCESS_TOKEN = env_str("IG_ACCESS_TOKEN")
FB_PAGE_ID = env_str("FB_PAGE_ID")
FB_PAGE_TOKEN = env_str("FB_PAGE_TOKEN")
META_APP_ID = env_str("META_APP_ID")
META_APP_SECRET = env_str("META_APP_SECRET")

IDEM_URL = env_str("IDEM_URL") or env_str("CLOUDFLARE_KV_URL")
CLOUDFLARE_KV_URL = IDEM_URL  # اسم قديم مدعوم مؤقتاً للتوافق الخلفي (V4.32)
IDEM_TOKEN = env_str("IDEM_TOKEN")
IDEM_ALLOW_UNCONFIGURED = env_str("IDEM_ALLOW_UNCONFIGURED").lower() in ("1", "true", "yes", "on")

HTTP_GET = requests.Session()
_get_retry = Retry(
    total=2,
    backoff_factor=1.5,
    status_forcelist=[500, 502, 503, 504],
    allowed_methods=["GET"],
    raise_on_status=False,
)
_get_adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=_get_retry)
HTTP_GET.mount("https://", _get_adapter)
HTTP_GET.mount("http://", _get_adapter)

HTTP_POST = requests.Session()
_post_adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0)
HTTP_POST.mount("https://", _post_adapter)
HTTP_POST.mount("http://", _post_adapter)

# V4.44 (بند 4): جلسة مستقلة للحذف من Google Drive (بلا أي retry تلقائي — الحذف بيتعامل مع 404 كنجاح).
HTTP_DELETE = requests.Session()
HTTP_DELETE.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=4, max_retries=0))
HTTP_DELETE.mount("http://", HTTPAdapter(pool_connections=4, pool_maxsize=4, max_retries=0))


# V5.28 (بند ٣٤٥): التنقية بتتبني من البيئة نفسها مش من قايمة ثابتة. القايمة القديمة كانت
# ناقصة مفاتيح المزوّدين الجديدة (ZAI/NVIDIA/CLOUDFLARE/Pollinations توكنز)، وأي مزوّد
# يتضاف بعدها كان هيطبع مفتاحه خام في اللوج. أي env اسمه فيه KEY/TOKEN/SECRET/PASSWORD/
# CREDENTIAL/PASS/JSON بيتنقّى تلقائياً، ومعاه قيم سجل المزوّدين (api_key_env + extra_env).
_SECRET_NAME_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "PASS", "JSON")


def _secret_values() -> list:
    vals = []
    try:
        for name, val in os.environ.items():
            up = str(name).upper()
            if not any(h in up for h in _SECRET_NAME_HINTS):
                continue
            if val and len(str(val)) >= 8:
                vals.append(str(val))
    except Exception:  # noqa: BLE001
        pass
    try:
        for _e in LLM_OPENAI_COMPATIBLE_PROVIDERS:
            for _k in [str(_e.get("api_key_env") or "")] + [str(x) for x in (_e.get("extra_env") or [])]:
                _v = os.environ.get(_k, "") if _k else ""
                if _v and len(str(_v)) >= 8:
                    vals.append(str(_v))
    except Exception:  # noqa: BLE001
        pass
    for s in (
        TELEGRAM_BOT_TOKEN, GROQ_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY,
        PEXELS_API_KEY, PIXABAY_API_KEY, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN,
        IG_ACCESS_TOKEN, FB_PAGE_TOKEN, META_APP_SECRET, IDEM_TOKEN,
    ):
        if s:
            vals.append(str(s))
    # الأطول الأول: منع تنقية جزئية تسيب بقية سر أطول
    return sorted({v for v in vals if v and len(v) >= 8}, key=len, reverse=True)


def redact_secrets(text: str) -> str:
    out = str(text or "")
    for s in _secret_values():
        if s in out:
            out = out.replace(s, "[REDACTED]")
    return out


# ==================== V4.64 (بند ٤): توزيع الشغل بالتوع (routing ثابت task←سلسلة) ====================
# ممنوع يتحرك أبداً (دقة وأمانة، مش إبداع): التحقق من المصادر، التشكيل، محكّم التشابه، كتابة السكريبت.
PROTECTED_TASKS = ("source_verification", "diacritics", "similarity_judge", "script_writing")
def parse_provider_chain(raw) -> list[str]:
    """V4.76 (بند ١): ترتيب المزوّدين من نص env — أسماء معروفة بس، وبلا تكرار، وباقي السلسلة في الآخر."""
    # V4.78 (بند ٩٩): الأسماء المعروفة بقت من الترتيب المعتمد (سبعة مزوّدين).
    known = tuple(LLM_PROVIDER_ORDER)
    out: list[str] = []
    for part in str(raw or "").replace(";", ",").split(","):
        name = part.strip().lower()
        if name in known and name not in out:
            out.append(name)
    for name in known:
        if name not in out:
            out.append(name)
    return out


# V4.76 (بند ١): الأسرع الأول. groq كان بييجي بعد gemini في السلسلة الثابتة، وgemini النهاردة
# وصل 44.9ث للنداء الواحد فكان بيحرق الميزانية قبل ما groq ياخد فرصة (30+ حزمة وقعت 26 ديسمبر).
# الترتيب بقى من env (`LLM_PROVIDER_CHAIN`) بدل ما يكون مثبت في الكود.
FIXED_PROVIDER_CHAIN = parse_provider_chain(env_str("LLM_PROVIDER_CHAIN", "groq,gemini,openrouter,cloudflare"))
TASK_PROVIDER_ROUTING = {
    "titles_captions": ["openrouter", "groq", "gemini", "cloudflare"],
    "idea_generation": ["groq", "gemini", "openrouter", "cloudflare"],
    "hook_candidates": ["groq", "openrouter", "gemini", "cloudflare"],
    "analytics_analysis": ["gemini", "openrouter", "groq", "cloudflare"],
    "pillar_classification": ["groq", "gemini", "openrouter", "cloudflare"],
}


def packages_left_today() -> int:
    """V5.26 (بند ٣٣٥): تقدير الحزم المتبقية النهاردة من جدول الفتحات (بحد أدنى ١).

    V5.28 (بند ٣٤٨): كانت بتقرا `str(slot_dict)` وتقسّمه على «:» — `int()` بيرمي ValueError
    على «{'slot'…» فالاستثناء كان بيرجّع ١ دايمًا، والحصة اليومية ماكانتش بتتوزع خالص
    (أول ٣-٤ حزم كانوا بياخدوها كلها). دلوقتي بنقرا `cairo_start` مباشرة.
    """
    try:
        h = now_cairo().hour
        slots = list(DAILY_SLOTS_SCHEDULE or [])
        if not slots:
            return 1
        left = sum(1 for s in slots
                   if int((s or {}).get("cairo_start", -1)) > int(h))
        # السلوت الحالي لسه محسوب: لو إحنا جوه نافذة سلوت (بداية + سماحية) فهو حزمة متبقية
        left += sum(1 for s in slots
                    if int((s or {}).get("cairo_start", -1)) <= int(h)
                    <= int((s or {}).get("cairo_end", -1)))
        return max(1, int(left))
    except Exception:  # noqa: BLE001
        return 1
