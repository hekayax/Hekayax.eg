# نظام إنتاج الريلز عبر تليجرام

ترسل عنواناً للبوت في تليجرام، فيعمل Google Apps Script على تشغيل GitHub Actions، وهو ينتج الفيديو (9:16) ويرسله لك مع زرّين: ✅ نشر الآن و ❌ إلغاء. عند الضغط على نشر، يرسل الجسر بيانات الفيديو إلى Make.

كل شيء مجاني. لا توجد أي مفاتيح داخل الكود. كل مفتاح تضعه أنت بنفسك في الأماكن الموضحة أدناه.

## الملفات

| الملف | وظيفته |
|---|---|
| `generate_reel.py` | ينتج الفيديو ويرسله لتليجرام (يقرأ TOPIC و CHAT_ID) |
| `.github/workflows/produce.yml` | يشغّل السكربت على GitHub Actions |
| `telegram_webhook.gs` | جسر Google Apps Script بين تليجرام وGitHub وMake |
| `requirements.txt` | مكتبات بايثون |
| `sample_script.json` | نص تجريبي يستخدمه وضع الاختبار DRY_RUN فقط |

## أين تضع كل مفتاح

| المفتاح | من أين تحصل عليه | أين تضعه |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | محادثة @BotFather بعد أمر /newbot | GitHub Secrets **و** Script Properties |
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey (مجاني) | GitHub Secrets فقط |
| `GITHUB_TOKEN` | GitHub > Settings > Developer settings > Fine-grained tokens، على المستودع فقط، صلاحية Contents: Read and write | Script Properties فقط |
| `GITHUB_REPO` | اسم المستودع بصيغة `اسمك/اسم-المستودع` | Script Properties |
| `MAKE_WEBHOOK_URL` | Make.com > سيناريو جديد > Custom webhook > انسخ الرابط | Script Properties |
| `ALLOWED_CHAT_ID` | أرسل رسالة لبوت @userinfobot فيعطيك رقمك | Script Properties (موصى به، يمنع غيرك من استخدام البوت) |
| `POLLINATIONS_API_KEY` | اختياري. يزيل حد سرعة الصور | GitHub Secrets |

لا تكتب أي مفتاح في ملفات الكود ولا ترسله لأحد.

## الخطوات

### 1) إنشاء البوت
1. افتح @BotFather في تليجرام وأرسل `/newbot` واتبع الأسئلة.
2. احفظ الـ Token الذي يعطيه لك (هذا هو `TELEGRAM_BOT_TOKEN`).
3. أرسل `/start` لبوتك الجديد مرة واحدة.

### 2) رفع الملفات على GitHub
1. أنشئ مستودعاً جديداً على GitHub (يفضل Private).
2. ارفع كل الملفات مع الحفاظ على المسار `.github/workflows/produce.yml`.
3. من Settings > Secrets and variables > Actions > New repository secret أضف:
   - `GEMINI_API_KEY`
   - `TELEGRAM_BOT_TOKEN`
4. من تبويب Actions فعّل الـ Workflows إن طلب منك ذلك.

### 3) نشر جسر Google Apps Script
1. افتح https://script.google.com وأنشئ مشروعاً جديداً، والصق محتوى `telegram_webhook.gs`.
2. من Project Settings > Script Properties أضف: `TELEGRAM_BOT_TOKEN` و `GITHUB_TOKEN` و `GITHUB_REPO` و `MAKE_WEBHOOK_URL` و `ALLOWED_CHAT_ID`.
3. Deploy > New deployment > النوع Web app > Execute as: Me > Who has access: Anyone. اقبل الصلاحيات.
4. من المحرر شغّل الدالة `setWebhook` مرة واحدة. هذا يربط البوت بالرابط تلقائياً.
   (بديل يدوي: افتح `https://api.telegram.org/bot<TOKEN>/setWebhook?url=<رابط الـ Web app>`.)

### 4) التجربة
أرسل لبوتك عنواناً مثل: `غرائب الصحراء`. سيرد «⏳ جاري إنتاج الفيديو...»، وبعد حوالي 12 إلى 20 دقيقة يصلك الفيديو مع الزرّين.

### 5) ربط النشر (Make)
أنشئ سيناريو في Make يبدأ بـ Custom webhook (هو `MAKE_WEBHOOK_URL`). البيانات التي تصله عند الضغط على نشر:
`action, chat_id, message_id, caption, file_id, file_unique_id, duration, video_url`.
`video_url` رابط تحميل مؤقت (ساعة تقريباً) ويحتوي توكن البوت، فلا تشاركه. أضف بعده وحدة النشر التي تريدها.

## ملاحظات مهمة
- **سرعة الصور**: واجهة Pollinations المجانية تسمح بصورة واحدة كل 45 ثانية لكل عنوان IP، ولذلك الإنتاج يأخذ من 12 إلى 20 دقيقة. هذا طبيعي. الكود ينتظر ويعيد المحاولة تلقائياً. إن فشلت صورة نهائياً يكرر الصورة السابقة بدل إفشال الفيديو. مفتاح `POLLINATIONS_API_KEY` الاختياري يلغي هذا الحد.
- **حدود GitHub Actions**: المستودعات الخاصة لها حصة مجانية شهرية. كل فيديو يستهلك 15 إلى 25 دقيقة.
- **Google Apps Script** يقبل الرد فوراً، وتليجرام قد يعيد الإرسال، لذلك الكود يتجاهل التحديثات المكررة.
- **حد تليجرام**: الفيديو أقل من 50 ميغابايت، والفيديو المنتج حوالي 5 ميغابايت.
- إن فشل الإنتاج يرسل البوت رسالة «⚠️ فشل إنتاج الفيديو» مع السبب، وتجد التفاصيل في تبويب Actions.
- الصوت `ar-EG-ShakirNeural` بسرعة +15%. لتغييره إلى `ar-SA-HamedNeural` غيّر قيمة `VOICE` في ملف produce.yml.

## اختبار محلي بدون مفاتيح
```
pip install -r requirements.txt
DRY_RUN=1 TOPIC="البحر الميت" python generate_reel.py
```
يستخدم `sample_script.json` بدل Gemini ولا يرسل شيئاً لتليجرام، ويحفظ الفيديو في `out/reel.mp4`. يحتاج FFmpeg وخط Noto Sans Arabic Black.
