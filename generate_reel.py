import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import random
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path

import edge_tts
import requests
from requests.adapters import HTTPAdapter
from gtts import gTTS
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, features

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
    HAS_BIDI_FALLBACK = True
except ImportError:
    HAS_BIDI_FALLBACK = False

HAS_RAQM = features.check("raqm")

TOPIC = os.environ.get("TOPIC", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
BATCH_SLOT = int(os.environ.get("BATCH_SLOT", "1") or "1")
BATCH_TOTAL = int(os.environ.get("BATCH_TOTAL", "1") or "1")
AUTO_PUBLISH = os.environ.get("AUTO_PUBLISH", "true").strip().lower() == "true"

# مفاتيح المنصات المجانية المتعددة (النظام يعمل حتى لو كان بعضها فارغاً)
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
HF_TOKEN = os.environ.get("HF_TOKEN", "").strip()
POLLINATIONS_API_KEY = os.environ.get("POLLINATIONS_API_KEY", "").strip()
ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "").strip()  # جاهز للاشتراكات المستقبلية تلقائياً

PREFERRED_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
MAKE_WEBHOOK_URL = os.environ.get("MAKE_WEBHOOK_URL", "").strip()

WORK_DIR = Path(f"build_reel_{BATCH_SLOT}")
WORK_DIR.mkdir(parents=True, exist_ok=True)

HTTP_SESSION = requests.Session()
_adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
HTTP_SESSION.mount("https://", _adapter)
HTTP_SESSION.mount("http://", _adapter)

GEMINI_IMAGE_UNAVAILABLE = False
HF_IMAGE_UNAVAILABLE = False

# مولّد أفكار درامية فيرال لا نهائي (16 بيئة × 14 صراع عاطفي = أكثر من 220 قصة مختلفة)
DRAMA_SETTINGS = [
    "شركة كبرى فخمة",
    "سوق شعبي عريق مزدحم",
    "قصر ملكي تاريخي فخم",
    "مطعم 5 نجوم راقي",
    "مستشفى خاص شهير",
    "محل مجوهرات وذهب فاخر",
    "قطار درجة أولى مزدحم",
    "فيلا عائلية فخمة ليلة العيد",
    "مدرسة دولية خاصة",
    "مطار دولي في صالة كبار الزوار",
    "حفل زفاف فاخر أمام المعازيم",
    "محكمة مزدحمة في جلسة مصيرية",
    "معرض سيارات فارهة",
    "مقهى شعبي قديم في حارة دافئة",
    "بنك كبير أمام العملاء",
    "فندق 7 نجوم على البحر",
]

DRAMA_CONFLICTS = [
    "سيدة عجوز بملابس بسيطة تتعرض للإهانة والضحك الساخر والطرد من موظفة متكبرة، فتبكي من القهر وتدافع عنها فتاة طيبة، والنهاية صدمة تهز المكان عن هوية العجوز",
    "شاب فقير المظهر يُتهم بالسرقة ظلماً وسط ضحكات وسخرية الحاضرين، فينهار من القهر حتى يقف عامل بسيط بجانبه وتكشف الكاميرات الحقيقة الصادمة",
    "أب مسن يختبر أولاده بعد أن يدّعي أنه خسر كل ثروته، فيضحك الابن المتكبر بسخرية ويطرده ويبكي الأب من القهر، فينكشف معدن الابن الطيب في لحظة تبكي القلوب",
    "فتاة يتيمة بريئة تتعرض لمؤامرة خبيثة وضحك شامت من زميلة حسودة لقطع رزقها، فتغرق في دموع القهر قبل أن يظهر شاهد غير متوقع يقلب الموازين",
    "رجل بسيط يُمنع من الدخول بسبب ملابسه القديمة ويسخر منه الحارس بضحكة مستفزة، فيساعده شاب طيب، ليكتشف الجميع في النهاية أنه المالك الحقيقي للمكان",
    "تاجر أمين يرفض الغش فيتعرض لمكيدة قاسية من منافسه الجشع الذي يضحك بشماتة، وينكشف السر أمام الجميع في نهاية تقشعر لها الأبدان",
    "أم فقيرة تدخل لشراء هدية بسيطة لابنها المريض فيسخر البائع من قلة نقودها وتبكي بحرقة، فيتدخل غريب بموقف إنساني يقلب المكان بكاءً وفرحاً",
    "عريس متكبر يسخر من والد زوجته البسيط أمام المعازيم ويكسر خاطره، فتقف العروس موقفاً صادماً يخرس القاعة كلها",
    "طفل صغير يبيع مناديل في المطر ويُطرد بقسوة ودموعه تختلط بالمطر، فيتبناه رجل ثري كان يراقب الموقف وتتحول حياته لمعجزة",
    "موظف نظافة مسن يُهان ويُسكب عليه العصير عمداً وسط ضحكات شاب مغرور، ثم يُصدم الشاب عندما يكتشف أنه والد خطيبته",
    "أخ كبير ضحّى بشبابه ليعلم أخاه الصغير، وعندما أصبح الصغير غنياً تنكّر له وأحرجه أمام أصدقائه، فتأتي صفعة القدر في النهاية",
    "جارة طيبة تُتهم ظلماً في شرفها وأمانتها وسط همز وضحك الجارات، وتبكي قهراً حتى ينطق طفل صغير بالحقيقة التي تفضح المدبّرة",
    "سائق تاكسي أمين يعيد حقيبة ملايين لصاحبها رغم حاجته الشديدة لعلاج ابنته، فيُكافأ بمفاجأة تغيّر مصير عائلته للأبد",
    "مريض فقير يُرفض علاجه ويُطرد بضحكة باردة من المدير، فتتحداه طبيبة شابة وتنقذه، ليتضح أنه المتبرع السري الذي يموّل المستشفى كله",
]

# تعدد اللهجات العربية (مصرية، سعودية/خليجية، شامية، إماراتية) لتوسيع الوصول والانتشار في كل الدول العربية
DIALECT_PROFILES = [
    {
        "key": "egyptian",
        "name_ar": "العامية المصرية",
        "female": "ar-EG-SalmaNeural",
        "male": "ar-EG-ShakirNeural",
        "setting_hint": "بيئة مصرية شعبية أو حديثة في القاهرة",
        "hashtag": "#مصر",
    },
    {
        "key": "saudi",
        "name_ar": "اللهجة السعودية الخليجية",
        "female": "ar-SA-ZariyahNeural",
        "male": "ar-SA-HamedNeural",
        "setting_hint": "بيئة خليجية أو سعودية فخمة وحديثة",
        "hashtag": "#السعودية",
    },
    {
        "key": "levantine",
        "name_ar": "اللهجة الشامية (سوري/أردني)",
        "female": "ar-SY-AmanyNeural",
        "male": "ar-SY-LaithNeural",
        "setting_hint": "بيئة شامية دافئة أو سوق دمشقي/عربي",
        "hashtag": "#الشام",
    },
    {
        "key": "gulf_uae",
        "name_ar": "اللهجة الخليجية الإماراتية",
        "female": "ar-AE-FatimaNeural",
        "male": "ar-AE-HamdanNeural",
        "setting_hint": "بيئة خليجية راقية في دبي أو أبوظبي",
        "hashtag": "#الخليج",
    },
]

ACTIVE_DIALECT = DIALECT_PROFILES[(BATCH_SLOT - 1 + int(time.time() // 3600)) % len(DIALECT_PROFILES)]

# أصوات الشخصيات حسب اللهجة النشطة + لون شريط الترجمة المميز لكل شخصية

# محرك الانفعالات العاطفية: يضبط نبرة الصوت وتعبيرات الوجه في كل مشهد (قهر، بكاء، ضحك ساخر، غضب، صدمة، فرح)
EMOTION_MODIFIERS = {
    "crying": {"rate_delta": -8, "pitch_delta": -8, "visual_cue": "tears streaming down face, trembling lips, heartbreaking sorrowful eyes"},
    "heartbroken": {"rate_delta": -6, "pitch_delta": -6, "visual_cue": "deeply hurt expression, bowed head, misty eyes full of oppression and pain"},
    "laughing": {"rate_delta": 6, "pitch_delta": 8, "visual_cue": "arrogant mocking smirk and loud sarcastic laughter, raised eyebrows"},
    "angry": {"rate_delta": 8, "pitch_delta": 6, "visual_cue": "furious shouting expression, furrowed brows, intense dramatic confrontation"},
    "shocked": {"rate_delta": 2, "pitch_delta": 10, "visual_cue": "wide-eyed stunned disbelief, jaw dropped in sudden plot twist shock"},
    "warm": {"rate_delta": -2, "pitch_delta": 2, "visual_cue": "warm tearful smile, emotional relief, compassionate comforting expression"},
}

VOICE_PROFILES = {
    "female_kind": {"voice": ACTIVE_DIALECT["female"], "rate": "+3%", "pitch": "+4Hz", "color": (218, 92, 34, 235)},
    "female_arrogant": {"voice": ACTIVE_DIALECT["female"], "rate": "+9%", "pitch": "+12Hz", "color": (185, 28, 45, 235)},
    "female_old": {"voice": ACTIVE_DIALECT["female"], "rate": "-6%", "pitch": "-12Hz", "color": (16, 118, 128, 235)},
    "male_hero": {"voice": ACTIVE_DIALECT["male"], "rate": "+4%", "pitch": "+2Hz", "color": (218, 92, 34, 235)},
    "male_villain": {"voice": ACTIVE_DIALECT["male"], "rate": "+8%", "pitch": "-8Hz", "color": (165, 24, 38, 235)},
    "male_old": {"voice": ACTIVE_DIALECT["male"], "rate": "-5%", "pitch": "-14Hz", "color": (16, 118, 128, 235)},
    "narrator": {"voice": ACTIVE_DIALECT["male"], "rate": "+6%", "pitch": "+0Hz", "color": (18, 24, 38, 225)},
}

_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
_BASE_VIGNETTE_CACHE: Image.Image | None = None


def prepare_arabic_text(text: str) -> str:
    if not text:
        return ""
    if HAS_RAQM:
        return text
    if HAS_BIDI_FALLBACK:
        return get_display(arabic_reshaper.reshape(text))
    return text


def load_arabic_font(size: int) -> ImageFont.FreeTypeFont:
    key = ("ar", size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    for path in [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]:
        if os.path.exists(path):
            font = ImageFont.truetype(path, size=size)
            _FONT_CACHE[key] = font
            return font
    return ImageFont.load_default()


def load_latin_font(size: int) -> ImageFont.FreeTypeFont:
    key = ("latin", size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    for path in [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]:
        if os.path.exists(path):
            font = ImageFont.truetype(path, size=size)
            _FONT_CACHE[key] = font
            return font
    return ImageFont.load_default()


def notify_telegram(text: str, silent: bool = True):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID:
        return
    try:
        HTTP_SESSION.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text[:3900], "disable_notification": silent},
            timeout=15,
        )
    except Exception as e:
        print(f"Telegram notify warning: {e}")


def extract_json_object(raw_text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.IGNORECASE).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", cleaned)
        if match:
            return json.loads(match.group(0))
        raise


# ==================== محرك النصوص متعدد المنصات المجانية ====================

def call_groq_json(prompt: str) -> dict | None:
    """1. Groq API (مجاني وفائق السرعة - Llama 3.3 70B)"""
    if not GROQ_API_KEY:
        return None
    for model in ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]:
        try:
            resp = HTTP_SESSION.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                    "temperature": 0.9,
                    "response_format": {"type": "json_object"},
                },
                timeout=45,
            )
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                print(f"Script generated via Groq ({model})")
                return extract_json_object(content)
            print(f"Groq ({model}) status={resp.status_code}")
        except Exception as e:
            print(f"Groq warning ({model}): {e}")
    return None


def call_gemini_text_json(prompt: str) -> dict | None:
    """2. Google Gemini API"""
    if not GEMINI_API_KEY:
        return None
    models = []
    if PREFERRED_MODEL and PREFERRED_MODEL != "auto" and "2.5" not in PREFERRED_MODEL:
        models.append(PREFERRED_MODEL)
    for m in ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3-flash-preview", "gemini-2.0-flash", "gemma-3-27b-it"]:
        if m not in models:
            models.append(m)

    for model_name in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        use_json_mode = not model_name.startswith("gemma")
        for attempt in range(2):
            gen_config = {"temperature": 0.92}
            if use_json_mode:
                gen_config["responseMimeType"] = "application/json"
            try:
                resp = HTTP_SESSION.post(
                    url,
                    json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen_config},
                    timeout=40,
                )
                if resp.status_code == 200:
                    candidates = resp.json().get("candidates", [])
                    if candidates:
                        print(f"Script generated via Gemini ({model_name})")
                        return extract_json_object(candidates[0]["content"]["parts"][0]["text"])
                if resp.status_code == 400 and "JSON mode" in resp.text and use_json_mode:
                    use_json_mode = False
                    continue
                if resp.status_code in (400, 403, 404, 429):
                    break
                if resp.status_code == 503:
                    time.sleep(2)
            except Exception as e:
                print(f"Gemini warning ({model_name}): {e}")
                break
    return None


def call_openrouter_json(prompt: str) -> dict | None:
    """3. OpenRouter Free Models"""
    if not OPENROUTER_API_KEY:
        return None
    for model in ["meta-llama/llama-3.3-70b-instruct:free", "google/gemma-3-27b-it:free"]:
        try:
            resp = HTTP_SESSION.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://hekayax.studio",
                },
                json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.9},
                timeout=45,
            )
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                print(f"Script generated via OpenRouter ({model})")
                return extract_json_object(content)
        except Exception as e:
            print(f"OpenRouter warning ({model}): {e}")
    return None


def call_pollinations_text_json(prompt: str) -> dict | None:
    """4. Pollinations AI Text (بدون مفتاح API - احتياطي دائم)"""
    endpoints = []
    if POLLINATIONS_API_KEY:
        endpoints.append((
            "https://gen.pollinations.ai/v1/chat/completions",
            {"Authorization": f"Bearer {POLLINATIONS_API_KEY}", "Content-Type": "application/json"},
        ))
    endpoints.append(("https://text.pollinations.ai/openai", {"Content-Type": "application/json"}))
    for url, headers in endpoints:
        try:
            resp = HTTP_SESSION.post(
                url,
                headers=headers,
                json={"model": "openai", "messages": [{"role": "user", "content": prompt}], "temperature": 0.9},
                timeout=60,
            )
            if resp.status_code == 200:
                content = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
                if content:
                    print("Script generated via Pollinations Text")
                    return extract_json_object(content)
        except Exception as e:
            print(f"Pollinations text warning: {e}")
    return None


def generate_json_multi_provider(prompt: str) -> dict:
    """يجرب كل المنصات المجانية بالترتيب حتى ينجح توليد السيناريو دون توقف أبداً"""
    for provider in (call_groq_json, call_gemini_text_json, call_openrouter_json, call_pollinations_text_json):
        result = provider(prompt)
        if isinstance(result, dict) and result.get("scenes"):
            return result
    raise RuntimeError("تعذر توليد السيناريو من جميع المنصات المتاحة.")


def build_viral_hashtags(title: str, ai_tags: list[str] | None = None) -> str:
    core = [
        "#HekayaX",
        "#fyp",
        "#اكسبلور",
        "#قصص_واقعية",
        "#حكايات",
        "#دراما",
        "#قصص_انيميشن",
        "#ترند",
        "#viral",
        "#shorts",
        "#reels",
    ]
    cleaned, seen = [], set()

    def add(raw: str):
        tag = raw.strip().replace(" ", "_")
        if not tag:
            return
        if not tag.startswith("#"):
            tag = f"#{tag}"
        tag = re.sub(r"[^#\w\u0600-\u06FF]", "", tag)
        if len(tag) >= 2 and tag.lower() not in seen:
            seen.add(tag.lower())
            cleaned.append(tag)

    add("#HekayaX")
    add("#fyp")
    add(ACTIVE_DIALECT["hashtag"])
    for t in (ai_tags or []):
        add(str(t))
    for t in core:
        add(t)
    return " ".join(cleaned[:13])


def generate_drama_script() -> dict:
    if TOPIC:
        seed_theme = TOPIC
    else:
        rng = random.Random(int(time.time() // 60) + BATCH_SLOT * 131)
        setting = rng.choice(DRAMA_SETTINGS)
        conflict = rng.choice(DRAMA_CONFLICTS)
        seed_theme = f"قصة درامية مشوقة تدور في {setting}: {conflict}"

    prompt = f"""
أنت كاتب ومخرج مسلسلات أنيميشن 3D درامية عربية قصيرة (بأسلوب Pixar/Disney) لقناة «HekayaX» تحقق ملايين المشاهدات.
اللهجة المطلوبة لهذه الحلقة: **{ACTIVE_DIALECT["name_ar"]}** ({ACTIVE_DIALECT["setting_hint"]}).
الفكرة الأساسية للحلقة: "{seed_theme}"

اكتب سيناريو درامي مشوّق جداً وعفوي بـ **{ACTIVE_DIALECT["name_ar"]}** مكوناً من **14 مشهداً متتابعاً** (مدة الفيديو بين 70 إلى 85 ثانية — أطول من دقيقة كاملة):
- اجعل الحوار عفوياً تماماً كحديث الشارع الحقيقي بدون تكلف أو فصحى مصطنعة، ولا مانع من وجود لمسة عفوية بسيطة أو زلّة لسان طريفة أو كلمة محكية غير متقنة في مشهد واحد أو اثنين فقط (وليس في كل الفيديو) لتشجيع الناس على التعليق والتفاعل.
- ابنِ القصة على منحنى درامي سينمائي من 3 فصول (14 مشهداً) يضمن بقاء المشاهد لأكثر من دقيقة كاملة:
  * المشهد 1-2: صدمة وظلم فوري (قهر وإهانة) يوقف المشاهد عن التمرير في أول ثانيتين!
  * المشهد 3-5: تصاعد الصراع وسخرية وضحك مستفز من الظالم (`laughing` / `angry`) يقهر المشاهد ويثير غضبه.
  * المشهد 6-8: لحظة انكسار وبكاء المظلوم (`crying` / `heartbroken`) وحوار إنساني عميق يلمس القلب.
  * المشهد 9-11: تدخل بطولي ومفاجأة كبرى تقلب الطاولة وتصدم الظالم والحاضرين (`shocked`).
  * المشهد 12-14: كشف الحقيقة الكاملة وانتصار مؤثر (`warm` / `shocked`) مع خاتمة تشويقية قوية تدفع المشاهد لدخول الصفحة/القناة لمتابعة باقي الحكايات!
- الحوار يكون بين شخصيات مختلفة بحيث يتنوع الصوت في كل مشهد.
- حدد في `character_bible` وصفاً ثابتاً بالإنجليزية لشكل وملابس الشخصيات والمكان بأسلوب 3D Pixar Disney animation.
- لكل مشهد حدد:
  - `voice_role`: واحد فقط من: `female_kind`, `female_arrogant`, `female_old`, `male_hero`, `male_villain`, `male_old`, `narrator`
  - `emotion`: واحد فقط من: `crying`, `heartbroken`, `laughing`, `angry`, `shocked`, `warm`
  - `dialogue`: جملة الحوار بـ {ACTIVE_DIALECT["name_ar"]} (10 إلى 15 كلمة مليئة بالمشاعر والانفعال والتفاصيل الحية).
  - `image_prompt`: وصف دقيق بالإنجليزية للمشهد بأسلوب 3D Pixar/Disney animation يظهر تعبيرات الوجه والانفعال بوضوح مع تنويع زوايا الكاميرا وتجنب اللقطات القريبة للأيدي.

أعد JSON فقط بهذه البنية تماماً:
{{
  "episode_title": "عنوان مثير للفضول بالعربية (3 إلى 5 كلمات)",
  "viral_hook_banner": "جملة صدمة قصيرة تظهر أول ثانيتين (4 كلمات مثل: لن تصدق ما حدث في النهاية!)",
  "hook_caption": "جملة وصف مشوّقة تحفّز المشاهد على التعليق",
  "search_hashtags": ["#هاشتاج1", "#هاشتاج2", "#هاشتاج3", "#هاشتاج4"],
  "character_bible": "Consistent 3D Pixar/Disney style description of characters, clothing, and setting",
  "end_cta_banner": "عبارة قوية لجذب المتابعة في آخر مشهد (مثل: ادخل الصفحة وتابع باقي الحكايات 🔥)",
  "scenes": [
    {{
      "voice_role": "female_arrogant",
      "emotion": "laughing",
      "dialogue": "نص الحوار باللهجة المختارة",
      "image_prompt": "3D Pixar Disney animated movie frame, expressive facial emotion, cinematic lighting, vertical 9:16, no text"
    }}
  ]
}}
"""
    parsed = generate_json_multi_provider(prompt)
    scenes = parsed.get("scenes", [])
    if not isinstance(scenes, list) or len(scenes) < 10:
        raise RuntimeError("السيناريو الدرامي المولّد غير مكتمل.")
    parsed["scenes"] = scenes[:14]
    return parsed


# ==================== محرك الصور الـ 3D متعدد المنصات المجانية ====================

def apply_pixar_color_grade(image_path: Path):
    try:
        with Image.open(image_path) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            crop_h = int(h * 0.94)
            if crop_h > 200:
                rgb = rgb.crop((0, 0, w, crop_h))
            rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
            rgb = ImageEnhance.Color(rgb).enhance(1.14)
            rgb = ImageEnhance.Sharpness(rgb).enhance(1.10)
            rgb.save(image_path, "JPEG", quality=92)
    except Exception as e:
        print(f"Color grade warning: {e}")


def try_huggingface_image(prompt: str, output_path: Path) -> bool:
    """1. Hugging Face Inference API (مجاني - FLUX.1-schnell جودة سينمائية عالية)"""
    global HF_IMAGE_UNAVAILABLE
    if not HF_TOKEN or HF_IMAGE_UNAVAILABLE:
        return False
    url = "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell"
    try:
        resp = HTTP_SESSION.post(
            url,
            headers={"Authorization": f"Bearer {HF_TOKEN}", "Content-Type": "application/json"},
            json={"inputs": prompt, "parameters": {"width": 768, "height": 1344}},
            timeout=75,
        )
        if resp.status_code == 200 and len(resp.content) > 15000:
            output_path.write_bytes(resp.content)
            apply_pixar_color_grade(output_path)
            print("Image generated via Hugging Face FLUX.1-schnell")
            return True
        if resp.status_code in (401, 403):
            HF_IMAGE_UNAVAILABLE = True
        print(f"HF image status={resp.status_code}")
    except Exception as e:
        print(f"HF image warning: {e}")
    return False


def try_gemini_image(prompt: str, output_path: Path) -> bool:
    """2. Google Gemini / Imagen API"""
    global GEMINI_IMAGE_UNAVAILABLE
    if not GEMINI_API_KEY or GEMINI_IMAGE_UNAVAILABLE:
        return False
    for model_name in ["gemini-2.0-flash-preview-image-generation", "imagen-3.0-generate-002"]:
        if "imagen" in model_name:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:predict?key={GEMINI_API_KEY}"
            payload = {
                "instances": [{"prompt": f"Vertical 9:16 3D Pixar Disney movie still, no text: {prompt}"}],
                "parameters": {"sampleCount": 1, "aspectRatio": "9:16"},
            }
        else:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "contents": [{"parts": [{"text": f"Create a vertical 9:16 3D Pixar Disney animated movie frame with zero text: {prompt}"}]}],
                "generationConfig": {"responseModalities": ["IMAGE"]},
            }
        try:
            resp = HTTP_SESSION.post(url, json=payload, timeout=60)
            if resp.status_code == 200:
                body = resp.json()
                preds = body.get("predictions", [])
                if preds and preds[0].get("bytesBase64Encoded"):
                    raw = base64.b64decode(preds[0]["bytesBase64Encoded"])
                    if len(raw) > 10000:
                        output_path.write_bytes(raw)
                        apply_pixar_color_grade(output_path)
                        return True
                for part in body.get("candidates", [{}])[0].get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        raw = base64.b64decode(inline["data"])
                        if len(raw) > 10000:
                            output_path.write_bytes(raw)
                            apply_pixar_color_grade(output_path)
                            return True
        except Exception as e:
            print(f"Gemini image warning: {e}")

    GEMINI_IMAGE_UNAVAILABLE = True
    return False


def fetch_3d_scene_image(prompt: str, char_bible: str, output_path: Path, seed: int, emotion: str = "warm") -> bool:
    emo_cue = EMOTION_MODIFIERS.get(emotion, EMOTION_MODIFIERS["warm"])["visual_cue"]
    combined = f"{prompt}, {emo_cue}, {char_bible}" if char_bible else f"{prompt}, {emo_cue}"
    clean = re.sub(r"[^a-zA-Z0-9 ,.-]", " ", combined)
    clean = re.sub(r"\s+", " ", clean).strip()[:320]
    styled = (
        f"{clean}, 3D Pixar and Disney animated movie frame, expressive character faces, "
        f"warm cinematic lighting, natural anatomy, intact limbs, vertical 9:16, no text, no watermark"
    )

    # 1. Hugging Face FLUX (الأسرع والأعلى جودة)
    if try_huggingface_image(styled, output_path):
        return True

    # 2. Gemini / Imagen
    if try_gemini_image(styled, output_path):
        return True

    # 3. Pollinations (مجاني بدون مفتاح)
    encoded = urllib.parse.quote(styled)
    urls = []
    if POLLINATIONS_API_KEY:
        urls.append(
            f"https://gen.pollinations.ai/image/{encoded}?width=1080&height=1920&seed={seed}&nologo=true&model=flux&key={POLLINATIONS_API_KEY}"
        )
    urls.extend([
        f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&seed={seed}&nologo=true&private=true&model=flux",
        f"https://image.pollinations.ai/prompt/{encoded}?width=768&height=1344&seed={seed + 19}&nologo=true&model=turbo",
    ])

    headers = {"User-Agent": "Mozilla/5.0 (HekayaX-Drama3D/2.0)"}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"

    for idx, url in enumerate(urls):
        for attempt in range(2):
            try:
                resp = HTTP_SESSION.get(url, headers=headers, timeout=90)
                ctype = resp.headers.get("Content-Type", "")
                if resp.status_code == 200 and "image" in ctype and len(resp.content) > 15000:
                    output_path.write_bytes(resp.content)
                    apply_pixar_color_grade(output_path)
                    return True
                if resp.status_code in (429, 502, 503):
                    time.sleep(5 * (attempt + 1))
                    continue
                break
            except Exception as e:
                print(f"Pollinations image warning ({idx + 1}, try {attempt + 1}): {e}")
                time.sleep(4)
        time.sleep(2.5)
    return False


def ensure_all_images_ready(image_paths: list[Path], failed_indices: list[int]):
    valid = [p for i, p in enumerate(image_paths) if i not in failed_indices and p.exists()]
    if valid:
        for idx in failed_indices:
            shutil.copyfile(valid[idx % len(valid)], image_paths[idx])
        return
    for path in image_paths:
        img = Image.new("RGB", (1080, 1920), (24, 30, 48))
        img.save(path, "JPEG", quality=90)


def _shift_param(base_str: str, delta: int, unit: str) -> str:
    try:
        val = int(base_str.replace(unit, "").replace("+", ""))
    except ValueError:
        val = 0
    new_val = max(-25, min(25, val + delta))
    sign = "+" if new_val >= 0 else ""
    return f"{sign}{new_val}{unit}"


async def synthesize_dialogue_audio(text: str, voice_role: str, output_path: Path, emotion: str = "warm"):
    # تفعيل ElevenLabs تلقائياً عند إضافة مفتاح الاشتراك مستقبلاً لأعلى واقعية تمثيلية
    if ELEVENLABS_API_KEY:
        try:
            el_voice = "EXAVITQu4vr4xnSDxMaL" if voice_role.startswith("female") else "pNInz6obpgDQGcFmaJgB"
            el_resp = HTTP_SESSION.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{el_voice}",
                headers={"xi-api-key": ELEVENLABS_API_KEY, "Content-Type": "application/json"},
                json={
                    "text": text,
                    "model_id": "eleven_multilingual_v2",
                    "voice_settings": {"stability": 0.42, "similarity_boost": 0.78},
                },
                timeout=35,
            )
            if el_resp.status_code == 200 and len(el_resp.content) > 1000:
                output_path.write_bytes(el_resp.content)
                return
        except Exception as e:
            print(f"ElevenLabs fallback to Edge-TTS: {e}")

    prof = VOICE_PROFILES.get(voice_role, VOICE_PROFILES["narrator"])
    emo = EMOTION_MODIFIERS.get(emotion, EMOTION_MODIFIERS["warm"])
    rate = _shift_param(prof["rate"], emo["rate_delta"], "%")
    pitch = _shift_param(prof["pitch"], emo["pitch_delta"], "Hz")

    fallback_voice = "ar-EG-SalmaNeural" if voice_role.startswith("female") else "ar-EG-ShakirNeural"
    voices_to_try = [prof["voice"]]
    if fallback_voice not in voices_to_try:
        voices_to_try.append(fallback_voice)

    for v in voices_to_try:
        try:
            comm = edge_tts.Communicate(text, v, rate=rate, pitch=pitch)
            await comm.save(str(output_path))
            if output_path.exists() and output_path.stat().st_size > 500:
                return
        except Exception as e:
            print(f"Edge-TTS warning ({v}): {e}")
            await asyncio.sleep(1.2)

    tts = gTTS(text=text, lang="ar")
    tts.save(str(output_path))


def get_media_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return max(2.0, float(res.stdout.strip()))


def get_text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, is_rtl: bool = True) -> tuple[int, int]:
    prepared = prepare_arabic_text(text) if is_rtl else text
    kwargs = {"direction": "rtl"} if (is_rtl and HAS_RAQM) else {}
    bbox = draw.textbbox((0, 0), prepared, font=font, **kwargs)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def split_dialogue_chunks(text: str) -> list[str]:
    words = text.split()
    if len(words) <= 5 and len(text) <= 34:
        return [text]
    mid = max(1, len(words) // 2)
    return [" ".join(words[:mid]), " ".join(words[mid:])]


def _get_base_vignette(width: int = 1080, height: int = 1920) -> Image.Image:
    global _BASE_VIGNETTE_CACHE
    if _BASE_VIGNETTE_CACHE is not None:
        return _BASE_VIGNETTE_CACHE
    vig = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(vig)
    for y in range(height - 420, height):
        alpha = int(145 * ((y - (height - 420)) / 420))
        d.line([(0, y), (width, y)], fill=(6, 9, 16, alpha))
    _BASE_VIGNETTE_CACHE = vig
    return vig


def create_viral_subtitle_overlay(
    subtitle_line: str,
    voice_role: str,
    overlay_path: Path,
    hook_banner: str = "",
    end_cta: str = "",
):
    """ترجمة درامية ملونة حسب الشخصية المتحدثة + شريط خطاف في أول ثانيتين لوقف التمرير"""
    width, height = 1080, 1920
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    overlay.paste(_get_base_vignette(width, height), (0, 0))
    draw = ImageDraw.Draw(overlay)
    rtl_kwargs = {"direction": "rtl"} if HAS_RAQM else {}

    # شعار القناة HekayaX أعلى اليمين
    brand_font = load_latin_font(26)
    bw, bh = get_text_size(draw, "HekayaX", brand_font, is_rtl=False)
    bx, by = width - bw - 44, 62
    draw.rounded_rectangle(
        [bx - 16, by - 7, bx + bw + 16, by + bh + 10],
        radius=13,
        fill=(12, 16, 24, 135),
        outline=(245, 130, 50, 195),
        width=2,
    )
    draw.text((bx, by), "HekayaX", font=brand_font, fill=(255, 255, 255, 245))

    # شريط الصدمة الافتتاحي في أول لقطة فقط (يوقف المشاهد عن السحب)
    if hook_banner:
        h_font = load_arabic_font(34)
        hw, hh = get_text_size(draw, hook_banner, h_font, is_rtl=True)
        if hw < width - 120:
            hx = (width - hw) // 2
            hy = 155
            draw.rounded_rectangle(
                [hx - 24, hy - 10, hx + hw + 24, hy + hh + 14],
                radius=18,
                fill=(185, 28, 45, 225),
                outline=(255, 215, 90, 230),
                width=2,
            )
            draw.text((hx, hy), prepare_arabic_text(hook_banner), font=h_font, fill=(255, 255, 255, 255), **rtl_kwargs)

    # شريط الترجمة الملون حسب دور الشخصية (برتقالي للبطل، قرمزي للمتكبر، تركوازي للحكيم)
    pill_color = VOICE_PROFILES.get(voice_role, VOICE_PROFILES["narrator"])["color"]
    sub_font = load_arabic_font(36)
    prepared = prepare_arabic_text(subtitle_line)
    sw, sh = get_text_size(draw, subtitle_line, sub_font, is_rtl=True)
    if sw > width - 130:
        sub_font = load_arabic_font(30)
        sw, sh = get_text_size(draw, subtitle_line, sub_font, is_rtl=True)

    pad_x, pad_y = 26, 12
    box_w = sw + pad_x * 2
    box_h = sh + pad_y * 2
    box_left = (width - box_w) // 2
    box_top = height - box_h - 260

    draw.rounded_rectangle(
        [box_left, box_top, box_left + box_w, box_top + box_h],
        radius=16,
        fill=pill_color,
    )

    tx = box_left + pad_x
    ty = box_top + pad_y - 2
    draw.text((tx + 2, ty + 2), prepared, font=sub_font, fill=(0, 0, 0, 185), **rtl_kwargs)
    draw.text((tx, ty), prepared, font=sub_font, fill=(255, 255, 255, 255), **rtl_kwargs)

    # شارة دعوة للمتابعة ودخول الصفحة في آخر لقطة
    if end_cta:
        c_font = load_arabic_font(28)
        cw, ch = get_text_size(draw, end_cta, c_font, is_rtl=True)
        if cw < width - 130:
            cx = (width - cw) // 2
            cy = box_top - ch - 30
            draw.rounded_rectangle(
                [cx - 22, cy - 9, cx + cw + 22, cy + ch + 12],
                radius=16,
                fill=(255, 210, 80, 240),
                outline=(185, 28, 45, 220),
                width=2,
            )
            draw.text((cx, cy), prepare_arabic_text(end_cta), font=c_font, fill=(14, 18, 28, 255), **rtl_kwargs)

    overlay.save(overlay_path, "PNG")


def make_scene_clip(
    image_path: Path,
    chunk_overlays: list[tuple[Path, float]],
    audio_path: Path,
    clip_path: Path,
    scene_index: int,
):
    duration = get_media_duration(audio_path) + 0.28
    fps = 30
    total_frames = max(45, int(duration * fps))

    motions = [
        f"zoompan=z='min(zoom+0.0007,1.07)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='1.06':x='(iw-iw/zoom)*(on/{total_frames})':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='max(1.07-0.0007*on,1.00)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='1.06':x='(iw-iw/zoom)*(1-on/{total_frames})':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
    ]
    cam = motions[scene_index % len(motions)]

    inputs = ["-i", str(image_path)]
    for ovl_path, _ in chunk_overlays:
        inputs.extend(["-i", str(ovl_path)])
    inputs.extend(["-i", str(audio_path)])
    audio_idx = len(chunk_overlays) + 1

    filter_parts = [f"[0:v]scale=1240:2204:force_original_aspect_ratio=increase,crop=1240:2204,{cam}[v0]"]
    cur_t = 0.0
    for i, (_, c_dur) in enumerate(chunk_overlays):
        end_t = duration if i == len(chunk_overlays) - 1 else min(duration, cur_t + c_dur)
        in_l = f"[v{i}]"
        out_l = f"[v{i + 1}]" if i < len(chunk_overlays) - 1 else "[vout]"
        filter_parts.append(f"{in_l}[{i + 1}:v]overlay=0:0:enable='between(t,{cur_t:.3f},{end_t:.3f})'{out_l}")
        cur_t = end_t

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            "[vout]",
            "-map",
            f"{audio_idx}:a",
            "-af",
            f"afade=t=in:st=0:d=0.04,afade=t=out:st={max(0.1, duration - 0.05):.3f}:d=0.05",
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(clip_path),
        ],
        check=True,
    )


def assemble_final_video(clip_paths: list[Path], output_video: Path):
    raw_merged = WORK_DIR / "merged_raw.mp4"
    try:
        if len(clip_paths) == 1:
            raw_merged = clip_paths[0]
        else:
            fade_dur = 0.22
            durations = [get_media_duration(p) for p in clip_paths]
            inputs = []
            for p in clip_paths:
                inputs.extend(["-i", str(p)])
            v_filters, a_filters = [], []
            offset = durations[0] - fade_dur
            prev_v, prev_a = "[0:v]", "[0:a]"
            transitions = ["fade", "dissolve", "smoothleft", "fade", "smoothright"]
            for i in range(1, len(clip_paths)):
                out_v = f"[v{i}]" if i < len(clip_paths) - 1 else "[vout]"
                out_a = f"[a{i}]" if i < len(clip_paths) - 1 else "[aout]"
                tr = transitions[(i - 1) % len(transitions)]
                v_filters.append(f"{prev_v}[{i}:v]xfade=transition={tr}:duration={fade_dur}:offset={max(0.4, offset):.3f}{out_v}")
                a_filters.append(f"{prev_a}[{i}:a]acrossfade=d={fade_dur}{out_a}")
                prev_v, prev_a = out_v, out_a
                offset += durations[i] - fade_dur
            subprocess.run(
                [
                    "ffmpeg", "-y", *inputs,
                    "-filter_complex", ";".join(v_filters + a_filters),
                    "-map", "[vout]", "-map", "[aout]",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k",
                    str(raw_merged),
                ],
                check=True,
            )
    except Exception as e:
        print(f"xfade fallback to concat: {e}")
        concat_file = WORK_DIR / "concat.txt"
        concat_file.write_text(
            "\n".join(f"file '{p.resolve().as_posix()}'" for p in clip_paths),
            encoding="utf-8",
        )
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(raw_merged)],
            check=True,
        )

    total_dur = max(1.0, get_media_duration(raw_merged))
    progress_filter = (
        f"[0:v]drawbox=x=0:y=ih-7:w=iw:h=7:color=black@0.45:t=fill[bgbar];"
        f"color=c=#F58232:s=1080x7:d={total_dur:.3f}[bar];"
        f"[bgbar][bar]overlay=x='-W+(W*(t/{total_dur:.3f}))':y=H-7:shortest=1[vfinal]"
    )
    fade_out_st = max(0.5, total_dur - 0.30)
    voice_master = (
        f"highpass=f=85,acompressor=threshold=-18dB:ratio=3:attack=10:release=120,"
        f"loudnorm=I=-15:TP=-1.5:LRA=9,afade=t=out:st={fade_out_st:.2f}:d=0.30"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(raw_merged),
            "-filter_complex",
            progress_filter,
            "-map",
            "[vfinal]",
            "-map",
            "0:a",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-af",
            voice_master,
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(output_video),
        ],
        check=True,
    )


def upload_and_auto_publish(video_path: Path, title: str, caption: str, hashtags: str):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("بيانات تليجرام غير مكتملة.")

    if AUTO_PUBLISH and MAKE_WEBHOOK_URL:
        with open(video_path, "rb") as vf:
            tg_resp = HTTP_SESSION.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo",
                data={
                    "chat_id": CHAT_ID,
                    "caption": f"🚀 [{BATCH_SLOT}/{BATCH_TOTAL}] {title}",
                    "supports_streaming": "true",
                    "disable_notification": "true",
                },
                files={"video": (f"hekayax_drama_{BATCH_SLOT}.mp4", vf, "video/mp4")},
                timeout=180,
            )
        if tg_resp.status_code != 200:
            raise RuntimeError(f"فشل رفع الفيديو إلى تليجرام: {tg_resp.text}")

        tg_json = tg_resp.json().get("result", {})
        file_id = tg_json.get("video", {}).get("file_id")
        msg_id = tg_json.get("message_id")

        file_info = HTTP_SESSION.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getFile",
            json={"file_id": file_id},
            timeout=20,
        ).json()
        file_path = file_info.get("result", {}).get("file_path")
        if not file_path:
            raise RuntimeError("تعذر استخراج رابط الفيديو للنشر التلقائي.")

        video_url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path}"

        make_resp = HTTP_SESSION.post(
            MAKE_WEBHOOK_URL,
            json={"video_url": video_url, "caption": caption, "title": title[:95], "hashtags": hashtags},
            timeout=30,
        )

        if msg_id:
            try:
                HTTP_SESSION.post(
                    f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/deleteMessage",
                    json={"chat_id": CHAT_ID, "message_id": msg_id},
                    timeout=10,
                )
            except Exception:
                pass

        if make_resp.ok:
            notify_telegram(f"✅ [{BATCH_SLOT}/{BATCH_TOTAL}] تم الإنتاج والنشر المباشر:\n🎬 {title}", silent=True)
        else:
            notify_telegram(f"⚠️ [{BATCH_SLOT}/{BATCH_TOTAL}] أُنتج «{title}» لكن Make أعاد ({make_resp.status_code}).", silent=False)
    else:
        reply_markup = {"inline_keyboard": [[{"text": "🚀 نشر الآن على المنصات", "callback_data": "publish_video"}]]}
        with open(video_path, "rb") as vf:
            HTTP_SESSION.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo",
                data={
                    "chat_id": CHAT_ID,
                    "caption": caption[:1000],
                    "supports_streaming": "true",
                    "reply_markup": json.dumps(reply_markup, ensure_ascii=False),
                },
                files={"video": (f"hekayax_drama_{BATCH_SLOT}.mp4", vf, "video/mp4")},
                timeout=180,
            )


async def main():
    try:
        if BATCH_SLOT > 1:
            time.sleep((BATCH_SLOT % 4) * 3)

        script = generate_drama_script()
        scenes = script["scenes"]
        ep_title = script.get("episode_title") or f"حكاية درامية {BATCH_SLOT}"
        hook_banner = (script.get("viral_hook_banner") or ep_title).strip()
        end_cta_banner = (script.get("end_cta_banner") or "ادخل الصفحة وتابع باقي الحكايات 🔥").strip()
        char_bible = script.get("character_bible") or "3D Pixar Disney expressive Egyptian characters"
        hook_caption = script.get("hook_caption") or f"🎬 {ep_title}"
        hashtags = build_viral_hashtags(ep_title, script.get("search_hashtags"))
        caption = f"🎬 {ep_title}\n{hook_caption}\n\n{hashtags}"

        audio_paths = [WORK_DIR / f"audio_{i}.mp3" for i in range(len(scenes))]
        await asyncio.gather(
            *[
                synthesize_dialogue_audio(
                    scene.get("dialogue", ""),
                    scene.get("voice_role", "narrator"),
                    audio_paths[i],
                    emotion=scene.get("emotion", "warm"),
                )
                for i, scene in enumerate(scenes)
            ]
        )

        image_paths = [WORK_DIR / f"scene_{i}.jpg" for i in range(len(scenes))]
        base_seed = (int(time.time()) + BATCH_SLOT * 997) % 100000
        failed_indices = []
        for idx, scene in enumerate(scenes):
            ok = fetch_3d_scene_image(
                scene.get("image_prompt", ""),
                char_bible,
                image_paths[idx],
                seed=base_seed + idx * 37,
                emotion=scene.get("emotion", "warm"),
            )
            if not ok:
                failed_indices.append(idx)
            if idx < len(scenes) - 1:
                time.sleep(3.5)

        ensure_all_images_ready(image_paths, failed_indices)

        clip_tasks = []
        for idx, scene in enumerate(scenes):
            dur = get_media_duration(audio_paths[idx]) + 0.28
            chunks = split_dialogue_chunks(scene.get("dialogue", ""))
            total_w = max(1, sum(len(c.split()) for c in chunks))
            role = scene.get("voice_role", "narrator")
            ovls = []
            for c_idx, c_text in enumerate(chunks):
                ovl_p = WORK_DIR / f"ovl_{idx}_{c_idx}.png"
                banner = hook_banner if (idx == 0 and c_idx == 0) else ""
                cta_b = end_cta_banner if (idx == len(scenes) - 1 and c_idx == len(chunks) - 1) else ""
                create_viral_subtitle_overlay(c_text, role, ovl_p, hook_banner=banner, end_cta=cta_b)
                ovls.append((ovl_p, dur * (len(c_text.split()) / total_w)))
            clip_p = WORK_DIR / f"clip_{idx}.mp4"
            clip_tasks.append((idx, image_paths[idx], ovls, audio_paths[idx], clip_p))

        def _render(task):
            idx, img_p, ovls, aud_p, out_p = task
            make_scene_clip(img_p, ovls, aud_p, out_p, scene_index=idx)
            return out_p

        with ThreadPoolExecutor(max_workers=2) as pool:
            clip_paths = list(pool.map(_render, clip_tasks))

        final_video = WORK_DIR / f"hekayax_drama_{BATCH_SLOT}.mp4"
        assemble_final_video(clip_paths, final_video)
        upload_and_auto_publish(final_video, ep_title, caption, hashtags)

    except Exception as exc:
        notify_telegram(f"⚠️ فشل إنتاج الفيديو [{BATCH_SLOT}/{BATCH_TOTAL}]:\n{exc}", silent=False)
        raise
    finally:
        shutil.rmtree(WORK_DIR, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
