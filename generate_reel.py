import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import requests

TOPIC = os.environ.get("TOPIC", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
STATUS_MESSAGE_ID = os.environ.get("STATUS_MESSAGE_ID", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
POLLINATIONS_API_KEY = os.environ.get("POLLINATIONS_API_KEY", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"

OUT = os.environ.get("OUT_DIR", "output")
W, H, FPS = 1080, 1920, 30
VOICE = os.environ.get("TTS_VOICE", "ar-EG-ShakirNeural")
BRAND_NAME = os.environ.get("BRAND_NAME", "HekayaX")


def log(msg):
    print(f"[HekayaX] {msg}", flush=True)


def notify_failure(error_text):
    log(f"ERROR: {error_text}")
    if DRY_RUN or not TELEGRAM_BOT_TOKEN or not CHAT_ID:
        return
    msg = f"⚠️ تعذّر إكمال إنتاج «{TOPIC}»:\n{str(error_text)[:350]}"
    try:
        endpoint = "editMessageText" if STATUS_MESSAGE_ID else "sendMessage"
        body = {"chat_id": CHAT_ID, "text": msg}
        if STATUS_MESSAGE_ID:
            body["message_id"] = int(STATUS_MESSAGE_ID)
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{endpoint}", json=body, timeout=10)
    except Exception:
        pass


try:
    import edge_tts
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "Pillow"])
        from PIL import Image, ImageDraw, ImageFont
except Exception as boot_err:
    notify_failure(f"خطأ في المكتبات: {boot_err}")
    raise


def make_bar(percent):
    p = max(0, min(100, int(round(percent))))
    filled = round(p / 10)
    return ("▓" * filled) + ("░" * (10 - filled)) + f" {p}%"


def update_progress(percent, stage_text):
    log(f"Progress {percent}%: {stage_text}")
    if DRY_RUN or not TELEGRAM_BOT_TOKEN or not CHAT_ID or not STATUS_MESSAGE_ID:
        return
    text = f"⏳ جاري إنتاج الفيديو: «{TOPIC}»\n{make_bar(percent)}\n📍 {stage_text}"
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText",
            json={"chat_id": CHAT_ID, "message_id": int(STATUS_MESSAGE_ID), "text": text},
            timeout=10,
        )
    except Exception:
        pass


def run_cmd(cmd):
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd[:4])}\n{res.stderr[-500:]}")
    return res.stdout


def get_duration(path):
    out = run_cmd([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        path,
    ])
    return float(out.strip())


def find_arabic_font():
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
        "/usr/share/fonts/truetype/arabeyes/ae_AlArabiya.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    for root, _, files in os.walk("/usr/share/fonts"):
        for f in files:
            if f.lower().endswith(".ttf") and ("arabic" in f.lower() or "noto" in f.lower()):
                return os.path.join(root, f)
    return "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def build_brand_watermark(tmp_dir):
    out_wm = os.path.join(tmp_dir, "watermark.png")
    for custom in ("logo.png", "watermark.png", "assets/logo.png"):
        if os.path.exists(custom):
            im = Image.open(custom).convert("RGBA")
            target_w = 220
            target_h = max(40, int(im.height * (target_w / float(im.width))))
            im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)
            r, g, b, a = im.split()
            if a.getpixel((0, 0)) > 200:
                mask_hi = Image.new("L", (target_w * 4, target_h * 4), 0)
                pad = int(target_w * 4 * 0.025)
                ImageDraw.Draw(mask_hi).ellipse((pad, pad, target_w * 4 - pad, target_h * 4 - pad), fill=255)
                a = mask_hi.resize((target_w, target_h), Image.Resampling.LANCZOS)
            if a.getextrema()[1] > 180:
                a = a.point(lambda p: int(p * 0.50))
            Image.merge("RGBA", (r, g, b, a)).save(out_wm)
            return out_wm

    bw, bh = 270, 68
    img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([(0, 0), (bw - 1, bh - 1)], radius=20, fill=(12, 16, 26, 128), outline=(255, 204, 77, 150), width=2)
    draw.polygon([(24, 21), (24, 47), (46, 34)], fill=(255, 204, 77, 180))
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 30)
    except Exception:
        font = ImageFont.load_default()
    draw.text((60, 17), BRAND_NAME, font=font, fill=(255, 255, 255, 180))
    img.save(out_wm)
    return out_wm


def generate_script_with_gemini(topic):
    prompt = f"""
أنت كاتب محتوى ومخرج أفلام أنيميشن قصيرة (YouTube Shorts / Reels) لقناة "{BRAND_NAME}".
اكتب حلقة مشوّقة باللغة العربية الفصحى البسيطة والواضحة حول الموضوع التالي: "{topic}".
أعد JSON صالح فقط بدون أي نص خارجي:
1. قسّم الحلقة إلى 6 مشاهد متسلسلة داخل مصفوفة "scenes".
2. كل مشهد يحتوي على:
   - "narration": جملة تعليق صوتي واحدة واضحة ومشوّقة (9 إلى 14 كلمة) مع كتابة الأسماء الأجنبية نطقاً بالعربية.
   - "subtitle_lines": مصفوفة من سطر واحد أو سطرين بحد أقصى (4 إلى 7 كلمات في السطر، ممنوع سطور من كلمتين).
   - "image_prompt": وصف إنجليزي لمشهد واحد يطابق "narration" حرفياً بأسلوب:
     "3D Pixar and Disney animation movie style, expressive animated characters, vibrant cinematic lighting, vertical 9:16 composition, no text, no watermark"
3. أضف "caption" (وصف عربي جذاب للنشر) و"hashtags" (مصفوفة من 6 وسوم).
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent?key={GEMINI_API_KEY}"
    res = requests.post(
        url,
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.7, "responseMimeType": "application/json"},
        },
        timeout=60,
    )
    if res.status_code != 200:
        raise RuntimeError(f"Gemini API error ({res.status_code}): {res.text[:250]}")
    raw = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
    parsed = json.loads(raw)
    if len(parsed.get("scenes") or []) < 3:
        raise RuntimeError("Gemini returned too few scenes.")
    return parsed


async def _tts_async(text, out_mp3):
    await edge_tts.Communicate(text, VOICE, rate="+2%").save(out_mp3)


def synthesize_scene_audio(text, out_mp3):
    asyncio.run(_tts_async(re.sub(r"\s+", " ", text).strip(), out_mp3))
    return get_duration(out_mp3)


def fetch_animation_image(prompt, idx, out_png):
    prefix = "3D Pixar and Disney animated film still, expressive 3D characters, cinematic lighting, vibrant colors, no text: "
    encoded = urllib.parse.quote(prefix + prompt.strip())
    seed = 4200 + idx * 17
    headers = {"User-Agent": "HekayaX-Studio/2.0"}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"
    urls = [
        f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&model=flux&seed={seed}&nologo=true&enhance=true",
        f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&model=flux&seed={seed + 5}&nologo=true",
        f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&seed={seed + 9}&nologo=true",
    ]
    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(urls[attempt % len(urls)], headers=headers, timeout=90)
            if r.status_code == 200 and len(r.content) > 8000:
                raw_path = out_png + ".raw"
                with open(raw_path, "wb") as f:
                    f.write(r.content)
                im = Image.open(raw_path).convert("RGB")
                cw, ch = int(im.width * 0.93), int(im.height * 0.93)
                left, top = (im.width - cw) // 2, (im.height - ch) // 2
                im.crop((left, top, left + cw, top + ch)).resize((W, H), Image.Resampling.LANCZOS).save(out_png, "PNG")
                return
            last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Failed generating scene {idx + 1} image: {last_err}")


def make_scene_clip(img_path, dur, idx, out_mp4):
    frames = max(int(round(dur * FPS)), FPS)
    zoom_expr = "min(zoom+0.0006,1.10)" if (idx % 2 == 0) else "if(lte(zoom,1.0),1.10,max(1.001,zoom-0.0006))"
    vf = (
        f"scale=2160:3840,"
        f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps={FPS},"
        f"format=yuv420p"
    )
    run_cmd([
        "ffmpeg", "-y", "-loop", "1", "-i", img_path,
        "-vf", vf, "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", out_mp4,
    ])


def normalize_subtitle_lines(lines):
    cleaned = [re.sub(r"\s+", " ", str(x)).strip() for x in (lines or []) if str(x).strip()]
    merged = []
    for line in cleaned:
        if merged and len(merged[-1].split()) <= 3:
            merged[-1] = merged[-1] + " " + line
        else:
            merged.append(line)
    if len(merged) > 1 and len(merged[-1].split()) <= 2:
        merged[-2] = merged[-2] + " " + merged[-1]
        merged.pop()
    return merged[:2]


def assemble_final_video(scene_clips, scene_audios, subtitle_events, watermark_png, tmp_dir, final_mp4):
    vid_list = os.path.join(tmp_dir, "videos.txt")
    with open(vid_list, "w", encoding="utf-8") as f:
        for vp in scene_clips:
            f.write(f"file '{os.path.abspath(vp)}'\n")
    merged_video = os.path.join(tmp_dir, "merged_video.mp4")
    run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", vid_list, "-c", "copy", merged_video])

    aud_list = os.path.join(tmp_dir, "audios.txt")
    with open(aud_list, "w", encoding="utf-8") as f:
        for ap in scene_audios:
            f.write(f"file '{os.path.abspath(ap)}'\n")
    merged_audio = os.path.join(tmp_dir, "merged_audio.mp3")
    run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", aud_list, "-c:a", "libmp3lame", "-q:a", "2", merged_audio])

    font_path = find_arabic_font()
    filters = ["[0:v][2:v]overlay=x=42:y=95[v0]"]
    prev_label = "v0"
    for i, ev in enumerate(subtitle_events):
        txt_file = os.path.join(tmp_dir, f"sub_{i}.txt")
        with open(txt_file, "w", encoding="utf-8") as tf:
            tf.write(ev["text"])
        next_label = f"v{i + 1}"
        start_t = ev["start"]
        end_t = max(start_t + 0.4, ev["end"] - 0.06)
        filters.append(
            f"[{prev_label}]drawtext=fontfile='{font_path}':textfile='{txt_file}':"
            f"fontcolor=white:fontsize=54:borderw=3:bordercolor=black@0.85:"
            f"box=1:boxcolor=black@0.48:boxborderw=22:x=(w-text_w)/2:y=h*0.73:"
            f"enable='between(t,{start_t:.3f},{end_t:.3f})'[{next_label}]"
        )
        prev_label = next_label

    run_cmd([
        "ffmpeg", "-y", "-i", merged_video, "-i", merged_audio, "-i", watermark_png,
        "-filter_complex", ";".join(filters),
        "-map", f"[{prev_label}]", "-map", "1:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", final_mp4,
    ])


def send_telegram(video_path, caption):
    reply_markup = json.dumps({
        "inline_keyboard": [[
            {"text": "🚀 نشر الآن على المنصات", "callback_data": "publish_video"},
            {"text": "❌ إلغاء", "callback_data": "cancel_video"},
        ]]
    })
    with open(video_path, "rb") as vf:
        res = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo",
            data={"chat_id": CHAT_ID, "caption": caption[:1020], "supports_streaming": "true", "reply_markup": reply_markup},
            files={"video": ("hekayax_reel.mp4", vf, "video/mp4")},
            timeout=120,
        )
    if res.status_code != 200 or not res.json().get("ok"):
        raise RuntimeError(f"Telegram sendVideo failed: {res.text[:300]}")


def main():
    try:
        if not TOPIC:
            raise RuntimeError("TOPIC is required")
        if not DRY_RUN:
            missing = [k for k in ("CHAT_ID", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN") if not os.environ.get(k)]
            if missing:
                raise RuntimeError("Missing environment variables: " + ", ".join(missing))

        os.makedirs(OUT, exist_ok=True)
        tmp = os.path.join(OUT, "tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)

        update_progress(15, "كتابة السكربت وتصميم مشاهد الأنيميشن...")
        script = generate_script_with_gemini(TOPIC)
        scenes = script["scenes"]
        total = len(scenes)

        update_progress(25, f"توليد التعليق الصوتي ومزامنة توقيت {total} مشاهد...")
        scene_audios, scene_durations = [], []
        for i, sc in enumerate(scenes):
            aud_path = os.path.join(tmp, f"voice_{i}.mp3")
            scene_durations.append(synthesize_scene_audio(sc["narration"], aud_path))
            scene_audios.append(aud_path)

        scene_images = []
        for i, sc in enumerate(scenes):
            update_progress(35 + int((i / total) * 45), f"رسم مشهد الأنيميشن ({i + 1} من {total})...")
            img_path = os.path.join(tmp, f"scene_{i}.png")
            fetch_animation_image(sc["image_prompt"], i, img_path)
            scene_images.append(img_path)

        update_progress(83, "تحريك مشاهد الأنيميشن ومطابقتها مع الصوت...")
        scene_clips, subtitle_events, cursor_t = [], [], 0.0
        for i, sc in enumerate(scenes):
            dur = scene_durations[i]
            clip_path = os.path.join(tmp, f"clip_{i}.mp4")
            make_scene_clip(scene_images[i], dur, i, clip_path)
            scene_clips.append(clip_path)
            lines = normalize_subtitle_lines(sc.get("subtitle_lines"))
            if lines:
                step = dur / len(lines)
                for j, line in enumerate(lines):
                    subtitle_events.append({"text": line, "start": cursor_t + (j * step), "end": cursor_t + ((j + 1) * step)})
            cursor_t += dur

        update_progress(91, "إضافة شعار المنصة والترجمة والمونتاج النهائي...")
        final_mp4 = os.path.join(OUT, "reel.mp4")
        assemble_final_video(scene_clips, scene_audios, subtitle_events, build_brand_watermark(tmp), tmp, final_mp4)
        log(f"Video ready: {final_mp4} ({get_duration(final_mp4):.1f}s)")

        caption = (script.get("caption", TOPIC) + "\n\n" + " ".join(script.get("hashtags", []))).strip()
        if not DRY_RUN:
            update_progress(97, "رفع الفيديو النهائي وإرساله إلى تليجرام...")
            send_telegram(final_mp4, caption)
            update_progress(100, "تم إنتاج الفيديو وإرساله بنجاح!")
    except Exception as exc:
        notify_failure(str(exc))
        raise


if __name__ == "__main__":
    main()
            
