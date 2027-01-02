# HekayaX | حكاية X (V4.61)

منظومة إنتاج ونشر عربية مستقلة (**8 منشورات يومياً كحد أدنى** عبر 6 محاور متنوعة: حكم، معلومات، جغرافيا، تاريخ، اجتماعيات، قصص — بصفر موسيقى وبوابات جودة صارمة قبل النشر).

## 0. متطلب إلزامي قبل أول تشغيل محلي — الخطوط واللوجو

**ملاحظة مهمة:** ملف الـ ZIP الأوفلاين لا يتضمن ملفات الخطوط داخل `assets/fonts/`، وسيتوقف فحص `preflight` أو أي رندر محلي بـ `FontVerificationError` إلى أن تضع الخطين المعتمدين بالاسمين والمسارين التاليين بالحرف:

1. **`assets/fonts/IBMPlexSansArabic-Bold.ttf`** — الخط الأساسي الموحّد للريلز والعناوين والترجمة.
2. **`assets/fonts/Amiri-Bold.ttf`** — خط بطاقات الاقتباس والحكم.

أوامر التنزيل المباشرة (لتجهيز التشغيل المحلي أو عمل `git commit` للخطوط في الريبو):
```bash
# خطوة التجهيز الموحّدة الرسمية من وسوم الإصدارات الثابتة في assets/fonts/font_pins.json (تحتاج إنترنت مرة واحدة):
python3 scripts/prepare_offline_assets.py --lock-pins
# التحقق الصارم بالبصمات المتوقعة مسبقاً (أوفلاين 100% بعد التجهيز):
python3 scripts/prepare_offline_assets.py --check-only --strict-pins
```
- **متى تلزم المتغيرات البيئية `IBMPLEX_FONT_SHA256` و`AMIRI_FONT_SHA256`؟**
  - تلزم في حالتين: (1) إذا كان حقل `expected_sha256` فارغاً في `assets/fonts/font_pins.json` قبل تشغيل `--lock-pins` ورفعه في المستودع؛ أو (2) عند الرغبة في فرض/تجاوز البصمة عبر GitHub Repository Variables (`vars.IBMPLEX_FONT_SHA256` و`vars.AMIRI_FONT_SHA256`)، وهي ممرَّرة الآن في الجوبات الثلاثة (`local_test_job`، `generate_job`، `smoke_test_job`).
  - **خطوة التأسيس الإلزامية لأول تشغيل:** لأن `expected_sha256` في الحزمة الموزّعة فارغ افتراضياً وسيرفض `--strict-pins` أول تشغيل قبل التثبيت، شغّل `python3 scripts/prepare_offline_assets.py --lock-pins` **مرة واحدة** على جهاز متصل بالإنترنت ثم ارفع `assets/fonts/font_pins.json` والخطّين (`IBMPlexSansArabic-Bold.ttf` و`Amiri-Bold.ttf`) إلى المستودع (أو عرّف `IBMPLEX_FONT_SHA256` و`AMIRI_FONT_SHA256` في GitHub Variables).

- *(على GitHub Actions يتم تنزيلهما والتحقق منهما عبر جدول `cmap` بصيغ 4 و12 و6 تلقائياً إن لم يكونا مرفوعين في الريبو).*
- **اللوجو:** ضع `logo.png` في جذر المستودع أو داخل `assets/logo.png` (في حال غيابه يعود النظام لنص `HekayaX` مع تسجيل تحذير صريح).

---

## 1. جدول الأسرار والمتغيرات (GitHub & Cloudflare)

### أولاً: GitHub Secrets (`Settings -> Secrets and variables -> Actions -> Secrets`)
| الاسم | الأهمية | الوصف |
| :--- | :--- | :--- |
| `TELEGRAM_BOT_TOKEN` | **إجباري** | توكن بوت تليجرام من BotFather |
| `TELEGRAM_CHAT_ID` | **إجباري** | رقم محادثتك الخاص (`/myid`) |
| `GROQ_API_KEY` | **إجباري** (أو Gemini) | مفتاح Groq (`openai/gpt-oss-120b` / `20b`) |
| `GEMINI_API_KEY` | مستحسن جداً | للنصوص (`gemini-3.5-flash-lite`)، الصوت (`gemini-3.8-flash-lite-tts`)، والمتجهات (`gemini-embedding-001`) |
| `PEXELS_API_KEY` | **إجباري للريلز** | لقطات 1080p حقيقية (الخلفية السادة ممنوعة نهائياً) |
| `PIXABAY_API_KEY` | مستحسن جداً | للتوزيع 70/30 ومنع مصدرين متتاليين |
| `IG_USER_ID` / `IG_ACCESS_TOKEN` | **إجباري للنشر** | حساب إنستجرام Business وتوكن طويل الأمد (Meta Graph `v27.0`) |
| `FB_PAGE_ID` / `FB_PAGE_TOKEN` | **إجباري للنشر** | صفحة فيسبوك المربوطة بإنستجرام |
| `META_APP_ID` / `META_APP_SECRET` | مستحسن | لفحص صلاحية التوكنات والتنبيه قبل 7 أيام |
| `GDRIVE_CLIENT_ID` / `GDRIVE_CLIENT_SECRET` / `GDRIVE_REFRESH_TOKEN` | مستحسن | حفظ الماستر الكامل (>18.5MB)؛ إذا فشل الرفع يُمنع نشر النسخة المضغوطة |

### ثانياً: GitHub Variables (اختياري)
- `WORKER_URL`: رابط Cloudflare Worker للفحص اليومي عبر `/ping`.
- `LOGO_PATH`: مسار اللوجو (الافتراضي `logo.png`).
- `LOGO_HEIGHT_CARD` / `LOGO_HEIGHT_REEL`: ارتفاع اللوجو بالبكسل (الافتراضي **`76`** للبطاقات/الكاروسيل و**`90`** للريلز).
- `FFMPEG_RENDER_WORKERS`: عدد مشاهد الرندر المتوازية (الافتراضي **`1`** لتجنب OOM على السيرفرات ذات 2GB RAM).
- `REEL_DURATION_MODE`: `ab_test` (افتراضي)، `short`، `standard`، أو `long`.
- `REEL_COVER_MODE`: `thumb_offset` (الافتراضي `500ms`) أو `cover_url` (غلاف منفصل عبر Meta CDN وقت النشر).
- `INCLUDE_FYP_HASHTAG`: `ab_test` أو `true` أو `false` (ضمن سقف 5 هاشتاجات).
- `IBMPLEX_FONT_SHA256` / `AMIRI_FONT_SHA256`: اختياري لتثبيت بصمة SHA256 للخطين.

### ثالثاً: Cloudflare Worker (`Settings -> Variables and Secrets`)
| الاسم | الوصف |
| :--- | :--- |
| `TELEGRAM_BOT_TOKEN` | توكن بوت تليجرام |
| `TELEGRAM_WEBHOOK_SECRET` | كلمة سر لتأمين Webhook (`X-Telegram-Bot-Api-Secret-Token`) |
| `ALLOWED_CHAT_ID` | رقم محادثتك الخاص فقط (`chat.type === "private"`) |
| `GITHUB_REPO` | اسم المستودع `owner/repo` |
| `RATE_LIMITER_DO` | *(مستحسن — Durable Object Binding لـ `RateLimiterDO`)* عدّاد Rate Limit ذرّي عالمياً |
| `RATE_LIMIT_KV` | *(مستحسن — KV Binding)* لحفظ عدّاد Rate Limit بثبات عبر عزلات Cloudflare |
| `GITHUB_TOKEN` | **Fine-Grained PAT** محصور على هذا المستودع (`Contents` + `Actions`) — راجع التوصية تحت الجدول |

> **توصية صلاحيات التوكن (V5.28، بند ٣٨٢):** خليه Fine-Grained على المستودع ده بس، بصلاحية
> `Contents: Read and write` و`Actions: Read and write` فقط. ممنوع `Administration` أو `Secrets`
> أو `Workflows` — اختراق الوركر بالتوكن ده معناه تعديل كود المستودع، وده اللي بيشغّل كل حاجة.
> فحص `/health` بيطبع `token_permissions` (تحذير مش فشل): للتوكنات الكلاسيكية بيعرض الـscopes،
> وللتوكنات الدقيقة بيكتب `fine_grained_or_unknown` لأن GitHub مابيرجّعش الصلاحيات في الهيدر.


### رابعاً: نشر Cloudflare Worker مع `RateLimiterDO` الذرّي (`wrangler.toml`)
ملف **`wrangler.toml`** المرفق في جذر المستودع يعرّف تلقائياً ربط `RATE_LIMITER_DO` وmigration لـ `RateLimiterDO`.
```bash
npm install -g wrangler
wrangler login
wrangler deploy
wrangler secret put TELEGRAM_BOT_TOKEN
wrangler secret put TELEGRAM_WEBHOOK_SECRET
wrangler secret put ALLOWED_CHAT_ID
wrangler secret put GITHUB_REPO
wrangler secret put GITHUB_TOKEN
```
- بعد النشر افحص `<WORKER_URL>/health`: يجب أن يعيد `"rate_limit_atomic": true` و`"rate_limit_mode": "atomic_do"` و`"rate_limit_warning": ""`.
- إذا ظهر تحذير `rate_limit_warning` غير فارغ، فهذا يعني أن `RATE_LIMITER_DO` غير مربوط بعد وأن الحماية عبر العزلات المتعددة ناقصة.

## 2. التفعيل وفحص `/preflight` وتجربة أول ريل على GitHub بدون نشر تلقائي
1. ارفع ملفات المشروع إلى مستودع GitHub (مع الخطين في `assets/fonts/` أو اترك Actions يحمّلهما تلقائياً)، وأضف مفاتيحك بنفسك في `GitHub -> Settings -> Secrets and variables -> Actions -> Secrets` (لا تشارك أي مفتاح في أي محادثة).
2. تأكد أن المتغير `AUTO_PUBLISH` غير مضبوط أو قيمته `false` في `Variables`.
3. شغّل فحص الجاهزية `/preflight`:
   - **من تليجرام:** أرسل `/preflight` للبوت بعد ربط Worker.
   - **أو من GitHub Actions:** `Actions` -> `HekayaX V4.36` -> `Run workflow` -> اختر `mode = preflight` -> `Run workflow` (يتحقق من الخطوط والتشكيل العربي والذاكرة وميزانية الميديا).
4. لإنتاج أول ريل تجريبي **بدون نشر تلقائي**:
   - **من GitHub Actions:** `Actions` -> `HekayaX V4.36` -> `Run workflow` -> `mode = generate`، `content_format = reel`، `auto_publish = false`، `dry_run = false` -> `Run workflow`.
   - **أو من تليجرام:** أرسل `/panel` واضغط `🎬 ريلز جديد (معاينة + MP3)`.
   - سيصلك الريل بنسخة معاينة متوافقة مع الموبايل (`H.264 Main` + `Keyframe` كل ثانيتين) مع أزرار النشر اليدوي دون أن يُنشر تلقائياً.

### مسار الاختبار المعزول والأوفلاين الكامل (`local_test` — V4.35)
1. **خطوة التجهيز (تحتاج إنترنت مرة واحدة فقط على الـ ZIP النظيف):**
   ```bash
   python3 scripts/prepare_offline_assets.py
   ```
   تحمّل هذه الخطوة الخطّين الأصليين للإنتاج (`IBMPlexSansArabic-Bold.ttf` و`Amiri-Bold.ttf`) وتراخيص SIL OFL 1.1 الرسمية (`IBM_PLEX_OFL.txt` و`AMIRI_OFL.txt`) داخل `assets/fonts/` وتتحقق من سلامتها وتغطيتها للعربية ومن ملفات الفيديو والصوت المتنوعة في `assets/test_fixtures/`.
   - للتحقق من الجاهزية أوفلاين دون إنترنت: `python3 scripts/prepare_offline_assets.py --check-only`
2. **التشغيل الأوفلاين 100% (بعد الخطوة 1 — بلا إنترنت ولا مفاتيح API ولا إرسال أو commit/push):**
   ```bash
   python3 main.py --mode local_test --format reel --offline
   python3 main.py --mode local_test --format carousel --offline
   ```
   - يُنتج المخرجات في مجلد وطابور منفصلين تحت `local_test_out/run_<id>/` باستخدام 7 لقطات فيديو متنوعة غير متكررة (`scene_01..07.mp4`، مدة كل لقطة 8 ثوانٍ) و7 إشارات صوتية اختبارية صناعية في نطاق الكلام مختلفة المدد (`speech_01..07.wav`، إجمالي 49.2 ثانية — للفحص الميكانيكي للرندر والوقفات وليست نطقاً بشرياً) مع صفر تعديل على `memory/` و`queue/`.
3. **المسار التشغيلي الطبيعي لمعاينة تليجرام:** يظل منفصلاً عبر `mode = generate` مع `auto_publish = false` و`dry_run = false`.

### سياسة فترات التجهيز الثمانية وسجل الأفكار (V4.36)
- الفترات الثمانية اليومية في الجدول هي **٨ فترات تجهيز يومية وليست ضماناً لنشر ٨ منشورات يومياً**: لا يجوز أبداً تجاوز بوابة الموافقة أو Kill Switch أو بوابة التحقق من المصادر لتعويض أي فترة متوقفة أو معلّقة.
- يحتفظ النظام بسجل خفيف مستقل للأفكار في `memory/idea_registry.json` (قيد المراجعة / مرفوضة / منشورة) منفصل تماماً عن ملفات الميديا ويُفحص قبل توليد أي فكرة جديدة.

### إعدادات الصوت والالتقاط المجدول وقائمة BotFather المختصرة (V4.36)
- **تدوير الأصوات الأربعة عبر `edge-tts` فقط (بلا بديل مدفوع):** حامد (`ar-SA-HamedNeural`) ⟵ علي (`ar-BH-AliNeural`) ⟵ معاذ (`ar-QA-MoazNeural`) ⟵ شاكر (`ar-EG-ShakirNeural`)؛ صوت واحد لكل مشاهد الريل، فحص آخر ريل منشور فعلياً على كل منصة قبل النشر لمنع تكرار نفس الراوي في ريلين متتاليين، وتشكيل كامل للنطق مع ترجمة شاشة بنفس الكلمات بلا تشكيل.
- **متغيرات GitHub Variables (قابلة للتعديل دون لمس الملفات):**
  - `VOICE_SPEED` (الافتراضي `1.0` — يتخطّى فلتر `atempo` تماماً لوضوح التشكيل، والنطاق `0.75–1.80`): سرعة السرد؛ وتبقى `1.1` أو أي سرعة أخرى متاحة باختيار المالك عبر `VOICE_SPEED` فتُطبَّق مرة واحدة عبر `atempo` بدون تغيير طبقة الصوت.
  - `VOICE_RETRY_MAX_ATTEMPTS` (الافتراضي `3`): عدد محاولات إعادة تجهيز نفس الريل تلقائياً عند تعذّر توفّر صوت مؤهّل.
  - `VOICE_RETRY_BACKOFF_MIN` (الافتراضي `30` دقيقة): التباعد الأساسي (مع 3 محاولات افتراضية: انتظار `30` دقيقة بعد الفشل الأول ثم `60` دقيقة بعد الفشل الثاني ثم استنفاد المحاولات؛ وتُضاف `120` دقيقة فقط عند رفع `VOICE_RETRY_MAX_ATTEMPTS` إلى 4 فأكثر).
- **متى يلتقط الـ workflow ريلًا مستحقاً للمحاولة فعلياً (التأخير الواقعي):**
  - إضافةً إلى فترات التجهيز الثمانية (`7 6,8,10,12,14,16,18,20 * * *` بتوقيت UTC)، أُضيف فحص دوري خفيف كل ساعة عند الدقيقة `:30` على مدار 24 ساعة (`30 * * * *`) يفحص `memory/pending_voice_reels.json` فقط: إذا لم يوجد ريل مستحق يتخطّى فوراً (`skip=true` خلال ثوانٍ بلا تثبيت FFmpeg أو توليد محتوى)، وإذا وُجد ريل مستحق يستكمل **نفس الريل** تلقائياً.
  - بالتالي: أقصى انتظار فعلي بعد حلول `next_retry_ts` هو **30–60 دقيقة** نهاراً (`06:00–20:30 UTC`) و**حتى 60 دقيقة** ليلاً (`20:30–06:00 UTC`) بدلاً من الانتظار 10 ساعات حتى الصباح، مضافاً إليها هامش تأخير GitHub Actions المعتاد للـ cron (عادةً 5–15 دقيقة).
- **قائمة الأوامر الزرقاء الصغيرة في تليجرام (يسجّلها المالك من BotFather بـ `/setcommands` دون تعديل GitHub):**
  ```text
  panel - لوحة التحكم السريعة
  status - حالة التشغيل والريلز المعلّقة
  analytics - سحب التحليلات الآن
  ```

### نتائج النشر (`PUBLISH_OUTCOME`) وأكواد الخروج وسقف التأجيل والأرشفة (V4.36)
- **نتائج `--mode publish` وأكواد الخروج في GitHub Actions:**
  - **خروج `0` (لا يُطلق إنذار فشل تشغيل، ويكتفي بإشعار المالك المخصّص):** `published`، `skipped_idempotent`، `paused` (Kill Switch)، `blocked` (بوابة التحقق)، `deferred_same_voice` (تأجيل منع تكرار الراوي)، `capped` (سقف 25 منشوراً/24 ساعة)، `in_progress`، و`dry_run`.
  - **خروج `2` (عطل فعلي يظهر أحمر في Actions مع ذكر `PUBLISH_OUTCOME` في التنبيه):** `failed`، `uncertain`، `partial`، أو أي نتيجة غير متوقعة؛ وتعمل خطوة `Persist State & Audit Log` دائماً (`if: always()`) لحفظ `ig_media_id` و`published.json` و`publish_inflight.json` و`retry_queue.json` منعاً لأي نشر مكرر.
- **سقف تأجيلات إعادة المحاولة (`MAX_PUBLISH_DEFER_CYCLES = 8`):** عند تأجيل محاولة من `retry_queue.json` بسبب `capped` أو `deferred_same_voice`، يُحفظ عدّاد `defer_count` منفصلاً عن `attempts`؛ يسمح بـ **8 تأجيلات فعلية** (`defer_count` من `1` إلى `8`)، وفي المحاولة التاسعة (`defer_count > 8`) يُحذف المدخل ويُرسل إشعار واحد أخير للمالك.
- **توافق سرعة الصوت للحزم القديمة (`prepare_trimmed_scene_voice`):** عند تمرير `voice_speed=None` تُقرأ السرعة من `VOICE_SPEED` (الافتراضي `1.0×`). الحزم المخزّنة مع `voice_speed` تلتزم بسرعتها، ولإعادة رندر حزمة قديمة بلا `voice_speed` بنفس سرعتها الأصلية يُمرَّر `voice_speed=1.0` صراحةً.
- **أرشفة `published.json` (`memory/published_archive.json`):** تُحفظ أحدث `500` عملية نشر في `published.json` ويمكن نقل الأقدم إلى `published_archive.json` يدوياً عبر `workflow_dispatch` (`mode=archive_published`) أو تلقائياً عند تشغيل `evolve` الأسبوعي كل جمعة (`0 19 * * 5`؛ بينما يعمل الكرون اليومي `30 20 * * *` في نفس الجوب لسحب التحليلات `sync_analytics` فقط) مع بقاء فحص منع التكرار (`is_already_published_on_platform`) شاملاً لكلا الملفين.
- **سلوك `--mode reject` (`reject_package`):** يعيد كود خروج `0` بشكل idempotent حتى لو لم توجد الحزمة في `queue/` (حُذفت أو انتهت مسبقاً) أو رُفض حذفها لأنها منشورة بالفعل على `IG` أو `FB` أو قناة تليجرام `TG` (مع إرسال تنبيه واضح للمالك على تليجرام)؛ وفي `publish_job` يُسجَّل `outcome=rejected` عند نجاح الأمر (`exit 0`) و`outcome=reject_error` مع كود خروج غير صفري عند حدوث خطأ تشغيل فعلي فقط.
- **حسم النتيجة غير المؤكدة لقناة تليجرام (`tg`):** يدعم الأمر `/verify_pub <pkg_id> <ig|fb|tg> <POST_ID>` (و`--mode resolve_uncertain --platform tg`) تأكيد نشر القناة بمعرّفها أو تأكيد عدم النشر لإتاحة الإعادة اليدوية؛ وعند حالة `uncertain` أو `in_progress` على القناة تُخفى أزرار «🚀 نشر» و«🗑️ رفض» ويظهر زر «📊 حالة النشر» فقط حتى الحسم.
- **الاسترجاع بعد الانهيار (`skipped_idempotent`):** يُكمل تلقائياً تسجيل `published.json` والراوي وحالة السلسلة باستخدام الطابع الأصلي المحفوظ (`prior_ts`) دون تكرار النشر أو استبدال راوٍ أحدث؛ وإذا كان الطابع الأصلي غير معروف لا يُسجَّل راوٍ أو طابع استرجاع بديل.
