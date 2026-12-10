import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path

import edge_tts
import requests
from gtts import gTTS
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, features

try:
    import arabic_reshaper
    from bidi.algorithm import get_display
    HAS_BIDI_FALLBACK = True
except ImportError:
    HAS_BIDI_FALLBACK = False

HAS_RAQM = features.check("raqm")

TOPIC = os.environ.get("TOPIC", "حكاية ملهمة").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
STATUS_MESSAGE_ID = os.environ.get("STATUS_MESSAGE_ID", "").strip()
TOTAL_EPISODES = max(1, min(10, int(os.environ.get("TOTAL_EPISODES", "1") or "1")))
EPISODE_NUM = max(1, int(os.environ.get("EPISODE_NUM", "1") or "1"))
SERIES_CONTEXT_RAW = os.environ.get("SERIES_CONTEXT", "").strip()
TRIGGER_SOURCE = os.environ.get("TRIGGER_SOURCE", "manual").strip()

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PREFERRED_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
TTS_VOICE = os.environ.get("TTS_VOICE", "ar-EG-ShakirNeural").strip()
VISUAL_STYLE_KEY = os.environ.get("VISUAL_STYLE", "cinematic").strip().lower()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
POLLINATIONS_API_KEY = os.environ.get("POLLINATIONS_API_KEY", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "").strip()

WORK_DIR = Path("build_reel")
WORK_DIR.mkdir(parents=True, exist_ok=True)

GEMINI_IMAGE_UNAVAILABLE = False

STYLE_PRESETS = {
    "cinematic": {
        "label_ar": "سينمائي دافئ",
        "prompt_style": "warm golden hour cinematic storybook realism, rich shadows, volumetric sunbeams, filmic color grading",
        "accent_rgb": (255, 210, 80),
        "accent_hex": "#FFD250",
        "badge_bg": (180, 48, 34, 190),
        "contrast": 1.06,
        "saturation": 1.12,
    },
    "mystery": {
        "label_ar": "غموض وتشويق",
        "prompt_style": "moody cinematic mystery thriller atmosphere, deep teal and warm amber rim lighting, dramatic fog, high detail",
        "accent_rgb": (56, 189, 248),
        "accent_hex": "#38BDF8",
        "badge_bg": (14, 95, 135, 195),
        "contrast": 1.10,
        "saturation": 1.08,
    },
    "history": {
        "label_ar": "تاريخ وحضارة",
        "prompt_style": "epic historical museum-grade illustration, royal bronze and desert gold lighting, intricate ancient textures",
        "accent_rgb": (245, 178, 65),
        "accent_hex": "#F5B241",
        "badge_bg": (145, 82, 24, 195),
        "contrast": 1.07,
        "saturation": 1.14,
    },
    "modern": {
        "label_ar": "عصري سريع",
        "prompt_style": "vibrant modern 3D editorial illustration, crisp studio lighting, vivid colors, clean depth of field",
        "accent_rgb": (52, 211, 153),
        "accent_hex": "#34D399",
        "badge_bg": (16, 115, 82, 195),
        "contrast": 1.08,
        "saturation": 1.16,
    },
}

ACTIVE_STYLE = STYLE_PRESETS.get(VISUAL_STYLE_KEY, STYLE_PRESETS["cinematic"])


def prepare_arabic_text(text: str) -> str:
    """يجهز النص العربي للرسم دون عكس مزدوج للحروف"""
    if not text:
        return ""
    if HAS_RAQM:
        return text
    if HAS_BIDI_FALLBACK:
        return get_display(arabic_reshaper.reshape(text))
    return text


def load_arabic_font(size: int) -> ImageFont.FreeTypeFont:
    font_candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for path in font_candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def load_latin_font(size: int) -> ImageFont.FreeTypeFont:
    font_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ]
    for path in font_candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def build_progress_bar(percent: int) -> str:
    filled = max(0, min(10, round(percent / 10)))
    return "▓" * filled + "░" * (10 - filled)


def ep_label() -> str:
    if TOTAL_EPISODES > 1:
        return f" (الحلقة {EPISODE_NUM}/{TOTAL_EPISODES})"
    return ""


def update_progress(percent: int, stage_text: str):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID or not STATUS_MESSAGE_ID:
        return
    bar = build_progress_bar(percent)
    prefix = "🤖 [مجدوَل تلقائياً] " if TRIGGER_SOURCE == "autopilot" else "⏳ "
    text = (
        f"{prefix}جاري إنتاج: «{TOPIC}»{ep_label()}\n"
        f"{bar} {percent}%\n"
        f"📍 {stage_text}"
    )
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText"
    try:
        requests.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "message_id": int(STATUS_MESSAGE_ID),
                "text": text,
            },
            timeout=15,
        )
    except Exception as e:
        print(f"Progress update warning: {e}")


def report_error_to_telegram(error_message: str):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID:
        return
    text = f"⚠️ تعذّر إكمال إنتاج «{TOPIC}»{ep_label()}:\n{error_message}"
    if STATUS_MESSAGE_ID:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText"
        try:
            resp = requests.post(
                url,
                json={
                    "chat_id": CHAT_ID,
                    "message_id": int(STATUS_MESSAGE_ID),
                    "text": text[:4000],
                },
                timeout=15,
            )
            if resp.status_code == 200:
                return
        except Exception:
            pass

    requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": text[:4000]},
        timeout=15,
    )


def get_available_free_models(api_key: str) -> list[str]:
    models = []
    if PREFERRED_MODEL and PREFERRED_MODEL != "auto" and "2.5" not in PREFERRED_MODEL:
        models.append(PREFERRED_MODEL)
    if "gemini-3.5-flash-lite" not in models:
        models.append("gemini-3.5-flash-lite")

    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        resp = requests.get(url, timeout=15)
        if resp.status_code == 200:
            for item in resp.json().get("models", []):
                name = item.get("name", "").replace("models/", "")
                methods = item.get("supportedGenerationMethods", [])
                if (
                    "generateContent" in methods
                    and ("gemini-3" in name or "gemma-3" in name)
                    and "2.5" not in name
                    and not any(
                        tag in name
                        for tag in ["image", "audio", "tts", "embedding", "vision"]
                    )
                    and name not in models
                ):
                    models.append(name)
    except Exception as e:
        print(f"Model discovery warning: {e}")
    return models


def call_gemini_json(api_key: str, prompt: str) -> dict:
    if not api_key:
        raise RuntimeError("متغير GEMINI_API_KEY غير مضبوط.")

    models = get_available_free_models(api_key)
    last_error = ""

    for model_name in models:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.85,
                "responseMimeType": "application/json",
            },
        }

        for attempt in range(4):
            try:
                resp = requests.post(url, json=payload, timeout=60)
                if resp.status_code == 200:
                    data = resp.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        raw_text = candidates[0]["content"]["parts"][0]["text"].strip()
                        raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text).strip()
                        return json.loads(raw_text)

                last_error = f"Gemini API error ({resp.status_code}): {resp.text[:320]}"
                print(f"[{model_name}] Attempt {attempt + 1} failed: {last_error}")

                if resp.status_code in (429, 503):
                    time.sleep(4 * (attempt + 1))
                    continue
                break
            except Exception as e:
                last_error = str(e)
                time.sleep(3 * (attempt + 1))

    raise RuntimeError(last_error or "تعذر الاتصال بنماذج Gemini.")


def build_viral_hashtags(topic: str, ai_tags: list[str] | None = None) -> str:
    core_viral = [
        "#HekayaX",
        "#fyp",
        "#اكسبلور",
        "#ترند",
        "#قصص",
        "#حكايات",
        "#معلومات",
        "#هل_تعلم",
        "#foryou",
        "#viral",
        "#shorts",
        "#reels",
    ]
    cleaned: list[str] = []
    seen_lower: set[str] = set()

    def add_tag(raw: str):
        tag = raw.strip().replace(" ", "_")
        if not tag:
            return
        if not tag.startswith("#"):
            tag = f"#{tag}"
        tag = re.sub(r"[^#\w\u0600-\u06FF]", "", tag)
        if len(tag) < 2:
            return
        key = tag.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            cleaned.append(tag)

    add_tag("#HekayaX")
    add_tag("#fyp")

    if ai_tags:
        for t in ai_tags:
            add_tag(str(t))

    topic_words = [w for w in re.sub(r"[^\w\s\u0600-\u06FF]", "", topic).split() if len(w) >= 3]
    if len(topic_words) >= 2:
        add_tag("_".join(topic_words[:3]))
    for w in topic_words[:2]:
        add_tag(w)

    for tag in core_viral:
        add_tag(tag)

    return " ".join(cleaned[:14])


def build_series_plan(topic: str, total_episodes: int, api_key: str) -> dict:
    style_desc = ACTIVE_STYLE["prompt_style"]
    prompt = f"""
أنت مخرج ومؤلف مسلسلات قصيرة عالية التشويق لقناة «HekayaX».
الموضوع العام للسلسلة: "{topic}"
عدد الحلقات المطلوبة: {total_episodes} حلقات مترابطة درامياً.

ضع خطة متماسكة للسلسلة مع هوية بصرية موحدة بالإنجليزية لضمان تناسق الصور في جميع الحلقات.
أعد JSON فقط بالصيغة التالية:
{{
  "visual_anchor": "Consistent English visual description of the recurring hero, setting, and era",
  "visual_style": "{style_desc}",
  "episodes": [
    {{
      "episode": 1,
      "title": "عنوان الحلقة الأولى بالعربية",
      "summary": "ملخص أحداث الحلقة ونقطة التشويق التي تربطها بالحلقة التالية"
    }}
  ]
}}
"""
    plan = call_gemini_json(api_key, prompt)
    episodes = plan.get("episodes", [])
    if not isinstance(episodes, list) or len(episodes) < total_episodes:
        raise RuntimeError("لم يتم توليد خطة الحلقات بالشكل المطلوب.")
    plan["episodes"] = episodes[:total_episodes]
    return plan


def generate_episode_script(topic: str, ep_num: int, total_eps: int, series_plan: dict, api_key: str) -> dict:
    base_style = ACTIVE_STYLE["prompt_style"]
    if total_eps > 1:
        ep_info = series_plan["episodes"][ep_num - 1]
        visual_anchor = series_plan.get("visual_anchor", "")
        visual_style = series_plan.get("visual_style", base_style)
        is_last = ep_num == total_eps
        ending_rule = (
            "اختم الحلقة بنهاية قوية ومؤثرة للسلسلة بالكامل."
            if is_last
            else f"اختم الحلقة بجملة تشويقية قصيرة تمهّد للحلقة {ep_num + 1}."
        )
        context_block = f"""
هذه الحلقة رقم {ep_num} من أصل {total_eps} حلقات في سلسلة: "{topic}".
عنوان هذه الحلقة: "{ep_info.get('title', topic)}"
ملخص أحداث هذه الحلقة: "{ep_info.get('summary', '')}"
العنصر البصري الثابت للشخصيات والمكان: "{visual_anchor}"
قاعدة النهاية: {ending_rule}
"""
    else:
        visual_style = base_style
        context_block = f'الموضوع المطلوب لحلقة مستقلة كاملة: "{topic}"'

    prompt = f"""
أنت كاتب سيناريو ومخرج بصري وخبير SEO لمنصات الفيديو القصير (YouTube Shorts, Reels, TikTok) في قناة «HekayaX».
{context_block}

اكتب سيناريو جذاباً ومشوّقاً مكوناً من 6 مشاهد مترابطة باللغة العربية الفصحى السلسة:
- المشهد الأول يجب أن يبدأ بـ «خطاف» قوي (سؤال مثير أو معلومة مدهشة تجذب المشاهد في أول 3 ثوانٍ).
- كل مشهد عبارة عن جملة واحدة مركّزة وممتعة بين 9 إلى 14 كلمة.
- حدد في حقل visual_anchor العنصر البصري المشترك (الشخصية أو الحقبة أو البيئة) الذي يربط المشاهد الستة معاً بالإنجليزية.
- اجعل حقل image_prompt يصف المشهد البصري الدقيق للمشهد بالإنجليزية مدمجاً معه visual_anchor وتحت نفس الهوية البصرية ({visual_style})، ودون أي عناصر عشوائية أو نصوص داخل الصورة.
- في حقل category_tag اكتب تصنيفاً قصيراً من كلمتين بالعربية مثل: أسرار التاريخ / علم النفس / غرائب العالم.
- في حقل search_hashtags اكتب 6 هاشتاجات عربية وإنجليزية هي الأكثر بحثاً وانتشاراً في هذا الموضوع تحديداً.

أعد النتيجة بصيغة JSON فقط بالبنية التالية تماماً:
{{
  "episode_title": "عنوان قصير وجذاب للحلقة بالعربية (3 إلى 5 كلمات)",
  "category_tag": "أسرار التاريخ",
  "visual_anchor": "Recurring English visual subject, era, and color atmosphere connecting all 6 scenes",
  "hook_description": "سطر وصف مشوّق يحفّز المشاهد على التعليق والمتابعة",
  "search_hashtags": ["#هاشتاج1", "#هاشتاج2", "#هاشتاج3", "#هاشتاج4", "#هاشتاج5", "#هاشتاج6"],
  "cta_text": "عبارة تفاعلية قصيرة للنهاية (3 إلى 5 كلمات مثل: ما رأيك؟ اكتب في التعليقات)",
  "scenes": [
    {{
      "narration": "نص التعليق الصوتي للمشهد بالعربية",
      "image_prompt": "Detailed English scene illustration directly depicting the narration, {visual_style}, vertical 9:16 composition, ultra detailed, no text, no watermark"
    }}
  ]
}}
"""
    parsed = call_gemini_json(api_key, prompt)
    scenes = parsed.get("scenes", [])
    if not isinstance(scenes, list) or len(scenes) < 4:
        raise RuntimeError("السيناريو المولّد غير مكتمل.")
    parsed["scenes"] = scenes[:6]
    return parsed


async def synthesize_scene_audio(text: str, output_path: Path, scene_index: int = 0, total_scenes: int = 6):
    if scene_index == 0:
        rate = "+8%"
    elif scene_index == total_scenes - 1:
        rate = "+3%"
    else:
        rate = "+5%"

    candidate_voices = []
    if TTS_VOICE:
        candidate_voices.append(TTS_VOICE)
    for fallback_voice in ["ar-EG-ShakirNeural", "ar-SA-HamedNeural"]:
        if fallback_voice not in candidate_voices:
            candidate_voices.append(fallback_voice)

    for voice in candidate_voices:
        for attempt in range(2):
            try:
                communicate = edge_tts.Communicate(text, voice, rate=rate)
                await communicate.save(str(output_path))
                if output_path.exists() and output_path.stat().st_size > 500:
                    return
            except Exception as e:
                print(f"Edge-TTS warning ({voice}, try {attempt + 1}): {e}")
                await asyncio.sleep(2)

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
    return max(2.2, float(res.stdout.strip()))


def apply_studio_color_grade(image_path: Path):
    try:
        with Image.open(image_path) as img:
            rgb = img.convert("RGB")
            rgb = ImageEnhance.Contrast(rgb).enhance(ACTIVE_STYLE["contrast"])
            rgb = ImageEnhance.Color(rgb).enhance(ACTIVE_STYLE["saturation"])
            rgb = ImageEnhance.Sharpness(rgb).enhance(1.12)
            rgb.save(image_path, "JPEG", quality=93)
    except Exception as e:
        print(f"Color grade warning: {e}")


def try_gemini_image(prompt: str, output_path: Path) -> bool:
    global GEMINI_IMAGE_UNAVAILABLE
    if not GEMINI_API_KEY or GEMINI_IMAGE_UNAVAILABLE:
        return False

    for model_name in ["gemini-2.0-flash-preview-image-generation", "imagen-3.0-generate-002"]:
        if "imagen" in model_name:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:predict?key={GEMINI_API_KEY}"
            payload = {
                "instances": [{"prompt": f"Vertical 9:16 illustration, no text: {prompt}"}],
                "parameters": {"sampleCount": 1, "aspectRatio": "9:16"},
            }
        else:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "contents": [
                    {
                        "parts": [
                            {
                                "text": (
                                    "Create a high-resolution vertical 9:16 cinematic illustration "
                                    f"with zero text and zero watermarks: {prompt}"
                                )
                            }
                        ]
                    }
                ],
                "generationConfig": {"responseModalities": ["IMAGE"]},
            }

        try:
            resp = requests.post(url, json=payload, timeout=60)
            if resp.status_code == 200:
                body = resp.json()
                # Imagen response
                preds = body.get("predictions", [])
                if preds and preds[0].get("bytesBase64Encoded"):
                    raw_bytes = base64.b64decode(preds[0]["bytesBase64Encoded"])
                    if len(raw_bytes) > 10000:
                        output_path.write_bytes(raw_bytes)
                        apply_studio_color_grade(output_path)
                        return True
                # Gemini multimodal response
                parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                for part in parts:
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        raw_bytes = base64.b64decode(inline["data"])
                        if len(raw_bytes) > 10000:
                            output_path.write_bytes(raw_bytes)
                            apply_studio_color_grade(output_path)
                            return True
            elif resp.status_code in (403, 404):
                print(f"Gemini image model {model_name} unavailable ({resp.status_code}).")
        except Exception as e:
            print(f"Gemini image warning ({model_name}): {e}")

    GEMINI_IMAGE_UNAVAILABLE = True
    return False


def fetch_scene_image(prompt: str, anchor: str, output_path: Path, seed: int) -> bool:
    combined = f"{prompt}, {anchor}" if anchor else prompt
    clean_prompt = re.sub(r"[^a-zA-Z0-9 ,.-]", " ", combined)
    clean_prompt = re.sub(r"\s+", " ", clean_prompt).strip()[:360]
    styled_prompt = (
        f"{clean_prompt}, {ACTIVE_STYLE['prompt_style']}, "
        f"vertical 9:16, no text, no watermark"
    )

    if try_gemini_image(styled_prompt, output_path):
        return True

    encoded = urllib.parse.quote(styled_prompt)
    candidate_urls = []
    if POLLINATIONS_API_KEY:
        candidate_urls.append(
            f"https://gen.pollinations.ai/image/{encoded}?width=1080&height=1920&seed={seed}&nologo=true&model=flux&key={POLLINATIONS_API_KEY}"
        )
    candidate_urls.extend([
        f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&seed={seed}&nologo=true&private=true&model=flux",
        f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&seed={seed + 11}&nologo=true&private=true&model=turbo",
    ])

    headers = {"User-Agent": "Mozilla/5.0 (HekayaX-Studio-Final/7.0)"}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"

    for idx, url in enumerate(candidate_urls):
        try:
            resp = requests.get(url, headers=headers, timeout=90)
            ctype = resp.headers.get("Content-Type", "")
            if resp.status_code == 200 and "image" in ctype and len(resp.content) > 15000:
                output_path.write_bytes(resp.content)
                apply_studio_color_grade(output_path)
                return True
        except Exception as e:
            print(f"Pollinations fallback warning (try {idx + 1}): {e}")
        time.sleep(2.5)

    return False


def ensure_all_images_ready(image_paths: list[Path], failed_indices: list[int]):
    valid_paths = [p for i, p in enumerate(image_paths) if i not in failed_indices and p.exists()]
    if valid_paths:
        for idx in failed_indices:
            donor = valid_paths[idx % len(valid_paths)]
            shutil.copyfile(donor, image_paths[idx])
        return

    for path in image_paths:
        fallback = Image.new("RGB", (1080, 1920), (20, 28, 46))
        draw = ImageDraw.Draw(fallback)
        for y in range(1920):
            r = int(20 + (y / 1920) * 40)
            g = int(28 + (y / 1920) * 35)
            b = int(46 + (y / 1920) * 60)
            draw.line([(0, y), (1080, y)], fill=(r, g, b))
        fallback.save(path, "JPEG", quality=92)


def get_text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, is_rtl: bool = True) -> tuple[int, int]:
    prepared = prepare_arabic_text(text) if is_rtl else text
    kwargs = {"direction": "rtl"} if (is_rtl and HAS_RAQM) else {}
    bbox = draw.textbbox((0, 0), prepared, font=font, **kwargs)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def split_narration_into_chunks(narration: str) -> list[str]:
    words = narration.split()
    if len(words) <= 5 and len(narration) <= 36:
        return [narration]

    total_chars = sum(len(w) for w in words)
    best_split = max(1, len(words) // 2)
    best_diff = total_chars

    for i in range(1, len(words)):
        left_len = sum(len(w) for w in words[:i])
        right_len = total_chars - left_len
        diff = abs(left_len - right_len)
        if diff < best_diff:
            best_diff = diff
            best_split = i

    return [" ".join(words[:best_split]), " ".join(words[best_split:])]


def create_chunk_overlay(
    subtitle_line: str,
    overlay_path: Path,
    scene_index: int = 0,
    total_scenes: int = 6,
    category_tag: str = "",
    hook_title: str = "",
    cta_badge: str = "",
):
    width, height = 1080, 1920
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    rtl_kwargs = {"direction": "rtl"} if HAS_RAQM else {}
    accent = ACTIVE_STYLE["accent_rgb"]

    for y in range(230):
        alpha = int(125 * (1 - y / 230))
        draw.line([(0, y), (width, y)], fill=(6, 9, 16, alpha))
    for y in range(height - 480, height):
        progress = (y - (height - 480)) / 480
        alpha = int(165 * progress)
        draw.line([(0, y), (width, y)], fill=(6, 9, 16, alpha))

    brand_font = load_latin_font(28)
    brand_text = "HekayaX"
    bw, bh = get_text_size(draw, brand_text, brand_font, is_rtl=False)
    dot_space = 18
    bx = width - bw - 48
    by = 64
    pill_left = bx - 16 - dot_space
    pill_right = bx + bw + 16
    draw.rounded_rectangle(
        [pill_left, by - 8, pill_right, by + bh + 11],
        radius=15,
        fill=(10, 14, 24, 160),
        outline=(accent[0], accent[1], accent[2], 195),
        width=2,
    )
    dot_y = by + (bh // 2) + 2
    draw.ellipse(
        [pill_left + 12, dot_y - 5, pill_left + 22, dot_y + 5],
        fill=(accent[0], accent[1], accent[2], 255),
    )
    draw.text((bx, by), brand_text, font=brand_font, fill=(255, 255, 255, 250))

    left_label = (
        f"الحلقة {EPISODE_NUM}/{TOTAL_EPISODES}"
        if TOTAL_EPISODES > 1
        else (category_tag or ACTIVE_STYLE["label_ar"])
    )
    if left_label:
        ep_prepared = prepare_arabic_text(left_label)
        ep_font = load_arabic_font(25)
        ew, eh = get_text_size(draw, left_label, ep_font, is_rtl=True)
        ex, ey = 46, 64
        draw.rounded_rectangle(
            [ex - 15, ey - 7, ex + ew + 15, ey + eh + 11],
            radius=15,
            fill=ACTIVE_STYLE["badge_bg"],
            outline=(255, 255, 255, 130),
            width=2,
        )
        draw.text((ex, ey), ep_prepared, font=ep_font, fill=(255, 255, 255, 250), **rtl_kwargs)

    if hook_title:
        hook_font = load_arabic_font(32)
        hw, hh = get_text_size(draw, hook_title, hook_font, is_rtl=True)
        if hw < width - 140:
            hx = (width - hw) // 2
            hy = 160
            draw.rounded_rectangle(
                [hx - 24, hy - 10, hx + hw + 24, hy + hh + 14],
                radius=18,
                fill=(10, 14, 24, 185),
                outline=(accent[0], accent[1], accent[2], 205),
                width=2,
            )
            draw.text(
                (hx, hy),
                prepare_arabic_text(hook_title),
                font=hook_font,
                fill=(accent[0], accent[1], accent[2], 255),
                **rtl_kwargs,
            )

    sub_font = load_arabic_font(32)
    prepared_sub = prepare_arabic_text(subtitle_line)
    sw, sh = get_text_size(draw, subtitle_line, sub_font, is_rtl=True)

    if sw > width - 140:
        sub_font = load_arabic_font(28)
        sw, sh = get_text_size(draw, subtitle_line, sub_font, is_rtl=True)

    pad_x = 22
    pad_y = 10
    box_w = sw + pad_x * 2
    box_h = sh + pad_y * 2
    box_left = (width - box_w) // 2
    box_top = height - box_h - 245

    draw.rounded_rectangle(
        [box_left, box_top, box_left + box_w, box_top + box_h],
        radius=16,
        fill=(6, 9, 16, 175),
        outline=(255, 255, 255, 50),
        width=1,
    )

    tx = box_left + pad_x
    ty = box_top + pad_y - 2
    draw.text((tx + 1, ty + 1), prepared_sub, font=sub_font, fill=(0, 0, 0, 225), **rtl_kwargs)
    draw.text((tx, ty), prepared_sub, font=sub_font, fill=(255, 255, 255, 255), **rtl_kwargs)

    dots_count = max(1, total_scenes)
    dot_spacing = 22
    total_dots_w = (dots_count - 1) * dot_spacing
    start_x = (width - total_dots_w) // 2
    dots_y = box_top + box_h + 22
    for d in range(dots_count):
        cx = start_x + d * dot_spacing
        if d == scene_index:
            draw.rounded_rectangle(
                [cx - 10, dots_y - 4, cx + 10, dots_y + 4],
                radius=4,
                fill=(accent[0], accent[1], accent[2], 245),
            )
        elif d < scene_index:
            draw.ellipse(
                [cx - 4, dots_y - 4, cx + 4, dots_y + 4],
                fill=(accent[0], accent[1], accent[2], 145),
            )
        else:
            draw.ellipse(
                [cx - 4, dots_y - 4, cx + 4, dots_y + 4],
                fill=(255, 255, 255, 85),
            )

    if cta_badge:
        cta_font = load_arabic_font(26)
        cw, ch = get_text_size(draw, cta_badge, cta_font, is_rtl=True)
        if cw < width - 180:
            cx = (width - cw) // 2
            cy = box_top - ch - 26
            draw.rounded_rectangle(
                [cx - 18, cy - 7, cx + cw + 18, cy + ch + 10],
                radius=14,
                fill=(accent[0], accent[1], accent[2], 225),
            )
            draw.text(
                (cx, cy),
                prepare_arabic_text(cta_badge),
                font=cta_font,
                fill=(12, 16, 26, 255),
                **rtl_kwargs,
            )

    overlay.save(overlay_path, "PNG")


def make_scene_clip(
    image_path: Path,
    chunk_overlays: list[tuple[Path, float]],
    audio_path: Path,
    clip_path: Path,
    scene_index: int,
):
    duration = get_media_duration(audio_path) + 0.22
    fps = 30
    total_frames = max(60, int(duration * fps))

    motions = [
        f"zoompan=z='min(zoom+0.0006,1.06)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='1.05':x='(iw-iw/zoom)*(on/{total_frames})':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='max(1.06-0.0006*on,1.00)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='1.05':x='(iw-iw/zoom)*(1-on/{total_frames})':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
    ]
    cam = motions[scene_index % len(motions)]

    inputs = ["-i", str(image_path)]
    for ovl_path, _ in chunk_overlays:
        inputs.extend(["-i", str(ovl_path)])
    inputs.extend(["-i", str(audio_path)])
    audio_input_idx = len(chunk_overlays) + 1

    filter_parts = [f"[0:v]scale=1620:2880,{cam}[v0]"]
    current_t = 0.0
    for i, (_, chunk_dur) in enumerate(chunk_overlays):
        end_t = duration if i == len(chunk_overlays) - 1 else min(duration, current_t + chunk_dur)
        in_label = f"[v{i}]"
        out_label = f"[v{i + 1}]" if i < len(chunk_overlays) - 1 else "[vout]"
        filter_parts.append(
            f"{in_label}[{i + 1}:v]overlay=0:0:enable='between(t,{current_t:.3f},{end_t:.3f})'{out_label}"
        )
        current_t = end_t

    cmd = [
        "ffmpeg",
        "-y",
        *inputs,
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "[vout]",
        "-map",
        f"{audio_input_idx}:a",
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
    ]
    subprocess.run(cmd, check=True)


def assemble_final_video(clip_paths: list[Path], output_video: Path):
    raw_merged = WORK_DIR / "merged_raw.mp4"

    try:
        if len(clip_paths) == 1:
            raw_merged = clip_paths[0]
        else:
            fade_dur = 0.30
            durations = [get_media_duration(p) for p in clip_paths]
            inputs = []
            for p in clip_paths:
                inputs.extend(["-i", str(p)])

            v_filters = []
            a_filters = []
            offset = durations[0] - fade_dur
            prev_v = "[0:v]"
            prev_a = "[0:a]"

            for i in range(1, len(clip_paths)):
                out_v = f"[v{i}]" if i < len(clip_paths) - 1 else "[vout]"
                out_a = f"[a{i}]" if i < len(clip_paths) - 1 else "[aout]"
                v_filters.append(
                    f"{prev_v}[{i}:v]xfade=transition=fade:duration={fade_dur}:offset={max(0.5, offset):.3f}{out_v}"
                )
                a_filters.append(f"{prev_a}[{i}:a]acrossfade=d={fade_dur}{out_a}")
                prev_v = out_v
                prev_a = out_a
                offset += durations[i] - fade_dur

            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    *inputs,
                    "-filter_complex",
                    ";".join(v_filters + a_filters),
                    "-map",
                    "[vout]",
                    "-map",
                    "[aout]",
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
                    str(raw_merged),
                ],
                check=True,
            )
    except Exception as e:
        print(f"xfade fallback to concat: {e}")
        concat_file = WORK_DIR / "concat_list.txt"
        concat_file.write_text(
            "\n".join(f"file '{p.resolve().as_posix()}'" for p in clip_paths),
            encoding="utf-8",
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_file),
                "-c",
                "copy",
                str(raw_merged),
            ],
            check=True,
        )

    total_dur = max(1.0, get_media_duration(raw_merged))
    bar_hex = ACTIVE_STYLE["accent_hex"]
    progress_filter = (
        f"[0:v]fade=t=in:st=0:d=0.25,drawbox=x=0:y=ih-7:w=iw:h=7:color=black@0.45:t=fill[bgbar];"
        f"color=c={bar_hex}:s=1080x7:d={total_dur:.3f}[accentbar];"
        f"[bgbar][accentbar]overlay=x='-W+(W*(t/{total_dur:.3f}))':y=H-7:shortest=1[vfinal]"
    )
    fade_out_st = max(0.5, total_dur - 0.35)
    voice_mastering = (
        f"highpass=f=85,acompressor=threshold=-18dB:ratio=3:attack=10:release=120,"
        f"loudnorm=I=-15:TP=-1.5:LRA=9,afade=t=out:st={fade_out_st:.2f}:d=0.35"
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
            voice_mastering,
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


def build_cover_image(first_scene_img: Path, ep_title: str, category_tag: str, cover_path: Path):
    with Image.open(first_scene_img) as base:
        cover = base.convert("RGBA").resize((1080, 1920), Image.Resampling.LANCZOS)

    overlay = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    rtl_kwargs = {"direction": "rtl"} if HAS_RAQM else {}
    accent = ACTIVE_STYLE["accent_rgb"]

    for y in range(1150, 1920):
        alpha = int(215 * ((y - 1150) / 770))
        draw.line([(0, y), (1080, y)], fill=(8, 11, 18, alpha))

    brand_font = load_latin_font(30)
    bw, bh = get_text_size(draw, "HekayaX", brand_font, is_rtl=False)
    bx, by = 1080 - bw - 50, 70
    draw.rounded_rectangle([bx - 18, by - 9, bx + bw + 18, by + bh + 12], radius=16, fill=(10, 14, 24, 175), outline=(accent[0], accent[1], accent[2], 210), width=2)
    draw.text((bx, by), "HekayaX", font=brand_font, fill=(255, 255, 255, 255))

    cat_font = load_arabic_font(30)
    cw, ch = get_text_size(draw, category_tag, cat_font, is_rtl=True)
    cx = (1080 - cw) // 2
    cy = 1430
    draw.rounded_rectangle([cx - 22, cy - 8, cx + cw + 22, cy + ch + 12], radius=16, fill=(accent[0], accent[1], accent[2], 235))
    draw.text((cx, cy), prepare_arabic_text(category_tag), font=cat_font, fill=(12, 16, 26, 255), **rtl_kwargs)

    title_font = load_arabic_font(54)
    tw, th = get_text_size(draw, ep_title, title_font, is_rtl=True)
    if tw > 940:
        title_font = load_arabic_font(42)
        tw, th = get_text_size(draw, ep_title, title_font, is_rtl=True)
    tx = (1080 - tw) // 2
    ty = 1520
    draw.text((tx + 3, ty + 3), prepare_arabic_text(ep_title), font=title_font, fill=(0, 0, 0, 240), **rtl_kwargs)
    draw.text((tx, ty), prepare_arabic_text(ep_title), font=title_font, fill=(255, 255, 255, 255), **rtl_kwargs)

    composed = Image.alpha_composite(cover, overlay).convert("RGB")
    # تصغير الغلاف لمقاس تليجرام القياسي (180x320 وحجم أقل من 200KB) لضمان ظهوره دائماً
    tg_thumb = composed.resize((180, 320), Image.Resampling.LANCZOS)
    tg_thumb.save(cover_path, "JPEG", quality=85, optimize=True)


def send_telegram_episode(video_path: Path, cover_path: Path, caption: str):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("بيانات تليجرام غير مكتملة.")

    btn_text = (
        f"🚀 نشر الحلقة ({EPISODE_NUM}/{TOTAL_EPISODES}) على المنصات"
        if TOTAL_EPISODES > 1
        else "🚀 نشر الآن على المنصات"
    )
    reply_markup = {
        "inline_keyboard": [
            [{"text": btn_text, "callback_data": "publish_video"}],
            [{"text": "🔄 إعادة إنتاج نسخة أخرى", "callback_data": "regen_video"}],
        ]
    }

    with open(video_path, "rb") as video_file, open(cover_path, "rb") as cover_file:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo",
            data={
                "chat_id": CHAT_ID,
                "caption": caption[:1000],
                "supports_streaming": "true",
                "reply_markup": json.dumps(reply_markup, ensure_ascii=False),
            },
            files={
                "video": (f"hekayax_ep{EPISODE_NUM}.mp4", video_file, "video/mp4"),
                "thumbnail": (f"hekayax_cover{EPISODE_NUM}.jpg", cover_file, "image/jpeg"),
            },
            timeout=180,
        )

    if resp.status_code != 200:
        raise RuntimeError(f"فشل إرسال الفيديو إلى تليجرام ({resp.status_code}): {resp.text}")


def trigger_next_episode(series_plan: dict):
    next_ep = EPISODE_NUM + 1
    if next_ep > TOTAL_EPISODES or not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        return

    next_title = series_plan["episodes"][next_ep - 1].get("title", TOPIC)
    msg_resp = requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        json={
            "chat_id": CHAT_ID,
            "text": f"⏳ بدء إنتاج الحلقة ({next_ep}/{TOTAL_EPISODES}): «{next_title}»...",
        },
        timeout=15,
    )
    next_status_id = ""
    if msg_resp.status_code == 200:
        next_status_id = str(msg_resp.json().get("result", {}).get("message_id", ""))

    requests.post(
        f"https://api.github.com/repos/{GITHUB_REPOSITORY}/dispatches",
        headers={
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "HekayaX-Series-Runner",
        },
        json={
            "event_type": "produce_reel",
            "client_payload": {
                "topic": TOPIC,
                "chat_id": CHAT_ID,
                "status_message_id": next_status_id,
                "total_episodes": str(TOTAL_EPISODES),
                "episode_num": str(next_ep),
                "series_context": json.dumps(series_plan, ensure_ascii=False),
                "trigger_source": TRIGGER_SOURCE,
            },
        },
        timeout=20,
    )


async def main():
    try:
        series_plan = {}
        if TOTAL_EPISODES > 1:
            if SERIES_CONTEXT_RAW:
                series_plan = json.loads(SERIES_CONTEXT_RAW)
            else:
                update_progress(5, f"تخطيط قصة السلسلة الكاملة ({TOTAL_EPISODES} حلقات)...")
                series_plan = build_series_plan(TOPIC, TOTAL_EPISODES, GEMINI_API_KEY)

        update_progress(12, "كتابة السيناريو وتحديد الهوية البصرية والهاشتاجات...")
        script = generate_episode_script(TOPIC, EPISODE_NUM, TOTAL_EPISODES, series_plan, GEMINI_API_KEY)
        scenes = script["scenes"]
        ep_title = script.get("episode_title") or TOPIC
        category_tag = script.get("category_tag") or ACTIVE_STYLE["label_ar"]
        visual_anchor = script.get("visual_anchor") or series_plan.get("visual_anchor", "")
        hook_desc = script.get("hook_description") or f"✨ {ep_title}"
        cta_text = script.get("cta_text") or "تابع HekayaX للمزيد ✨"
        hashtags_line = build_viral_hashtags(TOPIC, script.get("search_hashtags"))

        prefix = f"🎬 {ep_title} (الحلقة {EPISODE_NUM}/{TOTAL_EPISODES})\n" if TOTAL_EPISODES > 1 else f"🎬 {ep_title}\n"
        caption = f"{prefix}{hook_desc}\n\n{hashtags_line}"

        update_progress(28, f"توليد التعليق الصوتي الديناميكي لـ {len(scenes)} مشاهد...")
        audio_paths = [WORK_DIR / f"audio_{idx}.mp3" for idx in range(len(scenes))]
        await asyncio.gather(
            *[
                synthesize_scene_audio(scene["narration"], audio_paths[idx], scene_index=idx, total_scenes=len(scenes))
                for idx, scene in enumerate(scenes)
            ]
        )

        update_progress(52, f"رسم وتوحيد ألوان {len(scenes)} مشاهد بستايل ({ACTIVE_STYLE['label_ar']})...")
        image_paths = [WORK_DIR / f"scene_{idx}.jpg" for idx in range(len(scenes))]
        base_seed = int(time.time()) % 100000

        def _fetch_worker(idx: int) -> tuple[int, bool]:
            time.sleep(idx * 0.9)
            ok = fetch_scene_image(scenes[idx]["image_prompt"], visual_anchor, image_paths[idx], seed=base_seed + idx * 23)
            return idx, ok

        failed_indices = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            for idx, ok in pool.map(_fetch_worker, range(len(scenes))):
                if not ok:
                    failed_indices.append(idx)

        ensure_all_images_ready(image_paths, failed_indices)

        update_progress(76, "تنسيق الهوية البصرية والترجمة ومؤشر المشاهد...")
        clip_paths = []
        total_s = len(scenes)
        for idx, scene in enumerate(scenes):
            total_scene_dur = get_media_duration(audio_paths[idx]) + 0.22
            chunks = split_narration_into_chunks(scene["narration"])
            total_words = max(1, sum(len(c.split()) for c in chunks))

            chunk_overlays = []
            for c_idx, chunk_text in enumerate(chunks):
                ovl_path = WORK_DIR / f"overlay_{idx}_{c_idx}.png"
                hook = ep_title if (idx == 0 and c_idx == 0) else ""
                cta = cta_text if (idx == total_s - 1 and c_idx == len(chunks) - 1) else ""
                create_chunk_overlay(
                    chunk_text,
                    ovl_path,
                    scene_index=idx,
                    total_scenes=total_s,
                    category_tag=category_tag,
                    hook_title=hook,
                    cta_badge=cta,
                )
                chunk_dur = total_scene_dur * (len(chunk_text.split()) / total_words)
                chunk_overlays.append((ovl_path, chunk_dur))

            clip_path = WORK_DIR / f"clip_{idx}.mp4"
            make_scene_clip(
                image_paths[idx],
                chunk_overlays,
                audio_paths[idx],
                clip_path,
                scene_index=idx,
            )
            clip_paths.append(clip_path)

        update_progress(92, "إخراج الفيديو والغلاف وإرسالهما إلى تليجرام...")
        final_video = WORK_DIR / f"final_reel_ep{EPISODE_NUM}.mp4"
        cover_image = WORK_DIR / f"cover_ep{EPISODE_NUM}.jpg"
        assemble_final_video(clip_paths, final_video)
        build_cover_image(image_paths[0], ep_title, category_tag, cover_image)
        send_telegram_episode(final_video, cover_image, caption)

        if STATUS_MESSAGE_ID:
            auto_tag = "🤖 [المجدوِل التلقائي]\n" if TRIGGER_SOURCE == "autopilot" else ""
            done_msg = (
                f"{auto_tag}✅ اكتملت الحلقة ({EPISODE_NUM}/{TOTAL_EPISODES}): «{ep_title}»!\n"
                f"اضغط زر النشر أسفل الفيديو لنشرها وقتما تشاء."
                if TOTAL_EPISODES > 1
                else f"{auto_tag}✅ اكتمل إنتاج حلقة «{ep_title}» بنجاح! اضغط زر النشر أسفل الفيديو."
            )
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText",
                json={
                    "chat_id": CHAT_ID,
                    "message_id": int(STATUS_MESSAGE_ID),
                    "text": done_msg,
                },
                timeout=15,
            )

        if EPISODE_NUM < TOTAL_EPISODES:
            trigger_next_episode(series_plan)

    except Exception as exc:
        report_error_to_telegram(str(exc))
        raise


if __name__ == "__main__":
    asyncio.run(main())
