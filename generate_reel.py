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
    short_err = str(error_text)[:350]
    msg = f"⚠️ تعذّر إكمال إنتاج «{TOPIC}»:\n{short_err}"
    try:
        if STATUS_MESSAGE_ID:
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText",
                json={
                    "chat_id": CHAT_ID,
                    "message_id": int(STATUS_MESSAGE_ID),
                    "text": msg,
                },
                timeout=10,
            )
        else:
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                json={"chat_id": CHAT_ID, "text": msg},
                timeout=10,
            )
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
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText"
    text = (
        f"⏳ جاري إنتاج الفيديو: «{TOPIC}»\n"
        f"{make_bar(percent)}\n"
        f"📍 {stage_text}"
    )
    try:
        requests.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "message_id": int(STATUS_MESSAGE_ID),
                "text": text,
            },
            timeout=10,
        )
    except Exception as exc:
        log(f"Progress update skipped: {exc}")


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
            ratio = target_w / float(im.width)
            target_h = max(40, int(im.height * ratio))
            im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)

            r, g, b, a = im.split()
            # تفريغ الزوايا خارج إطار الدائرة بنعومة عالية
            if a.getpixel((0, 0)) > 200:
                hi_w, hi_h = target_w * 4, target_h * 4
                mask_hi = Image.new("L", (hi_w, hi_h), 0)
                mdraw = ImageDraw.Draw(mask_hi)
                pad = int(hi_w * 0.025)
                mdraw.ellipse((pad, pad, hi_w - pad, hi_h - pad), fill=255)
                a = mask_hi.resize((target_w, target_h), Image.Resampling.LANCZOS)

            # ضبط شفافية الشعار إلى 50%
            max_alpha = a.getextrema()[1]
            if max_alpha > 180:
                a = a.point(lambda p: int(p * 0.50))

            im = Image.merge("RGBA", (r, g, b, a))
            im.save(out_wm)
            return out_wm

    bw, bh = 270, 68
    img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [(0, 0), (bw - 1, bh - 1)],
        radius=20,
        fill=(12, 16, 26, 128),
        outline=(255, 204, 77, 150),
        width=2,
    )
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

الشروط الصارمة للإخراج (أعد JSON صالح فقط بدون أي نص خارجي):
1. قسّم الحلقة إلى 6 مشاهد متسلسلة بالضبط داخل مصفوفة "scenes".
2. كل مشهد يحتوي على:
   - "narration": جملة تعليق صوتي واحدة واضحة ومشوّقة (من 9 إلى 14 كلمة)، مع كتابة أي اسم أجنبي نطقاً بالعربية وتجنب التنوين المتطرف حتى ينطقها المعلّق الصوتي بدقة.
   - "subtitle_lines": مصفوفة من سطر واحد أو سطرين بحد أقصى، كل سطر يحتوي على 4 إلى 7 كلمات واضحة وسهلة القراءة (لا تكتب سطوراً من كلمتين أبداً).
   - "image_prompt": وصف إنجليزي دقيق ومباشر لمشهد واحد يطابق "narration" لهذا المشهد حرفياً، وبأسلوب موحّد:
     "3D Pixar and Disney animation movie style, expressive animated characters, vibrant cinematic lighting, rich textures, vertical 9:16 composition, no text, no watermark"
     مع تحديد العناصر البصرية الملموسة بدقة.
3. أضف "caption": وصف عربي جذاب للنشر مع دعوة للتعليق.
4. أضف "hashtags": مصفوفة من 6 وسوم عربية وإنجليزية مناسبة.

الصيغة المطلوبة:
{{
  "scenes": [
    {{
      "narration": "...",
      "subtitle_lines": ["...", "..."],
      "image_prompt": "..."
    }}
  ],
  "caption": "...",
  "hashtags": ["#HekayaX", "#حكايات"]
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
            "responseMimeType": "application/json",
        },
    }
    res = requests.post(url, json=payload, timeout=60)
    if res.status_code != 200:
        raise RuntimeError(f"Gemini API error ({res.status_code}): {res.text[:250]}")

    data = res.json()
    raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.MULTILINE).strip()
    parsed = json.loads(raw_text)

    scenes = parsed.get("scenes") or []
    if len(scenes) < 3:
        raise RuntimeError("Gemini returned too few scenes.")
    return parsed


async def _tts_async(text, out_mp3):
    communicate = edge_tts.Communicate(text, VOICE, rate="+2%")
    await communicate.save(out_mp3)


def synthesize_scene_audio(text, out_mp3):
    clean_text = re.sub(r"\s+", " ", text).strip()
    asyncio.run(_tts_async(clean_text, out_mp3))
    return get_duration(out_mp3)


def fetch_animation_image(prompt, idx, out_png):
    style_prefix = (
        "3D Pixar and Disney animated film still, high-detail stylized 3D character and environment, "
        "cinematic warm lighting, depth of field, vibrant colors, clean frame with no text or logos: "
    )
    full_prompt = style_prefix + prompt.strip()
    encoded = urllib.parse.quote(full_prompt)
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
        url = urls[attempt % len(urls)]
        try:
            r = requests.get(url, headers=headers, timeout=90)
            if r.status_code == 200 and len(r.content) > 8000:
                raw_path = out_png + ".raw"
                with open(raw_path, "wb") as f:
                    f.write(r.content)
                im = Image.open(raw_path).convert("RGB")
                cw, ch = int(im.width * 0.93), int(im.height * 0.93)
                left = (im.width - cw) // 2
                top = (im.height - ch) // 2
                im = im.crop((left, top, left + cw, top + ch)).resize((W, H), Image.Resampling.LANCZOS)
                im.save(out_png, "PNG")
                return
            last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2 * (attempt + 1))

    raise RuntimeError(f"Failed generating scene {idx + 1} image: {last_err}")


def make_scene_clip(img_path, dur, idx, out_mp4):
    frames = max(int(round(dur * FPS)), FPS)
    if idx % 2 == 0:
        zoom_expr = "min(zoom+0.0006,1.10)"
    else:
        zoom_expr = "if(lte(zoom,1.0),1.10,max(1.001,zoom-0.0006))"

    vf = (
        f"scale=2160:3840,"
        f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={W}x{H}:fps={FPS},"
        f"format=yuv420p"
    )
    run_cmd([
        "ffmpeg", "-y",
        "-loop", "1", "-i", img_path,
        "-vf", vf,
        "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        out_mp4,
    ])


def normalize_subtitle_lines(lines):
    cleaned = [re.sub(r"\s+", " ", str(x)).strip() for x in (lines or []) if str(x).strip()]
    if not cleaned:
        return []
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
        dt = (
            f"[{prev_label}]drawtext=fontfile='{font_path}':textfile='{txt_file}':"
            f"fontcolor=white:fontsize=54:borderw=3:bordercolor=black@0.85:"
            f"box=1:boxcolor=black@0.48:boxborderw=22:"
            f"x=(w-text_w)/2:y=h*0.73:"
            f"enable='between(t,{start_t:.3f},{end_t:.3f})'[{next_label}]"
        )
        filters.append(dt)
        prev_label = next_label

    filter_complex = ";".join(filters)
    run_cmd([
        "ffmpeg", "-y",
        "-i", merged_video,
        "-i", merged_audio,
        "-i", watermark_png,
        "-filter_complex", filter_complex,
        "-map", f"[{prev_label}]",
        "-map", "1:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        "-movflags", "+faststart",
        final_mp4,
    ])


def send_telegram(video_path, caption):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo"
    reply_markup = json.dumps({
        "inline_keyboard": [[
            {"text": "🚀 نشر الآن على المنصات", "callback_data": "publish_video"},
            {"text": "❌ إلغاء", "callback_data": "cancel_video"},
        ]]
    })
    with open(video_path, "rb") as vf:
        res = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "caption": caption[:1020],
                "supports_streaming": "true",
                "reply_markup": reply_markup,
            },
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
        with open(os.path.join(OUT, "script.json"), "w", encoding="utf-8") as f:
            json.dump(script, f, ensure_ascii=False, indent=2)

        scenes = script["scenes"]
        total = len(scenes)
        scene_audios = []
        scene_durations = []

        update_progress(25, f"توليد التعليق الصوتي ومزامنة توقيت {total} مشاهد...")
        for i, sc in enumerate(scenes):
            aud_path = os.path.join(tmp, f"voice_{i}.mp3")
            dur = synthesize_scene_audio(sc["narration"], aud_path)
            scene_audios.append(aud_path)
            scene_durations.append(dur)

        scene_images = []
        for i, sc in enumerate(scenes):
            pct = 35 + int((i / total) * 45)
            update_progress(pct, f"رسم مشهد الأنيميشن ({i + 1} من {total})...")
            img_path = os.path.join(tmp, f"scene_{i}.png")
            fetch_animation_image(sc["image_prompt"], i, img_path)
            scene_images.append(img_path)

        update_progress(83, "تحريك مشاهد الأنيميشن ومطابقتها مع الصوت...")
        scene_clips = []
        subtitle_events = []
        cursor_t = 0.0

        for i, sc in enumerate(scenes):
            dur = scene_durations[i]
            clip_path = os.path.join(tmp, f"clip_{i}.mp4")
            make_scene_clip(scene_images[i], dur, i, clip_path)
            scene_clips.append(clip_path)

            lines = normalize_subtitle_lines(sc.get("subtitle_lines"))
            if lines:
                step = dur / len(lines)
                for j, line in enumerate(lines):
                    subtitle_events.append({
                        "text": line,
                        "start": cursor_t + (j * step),
                        "end": cursor_t + ((j + 1) * step),
                    })
            cursor_t += dur

        update_progress(91, "إضافة شعار المنصة والترجمة والمونتاج النهائي...")
        watermark_png = build_brand_watermark(tmp)
        final_mp4 = os.path.join(OUT, "reel.mp4")
        assemble_final_video(scene_clips, scene_audios, subtitle_events, watermark_png, tmp, final_mp4)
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
idx % 2 == 0:
        zoom_expr = "min(zoom+0.0006,1.10)"
    else:
        zoom_expr = "if(lte(zoom,1.0),1.10,max(1.001,zoom-0.0006))"

    vf = (
        f"scale=2160:3840,"
        f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={W}x{H}:fps={FPS},"
        f"format=yuv420p"
    )
    run_cmd([
        "ffmpeg", "-y",
        "-loop", "1", "-i", img_path,
        "-vf", vf,
        "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        out_mp4,
    ])


def normalize_subtitle_lines(lines):
    cleaned = [re.sub(r"\s+", " ", str(x)).strip() for x in (lines or []) if str(x).strip()]
    if not cleaned:
        return []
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
        dt = (
            f"[{prev_label}]drawtext=fontfile='{font_path}':textfile='{txt_file}':"
            f"fontcolor=white:fontsize=54:borderw=3:bordercolor=black@0.85:"
            f"box=1:boxcolor=black@0.48:boxborderw=22:"
            f"x=(w-text_w)/2:y=h*0.73:"
            f"enable='between(t,{start_t:.3f},{end_t:.3f})'[{next_label}]"
        )
        filters.append(dt)
        prev_label = next_label

    filter_complex = ";".join(filters)
    run_cmd([
        "ffmpeg", "-y",
        "-i", merged_video,
        "-i", merged_audio,
        "-i", watermark_png,
        "-filter_complex", filter_complex,
        "-map", f"[{prev_label}]",
        "-map", "1:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        "-movflags", "+faststart",
        final_mp4,
    ])


def send_telegram(video_path, caption):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo"
    reply_markup = json.dumps({
        "inline_keyboard": [[
            {"text": "🚀 نشر الآن على المنصات", "callback_data": "publish_video"},
            {"text": "❌ إلغاء", "callback_data": "cancel_video"},
        ]]
    })
    with open(video_path, "rb") as vf:
        res = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "caption": caption[:1020],
                "supports_streaming": "true",
                "reply_markup": reply_markup,
            },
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
        with open(os.path.join(OUT, "script.json"), "w", encoding="utf-8") as f:
            json.dump(script, f, ensure_ascii=False, indent=2)

        scenes = script["scenes"]
        total = len(scenes)
        scene_audios = []
        scene_durations = []

        update_progress(25, f"توليد التعليق الصوتي ومزامنة توقيت {total} مشاهد...")
        for i, sc in enumerate(scenes):
            aud_path = os.path.join(tmp, f"voice_{i}.mp3")
            dur = synthesize_scene_audio(sc["narration"], aud_path)
            scene_audios.append(aud_path)
            scene_durations.append(dur)

        scene_images = []
        for i, sc in enumerate(scenes):
            pct = 35 + int((i / total) * 45)
            update_progress(pct, f"رسم مشهد الأنيميشن ({i + 1} من {total})...")
            img_path = os.path.join(tmp, f"scene_{i}.png")
            fetch_animation_image(sc["image_prompt"], i, img_path)
            scene_images.append(img_path)

        update_progress(83, "تحريك مشاهد الأنيميشن ومطابقتها مع الصوت...")
        scene_clips = []
        subtitle_events = []
        cursor_t = 0.0

        for i, sc in enumerate(scenes):
            dur = scene_durations[i]
            clip_path = os.path.join(tmp, f"clip_{i}.mp4")
            make_scene_clip(scene_images[i], dur, i, clip_path)
            scene_clips.append(clip_path)

            lines = normalize_subtitle_lines(sc.get("subtitle_lines"))
            if lines:
                step = dur / len(lines)
                for j, line in enumerate(lines):
                    subtitle_events.append({
                        "text": line,
                        "start": cursor_t + (j * step),
                        "end": cursor_t + ((j + 1) * step),
                    })
            cursor_t += dur

        update_progress(91, "إضافة شعار المنصة والترجمة والمونتاج النهائي...")
        watermark_png = build_brand_watermark(tmp)
        final_mp4 = os.path.join(OUT, "reel.mp4")
        assemble_final_video(scene_clips, scene_audios, subtitle_events, watermark_png, tmp, final_mp4)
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
    short_err = str(error_text)[:350]
    msg = f"⚠️ تعذّر إكمال إنتاج «{TOPIC}»:\n{short_err}"
    try:
        if STATUS_MESSAGE_ID:
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText",
                json={
                    "chat_id": CHAT_ID,
                    "message_id": int(STATUS_MESSAGE_ID),
                    "text": msg,
                },
                timeout=10,
            )
        else:
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                json={"chat_id": CHAT_ID, "text": msg},
                timeout=10,
            )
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
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/editMessageText"
    text = (
        f"⏳ جاري إنتاج الفيديو: «{TOPIC}»\n"
        f"{make_bar(percent)}\n"
        f"📍 {stage_text}"
    )
    try:
        requests.post(
            url,
            json={
                "chat_id": CHAT_ID,
                "message_id": int(STATUS_MESSAGE_ID),
                "text": text,
            },
            timeout=10,
        )
    except Exception as exc:
        log(f"Progress update skipped: {exc}")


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
            ratio = target_w / float(im.width)
            target_h = max(40, int(im.height * ratio))
            im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)

            r, g, b, a = im.split()
            if a.getpixel((0, 0)) > 200:
                mask = Image.new("L", (target_w, target_h), 0)
                mdraw = ImageDraw.Draw(mask)
                pad = int(target_w * 0.03)
                mdraw.ellipse((pad, pad, target_w - pad, target_h - pad), fill=255)
                a = mask

            max_alpha = a.getextrema()[1]
            if max_alpha > 180:
                a = a.point(lambda p: int(p * 0.50))

            im = Image.merge("RGBA", (r, g, b, a))
            im.save(out_wm)
            return out_wm

    bw, bh = 270, 68
    img = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [(0, 0), (bw - 1, bh - 1)],
        radius=20,
        fill=(12, 16, 26, 128),
        outline=(255, 204, 77, 150),
        width=2,
    )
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

الشروط الصارمة للإخراج (أعد JSON صالح فقط بدون أي نص خارجي):
1. قسّم الحلقة إلى 6 مشاهد متسلسلة بالضبط داخل مصفوفة "scenes".
2. كل مشهد يحتوي على:
   - "narration": جملة تعليق صوتي واحدة واضحة ومشوّقة (من 9 إلى 14 كلمة)، مع كتابة أي اسم أجنبي نطقاً بالعربية وتجنب التنوين المتطرف حتى ينطقها المعلّق الصوتي بدقة.
   - "subtitle_lines": مصفوفة من سطر واحد أو سطرين بحد أقصى، كل سطر يحتوي على 4 إلى 7 كلمات واضحة وسهلة القراءة (لا تكتب سطوراً من كلمتين أبداً).
   - "image_prompt": وصف إنجليزي دقيق ومباشر لمشهد واحد يطابق "narration" لهذا المشهد حرفياً، وبأسلوب موحّد:
     "3D Pixar and Disney animation movie style, expressive animated characters, vibrant cinematic lighting, rich textures, vertical 9:16 composition, no text, no watermark"
     مع تحديد العناصر البصرية الملموسة بدقة.
3. أضف "caption": وصف عربي جذاب للنشر مع دعوة للتعليق.
4. أضف "hashtags": مصفوفة من 6 وسوم عربية وإنجليزية مناسبة.

الصيغة المطلوبة:
{{
  "scenes": [
    {{
      "narration": "...",
      "subtitle_lines": ["...", "..."],
      "image_prompt": "..."
    }}
  ],
  "caption": "...",
  "hashtags": ["#HekayaX", "#حكايات"]
}}
"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
            "responseMimeType": "application/json",
        },
    }
    res = requests.post(url, json=payload, timeout=60)
    if res.status_code != 200:
        raise RuntimeError(f"Gemini API error ({res.status_code}): {res.text[:250]}")

    data = res.json()
    raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.MULTILINE).strip()
    parsed = json.loads(raw_text)

    scenes = parsed.get("scenes") or []
    if len(scenes) < 3:
        raise RuntimeError("Gemini returned too few scenes.")
    return parsed


async def _tts_async(text, out_mp3):
    communicate = edge_tts.Communicate(text, VOICE, rate="+2%")
    await communicate.save(out_mp3)


def synthesize_scene_audio(text, out_mp3):
    clean_text = re.sub(r"\s+", " ", text).strip()
    asyncio.run(_tts_async(clean_text, out_mp3))
    return get_duration(out_mp3)


def fetch_animation_image(prompt, idx, out_png):
    style_prefix = (
        "3D Pixar and Disney animated film still, high-detail stylized 3D character and environment, "
        "cinematic warm lighting, depth of field, vibrant colors, clean frame with no text or logos: "
    )
    full_prompt = style_prefix + prompt.strip()
    encoded = urllib.parse.quote(full_prompt)
    seed = 4200 + idx * 17
    url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width=1080&height=1920&model=flux&seed={seed}&nologo=true&enhance=true"
    )
    headers = {"User-Agent": "HekayaX-Studio/2.0"}
    if POLLINATIONS_API_KEY:
        headers["Authorization"] = f"Bearer {POLLINATIONS_API_KEY}"

    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(url, headers=headers, timeout=90)
            if r.status_code == 200 and len(r.content) > 8000:
                raw_path = out_png + ".raw"
                with open(raw_path, "wb") as f:
                    f.write(r.content)
                im = Image.open(raw_path).convert("RGB")
                cw, ch = int(im.width * 0.93), int(im.height * 0.93)
                left = (im.width - cw) // 2
                top = (im.height - ch) // 2
                im = im.crop((left, top, left + cw, top + ch)).resize((W, H), Image.Resampling.LANCZOS)
                im.save(out_png, "PNG")
                return
            last_err = f"HTTP {r.status_code}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(2 * (attempt + 1))

    raise RuntimeError(f"Failed generating scene {idx + 1} image: {last_err}")


def make_scene_clip(img_path, dur, idx, out_mp4):
    frames = max(int(round(dur * FPS)), FPS)
    if idx % 2 == 0:
        zoom_expr = "min(zoom+0.0006,1.10)"
    else:
        zoom_expr = "if(lte(zoom,1.0),1.10,max(1.001,zoom-0.0006))"

    vf = (
        f"scale=2160:3840,"
        f"zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
        f":d={frames}:s={W}x{H}:fps={FPS},"
        f"format=yuv420p"
    )
    run_cmd([
        "ffmpeg", "-y",
        "-loop", "1", "-i", img_path,
        "-vf", vf,
        "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        out_mp4,
    ])


def normalize_subtitle_lines(lines):
    cleaned = [re.sub(r"\s+", " ", str(x)).strip() for x in (lines or []) if str(x).strip()]
    if not cleaned:
        return []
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
        dt = (
            f"[{prev_label}]drawtext=fontfile='{font_path}':textfile='{txt_file}':"
            f"fontcolor=white:fontsize=54:borderw=3:bordercolor=black@0.85:"
            f"box=1:boxcolor=black@0.48:boxborderw=22:"
            f"x=(w-text_w)/2:y=h*0.73:"
            f"enable='between(t,{start_t:.3f},{end_t:.3f})'[{next_label}]"
        )
        filters.append(dt)
        prev_label = next_label

    filter_complex = ";".join(filters)
    run_cmd([
        "ffmpeg", "-y",
        "-i", merged_video,
        "-i", merged_audio,
        "-i", watermark_png,
        "-filter_complex", filter_complex,
        "-map", f"[{prev_label}]",
        "-map", "1:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        "-movflags", "+faststart",
        final_mp4,
    ])


def send_telegram(video_path, caption):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo"
    reply_markup = json.dumps({
        "inline_keyboard": [[
            {"text": "🚀 نشر الآن على المنصات", "callback_data": "publish_video"},
            {"text": "❌ إلغاء", "callback_data": "cancel_video"},
        ]]
    })
    with open(video_path, "rb") as vf:
        res = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "caption": caption[:1020],
                "supports_streaming": "true",
                "reply_markup": reply_markup,
            },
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
        with open(os.path.join(OUT, "script.json"), "w", encoding="utf-8") as f:
            json.dump(script, f, ensure_ascii=False, indent=2)

        scenes = script["scenes"]
        total = len(scenes)
        scene_audios = []
        scene_durations = []

        update_progress(25, f"توليد التعليق الصوتي ومزامنة توقيت {total} مشاهد...")
        for i, sc in enumerate(scenes):
            aud_path = os.path.join(tmp, f"voice_{i}.mp3")
            dur = synthesize_scene_audio(sc["narration"], aud_path)
            scene_audios.append(aud_path)
            scene_durations.append(dur)

        scene_images = []
        for i, sc in enumerate(scenes):
            pct = 35 + int((i / total) * 45)
            update_progress(pct, f"رسم مشهد الأنيميشن ({i + 1} من {total})...")
            img_path = os.path.join(tmp, f"scene_{i}.png")
            fetch_animation_image(sc["image_prompt"], i, img_path)
            scene_images.append(img_path)

        update_progress(83, "تحريك مشاهد الأنيميشن ومطابقتها مع الصوت...")
        scene_clips = []
        subtitle_events = []
        cursor_t = 0.0

        for i, sc in enumerate(scenes):
            dur = scene_durations[i]
            clip_path = os.path.join(tmp, f"clip_{i}.mp4")
            make_scene_clip(scene_images[i], dur, i, clip_path)
            scene_clips.append(clip_path)

            lines = normalize_subtitle_lines(sc.get("subtitle_lines"))
            if lines:
                step = dur / len(lines)
                for j, line in enumerate(lines):
                    subtitle_events.append({
                        "text": line,
                        "start": cursor_t + (j * step),
                        "end": cursor_t + ((j + 1) * step),
                    })
            cursor_t += dur

        update_progress(91, "إضافة شعار المنصة والترجمة والمونتاج النهائي...")
        watermark_png = build_brand_watermark(tmp)
        final_mp4 = os.path.join(OUT, "reel.mp4")
        assemble_final_video(scene_clips, scene_audios, subtitle_events, watermark_png, tmp, final_mp4)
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
font, fill="white", stroke_width=10, stroke_fill="black")
        p = os.path.join(tmp, "sub%03d.png" % len(items))
        im.save(p)
        items.append((p, t, t + d))
        t += d
    return items


# ---------------------------------------------------------------- 5. video
def make_clips(images, total, tmp):
    n = len(images)
    per = total / n
    frames = max(1, round(per * FPS))
    clips = []
    for i, img in enumerate(images):
        mode = i % 4
        if mode == 0:
            z, x, y = "1.0+0.0045*on", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
        elif mode == 1:
            z, x, y = "max(1.0,1.28-0.0045*on)", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
        elif mode == 2:
            z, x, y = "1.25", "(iw-iw/zoom)*on/%d" % frames, "ih/2-(ih/zoom/2)"
        else:
            z, x, y = "1.25", "(iw-iw/zoom)*(1-on/%d)" % frames, "ih/2-(ih/zoom/2)"
        out = os.path.join(tmp, "clip%02d.mp4" % i)
        vf = ("scale=1296:2304:force_original_aspect_ratio=increase,crop=1296:2304,"
              "zoompan=z='%s':x='%s':y='%s':d=%d:s=%dx%d:fps=%d,format=yuv420p" % (z, x, y, frames, W, H, FPS))
        run("ffmpeg", "-y", "-v", "error", "-i", img, "-vf", vf, "-frames:v", frames,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", out)
        clips.append(out)
    return clips


def assemble(clips, subs, voice, total, tmp, final):
    lst = os.path.join(tmp, "clips.txt")
    with open(lst, "w") as f:
        for c in clips:
            f.write("file '%s'\n" % os.path.abspath(c))
    base = os.path.join(tmp, "base.mp4")
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", base)
    args = ["ffmpeg", "-y", "-v", "error", "-i", base, "-i", voice]
    for p, _, _ in subs:
        args += ["-i", p]
    fc, prev = [], "0:v"
    for k, (_, a, b) in enumerate(subs):
        fc.append("[%s][%d:v]overlay=enable='between(t,%.3f,%.3f)'[o%d]" % (prev, k + 2, a, b + 0.05, k))
        prev = "o%d" % k
    script = os.path.join(tmp, "filter.txt")
    with open(script, "w") as f:
        f.write(";".join(fc) if fc else "[0:v]null[o0]")
        if not fc:
            prev = "o0"
    args += ["-filter_complex_script", script, "-map", "[%s]" % prev, "-map", "1:a",
             "-t", "%.3f" % total, "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
             "-pix_fmt", "yuv420p", "-r", FPS, "-c:a", "aac", "-b:a", "160k",
             "-movflags", "+faststart", final]
    run(*args)


# ---------------------------------------------------------------- 6. telegram
def send_telegram(video, caption):
    api = "https://api.telegram.org/bot%s" % TELEGRAM_BOT_TOKEN
    markup = {"inline_keyboard": [[
        {"text": "✅ نشر الآن", "callback_data": "publish_video"},
        {"text": "❌ إلغاء", "callback_data": "cancel_video"},
    ]]}
    with open(video, "rb") as f:
        r = requests.post(api + "/sendVideo",
                          data={"chat_id": CHAT_ID, "caption": caption[:1000],
                                "reply_markup": json.dumps(markup), "supports_streaming": "true",
                                "width": W, "height": H},
                          files={"video": ("reel.mp4", f, "video/mp4")}, timeout=300)
    if r.status_code != 200:
        raise RuntimeError("Telegram sendVideo failed: %s %s" % (r.status_code, r.text[:300]))
    log("sent to Telegram")


def notify_failure(msg):
    if TELEGRAM_BOT_TOKEN and CHAT_ID and not DRY_RUN:
        api = "https://api.telegram.org/bot%s" % TELEGRAM_BOT_TOKEN
        try:
            if _status_msg_id:
                requests.post(
                    api + "/editMessageText",
                    json={"chat_id": CHAT_ID, "message_id": int(_status_msg_id), "text": "❌ توقف إنتاج الفيديو بسبب خطأ."},
                    timeout=15,
                )
            requests.post(
                api + "/sendMessage",
                data={"chat_id": CHAT_ID, "text": "⚠️ فشل إنتاج الفيديو: " + msg[:300]},
                timeout=30,
            )
        except Exception:
            pass


# ---------------------------------------------------------------- main
def main():
    if not TOPIC:
        sys.exit("TOPIC is required")
    if not DRY_RUN:
        missing = [k for k in ("CHAT_ID", "GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN") if not os.environ.get(k)]
        if missing:
            sys.exit("Missing environment variables: " + ", ".join(missing))
    os.makedirs(OUT, exist_ok=True)
    tmp = os.path.join(OUT, "tmp")
    if os.environ.get("KEEP_TMP") != "1":
        shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)

    try:
        update_progress(15, "كتابة السكربت وتقسيم المشاهد بالذكاء الاصطناعي...")
        if DRY_RUN:
            here = os.path.dirname(os.path.abspath(__file__))
            script = validate_script(json.load(open(os.path.join(here, "sample_script.json"), encoding="utf-8")))
            log("DRY_RUN: using sample_script.json (Gemini skipped)")
        else:
            script = gemini_script(TOPIC)
        with open(os.path.join(OUT, "script.json"), "w", encoding="utf-8") as f:
            json.dump(script, f, ensure_ascii=False, indent=2)

        update_progress(25, "توليد التعليق الصوتي بالعربية...")
        voice, vdur = build_voice(script["voiceover_text"], tmp)
        log("voice length: %.1f s" % vdur)
        if not 20 <= vdur <= 31:
            log("warning: voice length is outside the 22-28 s target")

        update_progress(35, "توليد صور المشاهد (0 من %d)..." % len(script["image_prompts"]))
        images = build_images(script["image_prompts"], tmp)

        update_progress(84, "تجهيز الترجمة النصية على الشاشة...")
        subs = render_subs(script["subtitle_sentences"], vdur - 0.7, tmp)

        update_progress(88, "تحريك المشاهد وبناء اللقطات...")
        clips = make_clips(images, vdur, tmp)

        update_progress(93, "دمج الصوت والصور والمونتاج النهائي...")
        final = os.path.join(OUT, "reel.mp4")
        assemble(clips, subs, voice, vdur, tmp, final)
        log("video ready: %s (%.1f s, %.1f MB)" % (final, duration(final), os.path.getsize(final) / 1e6))

        caption = (script["caption"] + "\n\n" + " ".join(script["hashtags"])).strip()
        with open(os.path.join(OUT, "caption.txt"), "w", encoding="utf-8") as f:
            f.write(caption)
        if DRY_RUN:
            log("DRY_RUN: Telegram skipped")
        else:
            update_progress(97, "رفع الفيديو النهائي وإرساله إلى تليجرام...")
            send_telegram(final, caption)
            update_progress(100, "تم إنتاج الفيديو وإرساله بنجاح!")
    except Exception as exc:
        notify_failure(str(exc))
        raise


if __name__ == "__main__":
    main()
