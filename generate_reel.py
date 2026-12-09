#!/usr/bin/env python3
"""Produce one 9:16 Reel from a topic and send it to Telegram.

Environment variables
  TOPIC               reel topic (required)
  CHAT_ID             Telegram chat that receives the video (required unless DRY_RUN=1)
  GEMINI_API_KEY      Google AI Studio key (required unless DRY_RUN=1)
  TELEGRAM_BOT_TOKEN  bot token from @BotFather (required unless DRY_RUN=1)

Optional
  STATUS_MESSAGE_ID   Telegram message ID to edit with live progress updates
  DRY_RUN=1           skip Gemini and Telegram, use sample_script.json, keep video in out/
  OUT_DIR             output folder (default: out)
  VOICE               edge-tts voice (default: ar-EG-ShakirNeural, or ar-SA-HamedNeural)
  FONT_PATH           path to NotoSansArabic-Black.ttf if it is not found automatically
"""
import asyncio
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time

import requests
import arabic_reshaper
from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

TOPIC = os.environ.get("TOPIC", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
STATUS_MESSAGE_ID = os.environ.get("STATUS_MESSAGE_ID", "").strip()
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
OUT = os.environ.get("OUT_DIR", "out")
VOICE = os.environ.get("VOICE", "ar-EG-ShakirNeural")
RATE = "+15%"
GEMINI_MODEL = "gemini-3.5-flash"
W, H, FPS = 1080, 1920, 30
STYLE = ("3D Pixar style cinematic animation, consistent characters and colors, "
         "dramatic lighting, vibrant colors, vertical 9:16, no text, no letters, no watermark. ")
TASHKEEL = re.compile("[\u064B-\u0652\u0670]")

_status_msg_id = STATUS_MESSAGE_ID


def log(*a):
    print(*a, flush=True)


def run(*cmd):
    subprocess.run([str(c) for c in cmd], check=True)


def duration(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", path])
    return float(out.decode().strip())


def update_progress(percent, stage):
    global _status_msg_id
    if DRY_RUN or not TELEGRAM_BOT_TOKEN or not CHAT_ID:
        return
    p = max(0, min(100, int(round(percent))))
    filled = round(p / 10)
    bar = "▓" * filled + "░" * (10 - filled)
    icon = "✅" if p >= 100 else "⏳"
    title_line = "«%s»\n" % TOPIC if TOPIC else ""
    text = "%s جاري إنتاج الفيديو: %s%s %d%%\n📍 %s" % (icon, title_line, bar, p, stage)
    api = "https://api.telegram.org/bot%s" % TELEGRAM_BOT_TOKEN
    try:
        if _status_msg_id:
            r = requests.post(
                api + "/editMessageText",
                json={"chat_id": CHAT_ID, "message_id": int(_status_msg_id), "text": text},
                timeout=15,
            )
            if r.status_code == 200:
                return
        r = requests.post(
            api + "/sendMessage",
            json={"chat_id": CHAT_ID, "text": text},
            timeout=15,
        )
        data = r.json()
        if data.get("ok") and data.get("result"):
            _status_msg_id = str(data["result"]["message_id"])
    except Exception as exc:
        log("progress update skipped:", exc)


# ---------------------------------------------------------------- 1. script
def gemini_script(topic):
    prompt = (
        "أنت كاتب سيناريو ريلز عربي. الموضوع: «%s».\n"
        "أعد JSON فقط بالحقول التالية:\n"
        "voiceover_text: نص تعليق صوتي بالعربية الفصحى المبسطة ومشكّل بالكامل، من 55 إلى 70 كلمة "
        "(مدة 22 إلى 28 ثانية)، يبدأ بخطاف قوي في أول جملة، ويحتوي معلومات حقيقية فقط، وينتهي بسؤال أو نهاية معلقة.\n"
        "subtitle_sentences: نفس النص بدون أي تشكيل ومقسم إلى جمل قصيرة (كل جملة من 3 إلى 8 كلمات)، "
        "بنفس الترتيب والكلمات تماما.\n"
        "image_prompts: 14 وصفا بصريا بالإنجليزية بأسلوب 3D Pixar سينمائي متناسق، بدون أي نصوص داخل الصور، "
        "كل وصف يناسب جزءا متتابعا من النص.\n"
        "caption: كابشن قصير للنشر بالعربية.\n"
        "hashtags: 5 هاشتاجات." % topic
    )
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "voiceover_text": {"type": "STRING"},
                    "subtitle_sentences": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "image_prompts": {"type": "ARRAY", "items": {"type": "STRING"}},
                    "caption": {"type": "STRING"},
                    "hashtags": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["voiceover_text", "subtitle_sentences", "image_prompts", "caption", "hashtags"],
            },
        },
    }
    url = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % GEMINI_MODEL
    last = None
    for attempt in range(1, 5):
        try:
            r = requests.post(url, json=body, headers={"x-goog-api-key": GEMINI_API_KEY}, timeout=90)
            if r.status_code != 200:
                raise RuntimeError("Gemini HTTP %s: %s" % (r.status_code, r.text[:300]))
            text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            return validate_script(json.loads(text))
        except Exception as exc:  # retry on any failure, incl. bad JSON
            last = exc
            log("Gemini attempt %d failed: %s" % (attempt, exc))
            time.sleep(3 * attempt)
    raise RuntimeError("Gemini failed after retries: %s" % last)


def validate_script(d):
    for k in ("voiceover_text", "subtitle_sentences", "image_prompts"):
        if not d.get(k):
            raise ValueError("missing field: " + k)
    prompts = [str(p) for p in d["image_prompts"]]
    while len(prompts) < 14:  # pad by repeating if the model returned fewer
        prompts.append(prompts[len(prompts) % max(1, len(prompts))])
    d["image_prompts"] = prompts[:14]
    d["subtitle_sentences"] = [TASHKEEL.sub("", str(s)).strip() for s in d["subtitle_sentences"] if str(s).strip()]
    d.setdefault("caption", "")
    d.setdefault("hashtags", [])
    return d


# ---------------------------------------------------------------- 2. voice
def split_sentences(text):
    parts = re.split(r"(?<=[.!؟?…])\s+", text.strip())
    return [p for p in parts if p.strip()]


async def _tts(text, path):
    import edge_tts
    await edge_tts.Communicate(text, VOICE, rate=RATE).save(path)


def tts_sentence(text, path):
    """Synthesize one sentence. edge-tts sometimes returns a cut-off file, so check the length."""
    letters = len(TASHKEEL.sub("", re.sub(r"[^\w]", "", text)))
    min_dur = letters * 0.04  # a spoken Arabic letter takes about 0.06 s, so this is a safe floor
    for attempt in range(1, 7):
        try:
            asyncio.run(_tts(text, path))
            if duration(path) >= min_dur:
                return
            log("short audio, retrying:", text[:30])
        except Exception as exc:
            log("tts attempt %d failed: %s" % (attempt, exc))
        time.sleep(2 * attempt)
    raise RuntimeError("edge-tts failed for: " + text[:40])


def build_voice(text, tmp):
    sentences = split_sentences(text)
    files = []
    for i, s in enumerate(sentences):
        raw = os.path.join(tmp, "raw%02d.mp3" % i)
        clean = os.path.join(tmp, "clean%02d.wav" % i)
        if not (os.environ.get("KEEP_TMP") == "1" and os.path.exists(raw) and os.path.getsize(raw) > 2000):
            tts_sentence(s, raw)
        # remove silence at both ends of every sentence
        run("ffmpeg", "-y", "-v", "error", "-i", raw, "-af",
            "silenceremove=start_periods=1:start_threshold=-45dB:detection=peak,"
            "areverse,silenceremove=start_periods=1:start_threshold=-45dB:detection=peak,areverse,"
            "aresample=44100", "-ac", "1", clean)
        files.append(clean)
    lst = os.path.join(tmp, "voice.txt")
    with open(lst, "w") as f:
        for c in files:
            f.write("file '%s'\n" % os.path.abspath(c))
    joined = os.path.join(tmp, "voice_joined.wav")
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", joined)
    final = os.path.join(tmp, "voice.wav")
    # 0.7 s of silence at the end
    run("ffmpeg", "-y", "-v", "error", "-i", joined, "-af", "apad=pad_dur=0.7", final)
    return final, duration(final)


# ---------------------------------------------------------------- 3. images
def fetch_image(prompt, idx, path):
    """Pollinations' free tier allows 1 image every ~45 s per IP and answers HTTP 402/429 with
    Retry-After when the limit is hit, so we wait and retry (up to ~12 minutes per image)."""
    from urllib.parse import quote
    full = quote(STYLE + prompt)
    headers = {}
    if os.environ.get("POLLINATIONS_API_KEY"):  # optional, removes the rate limit
        headers["Authorization"] = "Bearer " + os.environ["POLLINATIONS_API_KEY"]
    deadline = time.time() + int(os.environ.get("IMAGE_DEADLINE", "720"))
    attempt = 0
    while time.time() < deadline:
        attempt += 1
        url = ("https://image.pollinations.ai/prompt/%s?width=%d&height=%d&nologo=true&model=flux&seed=%d"
               % (full, W, H, 1000 * idx + attempt))
        wait = 6
        try:
            r = requests.get(url, headers=headers, timeout=150)
            ok = r.status_code == 200 and r.headers.get("content-type", "").startswith("image") and len(r.content) > 5000
            if ok:
                with open(path, "wb") as f:
                    f.write(r.content)
                Image.open(path).verify()
                return True
            log("image %d attempt %d: HTTP %s" % (idx, attempt, r.status_code))
            if r.status_code in (402, 429):
                try:
                    wait = int(r.headers.get("retry-after", "45")) + 2
                except ValueError:
                    wait = 47
        except Exception as exc:
            log("image %d attempt %d failed: %s" % (idx, attempt, exc))
        time.sleep(wait)
    return False


def build_images(prompts, tmp):
    paths = []
    total_imgs = len(prompts)
    for i, p in enumerate(prompts):
        path = os.path.join(tmp, "img%02d.jpg" % i)
        if not (os.path.exists(path) and os.path.getsize(path) > 5000):
            if not fetch_image(p, i + 1, path):
                if paths:  # reuse the previous picture rather than failing the whole reel
                    log("image %d failed, reusing the previous image" % (i + 1))
                    shutil.copy(paths[-1], path)
                else:
                    raise RuntimeError("first image could not be generated")
        paths.append(path)
        pct = 35 + round(((i + 1) / max(1, total_imgs)) * 45)
        update_progress(pct, "توليد صور المشاهد (%d من %d)..." % (i + 1, total_imgs))
    return paths


# ---------------------------------------------------------------- 4. subtitles
def find_font():
    cands = [os.environ.get("FONT_PATH", "")]
    cands += ["/usr/share/fonts/truetype/noto/NotoSansArabic-Black.ttf",
              "/usr/share/fonts/opentype/noto/NotoSansArabic-Black.ttf"]
    cands += glob.glob("/usr/share/fonts/**/NotoSansArabic-Black*.ttf", recursive=True)
    cands += glob.glob("/usr/share/fonts/**/NotoSansArabic-Bold.ttf", recursive=True)
    cands += glob.glob("/usr/share/fonts/**/NotoSansArabic*.ttf", recursive=True)
    for c in cands:
        if c and os.path.exists(c):
            return c
    raise RuntimeError("Noto Sans Arabic font not found (install fonts-noto-core or set FONT_PATH)")


def chunk_words(sentences, max_words=3):
    chunks = []
    for s in sentences:
        s = re.sub(r"[!؟?.،,؛;…«»\"]", " ", s)
        words = s.split()
        i = 0
        while i < len(words):
            rem = len(words) - i
            k = max_words if rem != 4 else 2
            k = min(k, rem)
            chunks.append(" ".join(words[i:i + k]))
            i += k
    return chunks


def render_subs(sentences, speech_dur, tmp):
    font_path = find_font()
    chunks = chunk_words(sentences)
    weights = [len(c) + 1 for c in chunks]
    total = float(sum(weights))
    t = 0.0
    items = []
    for c, w in zip(chunks, weights):
        d = speech_dur * w / total
        shaped = get_display(arabic_reshaper.reshape(c))
        size = 100
        while True:
            font = ImageFont.truetype(font_path, size, layout_engine=ImageFont.Layout.BASIC)
            im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            dr = ImageDraw.Draw(im)
            bb = dr.textbbox((0, 0), shaped, font=font, stroke_width=10)
            if bb[2] - bb[0] <= 980 or size <= 50:
                break
            size -= 6
        x = (W - (bb[2] - bb[0])) // 2 - bb[0]
        y = H // 2 - (bb[3] - bb[1]) // 2 - bb[1]
        dr.text((x, y), shaped, font=font, fill="white", stroke_width=10, stroke_fill="black")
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
