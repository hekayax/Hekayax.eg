# دليل التشغيل والتأمين والاسترجاع — HekayaX | حكاية وفكرة (V4.50)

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
       - إذا كان `inflight` قديماً (`>= 30 دقيقة`) ⟵ يعمل التحقق الثانوي (تطبيع الكابشن: `NFKC` + إزالة التشكيل و`VS16` + توحيد المسافات + `trim` قبل `SHA-256` + `limit=50` + رفض نوع الميديا المجهول كـ `unverified` + `/video_reels` للريلز الذي يتطلب صلاحية `pages_read_engagement`). إذا رجع `/video_reels` كود `403` أو صلاحية ناقصة يُسجّل تحذير `duplicate_check_unverified` ويُعتبر `unverified` (وفي حالة `inflight` القديمة لا ينشر ويخرج بكود **`2`**).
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
- **إعادة المحاولة المجدولة كل ساعة (`45 * * * *`):** وظيفة `publish_job` بتشغّل `python main.py --mode retry_pending` كل ساعة على الدقيقة `45` UTC (24/7) بلا حاجة لحزمة جديدة، وبتستدعي `process_due_publish_retries` اللي بيحسم أقفال `post_error_unverified` / `provider_response_uncertain` / `publish_exception_unverified` على `ig`/`fb`/`tg` وبيعيد المحاولات المستحقة من `memory/retry_queue.json` (مع احترام `retry_after` لرفض `429` الصريح، وسقف 3 محاولات و8 تأجيلات). نفس التشغيل بقى بيفحص **Watchdog** النشر (تحت).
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
- **موديلات OpenRouter المجانية:** `google/gemma-4-31b-it:free` ثم `z-ai/glm-5.3:free` (القايمة في `core/config.py` → `OPENROUTER_TEXT_MODELS`). الأسماء القديمة (`meta-llama/llama-3.3-70b-instruct:free` و`google/gemma-3-27b-it:free`) اتلغت من OpenRouter. أي اسم مستقبلاً بيتأكد من `https://openrouter.ai/api/v1/models?max_price=0` (لازم `response_format` في `supported_parameters`).
- **موديلات Gemini:** `gemma-3-27b-it` اتشال من `GEMINI_TEXT_MODELS` (صفحته 404 والموديل discontinued)؛ الباقي `gemini-3.5-flash-lite` و`gemini-3.8-flash`.
- **مساحة درايف:** `check_tokens` بيقرا `about.get(storageQuota)` وبيضيف سطر المساحة في التقرير، وبيعتبر التقرير تحذيراً (وبيرن) عند `GDRIVE_QUOTA_ALERT_PERCENT`% (افتراضي 80%) مع قيد `gdrive_quota_warning` في `audit_log.json`.
- **فحص حاوية إنستجرام:** 8 محاولات بدل 30، ببداك تدريجي (يبدأ 2× وينتهي 6× الفاصل الأساسي) وإجمالي انتظار 145 ثانية زي الإصدار القديم بالظبط، فمفيش نشر بيفشل بدري.
- **429 من تليجرام:** `tg_call` بيقرا `retry_after` وبيستنى المدة ويعيد مرة واحدة لو المدة `<= TG_429_MAX_INLINE_WAIT_SEC` (افتراضي 30 ث). أي مدة أطول بترجع للمتصل كرد 429 عادي عشان `retry_queue` يحسمها في الدورة الجاية (منع تعليق تشغيل Actions).
- **مسودة بديلة لو الـAI وقع:** لو كل مزودي الـAI الأربعة (Groq/Gemini/OpenRouter/Pollinations) فشلوا، التوليد بيرجع مسودة محلية معلّمة (`generation_fallback=local_offline_fixture`) بـ`source_verified=False`، فبتدخل بوابة المراجعة اليدوية ومستحيل تتنشر تلقائياً.
- **الاعتماديات:** `gTTS` اتشال من `requirements.txt` لأنه مش مستخدم في أي مسار صوتي (الصوت كله `edge-tts`).

## 10. ملاحظات V4.45 (سلسلة بدائل الصوت وحدود إنستجرام وحجم الريبو)

### 10.1 سلسلة بدائل الصوت (بند 1)
- **الترتيب الإلزامي:** `edge-tts` أولاً بنفس الأصوات الأربعة المعتمدة (`VOICE_ROTATION_POOL`) — لو نجح مفيش أي مزوّد تاني بيتلمس. لو فشل في كل الأصوات: **Gemini TTS** (`GEMINI_TTS_MODELS`، الصوت `GEMINI_TTS_VOICE` افتراضي `Charon`) ثم **Piper** (محلي، يحتاج `PIPER_MODEL_PATH` و`piper` على الـPATH). **مفيش أي مزوّد صوت مدفوع في الكود خالص** — دالة ElevenLabs المدفوعة اتشالت بالكامل من الكود ومن `core/config.py`.
- **التنبيه:** أي ريل بيتولد بصوت بديل بيتبعت للمالك تنبيه غير صامت **قبل** النشر فيه اسم المزوّد وسبب فشل `edge-tts`، ومكتوب في الحزمة (`voice_provider` + `voice_fallback_used`) وفي تقرير البناء (`tts_providers`).
- **إرجاع سلوك V4.44 بالظبط:** حط Variable اسمه `VOICE_FALLBACK_ENABLED` بقيمة `false` — ساعتها لو `edge-tts` وقع الريل بيتأجل زي الأول (`NarratorVoiceUnavailableError` + إشعار للمالك) ومفيش أي بديل.
- **اللي بيتأجل:** لو التلاتة (edge + Gemini + Piper) فشلوا، نفس سلوك V4.44: مسودة محفوظة بنفس المعرّف بانتظار صوت مؤهّل + إشعار. الصوت البديل بيتسجل بتوقيت تقديري للكاريوكي (مفيش WordBoundary)، والتحذير بيظهر في رسالة المعاينة.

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

### 11.1 توقيت الصوت البديل من الصوت نفسه (بند 1)
- المزوّد البديل (Gemini TTS أو Piper) مش بيرجّع WordBoundary زي edge-tts. بعد V4.46 الكود بيقيس حدود الكلام
  الحقيقية على الملف المتولّد بـ`ffmpeg silencedetect` (`noise=-35dB`, `d=0.12s`) ويوزّع كلمات كل جملة على
  مقطعها المقاس، فالكاريوكي بيمشي مع الصوت بدل تقدير بالحروف.
- لو القياس فشل (ffmpeg مش موجود، ملف غير قابل للفك، أو مفيش صمت خالص): المسار بيرجع للتقدير القديم بالظبط
  ويسجل `voice_timing_estimate_fallback` في السجل. `scene_report` بيقول لكل مشهد `subtitle_timing_source`:
  `word_boundary` (edge-tts) أو `silencedetect` (بديل مقاس) أو `char_estimate` (تقدير).
- للتشغيل اليدوي: `ffmpeg -i voice.wav -af silencedetect=noise=-35dB:d=0.12 -f null -`.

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
- OpenRouter (مجاني): `google/gemma-4-31b-it:free` ثم `z-ai/glm-5.3:free`.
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
