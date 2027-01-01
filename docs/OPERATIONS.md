# دليل التشغيل والتأمين والاسترجاع — HekayaX | حكاية X (V4.61)

راجع `README.md` لجدول الأسرار وتعليمات تنزيل الخطين المطلوبين قبل أول تشغيل محلي.

## 1. جدول النشر اليومي (8 بوستات يومياً) ومواعيد الصيانة
- **8 فترات يومياً (08:00–23:59 بتوقيت القاهرة):** `cron: "7 6,8,10,12,14,16,18,20 * * *"`، مع ترقية الفترة المطابقة لأفضل ساعة أداء (`recommended_prime_hour_cairo`) إلى `reel`.
- **بوابة موافقة أول 5 منشورات:** حتى مع `AUTO_PUBLISH=true`، تتوقف أول 5 منشورات على موافقتك اليدوية في تليجرام.
- **حارس التكرار بين الفترات:** يفحص آخر **1.5 ساعة (90 دقيقة)** لنفس الفترة لمنع أي تكرار عند فشل push سابق.
- **سحب التحليلات اليومي وتنبيه الانتشار (3×):** الساعة `20:30 UTC` (`cron: "30 20 * * *"`) ضمن مجموعة `concurrency: hekayax-state-writer` الموحّدة لكل الوظائف الكاتبة في `memory/`.
- **الفحص اليومي:** `05:00 UTC`.

## 2. بوابات الجودة الموحّدة (على الملف النهائي المسلّم)
- **الصوت على الـ WAV (قبل AAC):** قياس بدقة `2ms` بعتبة نسبية `-28dB` تحت مستوى الكلام الفعّال بدون هامش صمت مضاف؛ أقصى وقفة داخلية **`130.0ms`** (هدف `120ms`) وصمت الأطراف **`<= 10.0ms`** على البداية والنهاية.
- **الصوت على الـ MP4 النهائي المسلّم (بعد AAC):** بداية **`<= 10.0ms`**، وقفة داخلية **`<= 130.0ms`**، نهاية **`<= 22.0ms`** (سقف إطار AAC-LC واحد = `1024/48000 = 21.33ms`)، ذروة **`<= 0.995`** (`< 0.0 dBFS` بفضل `loudnorm` بتمريرتين عند `TP=-2.0` بدون `alimiter` وبصفر تأخير)، و`LUFS` في `-16 ± 1.0 LU`.
- **الفيديو:** `24fps`، `xfade` بـ 4 فريمات (`0.167ث`)، المشهد 1 فيديو حقيقي إلزاماً، آخر مشهد يحتوي سؤالاً تفاعلياً إلزاماً في كل الأوضاع (`short`/`standard`/`long`)، `stock_clips_used == total_scenes`، و`start_drift <= 1ms`.

## 3. الدمج الآمن والاسترجاع من `memory-backup`
- عند أي تعارض Git على `memory/*.json`، يدمج `scripts/merge_memory_state.py` السجلات على مستوى الحقل (بدون `-X theirs`) ويفشل بصوت عالٍ عند أي تعارض غير قابل للدمج.
- **مصادر قفل العزل (`memory/published_corrupt.lock`) و`Kill Switch`:** يفعّل النظام القفل تلقائياً لإيقاف النشر ومنع التكرار عند تلف أو تعذّر قراءة أو فقدان أيٍّ من: `memory/published.json`، أو `memory/publish_inflight.json`، أو `memory/published_archive.json` (وعند تلف `memory/retry_queue.json` يُعزل الملف ويُنبه المالك مع الإبقاء على حالة `transient_retry_pending` دون إسقاطها صامتاً). ويستثني `.gitignore` صراحةً `!memory/published_corrupt.lock` لضمان حفظ القفل بين التشغيلات في Git حتى الاسترجاع عبر `restore_backup` أو `bash scripts/restore_memory.sh && git push origin main`، ثم تشغيل **`python main.py --mode resume`** (أو زر «▶️ استئناف التشغيل») الذي يزيل `published_corrupt.lock` و`paused.flag` ويصفّر عدادات الأمان.

## 4. الأرباح الحقيقية وإعادة المحاولة
- سجّل العوائد الحقيقية فقط في `memory/revenue.json` — بدونها يعرض تقرير الجمعة «غير متاح».
- الأخطاء المؤقتة (`429`/`500`/`80002`) تُسجل في `memory/retry_queue.json` (سقف 3 دورات) وتُنفّذ عبر `python main.py --mode retry_pending`.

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
  - إضافةً إلى فترات التجهيز الثمانية (`7 6,8,10,12,14,16,18,20 * * *` بتوقيت UTC)، أُضيف فحص دوري خفيف كل ساعة عند الدقيقة `:30` على مدار 24 ساعة (`30 6,12,18 * * *` — V4.96: ٣ مرات/يوم بدل كل ساعة) يفحص `memory/pending_voice_reels.json` فقط: إذا لم يوجد ريل مستحق يتخطّى فوراً (`skip=true` خلال ثوانٍ بلا تثبيت FFmpeg أو توليد محتوى)، وإذا وُجد ريل مستحق يستكمل **نفس الريل** تلقائياً.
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
- **`/pending` (V4.78):** يعيد إرسال معاينة كاملة جديدة لكل حزمة مستنية (`preview_sent`) برسالة تحكم جديدة — بحد أقصى ٥ حزم في الطلب، وكل إرسال بيتأكد من رد تليجرام نفسه (`PREVIEW_SENT_VERIFIED`). بيتنفّذ عبر `--mode pending_previews`، وللحزمة الواحدة `/pending` أو `--mode resend_preview --pkg-id <id>`.
- **حسم النتيجة غير المؤكدة لقناة تليجرام (`tg`):** يدعم الأمر `/verify_pub <pkg_id> <ig|fb|tg> <POST_ID>` (و`--mode resolve_uncertain --platform tg`) تأكيد نشر القناة بمعرّفها أو تأكيد عدم النشر لإتاحة الإعادة اليدوية؛ وعند حالة `uncertain` أو `in_progress` على القناة تُخفى أزرار «🚀 نشر» و«🗑️ رفض» ويظهر زر «📊 حالة النشر» فقط حتى الحسم.
- **الاسترجاع بعد الانهيار (`skipped_idempotent`):** يُكمل تلقائياً تسجيل `published.json` والراوي وحالة السلسلة باستخدام الطابع الأصلي المحفوظ (`prior_ts`) دون تكرار النشر أو استبدال راوٍ أحدث؛ وإذا كان الطابع الأصلي غير معروف لا يُسجَّل راوٍ أو طابع استرجاع بديل.
- **الأقفال المستقبلية (`lock_clock_invalid`) وفحص الساعة وبوابة الميديا قبل الرفع (V4.36):**
  - قفل `in_progress` بطابع مستقبلي (`> now + 300s`) يُرفض صراحةً كخطأ `lock_clock_invalid` ويعيد نتيجة `failed` مع كود خروج **`2`** وتنبيه للمالك (لا يُجمَّد صامتاً كـ `in_progress`).
  - سقف الـ24 ساعة (`count_posts_last_24h`) محمي بثلاث طبقات محدّدة النطاق ومسار خروج صريح (V4.36):
    1) **داخل نفس إقلاع المضيف (حتى في عملية جديدة):** مرجع `memory/.clock_anchor.json` يلتقط أي قفزة `> 6 ساعات` ويتجمّد عن قصد بعد القفزة (فيبقى النشر محبوساً على آخر نافذة حتى مرور ~24 ساعة من الزمن الرتيب أو الاسترجاع اليدوي).
    2) **أي فجوة > 6 ساعات بلا سقف أعلى على runner جديد بلا anchor محلي (بما فيها > 7 أيام):** يُرسل `execute_publish_package` قبل قرار السقف طلب `HTTP HEAD` خفيفاً لمرة واحدة في العملية (`timeout <= 5s`، محاولة واحدة بلا إعادة) لقراءة ترويسة `Date`؛ يُرفض أي `Date` أقدم من أحدث `published_at` (-10 دقائق) أو بإزاحة `|offset| > 7 أيام` مع تسجيل `http_date_clock_probe_rejected` (fail-open). وإن طابقت الساعة `Date` يُسمح بالنشر (حتى بعد راحة 8+ أيام)، وإن أُوقف النشر بسبب حارس الساعة (وليس السقف العادي 25/24س) يعيد `--mode publish` كود خروج **`2`** و`outcome=clock_guard_blocked` مع إشعار للمالك وقيد `clock_guard_blocked` في `audit_log.json`.
    3) **مرجع `published.json` الأوفلاين (`> 7 أيام`):** يُستخدم آخر `published_at` كمرجع دائم لأي فجوة `> 7 أيام` بدون شرط كثافة.
    4) **الاسترجاع اليدوي ومسار الخروج الصريح:** كل من زر «▶️ استئناف التشغيل» والأمر النصي `/resume` في تليجرام يمرّان بنفس الخطوتين (تأكيد أولاً ثم تنفيذ بلا أي مسار التفاف)، ويُجري `python main.py --mode resume` فحص ساعة فعلياً عبر `HTTP Date`: إذا بقي الفارق `> 2h` يُرفض الاستئناف (خروج `2`) دون مسح `.clock_anchor.json`؛ وإذا تعذّر فحص الساعة (انقطاع شبكة أو رفض `HEAD` أو غياب `Date`) يكمّل `--mode resume` التنفيذ مع تسجيل `resume_clock_check_unavailable`؛ وإذا تطابقت الساعة يُحذف `memory/.clock_anchor.json` ويُطبع `CLOCK_GUARD_RESET:` (وعلى المضيف المحلي يكفي حذف `memory/.clock_anchor.json` لفك تجميد الـanchor)؛ و**`--force`** (`python main.py --mode resume --force`) هو المخرج اليدوي القسري عند استمرار فارق الساعة مع تسجيل تحذير عالٍ (`severity=HIGH`, `clock_guard_force_resume`). وفي مسار `--mode generate --auto-publish` أيضاً يُعاد كود خروج `2` ويُسجّل `clock_guard_blocked` عند حجب الحارس.
    5) **مرساة منع النشر المكرر بمفتاح `pkg_id` في Cloudflare Worker Durable Object (`IdemDO` — V4.35):**
       - يُستدعى `POST /idem/claim` قبل أي نداء مزوّد (`IG`/`FB`/`TG`) ويُحجز المفتاح `pkg:<pkg_id>` ذرّياً داخل `IdemDO` (متسق بقوة وذرّي لمنع السباقات المتزامنة بدون الحاجة إلى KV namespace). بعد النجاح يُستدعى `POST /idem/commit` قبل أي `git push`.
       - إذا كان `claimed=false` وحالته `published` ⟵ `skipped_idempotent` فوراً بلا أي نداء مزوّد. إذا كان `inflight` حديثاً (`< 30 دقيقة`) ⟵ لا ينشر، `outcome=inflight_elsewhere`، قيد `inflight_elsewhere` في `audit_log.json`، إشعار، وكود خروج **`2`**.
       - إذا كان `inflight` قديماً (`>= 30 دقيقة`) ⟵ يعمل التحقق الثانوي (تطبيع الكابشن: `NFKC` + إزالة التشكيل و`VS16` + توحيد المسافات + `trim` قبل `SHA-256` + `limit=50` + رفض نوع الميديا المجهول كـ `unverified`). **V4.56 (بند 1):** التحقق من ريلز فيسبوك بقى من `/{page-id}/posts` مع `attachments` فقط (الريلز بتظهر هناك بـ`media_type=video` أو `status_type=added_video`) — **ممنوع أي قراءة من `/{page-id}/video_reels`** لأن ميتا لا تدعم القراءة منه (ترجع `400` «You can't perform this operation on this endpoint»)، وكان الكود بيفسّرها «صلاحية ناقصة» فيقفل النشر — وده مش علاقة له بصلاحية `pages_read_engagement`: الرابط نفسه غير مدعوم للقراءة مهما كانت الصلاحيات. أي `400` من قراءة غير مدعومة يُسجّل `duplicate_check_bad_request` ويُصنَّف `payload_invalid` (لا `auth_permanent`، ولا `set_system_paused`، ولا قاطع). `401/403` على `/posts` نفسه (رابط مدعوم للقراءة) يفضل `duplicate_check_unverified` → `unverified` (وفي حالة `inflight` القديمة لا ينشر ويخرج بكود **`2`**).
       <!-- REQUIRED: tg-ledger-only -->
       - **قناة تليجرام (إلزامي في الإنتاج — V4.36):** تم حذف `pinChatMessage` و`getChat`/`getUpdates` بالكامل من مسار التحقق الثانوي؛ يلتقط Cloudflare Worker تحديثات `channel_post` و`edited_channel_post` من الـwebhook ويسجّلها في سجل القناة داخل `IdemDO` (`POST /tg/recent`) مع `message_id` رقمي موجب والكابشن المطبّع و`media_group_id`. تعتمد حماية القناة بالكامل على مخزن Idempotency الخارجي (`IdemDO`) وسجل الـwebhook (`POST /tg/recent`) الذي يُعدّ إلزامياً في الإنتاج؛ وعند غياب السجل أو تعذّر الوصول (`unverified`) أو عدم تأكيد الحجز يُمنع الإرسال وتُقفل الحالة كـ `uncertain` لحماية القناة من التكرار.
         - **مسار فك قفل `uncertain` لقناة تليجرام:** بعد مراجعة القناة يدوياً:
           - إن وُجد المنشور في القناة: نفّذ `/verify_pub <pkg_id> tg <POST_ID>` (أو `python main.py --mode resolve_uncertain --pkg-id <pkg_id> --platform tg --outcome published --media-id <POST_ID>`).
           - إن لم يُنشر: نفّذ `python main.py --idem-clear <pkg_id> --platform tg --confirm` (أو `python main.py --mode resolve_uncertain --pkg-id <pkg_id> --platform tg --outcome not_published`).
       - **مهلة المخزن وتصنيفات الأعطال (D5):** مهلة طلبات المخزن (`IDEM_REQUEST_TIMEOUT_SEC`) هي **`3 ثوانٍ`**؛ وعند انتهاء المهلة يُصنَّف العطل كـ **`idempotency_store_timeout`**، وعند رجوع رد `200` بجسم فارغ أو غير `dict` أو ناقص الحقول (مثل `status=published` بلا `media_id` رقمي صالح — D2) يُصنَّف كـ **`idempotency_store_bad_response`**، وعند أخطاء الشبكة أو `401`/`5xx` يُصنَّف كـ **`idempotency_store_unavailable`**، وعند غياب `IDEM_URL` يُصنَّف كـ **`idempotency_store_not_configured`**؛ في جميع هذه الحالات يُسجّل التحذير في `audit_log.json` ويُضاف سطر تنبيه في رسالة الملخص الحالية (بلا إشعار إضافي منفصل) ويستمر النشر بالفحوص الثانوية.
       - **معرّف قناة تليجرام (`message_id` — V4.35):** يُخزَّن `message_id` الفعلي للرسالة المفردة وأول `message_id` من `sendMediaGroup` للألبوم (تمت إزالة القيم الوهمية `"tg_sent"` و`"Telegram Channel Album"`)؛ وإذا لم يُرجع تليجرام `message_id` صالحاً تُقفل الحالة كـ `uncertain` (`tg_channel_missing_message_id`) دون تمرير معرّف وهمي لـ `idem_commit`.
       - **إغلاق دورة الحجز واسترجاع فشل `commit` (D1/D3/D4):**
         - يعتمد التحقق من `inflight` على `age_sec` الراجع من ساعة `IdemDO` الداخلية (`Date.now()`) وحدها (عتبة `IDEM_STALE_SEC = 1800` ثانية).
         - **D4 (فشل `idem_commit` بعد نشر ناجح):** يُسجَّل تحذير `severity=HIGH` (`idem_commit_failed_after_publish`) وتُحفظ الحالة المحلية كـ `uncertain`؛ وفي المحاولة التالية يُجرى تحقق فعلي (`idem_get` + تحقق ثانوي على المنصة) قبل قفل الـ30 دقيقة — فإذا وُجد المنشور يُثبَّت عبر `idem_commit` ويُعاد `skipped_idempotent` (وليس `inflight_elsewhere`).
         - **D1 (تكلفة معروفة عند الاستثناء مع تعذّر التحقق الثانوي):** إذا وقع استثناء أثناء النشر، يُشغَّل التحقق الثانوي قبل تحرير الحجز (`found` ⟵ `idem_commit` + `skipped_idempotent`، `not_found` ⟵ `idem_clear`). أما إذا رجع التحقق الثانوي `unverified` (تعذّر إكمال التحقق)، **فالتكلفة المقصودة والمصمَّمة هي قفل الحالة كـ `uncertain` وإبقاء حجز `IdemDO` معلّقاً دون `idem_clear` لمنع أي نشر مكرر**؛ ويتطلب فكّها تدخلاً يدوياً بعد مراجعة الحساب عبر:
           - لتأكيد تمام النشر: `python main.py --mode resolve_uncertain --pkg-id <pkg_id> --platform <ig|fb|tg> --outcome published --media-id <POST_ID>` (أو `/verify_pub <pkg_id> <ig|fb|tg> <POST_ID>`).
           - لتأكيد عدم النشر وإتاحة الإعادة اليدوية: `python main.py --mode resolve_uncertain --pkg-id <pkg_id> --platform <ig|fb|tg> --outcome not_published` (وعند الحاجة لتحرير القفل الخارجي يدوياً: `python main.py --idem-clear <pkg_id> --platform <ig|fb|tg> --confirm`).
       - **الحل اليدوي من الـCLI:** `python main.py --idem-status <pkg_id>` لعرض الحالة، و`python main.py --idem-clear <pkg_id> --platform <fb|ig|tg> --confirm` لمسح منصة محددة (مع الاستثناء الصريح `--all-platforms --confirm` لمسح جميع المنصات).

### إعداد مرساة Idempotency (`IdemDO` / `IDEM_URL` / `IDEM_TOKEN` — V4.35 — إلزامي في الإنتاج)
1. تأكد أن `wrangler.toml` يحتوي ربط Durable Object باسم `IDEMPOTENCY` (`class_name = "IdemDO"`) وترحيل `v2` (متسق بقوة وذرّي؛ ولا يلزم إنشاء KV namespace منفصل؛ وإن رغبت لاحقاً بـ KV namespace بديل يُنشأ عبر `npx wrangler kv namespace create IDEMPOTENCY`).
2. انشر الـ Worker بعد تحديثه: `npx wrangler deploy`.
3. اضبط سر الحماية المشترك في Cloudflare Worker (بلا أي قيمة في الملفات): `npx wrangler secret put IDEM_TOKEN`.
4. في GitHub افتح **Settings → Secrets and variables → Actions** وأضف:
   - **`IDEM_URL`** (في Variables أو Secrets): عنوان الـ Worker الأساسي مثل `https://hekayax-editorial-worker.<subdomain>.workers.dev` *(الاسم القديم `CLOUDFLARE_KV_URL` مدعوم مؤقتاً للتوافق الخلفي فقط)*.
   - **`IDEM_TOKEN`** (في Secrets): نفس القيمة المضبوطة في خطوة `wrangler secret put IDEM_TOKEN`.
5. تحقق من الجاهزية عبر `GET <IDEM_URL>/health` للتأكد من `idempotency_do_configured: true` و`idem_token_configured: true`.
6. **خطوة الترقية الآمنة الإلزامية قبل أول تشغيل على مخزن قائم (V4.36):** نفّذ `python main.py --idem-audit` (يعيد كود خروج `2` ويطبع `invalid_count` عند وجود أي مفتاح غير رقمي في الفهرس أو المفاتيح المحلية)، ثم نفّذ `python main.py --idem-migrate --confirm` لتحويلها إلى `uncertain` (بدلاً من `published`) حتى تتحقق المحاولة التالية من المنشور فعلياً بدلاً من تخطّيه أو قفله خطأً.
7. **رسالة التشخيص الموحّدة للنتائج غير الناجحة (V4.36):** عند أي نتيجة غير ناجحة (`failed`، `uncertain`، `in_progress`، `inflight_elsewhere`، `clock_guard_blocked`، `capped`، `partial`) يُرسل النظام رسالة واحدة فقط لكل حزمة في الدورة تتضمن: `pkg_id` والمنصة، و`reason_code` بجملة عربية واضحة، وحالة التأكيد (`اتنشر` / `مش اتنشر` / `مش عارف`)، وخطوة مقترحة واحدة مع الأمر الجاهز للتنفيذ.
  - قبل الرفع تُفحص كل صورة (PNG/JPEG) وفيديو (MP4 بما فيه CMAF المجزّأ و`stsd`) ببوابة بايثون صافية؛ وعند توفّر `ffprobe` يعمل كمرجع ثانٍ لإنقاذ نقص الميتاداتا غير البنيوي فقط (المدة `0` أو الأبعاد `0×0`) وممنوع إنقاذ أي عطل بنيوي (مثل `box truncation` أو `mdat` مقطوع في `+faststart` أو `moov` مفقود)، مع حفظ `metrics_source` و`python_metrics` و`ffprobe_metrics` ومعالجة `OSError`/`PermissionError` كفشل نظيف.

### إشعارات التشغيل وإعادة المحاولة المجدولة (V4.42)
- **إعادة المحاولة المجدولة كل ٣ ساعات (`45 */3 * * *` — V4.96، كانت كل ساعة):** وظيفة `publish_job` بتشغّل `python main.py --mode retry_pending` كل ٣ ساعات على الدقيقة `45` UTC بلا حاجة لحزمة جديدة، وبتستدعي `process_due_publish_retries` اللي بيحسم أقفال `post_error_unverified` / `provider_response_uncertain` / `publish_exception_unverified` على `ig`/`fb`/`tg` وبيعيد المحاولات المستحقة من `memory/retry_queue.json` (مع احترام `retry_after` لرفض `429` الصريح، وسقف 3 محاولات و8 تأجيلات). نفس التشغيل بقى بيفحص **Watchdog** النشر (تحت).
- **إشعار «بدأ النشر الآن» (`publish_started`):** رسالة واحدة لكل تشغيل نشر فعلي، بتوقيت القاهرة الحقيقي، وفيها رقم/اسم الحزمة والمنصات اللي هتتنشر عليها. بتُطلق لحظة أول نداء فعلي لمزوّد (`fn()` في `_attempt_platform_publish` أو `publish_to_telegram_channel`) بعد اجتياز كل البوابات (Kill Switch، بوابة التحقق، سقف الـ24 ساعة، حارس الراوي، بوابة جودة الميديا). ممنوع تُرسل في `--mode plan` أو `dry_run` أو `local_test` أو لو كل المنصات المطلوبة منشورة بالفعل (`skipped_idempotent`). الإشعار **صامت** (`silent=True`) لأن رسالة النتيجة هي اللي بترن.
- **الملخص اليومي (`--mode daily_summary`، cron `0 19 * * *` = 21:00 بتوقيت القاهرة):** رسالة واحدة في آخر اليوم فيها: عدد الحزم اللي اتنشرت، عدد اللي نجحت (مع تفصيل إنستجرام/فيسبوك/قناة تليجرام)، عدد اللي فشلت أو اتوقفت، عدد المعلّق (طابور إعادة المحاولة + الأقفال غير المؤكدة/الجارية)، عدد محاولات النشر اللي بدأت، وآخر نشر معروف. لو مفيش أي نشر ولا محاولة خالص، الرسالة بتقول كده صريح. الرسالة **صامتة** لو كله تمام، وبترن لو فيه فشل/تعليق أو مفيش أي نشر.
  - العدّاد اليومي بيتحسب على يوم القاهرة (`Africa/Cairo`) من `memory/published.json` + `published_archive.json` + `memory/audit_log.json` + `retry_queue.json` + `publish_inflight.json`، وبيتسجل قيد `daily_summary_sent` في سجل التدقيق.
- **Watchdog الجدولة:** لو عدّى **24 ساعة** من غير أي محاولة نشر معروفة (نشر ناجح، أو محاولة مسجّلة في سجل التدقيق/طابور الإعادة/أقفال النشر)، بيوصل تنبيه واضح إن الجدولة ممكن تكون واقفة، مع **آخر وقت نشر معروف** ومصدره. بيتفحص كل ساعة مع `--mode retry_pending` وكذلك مع الملخص اليومي، وبيرن (`silent=False`)، وبحد أقصى تنبيه واحد كل 24 ساعة (منع التكرار عبر قيد `watchdog_stale_alert` في سجل التدقيق).
  - حدود التنبيه: لو GitHub Actions نفسه واقف تماماً (مفيش أي run خالص)، الـWatchdog مش هيشتغل لأنه بيدور جوه التشغيل نفسه — في الحالة دي الاعتماد على ملاحظة غياب الملخص اليومي/الرسائل.
- **سياسة الضجيج (V4.42):** إشعارات الروتين صامتة (`silent=True`): نجاح قناة تليجرام، «منشور مسبقاً — تم منع التكرار»، رسالة حالة النشر الناجحة، بدء النشر، ملخص التحليلات، إعادة توليد المتجهات، وتأكيد الاستئناف الناجح، والملخص اليومي الهادي. اللي بيفضل يرن (`silent=False`): كل الفشل والاستثناءات، أقفال «غير مؤكد»، قاطع الدائرة، حارس الساعة، سقف الـ24 ساعة، بوابة التحقق، تأجيل الراوي، تنبيهات الأمان/التلف، وWatchdog، والملخص اليومي لما فيه مشكلة. مفيش إشعار قديم اتشال — الضوضاء بس اللي اتخفضت.

## 6. dead-man's switch من Cloudflare Worker (V4.43 — بند 4)
- **إيه اللي بيحصل:** `worker.js` فيه معالج `scheduled` بيصحى على **cron كل ساعة (`0 * * * *`)** المعلن في `wrangler.toml` تحت `[triggers]`، وبيبعت `repository_dispatch` لـGitHub بنوع `check_tokens` وبـ`client_payload.alert_only="true"` عشان يتأكد إن الجدولة شغالة فعلاً: الهارت-بيت الخارجي ده بيحرّك دورة فحص حقيقية كل ساعة، ولو جدولة GitHub اتأخرت أو اتوقفت لأي سبب (تأخير، تعطيل جدولة بعد خمول، أو cron ضايع) المنظومة بتفضل بتتنفس والفحص بيوصل.
- **المتغيرين اللي لازم عبدالله يحطهم في Cloudflare** (نفس الأسماء المستخدمة أصلاً في أزرار البوت — لو موجودين خلاص مفيش شغل إضافي):
  - `GITHUB_REPO` = `hekayax/Hekayax.eg` (أو `owner/repo`).
  - `GITHUB_TOKEN` = توكن GitHub بصلاحية `Actions: write` على نفس الريبو (fine-grained token على الريبو نفسه، أو classic بـ`repo` scope).
  - الطريقة: Cloudflare Dashboard → Workers & Pages → المشروع → Settings → Variables and Secrets → Add → نوع **Secret** للتوكن، و**Text** للريبو. أو من الطرفية: `npx wrangler secret put GITHUB_TOKEN`.
- **معطّل بأمان:** لو أي واحد من المتغيرين مش مضبوط، المعالج بيعمل skip ويكتب سطر في اللوج من غير أي خطأ، ومش بيبعت أي حاجة.
- **مرة كل ساعة بالكتير:** في حجز ذرّي لساعة الساعة عبر `RateLimiterDO` (مسار `/deadman`، `allowed` مرة واحدة لكل `hour_key`) + حجز في العزلة نفسها كاحتياطي، فمستحيل يتبعت أكتر من dispatch واحد في الساعة.
- **الفحص اللي بيتشغّل:** `python main.py --mode check_tokens --alert-only` داخل `control_and_check_job` — يعني **صامت** ومش بيبعت رسالة إلا لو فيه مشكلة حقيقية (توكن/نموذج/Worker/توقف النظام). ده مقصود عشان مايبقاش فيه 24 رسالة فحص في اليوم.
- **للتحقق:** `GET /ping` على الـWorker بيرجّع `deadman_switch_configured` و`deadman_switch_cron` — لو `false` يبقى المتغيرين ناقصين.

## 7. ملاحظات V4.43 السريعة (الصور والهاشتاجات والـSEO وإعادة المحاولة)
- **صور إنستجرام JPEG:** أي صورة أو شريحة كاروسيل بتترفع لإنستجرام بتتحول نسخة JPEG عالية الجودة (`quality=92`، `subsampling=0`، نفس الأبعاد بالظبط، والشفافية بتتسطّح على أبيض) قبل رفعها لـMeta CDN بـ`image/jpeg`. فيسبوك فاضل زي ما هو (PNG) ولو الصورة اترفعت للمنصتين بيتم رفع نسختين.
- **`alt_text` / `alt_text_custom`:** نص عربي من عنوان الحزمة وفكرتها الجوهرية، مقصوص عند 1000 حرف. لو إنستجرام رفض الحقل، الحاوية بتتعاد مرة واحدة بدونه والنشر بيكمل (الحقل مش سبب فشل أبداً). ممنوع على الريلز والستوري.
- **الهاشتاجات:** `#fyp` أول واحد، 2-3 هاشتاجات موضوع من الموديل، هوية واحدة للعلامة، وواحد بالكتير من `#وعي`/`#تطوير_الذات` وبس لو فيه موقع فاضي — السقف 5 زي ما هو. تقرير الجمعة بقى فيه قراية A/B حقيقية لـ`#fyp` (عدد البوستات، المشاهدات، متوسط المشاهدات للبوست، نقاط التفاعل، والأفضل وبفرق كام في المية، وتصريح لو العينة صغيرة).
- **عبارة البحث في الكابشن:** الموديل بيرجّع حقل `search_phrase` (جملة عربية طبيعية 6-12 كلمة فيها كلمات البحث الحقيقية) وبتتكتب أول سطر في الكابشن قبل نفس القالب القديم (الفكرة + الدليل والمصدر + التطبيق + السؤال + الهاشتاجات).
- **إعادة المحاولة:** `tg_call` ورفع Google Drive بقى فيهم محاولتين + backoff على الأخطاء العابرة بس (5xx/timeout/اتصال). الأخطاء الدائمة (401/403/400/429) ما بتتكررش. وأي `ReadTimeout` على إرسال تليجرام **مش** بيتكرر تلقائياً لأن الإرسال ممكن يكون وصل — المسار الآمن بتاعه هو ledger/uncertain في `publisher`.
- **الاعتماديات:** `requirements.txt` كله إصدارات مثبتة بـ`==`؛ `edge-tts==7.3.1` (المدى القديم `>=7.4.2` كان مستحيل يتحل لأن مفيش إصدار 7.4.2 على PyPI، فـ`pip install` كان هيفشل من أول تشغيل).
- **فترات التجهيز:** اتقدمت من الدقيقة `:00` لـ`:07` (`7 6,8,10,12,14,16,18,20 * * *`) عشان زحام بداية الساعة على GitHub Actions.

## 8. سياسة الاحتفاظ بماستر الريل على Google Drive (V4.44)
- **القاعدة:** الماستر الكامل بيتشال من درايف بعد النشر الناجح، وبيفضل في الأرشيف **`MASTER_ARCHIVE_DAYS` يوم (افتراضي 7)** عشان أي مراجعة أو إعادة رندر قريبة. بعد كده `python main.py --mode purge_masters` بيحذف الملف ويفضّي `master_gdrive_id` من `published.json` ومن ملف الحزمة.
- **بيتشغل إمتى:** تلقائياً كل يوم بعد الملخص اليومي (`0 19 * * *` = 21:00 بتوقيت القاهرة) في نفس `control_and_check_job` — **مفيش job جديد في الـworkflow**، وممكن يتشغّل يدوياً من Actions → Run workflow → `purge_masters`.
- **إزاي تغيّر المدة:** حط Variable في GitHub اسمه `MASTER_ARCHIVE_DAYS` بقيمة من `1` لـ`90` (7 = أسبوع، 30 = شهر). نفس المتغير بيتقرا محلياً من البيئة، و`GDRIVE_QUOTA_ALERT_PERCENT` (افتراضي 80) بيضبط عتبة تنبيه المساحة.
- **الأمان:** مفيش حذف لحزمة عندها قفل نشر مفتوح (`inflight`/`uncertain`) على أي منصة، ولا حزمة لسه في `retry_queue`، ولا حزمة من غير معرّف نشر حقيقي في `published.json`. فشل حذف واحد = تحذير في اللوج + الملف يفضل في السجل لمحاولة تانية + باقي الدورة تكمل، ومفيش أي استثناء بيطلع من الوضع (بيخرج بكود `0` دايماً عشان مايكسرش الـjob اليومي).
- **الاسترجاع:** الملف المحذوف بيفضل في سلة Google Drive 30 يوم كمان، فلو احتجت ترجّعه قبل ما السلة تفضى ارجعه من الدرايف نفسه.

## 9. ملاحظات V4.44 السريعة (النماذج والحدود وإعادة المحاولة)
- **إعادة إرسال المعاينات (V4.69):** `repair_buttons` بيتنادى مرة واحدة في الـjob (خطوة أزرار النشر بـalways()).
  أي حزمة ليها `preview_sent_at` في آخر ساعة (`PREVIEW_DEDUPE_WINDOW_SEC = 3600`) ممنوع تتبعت لها معاينة تانية —
  المعاينة الواحدة بتتحسب `resent` مرة واحدة، واللي بعدها `skipped_recent`. الحزم المقفولة نهائياً
  (`local_fixture_skipped` / `local_offline_fixture`) متتبعتش خالص، والريل اللي `app_version < 4.67` بيتعاد
  توليده أو يترمي من الطابور.
- **حارس المعنى (V4.69):** `core/meaning_guard.py` بيمسك الكلمة الصحيحة إملائياً والغلط في السياق
  (التاني/التأني وأمثالها). خطأ الرسم بيتصلّح ويتسجل، وخطأ المعنى بيوقف الحزمة وتتعاد توليدها.
  مراجعة الموديل الرخيصة (`MEANING_LLM_REVIEW_ENABLED`) لو فشلت مفيش حجب بلا دليل.
- **هاشتاج العلامة (V4.69):** شكل واحد قانوني `BRAND_HASHTAG_AR` في `core/config.py`، وأي شكل تاني
  بيتحوّل ليه قبل النشر أو إعادة الإرسال (`normalize_brand_hashtags`).
- **موديلات OpenRouter المجانية:** `prime-intellect/intellect-4:free` ثم `particle-ai/particle-1:free` ثم `openrouter/free` (القايمة في `core/config.py` → `OPENROUTER_TEXT_MODELS`). الموديلين القديمين (`google/gemma-4-31b-it:free` و`z-ai/glm-5.3:free`) لسه مجانيين في القايمة بس عدّاد الـ24 ساعة عندهم 0 نجاح / 5 فشل فاتشالوا في V4.68. الأسماء القديمة (`meta-llama/llama-3.3-70b-instruct:free` و`google/gemma-3-27b-it:free`) اتلغت من OpenRouter. أي اسم مستقبلاً بيتأكد من `https://openrouter.ai/api/v1/models?max_price=0` (لازم `response_format` في `supported_parameters`).
- **موديلات Gemini:** `gemma-3-27b-it` اتشال من `GEMINI_TEXT_MODELS` (صفحته 404 والموديل discontinued)؛ الباقي `gemini-3.5-flash-lite` و`gemini-3.8-flash`.
- **مساحة درايف:** `check_tokens` بيقرا `about.get(storageQuota)` وبيضيف سطر المساحة في التقرير، وبيعتبر التقرير تحذيراً (وبيرن) عند `GDRIVE_QUOTA_ALERT_PERCENT`% (افتراضي 80%) مع قيد `gdrive_quota_warning` في `audit_log.json`.
- **فحص حاوية إنستجرام:** 8 محاولات بدل 30، ببداك تدريجي (يبدأ 2× وينتهي 6× الفاصل الأساسي) وإجمالي انتظار 145 ثانية زي الإصدار القديم بالظبط، فمفيش نشر بيفشل بدري.
- **429 من تليجرام:** `tg_call` بيقرا `retry_after` وبيستنى المدة ويعيد مرة واحدة لو المدة `<= TG_429_MAX_INLINE_WAIT_SEC` (افتراضي 30 ث). أي مدة أطول بترجع للمتصل كرد 429 عادي عشان `retry_queue` يحسمها في الدورة الجاية (منع تعليق تشغيل Actions).
- **مسودة بديلة لو الـAI وقع:** لو كل مزودي الـAI الأربعة (Groq/Gemini/OpenRouter/Pollinations) فشلوا، التوليد بيرجع مسودة محلية معلّمة (`generation_fallback=local_offline_fixture`) بـ`source_verified=False`، فبتدخل بوابة المراجعة اليدوية ومستحيل تتنشر تلقائياً.
- **الاعتماديات:** `gTTS` اتشال من `requirements.txt` لأنه مش مستخدم في أي مسار صوتي (الصوت كله `edge-tts`).

## 10. ملاحظات V4.45 (سلسلة بدائل الصوت وحدود إنستجرام وحجم الريبو)

### 10.1 مزوّد الصوت الوحيد (V4.63 بند ٢ — شيل سلسلة البدائل نهائياً)
- **مزوّد واحد بس:** `edge-tts` بالأصوات الأربعة المعتمدة (`VOICE_ROTATION_POOL`). مفيش أي مزوّد صوت تاني في الكود:
  Gemini TTS وPiper اتشالوا نهائياً (دوال `_try_gemini_tts` / `_try_piper_tts` / `synthesize_scenes_with_voice_fallback`
  / `announce_voice_fallback` مش موجودة)، وكذلك ثوابت `VOICE_FALLBACK_ENABLED` / `VOICE_FALLBACK_PROVIDERS` /
  `GEMINI_TTS_VOICE` / `GEMINI_TTS_MODELS` / `PIPER_MODEL_PATH` من `core/config.py`.
- **لو الأصوات الأربعة فشلت:** مفيش بديل ومفيش تنبيه «صوت بديل». الريل بيتحفظ بنفس المعرّف في حالة
  `waiting_voice` على محرك الهولد (بند ١) وينتظر توفّر الصوت لحد 72 ساعة، والفكرة ترجع للمخزون لو انتهت المدة.
- **التسجيل:** الحزمة وتقرير البناء فيهم `voice_provider` (دايماً `edge-tts:<voice>`) و`tts_providers` بس —
  مفيش `voice_fallback_used` ولا `voice_fallback_reason` في أي مسار.

### 10.2 حدود إنستجرام قبل النشر (بند 2)
- **الفحص:** قبل أي نشر لإنستجرام، `content_publishing_limit` (حقول `quota_usage,config`) + هيدر `X-Business-Use-Case-Usage` من نفس النداء، والنتيجة = أعلى نسبة من الاتنين.
- **التأجيل:** لو النسبة وصلت `IG_QUOTA_DEFER_PERCENT`% (افتراضي 80%)، الحزمة **بتتأجل للدورة اللي بعدها** (`retry_queue`، بعد `IG_QUOTA_DEFER_DELAY_SEC` ثانية، افتراضي 1800) مع تنبيه واحد للمالك بالسبب وقيد `publish_deferred_ig_quota` في `audit_log.json` — **مش فشل**. لو فيسبوك مطلوب في نفس الحزمة بيكمل عادي.
- **الفشل الآمن:** لو النداء نفسه فشل (شبكة/500/توكن)، النشر بيكمل عادي بلا تأجيل — الحماية دي عمرها ما تبقى سبب في توقف النشر. وفيها مفتاح إيقاف `IG_QUOTA_GUARD_ENABLED=false` لو حبيت تلغيها خالص.

### 10.3 حماية حجم الريبو (بند 3)
- **الفحص:** `check_tokens` (كل يوم 05:00 UTC وكمان في الملخص اليومي) بقى بيطبع سطر `🗂️ حجم الذاكرة` ويحذر لو `memory/` عدّى `MEMORY_DIR_WARN_MB` (افتراضي 25MB) أو لو نسخة `memory_latest.tar.gz` عدّت `MEMORY_BACKUP_TAR_WARN_MB` (افتراضي 50MB).
- **النسخة الاحتياطية بتتقاس فين:** ملف الـ`tar.gz` نفسه بيتعمل ويتكوميت على فرع `memory-backup` بس، فمش موجود على main. عشان كده `evolve_job` بيقيس حجمه **لحظة إنشائه (قبل الكوميت)** وبيكتب النتيجة في `memory/memory_backup_state.json` اللي بيتكوميت على main بـ`safe_git_push` (خطوة `scripts/ci_helpers.py record_backup_size`)، و`check_tokens` بيقرأ منه لو الملف نفسه مش موجود. فشل خطوة التسجيل مايفشّلش وظيفة النسخ (بس بيطبع WARN).
- **ليه الحدود دي:** `memory/` ملفات JSON بس (الميديا في درايف/تليجرام)، وبعد سقف 500 منشور + 500 فكرة الحجم الطبيعي ميجابايتات قليلة — 25MB معناها حاجة غريبة اتنسخت جوّه المجلد. النسخة الأسبوعية بتتضاف لتاريخ الريبو، فـ50MB في الأسبوع = حوالي 2.6GB في السنة.
- **القيد:** كل تحذير بيتسجل في `audit_log.json` بـ`memory_footprint_warning` مع الحجمين والعتبتين، والتقرير بيرن (مش صامت) عشان تلحق تمسح قبل ما الريبو يتضخم.

## 11. ملاحظات V4.46 (توقيت الصوت البديل، كاش الحصة، تأخير التأجيل، تدوير السجل)

### 11.1 توقيت الكاريوكي (V4.63: مسار الصوت البديل اتشال)
- التوقيت بييجي من `WordBoundary` بتاع `edge-tts` (`subtitle_timing_source=word_boundary`). محرك قياس
  `ffmpeg silencedetect` اللي كان مكتوب للصوت البديل اتشال مع السلسلة نفسها — مفيش مزوّد صوت تاني.

### 11.2 كاش فحص حصة إنستجرام (بند 2)
- نتيجة الفحص الناجحة (بدون تأجيل) بتتخزن في `memory/ig_quota_cache.json` لمدة `IG_QUOTA_CACHE_TTL_SEC`
  (افتراضي 90 ثانية، بين 60 و120). حزمتين في نفس الدورة = نداء Graph واحد.
- الكاش بينتهي بالتوقيت؛ ونتيجة التأجيل أو أي فشل في الفحص ممنوع تتخزن. لإلغاء الكاش فوراً: امسح الملف.

### 11.3 تأخير إعادة المحاولة بعد تأجيل إنستجرام (بند 3)
- التأخير بقى محسوب من `estimated_time_to_regain_access` ثم `quota_duration` الراجعين من نداء الحدود، محصور بين
  `IG_QUOTA_DEFER_DELAY_MIN_SEC` (5 دقايق) و`IG_QUOTA_DEFER_DELAY_MAX_SEC` (6 ساعات). لو الاتنين مش موجودين
  بيرجع لـ`IG_QUOTA_DEFER_DELAY_SEC` (30 دقيقة). التأخير بيتسجل في `retry_queue.json` وفي الحزمة
  (`ig_quota_defer_retry_delay_sec` / `..._source`) وفي قيد `publish_deferred_ig_quota`.

### 11.4 تدوير audit_log (بند 4)
- `memory/audit_log.json` بيفضل مسقوف بعدد (`AUDIT_LOG_MAX_ENTRIES`=500) وبحجم (`AUDIT_LOG_MAX_BYTES`=512KB).
- عند التجاوز بيتنقل الفايض المهم (نشر، فشل، قرارات، تأجيل، حصة، نسخ احتياطي/استرجاع، إيقاف/استئناف، تنبيهات)
  لأرشيف مضغوط `memory/audit_log_archive.jsonl.gz`، وغير المهم بيتقصّ بعدّاد في قيد `audit_log_rotated`.
- الأرشيف نفسه مسقوف بـ`AUDIT_LOG_ARCHIVE_MAX_ENTRIES` (20000). للقراءة: `load_audit_archive_entries()`.
- القراء الحاليون (`load_audit_log_entries` و`get_recent_reel_attempts`) زي ما هما على الملف الحالي.

### 11.5 فشل فحص الحصة (بند 5)
- فشل نداء الفحص بيتسجل قيد `ig_quota_check_failed` مرة كل `IG_QUOTA_FAIL_AUDIT_INTERVAL_SEC` (ساعة افتراضياً)
  بدل `log_warning` بس، والنشر بيكمل عادي. الفترة محفوظة في نفس ملف `ig_quota_cache.json`.

### 11.6 voice_provider في كل مسار ريل (بند 6)
- أي حزمة أو تقرير ريل فيه `voice_provider`، وبافتراض «edge-tts» لو meta مالهاش مزوّد
  (`voice_provider_or_default`). بيغطي video_studio ومساري main: التجهيز العادي واستكمال الريل المنتظر للصوت.
- V4.63 (بند ٢): `voice_provider` بقى دايماً `edge-tts:<voice>` — مفيش أي قيمة تانية ممكنة.

## 12. ملاحظات V4.47 (مصدر توقيت الترجمة في المعاينة، الأرشيف في التقارير، إضافة الأرشيف)

### 12.1 سطر مصدر التوقيت في رسالة معاينة الريلز (بند 1)
- كل مشهد في `scene_report` فيه `subtitle_timing_source`: `word_boundary` (edge-tts)، `silencedetect`
  (قياس فعلي لصوت المزوّد البديل)، أو `char_estimate` (تقدير بالحروف).
- رسالة المعاينة على تليجرام فيها سطر واحد قصير من `build_subtitle_timing_note(meta)` في `core/telegram_ui.py`:
  «🧭 التوقيت: مقاس 7/8 مشاهد (1 تقديري)» أو «🧭 التوقيت: تقديري بالحروف (8 مشاهد)».
- السطر **مايظهرش خالص** لو كل المشاهد `word_boundary` (الحالة العادية)، ومابيوصلش للكابشن المنشور —
  هو سطر تشخيصي للمالك بس.

### 12.2 الأرشيف في تقرير الصحة/التقرير اليومي (بند 3)
- `check_system_health` بيضيف سطر: «🗄️ أرشيف السجل: 1234 قيد | 210.5KB» (أو «فاضي (لسه مفيش تدوير)»).
- العدد من فهرس `memory/audit_log_archive.jsonl.gz.index.json` لو حجمه مطابق للملف؛ غير كده قراءة كاملة مرة
  واحدة وكتابة الفهرس. السطر معلوماتي ومابيرفعش `has_warning`.

### 12.3 كتابة الأرشيف: إضافة بدل إعادة كتابة (بند 4)
- لو عدد قيود الأرشيف >= `AUDIT_LOG_ARCHIVE_APPEND_MIN_ENTRIES` (1000) أو حجمه المضغوط >=
  `AUDIT_LOG_ARCHIVE_APPEND_MIN_BYTES` (256KB)، القيود الجديدة بتتكتب **كعضو gzip جديد في آخر الملف**
  (append) بدل قراءة الأرشيف كله وإعادة كتابته.
- الصيغة زي ما هي gzip JSONL: كل عضو فيه سطور JSON، و`gzip.open(..., "rt")` بيقرا كل الأعضاء بالترتيب،
  فـ`load_audit_archive_entries` و`get_recent_reel_attempts` و`_read_audit_archive_entries` مابيتغيروش.
- الإضافة مشروطة بفهرس مطابق لحجم الملف (حماية من تعديل خارجي/تلف): لو الفهرس مش مطابق بيرجع للمسار الكامل
  الذرّي. القص عند تجاوز `AUDIT_LOG_ARCHIVE_MAX_ENTRIES` لسه إعادة كتابة كاملة (نادر: مرة كل دورة تدوير).
- الفهرس ملف صغير `memory/audit_log_archive.jsonl.gz.index.json` (عدد القيود + الحجم + وقت التحديث) بيتكتب
  في نفس مجلد الذاكرة وبيتمرّر مع `git add -A memory/`.

### 12.4 محاولات الريلز بعد التدوير (بند 2)
- `get_recent_reel_attempts(limit)` بياخد من `audit_log.json`، ولو أقل من `limit` بيكمّل من الأرشيف المضغوط
  (قيود `reel_attempt` المهمة بتتنقل للأرشيف وقت التدوير) — فقرارات إعادة المحاولة ماتضيعش بعد التدوير.

## 13. ملاحظات V4.48 (المكتبات، بايثون، Graph API، الموديلات)

### 13.1 مصفوفة الاعتماديات (`requirements.txt`)
كل إصدار اتفحص لايف على PyPI واتثبت بـ`==`، وكل ترقية عدّت السويت كاملة قبل التسليم:

| المكتبة | V4.47 | V4.48 | سبب الترقية |
| :--- | :--- | :--- | :--- |
| requests | 2.32.3 | `requests==2.34.2` | آخر إصدار مستقر (مايو 2026)، إصلاحات أمان/شبكة بلا تغيير واجهة |
| edge-tts | 7.3.1 | `edge-tts==7.4.2` | آخر إصدار مستقر (نوفمبر 2026)؛ الأصوات الأربعة اتأكدت لايف واتولد صوت فعلي |
| Pillow | 10.4.0 | `Pillow==13.0.0` | آخر إصدار مستقر (أكتوبر 2026)؛ السويت بتغطي الرسم/الـJPEG/النص العربي كله |
| numpy | 1.26.4 | `numpy==2.5.5` | آخر إصدار مستقر (نوفمبر 2026)؛ كود الصوت والمتجهات عدّى على numpy 2 بلا تعديل |
| arabic-reshaper | 3.0.0 | `arabic-reshaper==3.1.0` | آخر إصدار مستقر (نوفمبر 2026)؛ نفس واجهة `reshape` |
| python-bidi | 0.4.2 | `python-bidi==0.6.12` | آخر إصدار مستقر (أكتوبر 2026)؛ `bidi.algorithm.get_display` لسه شغالة (اتأكدت بتشغيل فعلي) |
| PyYAML | 6.0.2 | `PyYAML==6.0.5` | آخر إصدار مستقر (ديسمبر 2026)؛ بتستخدمها السويت لقراءة الـworkflow YAML |
| urllib3 | (ضمني من requests) | `urllib3==2.8.1` | بيتستورد مباشرة في `core/config.py`، فبقى مثبت صريح بدل ما يعتمد على requests |

- `requirements.txt` بقى محتاج **Python ≥3.12** (شرط `numpy==2.5.5`)، وده مطابق لـ`python-version` في الـworkflow.
- PyYAML مش بتتستورد في كود الإنتاج؛ بتستخدمها `tests/test_suite.py` لفحص الـworkflow YAML، فوجودها في
  `requirements.txt` مقصود (تشغيل السويت في CI بعد `pip install -r requirements.txt`).
- أي ترقية جديدة لازم تعدّي `python3 tests/test_suite.py` في الوضعين (بمفتاح `IDEM_ALLOW_UNCONFIGURED` وبدونه)
  قبل ما تتثبت؛ ولو كسرت أي اختبار بترجع للإصدار القديم والسبب يتكتب في `DECISION_LOG.md`.

### 13.2 نسخة بايثون
- الـworkflow بيستخدم `python-version: "3.12"` (setup-python) وده **مدعوم رسمياً** (مرحلة security، نهاية الدعم
  أكتوبر 2028 حسب جدول Python الرسمي)، وكافي لشروط كل الحزم المثبتة. مفيش ترقية مطلوبة دلوقتي.
- لو حبيت تنتقل لاحقاً: 3.14 هي أحدث نسخة في مرحلة bugfix، وأي انتقال لازم معاه تشغيل السويت كاملة على النسخة
  الجديدة قبل الدمج.

### 13.3 نسخة Graph API (`GRAPH_API_VERSION`)
- الثابت في `core/config.py` على `v27.0` = أحدث نسخة مدعومة (صدرت 4 نوفمبر 2026، ولسه مفيش تاريخ إيقاف).
- كل نداءات ميتا (فيسبوك/إنستجرام/`debug_token`/`content_publishing_limit`) بتقرا الثابت ده؛ مفيش نسخة مكتوبة
  بإيد في أي ملف — واختبار 127 بيفشل لو ظهرت أي نسخة يدوية.
- للمرجع: v20.0 انتهت 24 سبتمبر 2026، v21.0 بتتقفل 21 يناير 2027، v22.0 في مايو 2027 — الترقية القادمة تبقى
  قبل إيقاف `v27.0` (ميعاده لسه مش معلن).

### 13.4 الموديلات ونقاط النهاية
- Groq: `openai/gpt-oss-120b` ثم `openai/gpt-oss-20b` (موديلات إنتاج على GroqCloud).
- Gemini: `gemini-3.5-flash-lite` ثم `gemini-3.8-flash` للنص، و`gemini-3.8-flash-tts` ثم
  `gemini-3.8-flash-lite-tts` للصوت، و`gemini-embedding-001` للمتجهات (متغيرش عشان المتجهات المحفوظة تفضل صالحة).
- OpenRouter (مجاني): `prime-intellect/intellect-4:free` ثم `particle-ai/particle-1:free` ثم `openrouter/free`.
- نقاط النهاية: `api.groq.com/openai/v1/chat/completions`، `openrouter.ai/api/v1/chat/completions`،
  `generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`، وPollinations
  (`text.pollinations.ai/openai` و`gen.pollinations.ai/v1/chat/completions`) — كلها اتفحصت لايف 18 ديسمبر 2026.

## 14. V4.50 — إصلاحات أول تشغيل حي (19 ديسمبر 2026)

- **وقفة الصوت:** المرجع الموحّد للكلام بين المشاهد (`plan_shared_speech_reference`) + قص الفجوة المزروعة بالصمت
  المتبقي (`assemble_continuous_reel_audio`) => الفجوة الفعلية بين الجمل **120ms** (سماحية 6ms)، وبوابة الجودة
  (`QA_MAX_INTERNAL_PAUSE_MS = 130`) زي ما هي. عدّلت `rel_silence_db` لكل مشهد بيتسجل في تقرير البناء
  (`scene_report[].trim_rel_silence_db`) و`shared_speech_ref_db`/`boundary_adjustments` في إحصاءات الصوت.
- **سطوع الميديا:** `probe_media_brightness` في `core/media_studio.py` بيفحص أقل سطوع إطار قبل الرندر
  (8 عيّنات/ثانية + نفس فلتر الرندر)؛ الكليب الأقل من `MEDIA_MIN_CLIP_BRIGHTNESS = 16.0` بيترفض ويتبدل.
  لو `ffmpeg` مش متاح الفحص بيرجع `None` والكليب بيكمل (بيتسجل `brightness_probe: null`).
- **تنبيهات الاختبار:** `HEKAYAX_ALERT_TEST_MODE=1` => كل التنبيهات لسجل JSONL محلي
  (`HEKAYAX_ALERT_TEST_LOG`، الافتراضي `/tmp/hekayax_alert_test_log.jsonl`) بدل تليجرام. خطوة
  «Run Unit Tests» في الوركفلو بتفعّله، و`test_suite.py` بيفعّله لنفسه.
- **زرار البانل:** «📊 تقرير حصاد الشهر» → `menu:harvest` → `repository_dispatch: monthly_harvest` →
  `python main.py --mode monthly_harvest` (تقرير فوري، ومش بيعلّم دورة الشهر كمكتملة لو مش مستحقة).
- **توزيع الميديا:** مفتاح واحد فقط => 100% منه. رسالة الصحة بتقول «اختياري — التوزيع 100% Pixabay» لما Pexels ناقص.
- **الوركفلو:** `smoke_test_job` بينزّل `ffmpeg`، والاختبارات في خطوة منفصلة بلا `IDEM_URL`، والـpreflight+smoke في خطوة
  بـ`IDEM_URL`/`IDEM_TOKEN`.
- **الاختبارات:** `python tests/test_suite.py` (وضع السكربت) و`python -m pytest tests/test_suite.py` (وضع pytest)
  و`python scripts/stress_harness_v450.py --cycles 1000`.

## 15. V4.51 — إصلاح التشكيل التلقائي + رسالة نجاح الـpreflight (19 ديسمبر 2026)

- **إصلاح التشكيل قبل الرفض:** قبل كده أي مشهد بنسبة تشكيل أقل من 0.48 كان بيترمي فوراً
  (`ValueError` من `prepare_narration_for_tts`) والحزمة تتلغي بلا محاولة إصلاح. دلوقتي
  `brain.repair_tts_diacritization` بيبعت النص لوحده للنموذج بطلب تشكيل كامل، والقبول مشروط بـ:
  النسبة ≥ 0.48 **و** إن النص من غير التشكيل مطابق للأصل. 3 محاولات لكل مشهد، والإصلاح بيشتغل على
  **كل** المشاهد، والحزمة بتترفض بس لو كل المحاولات فشلت (رسالة فيها أرقام المشاهد المتأثرة).
  الحارس `brain.apply_tts_diacritics_guard` بيتنادى في `_generate_reel_script` (بعد حقن الخطاف
  والسؤال التفاعلي) وكمان في `video_studio.build_editorial_reel` قبل الرندر (شبكة أمان للحزم القديمة).
  السبب الجذري في التشغيل الحي: مشهد الخطاف المحقون كان بيتحط في `narration` بس من غير `narration_tts`،
  فكان بيوصل للنطق بنسبة 0.00. دلوقتي الحقن بيكتب في الحقلين، والسؤال التفاعلي كذلك.
- **رسالة نجاح:** `python3 scripts/ci_helpers.py alert_success <job> [detail]` + خطوة
  «Alert Telegram on Success» (`if: success()`) بعد «Preflight & Live Smoke Test». الرسالة فيها اسم
  الفحص و«عدّى» ووقت التشغيل بتوقيت القاهرة، وتحترم `HEKAYAX_ALERT_TEST_MODE` (سجل محلي في وضع الاختبار).
- **الاختبارات:** `python tests/test_suite.py` (130 سويت) و`python -m pytest tests/test_suite.py`
  و`python scripts/stress_harness_v451.py --cycles 1000 --audio-cycles 200`.

## 16. V4.52 — تحقق حرفي من الاقتباس + حارس الحروف الغريبة (19 ديسمبر 2026)

- **تحقق الاقتباس (بند 1):** `core/quote_guard.py` بيستخرج أي اقتباس حرفي من الحزمة (بين « » أو “” أو ""،
  أو حقل `quote` منسوب لمصدر) ويقارنه **حرفياً** بمستند بيتجاب في نفس اللحظة:
  رابط `source_url` اللي الموديل بيرجّعه، أو صفحة الحكمة على `albalagha.org` لما المصدر نهج البلاغة،
  أو مقال ويكيبيديا بعنوان المصدر. المطابقة بتتسامح في التشكيل وعلامات الترقيم بس (`quote_match_key`)،
  وأي فرق في الكلمات = رفض. وعنوان المصدر لازم يكون موجود فعلاً في ويكيبيديا/OpenLibrary/Crossref
  (`verify_source_title`)؛ الجزء اللي بعد الشرطة لو موضع/رقم (زي «الحكمة 10») مش بيتحسب اسم مؤلف.
- **النتيجة عند الفشل:** إعادة توليد واحدة بنص غير مقتبس (`source_reference = "صياغة أصلية — حكاية وفكرة"`،
  بلا علامات تنصيص وبلا نسبة)، ولو فشلت برضه الحزمة بتفشل برسالة واضحة. الشبكة واقعة = رفض (fail-closed).
  نتيجة التحقق بتتسجل في الحزمة (`quote_verification`) وفي تقرير البناء وبتظهر في رسالة تقرير المصدر:
  المصدر | الرابط | مطابقة حرفية نعم/لا.
- **حارس الحروف الغريبة (بند 2):** `core/text_integrity.py` بيفحص الكابشن والشرائح والنصوص المنطوقة قبل النشر.
  أي حرف خارج النطاقات المتوقعة (عربي/لاتيني/أرقام/ترقيم/رموز مسموحة) بيترصد؛ الحروف شبه العربية
  (العبرية زي س/ד، والفارسية/الأردية زي ک/پ) بتتصحح للبديل العربي المنطقي، وغير القابل للتصحيح
  بيرفض الحزمة برسالة فيها الكلمة وموضع الحرف. البوابتان بيتنادوا في `brain.generate_content`
  (مع إعادة محاولة) وفي `main._enforce_generation_guards` قبل الرندر/النشر وفي مسار استكمال الريل المحفوظ.
- **مفاتيح اختيارية:** `QUOTE_VERIFICATION_ENABLED` (افتراضي `true`؛ لو `false` الاقتباس بيترفض — fail-closed)
  و`QUOTE_VERIFICATION_TIMEOUT_SEC` (افتراضي 12 ثانية، من 3 لـ30).
- **الاختبارات:** `python tests/test_suite.py` (133 سويت) و`python -m pytest tests/test_suite.py`
  و`python scripts/stress_harness_v452.py --cycles 1000 --audio-cycles 200`.

## 17. V4.52 (بند 3) — فحص الكلمات العربية المشوّهة (20 ديسمبر 2026)

- **العيب اللي دفع للبند:** كابشن اتولد 20 ديسمبر 8:02 ص فيه «لو حاول **أحدهق** إحراجك علناً» بدل «أحد». كل حروفه
  عربية، فحارس الحروف (`core/text_integrity.py`) مش بيمسكه — المشكلة على مستوى **الكلمة** مش الحرف.
- **الملفات:** `core/word_integrity.py` (الفحص)، `assets/lexicon/ar_words.txt` (أعلى 150 ألف كلمة عربية بتكرارها)،
  `assets/lexicon/ar_allow.txt` (قايمة مسموحة يدوية)، `assets/lexicon/README.md` +
  `assets/lexicon/LICENSE_FrequencyWords.txt` (المصدر والترخيص)، `scripts/build_lexicon.py` (إعادة توليد القايمة)،
  والكاش المتعلَّم `memory/word_lexicon.json` (بيتكوميت مع `memory/` زي باقي الحالة).
- **الترتيب اللي بيتنفّذ (كل طبقة بتسجّل نتيجتها في تقرير الحزمة):**
  1. **تصحيح متعلَّم** من تشغيل سابق (`memory/word_lexicon.json`).
  2. **حكم لغوي** من نفس مزوّدي الـAI المجانيين الموجودين (Groq/Gemini/OpenRouter/Pollinations) — نداء واحد لكل
     حزمة لكل الكلمات المجهولة (سقف `WORD_INTEGRITY_MAX_LLM_WORDS`)، و«مشوّهة» مش بيتنفّذ غير بثقة `high`
     مع اقتراح كلمة عربية واحدة. «correct» بتتعلم كلمة معروفة، و«unsure» أو ثقة أقل = **ممنوع نلمس النص**.
  3. **تصحيح حتمي** (بديل لما الـLLM مش متاح/مش راجع الكلمة): كلمة 5 حروف أو أكتر، مش بادئة معروفة، آخر حرفين
     مش لاحقة ومش كلمة عربية بنفسهم ونهايتهم نادرة، والتسلسل الثلاثي مش موجود في أي كلمة معروفة، والكلمة من
     غيرهم شائعة جداً (ترتيب ≤ `WORD_INTEGRITY_AUTOFIX_MAX_RANK`). ده اللي بيحوّل «أحدهق» ← «أحد» أوفلاين.
  4. **غير قابل للتصحيح:** إعادة توليد واحدة للنص كله بملاحظات فيها الكلمة، وبعدها الحزمة بتفشل برسالة واضحة
     فيها الكلمة والموضع (مش تتنشر).
- **الكلام المحمي (ممنوع يترفض أو يتلمس):** أسماء الأعلام والكتب والأماكن، الكلمات النادرة، الكلمات المشكّلة
  (أي كلمة فيها تشكيل بتعدي من غير فحص)، والكلمات العامية المفهومة. السياسة: **الإيجابية الكاذبة أغلى من تفويت
  خطأ** — أي شك = النص بيعدي وبيتسجل «غير متحقق منه» في التقرير (fail-open)، مش رفض.
- **قياس الإيجابيات الكاذبة:** الفحص الحتمي اتقاس على 69,020 جملة عربية حقيقية (Tatoeba) → صفر تصحيح بعد
  تشديد الشروط (قبل التشديد كان فيه 3: «مناقض»، «أماجغ»، «اكنشف» — بقوا حالات انحدار في السويت 133).
- **مفاتيح اختيارية (GitHub Variables):** `WORD_INTEGRITY_ENABLED` (افتراضي `true`)،
  `WORD_INTEGRITY_LLM_ENABLED` (افتراضي `true` — لو `false` يبقى التصحيح الحتمي بس)،
  `WORD_INTEGRITY_TIMEOUT_SEC` (20ث)، `WORD_INTEGRITY_MAX_LLM_WORDS` (40)، `WORD_INTEGRITY_MAX_CORRECTIONS` (8 —
  أكتر من كده = النص كله محتاج إعادة توليد)، `WORD_INTEGRITY_AUTOFIX_MAX_RANK` (300)،
  `WORD_INTEGRITY_TAIL_MAX_SHARE` (0.001)، `WORD_INTEGRITY_LEARNED_MAX` (4000 كلمة متعلَّمة).
- **لو حصل تصحيح غلط:** التصحيح بيظهر في رسالة المعاينة نفسها (النص المصحح) وفي `word_integrity` جوه تقرير
  الحزمة و`audit_log`. علاج سريع: ضيف الكلمة الصح في `assets/lexicon/ar_allow.txt`، أو امسح التصحيح من
  `memory/word_lexicon.json` (`corrections`)، أو ارفع `WORD_INTEGRITY_AUTOFIX_MAX_RANK` لصفر عملياً بقيمة صغيرة.
- **إعادة توليد القايمة (نادراً، وقت التطوير بس):** `python scripts/build_lexicon.py --top 150000` (بيحتاج إنترنت
  وقت التوليد فقط؛ التشغيل والـActions بيقروا الملف المحلي).
- **الاختبارات:** `python tests/test_suite.py` (133 سويت) و`python -m pytest tests/test_suite.py`
  و`python scripts/stress_harness_v452.py --cycles 1000 --audio-cycles 200` (فيه 1000 دورة فحص كلمات:
  3000 تصحيح + 1000 رفض + 1000 نص سليم من غير أي تصحيح).

## 18. V4.53 — أولوية التصحيح الحتمي + منع أي نداء LLM في وضع الأوفلاين (20 ديسمبر 2026)

- **العيب اللي دفع للبند:** فشل step «Run Unit Tests» على GitHub Actions في V4.52 (المفاتيح الحقيقية موجودة هناك):
  (أ) الموديل الحقيقي رجّع «أحدهم» لكلمة «أحدهق» فاتنفّذ تصحيح الموديل بدل التصحيح الحتمي «أحد» (اختبار 133 سقط)،
  (ب) اختبارا 25 و31 بيفحصوا إن مسار الأوفلاين/local_test بيعمل صفر نداءات شبكة، وسقطوا لأن `word_integrity`
  كان بيعمل نداء LLM جوه الوضع ده لما المفاتيح موجودة.
- **الترتيب الجديد في `core/word_integrity.py`:** (1) التصحيح الحتمي أولاً وبأولوية مطلقة — الكلمة اللي الحتمي
  لقى لها تصحيحاً واثقاً **ما بتتبعتش للموديل خالص** والموديل ما ينفعش يغيّرها، وأي تصحيح متعلَّم قديم من الموديل
  لنفس الكلمة بيتصحح للحتمي؛ (2) التصحيح المتعلَّم للكلمات اللي الحتمي مالقهاش حل؛ (3) الحكم اللغوي للباقي بس.
- **وضع الأوفلاين (`core/config.py`):** `OFFLINE_MODE` / `offline_mode()` / `set_offline_mode()` /
  `offline_mode_ctx()`. بيترصد من: `HEKAYAX_OFFLINE=1` (بيتحط في وظيفة `local_test` في الوركفلو)،
  `--offline` أو `--mode local_test` في `main.py`، وكل تشغيل معزول في `run_generate_one`
  (الاستثناء الصريح الوحيد `--online`). في الوضع ده: `brain.generate_json_from_llm` بيرفض بلا أي شبكة،
  `word_integrity` بيرجّع حالة `offline`، و`memory.compute_idea_embedding` بيرجّع `None`.
- **عزل الاختبارات:** `tests/test_suite.py` بيقفل مفاتيح المزوّدين لكل السويت عند الاستيراد (نفس النتيجة مع أو
  بدون مفاتيح في البيئة)، والاختبارات اللي بتختبر وجود المزوّدين أو الأوفلاين بتفتح/تقفل المفاتيح صراحةً.
- **الاختبارات:** 134 (أولوية الحتمي والموديل مااتسألش)، 135 (أوفلاين مع مفاتيح = صفر نداءات + دخول/رجوع الوضع).
  **الهارنس:** `python scripts/stress_harness_v453.py --cycles 1000 --audio-cycles 200`.

## 19. V4.54 — قواعد الدقة في البرومبت، الاسم «حكاية X»، helium الأول، والفحص اللغوي (20 ديسمبر 2026)

- **قواعد الدقة (`core/brain.py` → `ACCURACY_RULES_AR`):** الإحداشر (15 ديسمبر) + الستة المؤكدة (20 ديسمبر)
  مكتوبين نصاً جوه `_deep_writing_constitution` اللي بيتبعت في كل صيغ التوليد الخمسة (ريل/كاروسيل/بطاقة/صورة/منشور).
  لو عايز تعدّل قاعدة: عدّلها في `ACCURACY_RULES_AR` بس (الاختبار 136 بيقارن نص البرومبت المرسل فعلاً بالـ17 قاعدة).
- **توافق قواعد الدقة مع بوابة المصدر:** الادعاء العلمي/الرقم/التاريخ بلا مصدر بيتكتب ملاحظة أو سؤال +
  `source_reference = «صياغة أصلية — حكاية X»`، وبوابة المصدر بتعامله `editorial_internal` (مش فشل للحزمة).
  المصدر المخترع/العام («كتاب غير معروف»، «قصة معروفة») لسه بيترفض في `validate_grounded_source`.
- **الاسم:** `BRAND_NAME_AR = «حكاية X»` و`BRAND_SIGNATURE = «HekayaX  |  حكاية X»`. التوقيع بيتكتب فعلاً أسفل
  البطاقات والشرائح من `design_studio._draw_header_and_footer`، و`HekayaX` الإنجليزي زي ما هو، وملفات اللوجو
  (`logo.png`/`assets/fonts/*`) ما اتلمستش.
- **الموديلات (`core/config.py`):** `GEMINI_TEXT_MODELS = ["gemini-helium", "gemini-3.8-flash", "gemini-3.5-flash-lite"]`
  — الكود بيجرب اللي بعده عند 400/403/404/429 أو خطأ JSON. `GEMINI_MODEL` فضل override (لو اتحط باسم موديل بيتجرب
  الأول)، وافتراضيه بقى `auto` في `config.py` و`.env.example` ووظائف الوركفلو. **ملاحظة تشغيل:** helium فيه مستويات
  تفكير وبيستهلك توكنز/وقت أكتر؛ سقف النداء الواحد `LLM_PER_CALL_TIMEOUT_SEC = 40` ثانية والميزانية الكلية 180 ثانية،
  فلو helium اتأخر الكود بينتقل لـ3.8-flash تلقائياً.
- **الفحص اللغوي (`core/grammar_guard.py`):** بيشتغل في بوابة `main._enforce_generation_guards` (قبل الرندر) وفي
  `brain.generate_content`. الترتيب: حتمي أولاً (همزة القطع/المطابقة/الإملاء)، وبعده حكم لغوي من نفس مزوّدي الـLLM
  المجانيين بيتطبق بس بثقة high ونفس عدد الكلمات ومسافة تعديل ≤ حرفين. **ما بيرفضش أي حزمة** — «مش متأكد» = النص
  بيفضل زي ما هو وبيتسجل «غير متحقق منه». التقرير: `grammar_guard` جوه `memory/last_build_report.json`
  (`before`/`after`/`position`/`reason`/`method` لكل تصحيح) + سطر `grammar_guard_line`.
- **مفاتيح التحكم:** `GRAMMAR_GUARD_ENABLED` (افتراضي true)، `GRAMMAR_GUARD_LLM_ENABLED` (true)،
  `GRAMMAR_GUARD_TIMEOUT_SEC=20`، `GRAMMAR_GUARD_MAX_LLM_CHARS=2500`، `GRAMMAR_GUARD_MAX_CORRECTIONS=12`
  (تجاوزها = `needs_review` في التقرير، مش رفض). في وضع الأوفلاين/الاختبار المحلي: صفر نداء شبكة، والحتمي شغال.
- **لو حصل تصحيح غلط:** الحقول المحمية هي النص المشكّل، وأي نص بين « »، و`source_reference`/`source_attribution`/
  `source_url`. لو لسه فيه تصحيح مزعج: قفل `GRAMMAR_GUARD_ENABLED` مؤقتاً أو عدّل القايمة المحددة في
  `core/grammar_guard.py` (`_HAMZA_WORDS`/`_SPELLING_MAP`/`_PLURAL_NOUNS`/`_ADJ_LEMMAS`).
- **الاختبارات:** `python3 tests/test_suite.py` (136 سويت) و`python3 -m pytest tests/test_suite.py`،
  والهارنس `python3 scripts/stress_harness_v454.py --cycles 1000 --audio-cycles 200`.

## 9. V4.55 — المراجعة في مرورين، الزرارين، المدة، رسالة كل حزمة، عزل الحزم، وبوابة المصدر

### 9.1 المراجعة في مرورين (`core/text_review.py`)
- **المرور الحتمي** (`deterministic_review`): حروف غريبة/شبه عربية، همزات القطع والوصل، أخطاء إملائية قاطعة، كلمات عربية مشوّهة (التصحيح الحتمي ثم المتعلَّم)، ومطابقة الصفة والموصف. **بلا أي شبكة** وبيشتغل أوفلاين، وبيرفع `TextIntegrityError` للحرف غير القابل للتصحيح (نفس سلوك V4.52).
- **المراجعة التحريرية** (`editorial_review`): **نداء LLM واحد** لكل حزمة (نفس نداء `word_integrity._llm_adjudicate` بعد توسيعه) بيمشي على قواعد الدقة الـ17 وبيرجع `issues` منظمة: `type` (grammar/accuracy/unsupported_claim/other) + `field` + `text` + `suggestion` + `confidence` + `reason`، مع أحكام الكلمات المجهولة.
- **السياسة:** أي شك = النص يعدي ويتسجل «غير متحقق منه». الرفض باقي للحالتين المؤكدتين بس (حرف غريب غير قابل للتصحيح، وكلمة مؤكدة مشوّهة بلا تصحيح واضح بعد إعادة توليد واحدة).
- التقارير القديمة `text_integrity`/`word_integrity`/`grammar_guard` لسه بتتكتب بشكلها، والتقرير الموحّد `text_review` بيتسجل في الحزمة وتقرير البناء (`text_review_line`).

### 9.2 الزرارين في تليجرام
- «🗑️ ارفض الفكرة» = الرفض القديم: `reject:` → `reject_package` → `reject_and_delete_package` (الفكرة `rejected` ورقم الحلقة يرجع).
- «🔁 أعد صياغة نفس الفكرة» = `rephrase:` → `rephrase_package` → `python main.py --mode rephrase --pkg-id X --defer-buttons`: الحزمة تتشال، الفكرة `pending_review` (حية)، رقم الحلقة يرجع، وتوليد جديد بنفس الفكرة بزاوية مختلفة مع إعفاء من التكرار ضد الأصل بس. لو الأصل اتنشر: العملية تترفض برسالة.
- اللوج: `audit_log` فيه `rephrase_same_idea` و`rephrase_same_idea_allowed`.

### 9.3 المدة بره 44.5–60.5
- V4.63 (بند ٩): مسار السرعة/القص القديم اتشال بالكامل (`plan_duration_retry` و`plan_extension` و`fine_speed_for` مش موجودين). العلاج الوحيد لأي مدة بره 44.5–60.5 هو **إعادة توليد النص فعلياً** (`brain.regenerate_reel_script_for_duration`) بعدد محاولات محدود، وبعدها فشل حزمة برسالة فيها المدة وسببها.
- أي فشل تاني (صوت/بوابة) بيفشل فوراً زي الأول.
- الحلقة صفر: نفس النطاق بالظبط، مفيش استثناء.

### 9.4 رسالة نهائية لكل حزمة
- `memory/package_lifecycle.json`: `started` → (`preview_sent` | `published` | `pending_voice` | `failed` | `skipped` | `died_alerted`).
- `finish_package(..., notify_failure=True)` بيبعت رسالة فشل واحدة (pkg + نوع + سبب + «باقي الحزم بتكمّل») وبيتعلّم `alerted_at` فما تتكررش.
- `python main.py --mode sweep_dead_packages` بيلاقي أي حزمة `started` وبيبعت تنبيه واحد عنها ويعلّمها `died_alerted`. الوركفلو بيناديها في خطوة «Sweep Dead Packages» بـ`if: always()` جوه `generate_job`.

### 9.5 عزل الحزم
- `_RUN_BATCH_STATS` (attempted/succeeded/failed/skipped). `_raise_if_unexpected_package_exceptions` بيطبع `GENERATE_PARTIAL_FAILURES_ISOLATED` ويكمّل بنجاح لو فيه حزمة نجحت، وبيرفع `SystemExit(3)` بس لما كل الحزم تفشل.

### 9.6 بوابة المصدر (`core/source_grounding.py`)
- كشف الادعاء الواقعي: رقم مُدّعى (نسبة/سنة/كمية بوحدة/مقارنة)، تاريخ، مؤشر علمي بعبارة («ثبت أن»، «الدراسات تشير»، «العلم يقول»، «وفقاً لـ»)، نسبة لجهة بصيغة «قال فلان إن»، أو نتيجة سببية (يرفع/تخفض/يجعل/يسبب…). النصيحة والتأمل والأمثال والأسئلة والتعريفات («ليس X بل Y») مستثناة.
- الجلب: ويكيبيديا ar/en (`list=search` + `prop=extracts`) + OpenLibrary للكتب + Crossref للدراسات. أي مستند نصه أقل من 200 حرف أو رابطه مش http بيترفض (ممنوع المصدر الوهمي).
- التحقق: تغطية كلمات الادعاء الأساسية في نص المصدر >= 0.60 وعلى الأقل كلمتين + مطابقة الأرقام لو الادعاء فيه رقم.
- النتيجة: `verified` → `source_reference` + `source_url` + سطر «📚 المصدر:» في الكابشن؛ `unsupported` → إعادة صياغة تأملية واحدة في `brain.generate_content`، ولو لسه بيدّعي حقيقة → `source_verified=False` + `review_required:unsupported_factual_claim` + توقف للنشر التلقائي للمراجعة اليدوية.
- وضع الأوفلاين/الاختبار المحلي ومسودة `local_test_fixture`: صفر نداءات.
- القياس: `python scripts/false_positive_audit_v455.py` (103 نص حقيقي → 0 إيجابية كاذبة، 20/20 ادعاء متكشف).

### 9.7 التشغيل والاختبار
- `python3 tests/test_suite.py` (142 سويت) و`python3 -m pytest tests/test_suite.py` (142) ومرة بمفاتيح وهمية (`GEMINI_API_KEY=dummy` …) — كلها لازم تعدي قبل أي تسليم.
- `python3 scripts/stress_harness_v455.py --cycles 1000`.
- أسرار جديدة: مفيش. متغيرات اختيارية: `SOURCE_GROUNDING_ENABLED` (افتراضي true)، `SOURCE_GROUNDING_MIN_SUPPORT` (افتراضي 0.60).

## 10. V4.56 — تحقق فيسبوك من `/posts` فقط، وتوافق فيديو إنستجرام قبل الرفع

**(بند 1) فيسبوك: `/video_reels` للكتابة فقط.**
- `_verify_recent_duplicate_on_platform` لفيسبوك بيعمل **نداء واحد** على `/{page-id}/posts?fields=id,message,created_time,status_type,attachments{media_type,subattachments}&limit=50`،
  والريلز بتتكشف من `attachments[0].media_type == "video"` أو `status_type == "added_video"`. الحماية الأساسية تفضل `IdemDO` + ليدجر القناة.
- سبب العطل الحقيقي (تشغيل حي 20/12): قراءة `/{page-id}/video_reels` ترجع `400` دايماً (الرابط للكتابة فقط)، والكود كان يحوّلها
  لرسالة «تعذر التحقق من ريلز فيسبوك (/video_reels HTTP 400 — صلاحية ناقصة أو مرفوضة)» ثم `unverified` فيقفل النشر،
  والمستخدم يشوفها كأنها مشكلة توكن. اتشالت القراءة بالكامل.
- تصنيف الأخطاء: `400` = `payload_invalid` (بلا إيقاف نظام) / `401|403` = `auth_permanent` / `429|5xx` = `transient`.

**(بند 2) إنستجرام: توافق الفيديو قبل الرفع + إعادة بحاوية جديدة.**
- `probe_video_for_ig(path)` بيقرأ بـ`ffprobe`: كوديك/بروفايل/`pix_fmt`/fps/مدة/حجم/كوديك الصوت.
- `ig_video_compat_issues` / `ig_video_fatal_issues`: المدة المسموحة **3–90 ثانية** والحجم حتى 1000MB (مواصفات ميتا للريلز) — دي مش قابلة للإصلاح بالترميز فبتوقف قبل إنشاء أي حاوية برسالة واضحة.
- `ensure_ig_compatible_video`: لو الكوديك مش H.264 أو `pix_fmt` مش `yuv420p` أو مفيش صوت AAC → ترميز محلي فعلي
  (`libx264 main level 4.0`, `yuv420p`, `crf 20`, `24fps`, `-g 48 -keyint_min 48 -sc_threshold 0` = closed GOP ثانيتين, `aac 128k/48k/stereo`,
  `+faststart`)، ولو مفيش مسار صوت بيضيف صمت AAC (`anullsrc`) لأن ميتا بترفض ريل بلا صوت في حالات كتير. الناتج بيتسجل في `audit_log` (`ig_upload_normalized`).
- `publish_ig_reel`: الرفع الثنائي بقى **محاولة واحدة لكل حاوية** (ممنوع إعادة `offset: 0` على نفس الحاوية). لو رجع
  `debug_info.type == "ProcessingFailedError"` بتتعمل محاولة تانية بـ**حاوية جديدة من غير `cover_url`/`thumb_offset`** (عزل المتغيّر)،
  وبعدها الفشل برسالة فيها `type`/`message`/`user_msg`/`fbtrace_id` + حجم المرفوع + سبب التوافق + **مصدر الماستر**.
- `_ig_error_details` بيستخرج `debug_info`/`error`/`fbtrace_id` من رد ميتا (المثال الرسمي لميتا بيحط الخطأ الحقيقي جوه
  `debug_info.message` كـ JSON داخلي — الكود القديم كان بيرمي المعلومة دي).
- لو النشر بيستخدم **معاينة تليجرام المضغوطة** (مفيش ماستر محلي ولا Google Drive) بيتسجل تحذير `reel_publish_using_telegram_preview`
  وبيظهر «مصدر الماستر» في رسالة أي فشل — ده كان بيخلي التشخيص أعمى.
- بديل لسه محتاج قرار المالك: رفع الفيديو بـ`video_url` (رابط عام) بدل الرفع الثنائي — محتاج هوستنج عام (GDrive/CDN/S3) ومش موجود دلوقتي.

## 11. V4.57 — توكن الصفحة من توكن المستخدم (إصلاح #200 على فيسبوك/إنستجرام)

**العَرَض الحقيقي (تشغيل 20/12، الحزمة a7ef334d):** كل عمليات «باسم الصفحة» رجعت
`403 {"error":{"message":"(#200) Unpublished posts must be posted to a page as the page itself.","code":200}}`:
رفع الصورة غير المنشورة (`POST /{page}/photos` مع `published=false`) وفشل إنستجرام تبعها بنفس السبب
(إنستجرام بيرفع صورة مؤقتة على فيسبوك قبل نشر الكاروسيل/الصورة). `FB_PAGE_TOKEN` هنا توكن
System User (توكن مستخدم)، وميتا بترفض بيه أي عملية لازم تكون باسم الصفحة.

**الحل (`core/publisher.py`):**
- `get_page_access_token()` — نداء واحد `GET /{page-id}?fields=access_token&access_token={FB_PAGE_TOKEN}`
  بيرجع توكن الصفحة، ويتخزن في **ذاكرة العملية فقط** (`_PAGE_TOKEN_CACHE`) — **ممنوع أي حفظ على القرص**:
  الـworkflow بيعمل `tar -czf memory_latest.tar.gz memory/` وبيكوميت الأرشيف على فرع `memory-backup` في ريبو عام،
  والـ`tar` مايحترمش `.gitignore` — فأي ملف توكن جوه `memory/` كان هيبقى مقروء للكل. للاحتياط الإضافي الـtar
  بقى فيه `--exclude='.fb_page_token.json' --exclude='*.token.json' --exclude='*_token.json'`، و`.gitignore` فيه السطر برضه.
  مفيش نداء استبدال في كل نشر (الكاش في الذاكرة لطول التشغيل).
- `_fb_with_page_token(call)` — الغلاف الوحيد لكل عملية صفحة (`/photos` غير منشورة، `/video_reels` start/upload/finish،
  `/photo_stories`، `/videos`، `/feed` للبوست والألبوم): أول نداء بيمشي بتوكن المستخدم (صفر تغيير في السلوك القديم)،
  ولو ميتا ردّت `#200` (`is_page_identity_error`) بيجيب توكن الصفحة مرة واحدة ويعيد نفس النداء بيه،
  وكل النداءات اللي بعده بتستخدمه من الكاش.
- **فشل الاستبدال = توقف واضح، مش إكمال بتوكن المستخدم:** `PageTokenUnavailableError` برسالة عربية فيها
  `HTTP <code>` + تفاصيل ميتا + الخطوة العملية (Business Settings → Users → System Users → Add Assets → Pages → Manage).
  كل دوال النشر بتمسكها وترجع `auth_permanent` بالرسالة دي (مش «صلاحية ناقصة» العامة).
- **401/403 على توكن صفحة مخزّن** → الكاش يتبطّل، توكن جديد، وإعادة محاولة واحدة.
- **القراءات** (`/posts` للتحقق من التكرار، `/photo_id?fields=images`، فحص `/{vid}`) بتستخدم توكن الصفحة لو اتجاب
  في نفس التشغيل، وإلا توكن المستخدم — وبلا أي نداء استبدال إضافي.
- **الأمان:** توكن الصفحة سر — بيتخزن في الذاكرة وكاش محلي مستثنى من git، ومش بيظهر في أي رسالة (بيتعمل له redact).

## 12. V4.58 — توكن الصفحة الصارم، ميزانية الـAI، ورجوع أزرار النشر

**(بند 1) توكن الصفحة: مفيش رجوع لتوكن المستخدم.**
- `get_page_access_token()` **عمره ما يرجع None**: أي فشل (شبكة، 5xx، 401/403، كائن صفحة بلا `access_token`، أو رد مش كائن صفحة)
  بيرفع `PageTokenUnavailableError` برسالة فيها **اللي ميتا رجّعته بالظبط** (HTTP + جسم الرد) + إن ده معناه إن الصفحة مش متعيّنة
  للـSystem User (Business Settings → Users → System Users → Add Assets → Pages → Manage).
- `_fb_with_page_token()` بقى بيجيب التوكن **قبل** النداء: كل عمليات الصفحة (`/photos` غير منشورة، `/video_reels` start/upload/finish،
  `/photo_stories`، `/videos`، `/feed`) بتتنفّذ بتوكن الصفحة من أول مرة. **ممنوع** أي نداء بتوكن المستخدم على endpoint صفحة.
- لو الاستبدال فشل: مفيش أي نداء POST على المنصة، والنشر بيرجع `auth_permanent` بالرسالة الواضحة (وقاطع التوقف بيعرض نفس السبب
  بدل «403 #200» المضلّل). 401/403 على توكن صفحة مخزّن → تجديد + إعادة واحدة.

**(بند 2) ميزانية الـAI ونصيب كل مزوّد.**
- `LLM_PER_CALL_TIMEOUT_SEC` 40 → **25ث**، وكل مزوّد بياخد نصيب من الوقت الباقي:
  `max(LLM_PROVIDER_SLICE_MIN_SEC, min(remaining/عدد المزوّدين الباقيين, LLM_PROVIDER_SLICE_MAX_SEC))` = 8ث كحد أدنى و**60ث كحد أقصى**.
  يعني مزوّد بطيء (زي Gemini وهو بيرجع timeout على 4 موديلات) مايقدرش يحرق الـ180ث لوحده — OpenRouter وPollinations بيفضل لهم وقت.
- المزوّد اللي أنتج فعلاً بيتسجل: `LLM_LAST_PROVIDER` + سجل تدقيق `llm_provider_used` (provider/elapsed_s/slice_s/remaining_s)
  + سطر `LLM_PROVIDER_USED:` في لوج الـActions + `llm_provider_exhausted(<name>)` لكل مزوّد فشل.

**(بند 3) أزرار النشر بترجع.**
- `activate_batch` بقى في اختيارات `workflow_dispatch` (mode)، وله شرط job وبranch تنفيذ (مع `pkg_id` اختياري
  في `PKG_ID` للتحكم في حزمة واحدة).
- `main.py --mode resume` بينادي `_reactivate_batch_buttons()` بعد فك القفل: بيرجّع أزرار كل حزم **آخر دفعة** اللي
  لسه ما اتنشرتش وعندها `control_message_id`، وبيبعت رسالة بعدد الحزم، ويسجّل `publish_buttons_reactivated` في التدقيق.

## 13. V4.59 — مدة الريل: تطويل النص بدل تسريع الصوت

**العَرَض (تشغيل 21/12، الحزمة b4aee71d):** نص الريل رندر 33.12ث، والتعديل الوحيد كان سرعة النطق مرة واحدة فبقى 43.96ث،
لسه أقصر من 44.5ث → فشل الحزمة. السرعة لوحدها مش حل لنص أقصر من النطاق بكتير.

**الحل (`core/duration_guard.py` + `core/video_studio.py` + `core/brain.py`):**
1. **حراسة قبل الـTTS والرندر:** `estimate_narration_seconds` بيقدّر مدة السرد من نص المشاهد
   (`ARABIC_CHARS_PER_SEC = 15.0`، معايرة على ريلز النظام). لو النص **قصير بشكل واضح** (أقل من الحد الأدنى بـ4ث+)
   بيتطوّل **قبل** أي TTS/رندر — عشان ما نصرفش وقت على ريل هيطلع قصير أصلاً.
2. **إعادة توليد النص:** أي سكريبت بره النطاق بيتعاد توليده بالكامل بتعليمة تصريحية بالطول المطلوب
   (`brain.regenerate_reel_script_for_duration`)، والتدقيق فيه `reel_script_regenerated_for_duration`.
3. **V4.63 (بند ٩):** مفيش تطويل نص ولا قص مشهد ولا تعديل سرعة صامت — التوليد من الأول هو المسار الوحيد،
   وبعد استهلاك المحاولات (`MAX_DURATION_ATTEMPTS`) الحزمة تفشل برسالة فيها مدة كل محاولة.
4. **فشل بوابة الجودة مايفشّلش الـjob:** `QualityGateError` (في `video_studio`) بيتسجل عبر
   `record_quality_gate_failure` (تدقيق `quality_gate_failed` + لوج + رسالة المالك) و**مش** بيدخل قايمة
   الاستثناءات غير المتوقعة، فالـjob بيفضل أخضر. أعطال الكود/البنية لسه بترجع كود خروج `3`.

## 14. V4.60 — تشكيل المشاهد المضافة، والرجوع للنص الأصلي، والـjob ما يبقاش أحمر

**العَرَض (تشغيل 21/12 14:45، الحزمة 7e9c591e):** المشاهد اللي ضافها `extend_reel_script` (مشهد 10 و11) رجعت
بلا تشكيل تقريباً (نسبة 0.03 و0.01 مقابل حد 0.48)، فحارس التشكيل رفض الحزمة قبل النطق، والـjob بقى أحمر.

**الحل:**
1. **نفس مسار التشكيل للمشاهد المضافة:** بعد ما `extend_reel_script` يتحقق من الطول والتكرار، بيشغّل
   `repair_tts_diacritization` على نصوص المشاهد المضافة (نفس الحد 0.48 ونفس 3 محاولات)، وبيحط الناتج في
   `narration_tts`. لو الإصلاح فشل، **التطويل بيترفض** (`reel_script_extension_rejected_diacritics` في التدقيق)
   واللي بيتصل بيقرر البديل. النسب بتتسجل في `reel_script_extended.diacritics_ratios`.
2. **الطلب نفسه بيطالب بتشكيل كامل:** برومبت التطويل بقى فيه شرط صريح إن كل حرف عربي مشكّل
   (فتحة/ضمة/كسرة/سكون/شدة/تنوين) لأن النص بيروح للنطق مباشرة.
3. **رجوع بدل إلغاء:** لو حصل `QualityGateError` أثناء رندر نص **متطوّل**، `build_editorial_reel` بيرجع
   للنص **قبل** التطويل (`reverted_to_pre_extension_script` + تدقيق `reel_extension_reverted`) ويعيد الرندر،
   والحزمة ما بتتلغيش.
4. **نوع خطأ موحّد:** `core/errors.py::QualityGateError` مشترك بين `brain` و`video_studio` و`main` (بلا دورة استيراد).
   حارس التشكيل بقى يرميه بدل `RuntimeError` العام، ففشل بوابة جودة حزمة واحدة بيتسجل (`quality_gate_failed`)
   ويتبعت للمالك، **والـjob بيفضل أخضر**. أعطال الكود/البنية لسه بترجع كود خروج 3.

## 15. V4.61 — إعادة توليد كاملة بدل أي «تطويل بعد الرندر»

**قرار المالك (21/12، بعد V4.60):** ممنوع إضافة مشاهد بعد كده. عدد المشاهد وطول كل مشهد بيتحددوا **وقت التوليد**
بما يتناسب مع المدة المسموحة. التطويل اللي اتضاف في V4.59/V4.60 اتشال خلاص من المسار.

**الوضع النهائي:**
1. **التوليد مستهدف من الأول:** `duration_guard.generation_target_spec()` بيحسب من معدل النطق المقاس (15 حرف/ثانية):
   عدد المشاهد 8–12، طول المشهد (إجمالي الحروف ÷ عدد المشاهد)، ومجموع نص المشاهد 667–907 حرف (= 44.5–60.5ث).
   البرومبت بياخد الأرقام دي حرفياً.
2. **تحقق بعد التوليد + إعادة توليد واحدة تصحيحية:** لو التقدير بره النطاق، السكريبت بيتعاد توليده **من الأول**
   بتعليمة تصريحية فيها الفرق بالثواني وبالحروف (`reel_script_off_target_regenerate`).
3. **بعد الرندر:** لو المدة لسه بره النطاق، العلاج الوحيد هو `brain.regenerate_reel_script_for_duration()`
   — إعادة توليد كاملة من الأول (`reel_script_regenerated_for_duration` + `reel_duration_full_regeneration`)،
   لحد `MAX_DURATION_ATTEMPTS = 3` محاولات، وبعدها `QualityGateError` برسالة فيها مدة كل محاولة.
   **مفيش** `extend_reel_script`، ولا تطويل قبل الرندر، ولا رجوع لنص قديم، ولا تعديل سرعة كعلاج.
4. **التشكيل:** أي نص بيتستخدم في النهاية (الأصلي أو المُعاد توليده) بيعدي على `apply_tts_diacritics_guard`
   بنفس الحد 0.48 و3 محاولات، وفشله `QualityGateError` (مش عطل كود) → الحزمة بتتسجل وتتبلّغ والـjob بيفضل أخضر.

**الاختبارات والهارنس (V4.61):**
- السويت: **148/148** في الوضعين (`python3 tests/test_suite.py` و`python3 -m pytest tests/test_suite.py`) ومرة
  بمفاتيح وهمية (`GEMINI_API_KEY=dummy GROQ_API_KEY=dummy OPENROUTER_API_KEY=dummy POLLINATIONS_API_KEY=dummy`).
  `test_139` (V4.55/3) اتحدّث لعقد V4.61: كان بيتأكد من «تعديل سرعة صامت» في المحاولة التانية — بقى بيتأكد إن
  العلاج إعادة توليد كاملة، وإن النص الجديد هو اللي اتبني بيه، وإن `extend_reel_script` مش موجود خالص.
- الهارنس: `scripts/stress_harness_v459.py` (1000 دورة تقدير + 200 محاولة + 200 بوابة جودة)،
  `scripts/stress_harness_v460.py` (1000 تشكيل/مواصفة + 200 إعادة توليد + 200 job)،
  `scripts/stress_harness_v461.py` (1000 «مفيش تطويل» + 1000 إعادة توليد + 200 job)،
  و`scripts/stress_harness_v456.py --cycles 1000`. السلسلة كاملة (`stress_harness_v461.py --cycles 10`) بتعدي
  من V4.55 لـV4.61 في تشغيل واحد.
- إصلاح في نفس النسخة: دورات «المحاولات» في هارنس V4.59 كانت لسه بتنادي `extend_reel_script` (اتشال في V4.61)
  فكانت هتفشل بـAttributeError، وسطور الطباعة النهائية في هارنس V4.59/V4.60 كانت بتقرأ مفاتيح قديمة
  (`accepted`/`reverted_ok`/`extend_ok`…) → اتصلحت كلها، والهارنسين بقوا بيخلصوا بـexit 0.

## 16. V4.62 — لا محتوى بديل، ولا نشر باقتباس غير متحقق، وتشخيص بدل تخمين

**السبب:** حزمة بطاقة حكمة اتولدت باقتباس «ليس القوي من يرفع صوته…» منسوب لكتاب الأدب الكبير لابن المقفع،
والجملة مش في الكتاب. السبب المباشر: كل مزوّدي الـAI وقعوا في نفس اللحظة، والنظام رجع لمسودة محلية
(`generate_local_offline_fixture`) فيها اقتباس مكتوب بالإيد ونسبة لكتاب حقيقي.

**التشخيص الحقيقي (من سجل التدقيق في `main`):** `groq` و`openrouter` كانوا `kind=skipped` (مفاتيحهم مش موجودة)،
و`pollinations` كان بيرجع `provider_error` في 1.75ث لأن اسم الموديل `openai` بقى alias ميت (HTTP 400)،
و`gemini` — المزوّد الوحيد الحيّ — وقع على `read timeout=5.0s` بعد ما الميزانية اتصرفت في نداءات سابقة.
يعني السلسلة كانت **مزوّد واحد** عملياً.

**الوضع النهائي:**
1. **انقطاع كامل = فشل الحزمة:** `ProviderOutageError` (فئة `PackageLevelError` مع بوابة الجودة) برسالة فيها كل
   مزوّد وسببه؛ الـjob يفضل أخضر؛ `LLM_PROVIDERS_EXHAUSTED` بيتطبع في لوج الـActions كمان.
2. **ممنوع النشر بلا تحقق:** `publish_blocked` على الحزمة لو الاقتباس مش متطابق (`quote_verification.ok=False`)،
   أو أصلها مسودة محلية، أو الكابشن مش 5 هاشتاجات و#fyp أول. الكيبورد بيبقى رفض/إعادة توليد بس،
   و`execute_publish_package` بيرفض من أي مسار تاني.
3. **الهاشتاجات:** `build_clean_hashtags` بتضمن 5 بالظبط (مع مخزون تكميل)، و`qa_gate.hashtag_rule_issues` هي القاعدة.
4. **طابور إعادة التوليد:** `memory/generation_retry_queue.json` — 5د → 15د → 30د ثم فشل حقيقي برسالة؛
   الطابور على القرص فالتشغيل اللي بعده بيكمّله. و`memory/failed_topics.json` بيمنع تكرار نفس الموضوع.
5. **السلسلة والميزانية:** `PROVIDER_CHAIN` = Gemini 45ث → Groq 15ث → OpenRouter 20ث → Pollinations 12ث،
   بسقف لكل مزوّد جوّه ميزانية الحزمة، وأسماء الموديلات من `/models` وقت التشغيل (كاش 6 ساعات + fallback محلي).
6. **سقف المخرجات:** `LLM_MAX_OUTPUT_TOKENS=4096` في كل نداء (`max_tokens` / `maxOutputTokens`).
7. **فحص الصحة:** `main.run_health_preflight()` قبل التوليد (في Actions)، ورسالة واحدة عند وجود نقص؛
   والرسالة اليومية بتقرأ أرقام المزوّدين من سجل التدقيق نفسه.
8. **نسخة الذاكرة:** `scripts/snapshot_memory_backup.sh` بيتنادى من كل تشغيل (`if: always()`) ففرع
   `memory-backup` مابيقعدش متأخر يوم.
9. **المكتبات:** rapidfuzz / PyArabic / pydantic / tenacity / imagehash + `scripts/check_dependencies.py`
   وكرون أسبوعي (اثنين 06:00 UTC) بيفحص الإصدارات والحزم المسحوبة.

**الاختبارات:** 154/154 (سويت سكريبت + pytest + مفاتيح وهمية) + هارنس 1000 دورة. الجديد: 149-154.
