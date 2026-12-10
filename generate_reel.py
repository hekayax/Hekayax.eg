import asyncio
import json
import os
import random
import re
import subprocess
import time
import urllib.parse
from pathlib import Path

import arabic_reshaper
import edge_tts
import requests
from bidi.algorithm import get_display
from gtts import gTTS
from PIL import Image, ImageDraw, ImageFont

TOPIC = os.environ.get("TOPIC", "حكاية ملهمة").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
STATUS_MESSAGE_ID = os.environ.get("STATUS_MESSAGE_ID", "").strip()
TOTAL_EPISODES = max(1, min(10, int(os.environ.get("TOTAL_EPISODES", "1") or "1")))
EPISODE_NUM = max(1, int(os.environ.get("EPISODE_NUM", "1") or "1"))
SERIES_CONTEXT_RAW = os.environ.get("SERIES_CONTEXT", "").strip()

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PREFERRED_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
TTS_VOICE = os.environ.get("TTS_VOICE", "ar-EG-ShakirNeural").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
POLLINATIONS_API_KEY = os.environ.get("POLLINATIONS_API_KEY", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "").strip()

WORK_DIR = Path("build_reel")
WORK_DIR.mkdir(parents=True, exist_ok=True)


def format_arabic_text(text: str) -> str:
    if not text:
        return ""
    return get_display(arabic_reshaper.reshape(text))


def load_font(size: int) -> ImageFont.FreeTypeFont:
    font_candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoKufiArabic-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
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
    text = (
        f"⏳ جاري إنتاج: «{TOPIC}»{ep_label()}\n"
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


def build_series_plan(topic: str, total_episodes: int, api_key: str) -> dict:
    prompt = f"""
أنت مخرج ومؤلف مسلسلات أنيميشن 3D Pixar/Disney لقناة «HekayaX».
الموضوع العام للسلسلة: "{topic}"
عدد الحلقات المطلوبة: {total_episodes} حلقات مترابطة درامياً.

ضع خطة متماسكة للسلسلة مع وصف بصري ثابت للشخصيات الرئيسية بالإنجليزية لضمان ظهور نفس الشخصيات في جميع الحلقات.
أعد JSON فقط بالصيغة التالية:
{{
  "character_bible": "Consistent English visual description of main characters, clothing, and 3D Pixar/Disney art style",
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
    if total_eps > 1:
        ep_info = series_plan["episodes"][ep_num - 1]
        char_bible = series_plan.get("character_bible", "3D Pixar Disney style characters")
        is_last = ep_num == total_eps
        ending_rule = (
            "اختم الحلقة بنهاية ملحمية مُرضية للسلسلة بالكامل."
            if is_last
            else f"اختم الحلقة بجملة تشويقية مشوّقة تمهّد للحلقة {ep_num + 1}."
        )
        context_block = f"""
هذه الحلقة رقم {ep_num} من أصل {total_eps} حلقات في سلسلة: "{topic}".
عنوان هذه الحلقة: "{ep_info.get('title', topic)}"
ملخص أحداث هذه الحلقة: "{ep_info.get('summary', '')}"
الوصف البصري الثابت للشخصيات: "{char_bible}"
قاعدة النهاية: {ending_rule}
"""
    else:
        char_bible = "3D Pixar Disney style expressive characters"
        context_block = f'الموضوع المطلوب لحلقة مستقلة كاملة: "{topic}"'

    prompt = f"""
أنت كاتب سيناريو ومخرج أنيميشن لقناة «HekayaX».
{context_block}

اكتب سيناريو مشوّقاً مكوناً من 6 مشاهد بالضبط باللغة العربية الفصحى السلسة (كل مشهد جملة واحدة مركّزة بين 10 إلى 15 كلمة).
أعد النتيجة بصيغة JSON فقط بالبنية التالية تماماً:
{{
  "episode_title": "عنوان الحلقة القصير بالعربية",
  "caption": "وصف جذاب للحلقة مع رقم الحلقة إن كانت سلسلة و5 هاشتاجات مناسبة #HekayaX",
  "scenes": [
    {{
      "narration": "نص التعليق الصوتي للمشهد بالعربية",
      "image_prompt": "Detailed English 3D Pixar Disney animation scene incorporating ({char_bible}), dynamic action pose, cinematic volumetric lighting, vertical 9:16, no text"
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


async def synthesize_scene_audio(text: str, output_path: Path):
    candidate_voices = []
    if TTS_VOICE:
        candidate_voices.append(TTS_VOICE)
    for fallback_voice in ["ar-EG-ShakirNeural", "ar-SA-HamedNeural"]:
        if fallback_voice not in candidate_voices:
            candidate_voices.append(fallback_voice)

    for voice in candidate_voices:
        for attempt in range(2):
            try:
                communicate = edge_tts.Communicate(text, voice, rate="+4%")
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


def fetch_animation_image(prompt: str, output_path: Path, seed: int):
    styled_prompt = (
        f"{prompt}, 3D Pixar and Disney animated movie frame, "
        f"expressive animation, dynamic camera angle, rich cinematic lighting, vertical 9:16, no text, no watermark"
    )
    encoded = urllib.parse.quote(styled_prompt)
    url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width=1080&height=1920&seed={seed}&nologo=true&model=flux"
    )
    headers = {}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"

    for attempt in range(3):
        try:
            resp = requests.get(url, headers=headers, timeout=90)
            if resp.status_code == 200 and len(resp.content) > 5000:
                output_path.write_bytes(resp.content)
                return
        except Exception as e:
            print(f"Image fetch warning (try {attempt + 1}): {e}")
        time.sleep(3 * (attempt + 1))

    fallback = Image.new("RGB", (1080, 1920), (18, 26, 48))
    draw = ImageDraw.Draw(fallback)
    for y in range(1920):
        r = int(18 + (y / 1920) * 35)
        g = int(26 + (y / 1920) * 55)
        b = int(48 + (y / 1920) * 90)
        draw.line([(0, y), (1080, y)], fill=(r, g, b))
    fallback.save(output_path, "JPEG", quality=92)


def wrap_arabic_lines(text: str, font: ImageFont.FreeTypeFont, max_width: int, draw: ImageDraw.ImageDraw) -> list[str]:
    words = text.split()
    lines = []
    current = []
    for word in words:
        trial = " ".join(current + [word])
        bbox = draw.textbbox((0, 0), format_arabic_text(trial), font=font)
        if (bbox[2] - bbox[0]) <= max_width or not current:
            current.append(word)
        else:
            lines.append(" ".join(current))
            current = [word]
    if current:
        lines.append(" ".join(current))
    return lines


def create_scene_overlay(narration: str, overlay_path: Path):
    width, height = 1080, 1920
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # شعار HekayaX أعلى اليمين
    brand_font = load_font(36)
    brand_text = "HekayaX"
    b_box = draw.textbbox((0, 0), brand_text, font=brand_font)
    bw, bh = b_box[2] - b_box[0], b_box[3] - b_box[1]
    bx, by = width - bw - 54, 68
    draw.rounded_rectangle(
        [bx - 20, by - 10, bx + bw + 20, by + bh + 14],
        radius=18,
        fill=(10, 15, 30, 140),
        outline=(255, 215, 0, 175),
        width=2,
    )
    draw.text((bx, by), brand_text, font=brand_font, fill=(255, 255, 255, 235))

    # شارة رقم الحلقة أعلى اليسار في حال كانت سلسلة
    if TOTAL_EPISODES > 1:
        ep_text = format_arabic_text(f"الحلقة {EPISODE_NUM} من {TOTAL_EPISODES}")
        ep_font = load_font(32)
        e_box = draw.textbbox((0, 0), ep_text, font=ep_font)
        ew, eh = e_box[2] - e_box[0], e_box[3] - e_box[1]
        ex, ey = 54, 68
        draw.rounded_rectangle(
            [ex - 18, ey - 10, ex + ew + 18, ey + eh + 14],
            radius=18,
            fill=(180, 45, 30, 175),
            outline=(255, 255, 255, 130),
            width=2,
        )
        draw.text((ex, ey), ep_text, font=ep_font, fill=(255, 255, 255, 245))

    # صندوق الترجمة السينمائي
    sub_font = load_font(48)
    lines = wrap_arabic_lines(narration, sub_font, max_width=880, draw=draw)
    line_height = 68
    box_height = len(lines) * line_height + 46
    box_top = height - box_height - 230
    box_bottom = box_top + box_height

    draw.rounded_rectangle(
        [62, box_top, width - 62, box_bottom],
        radius=28,
        fill=(8, 12, 24, 175),
        outline=(255, 215, 0, 75),
        width=2,
    )

    y_cursor = box_top + 20
    for line in lines:
        shaped = format_arabic_text(line)
        l_box = draw.textbbox((0, 0), shaped, font=sub_font)
        lw = l_box[2] - l_box[0]
        lx = (width - lw) // 2
        draw.text((lx + 2, y_cursor + 2), shaped, font=sub_font, fill=(0, 0, 0, 230))
        draw.text((lx, y_cursor), shaped, font=sub_font, fill=(255, 255, 255, 255))
        y_cursor += line_height

    overlay.save(overlay_path, "PNG")


def create_particles_layer(particles_path: Path, seed: int):
    """ينشئ طبقة جزيئات ضوئية ذهبية شفافة تتحرك فوق المشهد لإضفاء حيوية الأنيميشن"""
    rng = random.Random(seed)
    width, height = 1080, 1920
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for _ in range(42):
        cx = rng.randint(40, width - 40)
        cy = rng.randint(120, height - 120)
        radius = rng.randint(4, 14)
        alpha = rng.randint(45, 135)
        draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            fill=(255, 230, 150, alpha),
        )
    layer.save(particles_path, "PNG")


def make_animated_scene_clip(
    image_path: Path,
    overlay_path: Path,
    particles_path: Path,
    audio_path: Path,
    clip_path: Path,
    scene_index: int,
):
    """محرك أنيميشن 2.5D ينوّع حركة الكاميرا بين المشاهد ويضيف جزيئات ضوئية متحركة"""
    duration = get_media_duration(audio_path) + 0.25
    fps = 30
    total_frames = max(60, int(duration * fps))

    motion_presets = [
        f"zoompan=z='min(zoom+0.0014,1.18)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='1.15':x='(iw-iw/zoom)*(on/{total_frames})':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='1.15':x='iw/2-(iw/zoom/2)':y='(ih-ih/zoom)*(1-on/{total_frames})':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='max(1.18-0.0014*on,1.02)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
        f"zoompan=z='1.15':x='(iw-iw/zoom)*(1-on/{total_frames})':y='ih/2-(ih/zoom/2)':d={total_frames}:s=1080x1920:fps={fps}",
    ]
    camera_motion = motion_presets[scene_index % len(motion_presets)]

    filter_complex = (
        f"[0:v]scale=2160:3840,{camera_motion}[bg];"
        f"[bg][1:v]overlay=x='18*sin(t*1.5)':y='mod(-t*38,1920)-1920':format=auto[p1];"
        f"[p1][1:v]overlay=x='18*sin(t*1.5)':y='mod(-t*38,1920)':format=auto[p2];"
        f"[p2][2:v]overlay=0:0:format=auto[v]"
    )

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(image_path),
        "-loop",
        "1",
        "-i",
        str(particles_path),
        "-i",
        str(overlay_path),
        "-i",
        str(audio_path),
        "-filter_complex",
        filter_complex,
        "-map",
        "[v]",
        "-map",
        "3:a",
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
    """يدمج المشاهد بانتقالات Crossfade ناعمة ويضيف خلفية موسيقية هادئة"""
    raw_merged = WORK_DIR / "merged_raw.mp4"

    try:
        if len(clip_paths) == 1:
            raw_merged = clip_paths[0]
        else:
            fade_dur = 0.35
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

            cmd_xfade = [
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
            ]
            subprocess.run(cmd_xfade, check=True)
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

    total_dur = get_media_duration(raw_merged)
    cmd_music = [
        "ffmpeg",
        "-y",
        "-i",
        str(raw_merged),
        "-f",
        "lavfi",
        "-t",
        f"{total_dur:.3f}",
        "-i",
        "aevalsrc=0.018*sin(2*PI*220*t)+0.012*sin(2*PI*277.18*t)+0.010*sin(2*PI*329.63*t):s=44100",
        "-filter_complex",
        "[1:a]lowpass=f=480,afade=t=in:st=0:d=1.5,afade=t=out:st="
        f"{max(0.5, total_dur - 1.5):.2f}:d=1.5[bg];[0:a][bg]amix=inputs=2:duration=first[a]",
        "-map",
        "0:v",
        "-map",
        "[a]",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(output_video),
    ]
    subprocess.run(cmd_music, check=True)


def send_telegram_episode(video_path: Path, caption: str):
    if not TELEGRAM_BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("بيانات تليجرام غير مكتملة.")

    btn_text = (
        f"🚀 نشر الحلقة ({EPISODE_NUM}/{TOTAL_EPISODES}) على المنصات"
        if TOTAL_EPISODES > 1
        else "🚀 نشر الآن على المنصات"
    )
    reply_markup = {
        "inline_keyboard": [
            [{"text": btn_text, "callback_data": "publish_video"}]
        ]
    }

    with open(video_path, "rb") as video_file:
        resp = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo",
            data={
                "chat_id": CHAT_ID,
                "caption": caption[:1000],
                "supports_streaming": "true",
                "reply_markup": json.dumps(reply_markup, ensure_ascii=False),
            },
            files={"video": (f"hekayax_ep{EPISODE_NUM}.mp4", video_file, "video/mp4")},
            timeout=180,
        )

    if resp.status_code != 200:
        raise RuntimeError(f"فشل إرسال الفيديو إلى تليجرام ({resp.status_code}): {resp.text}")


def trigger_next_episode(series_plan: dict):
    """يطلق إنتاج الحلقة التالية في السلسلة تلقائياً على GitHub Actions"""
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

        update_progress(12, "كتابة السيناريو وتصميم مشاهد الأنيميشن...")
        script = generate_episode_script(TOPIC, EPISODE_NUM, TOTAL_EPISODES, series_plan, GEMINI_API_KEY)
        scenes = script["scenes"]
        ep_title = script.get("episode_title") or TOPIC
        prefix = f"🎬 {ep_title} (الحلقة {EPISODE_NUM}/{TOTAL_EPISODES})\n\n" if TOTAL_EPISODES > 1 else ""
        caption = prefix + (script.get("caption") or f"✨ {ep_title} #HekayaX #قصص #أنيميشن")

        update_progress(28, f"توليد التعليق الصوتي ومزامنة {len(scenes)} مشاهد...")
        audio_paths = []
        for idx, scene in enumerate(scenes):
            audio_path = WORK_DIR / f"audio_{idx}.mp3"
            await synthesize_scene_audio(scene["narration"], audio_path)
            audio_paths.append(audio_path)

        update_progress(52, "رسم مشاهد الأنيميشن ثلاثية الأبعاد (3D Pixar Style)...")
        image_paths = []
        overlay_paths = []
        particles_paths = []
        base_seed = int(time.time()) % 100000
        for idx, scene in enumerate(scenes):
            img_path = WORK_DIR / f"scene_{idx}.jpg"
            ovl_path = WORK_DIR / f"overlay_{idx}.png"
            prt_path = WORK_DIR / f"particles_{idx}.png"
            fetch_animation_image(scene["image_prompt"], img_path, seed=base_seed + idx * 19)
            create_scene_overlay(scene["narration"], ovl_path)
            create_particles_layer(prt_path, seed=base_seed + idx * 31)
            image_paths.append(img_path)
            overlay_paths.append(ovl_path)
            particles_paths.append(prt_path)

        update_progress(76, "تحريك الكاميرا والمؤثرات الضوئية والترجمة...")
        clip_paths = []
        for idx in range(len(scenes)):
            clip_path = WORK_DIR / f"clip_{idx}.mp4"
            make_animated_scene_clip(
                image_paths[idx],
                overlay_paths[idx],
                particles_paths[idx],
                audio_paths[idx],
                clip_path,
                scene_index=idx,
            )
            clip_paths.append(clip_path)

        update_progress(92, "دمج الانتقالات السينمائية والموسيقى وإرسال الحلقة...")
        final_video = WORK_DIR / f"final_reel_ep{EPISODE_NUM}.mp4"
        assemble_final_video(clip_paths, final_video)
        send_telegram_episode(final_video, caption)

        if STATUS_MESSAGE_ID:
            done_msg = (
                f"✅ اكتملت الحلقة ({EPISODE_NUM}/{TOTAL_EPISODES}): «{ep_title}»!\n"
                f"اضغط زر النشر أسفل الفيديو لنشرها وقتما تشاء."
                if TOTAL_EPISODES > 1
                else f"✅ اكتمل إنتاج حلقة «{ep_title}» بنجاح! اضغط زر النشر أسفل الفيديو."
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
