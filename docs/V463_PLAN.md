# V4.63 — خطة التنفيذ (مرجع للتشغيل الجاي)

الحالة: المرحلة ١ (عيوب V4.62 الستة) والمرحلة ٢ (شيل سلسلة الصوت البديلة) خلصوا ومتحققين — 155/155.
الكوميتات: `05a8411` (V4.62 baseline) → `467e990` (المرحلتين) → كوميت تنضيف `memory/`.

الترتيب المتبقي (حسب طلب عبدالله): (١) هولد الصوت → (٤) هولد الميديا → (٦) الـ13 موعد →
(٥) التنبيهات → (٧) deps_check/الكرون/RATE_LIMIT_KV → (٨) living_archive → (٩) مسار المدة القديم →
(٣) فضاءات المتجهات → (١٠) فحص الموديلات كل يومين.

---

## (١) محرك الهولد الحقيقي — تصميم التنفيذ

### الثوابت (core/config.py)
```python
VOICE_HOLD_MAX_HOURS = 72          # سقف زمني للهولد، بعده الفكرة ترجع للمخزون
VOICE_RETRY_BACKOFF_MAX_MIN = 120  # سقف التأخير التصاعدي
TTS_PROBE_TIMEOUT_SEC = 12
TTS_PROBE_CACHE_SEC = 600          # كاش فحص توفّر الصوت 10 دقايق
# VOICE_RETRY_MAX_ATTEMPTS يتشال (مفيش سقف محاولات طول ما السبب انقطاع مزوّد)
VOICE_RETRY_BACKOFF_MIN = 30       # يفضل كأساس للتأخير التصاعدي
```

### memory.py
- `classify_voice_failure(err) -> str`: `"provider_outage"` لو الرسالة/الاستثناء فيها شبكة/429/5xx/timeout/
  connection/reset/unavailable من edge-tts؛ غير كده `"local_error"` (مشكلة كود/ملف/فونت).
- `save_pending_voice_reel_draft(...)`: بلا سقف محاولات.
  - `status="waiting_voice"`, `reason=provider_outage|local_error`, `attempts` بيزيد للمعلومة بس.
  - `hold_deadline_at = created_at + VOICE_HOLD_MAX_HOURS*3600`.
  - `next_retry_ts = now + min(VOICE_RETRY_BACKOFF_MIN*60*2**(attempts-1), VOICE_RETRY_BACKOFF_MAX_MIN*60)`.
  - الحالة `voice_retries_exhausted` تتشال من الكود (واختباراتها تتكتب من جديد).
- `get_due_holds(now_ts=None, limit=1)`: مدخلات `waiting_voice` و`next_retry_ts<=now` (بديل `get_due_pending_voice_reels`).
- `expire_hold(pkg_id, now_ts=None)`: لما `hold_deadline_at<=now`:
  1. يمسح `queue/draft_voice_<pkg>.json`.
  2. `status="hold_expired"`, `next_retry_ts=0`, `expired_at`.
  3. الفكرة ترجع للمخزون: `record_idea_status(pkg, status="available")` أو حذفها من `idea_registry`
     (المطلوب: «تتمسح من idea_registry عشان ترجع للمخزون»).
  4. `release_episode_number(reserved_ep_num)`.
  5. رسالة واحدة للمالك + `append_audit_log({"action": "voice_hold_expired", ...})`.
- `probe_tts_available()`: نداء edge-tts حقيقي قصير (أو فحص DNS/TCP لو النداء مكلف) بمهلة
  `TTS_PROBE_TIMEOUT_SEC`، نتيجة متخزنة في `memory/tts_probe.json` لمدة `TTS_PROBE_CACHE_SEC`.
- `get_queue_status_summary`: `waiting_voice` بيعرض `hold_deadline_at` و`reason`؛ `voice_exhausted` يتحول
  لـ`hold_expired`.

### main.py
- في `_run_generate_one_impl` و`resume_pending_voice_reel`: عند `HamedVoiceUnavailableError`:
  - `classify_voice_failure` → `provider_outage`: حفظ الهولد + رسالة واحدة هادية («الريل محفوظ ومستني الصوت،
    لحد 72 ساعة») — من غير ما تفشّل الـjob.
  - `local_error`: مسار الفشل العادي (رسالة الفشل الواحدة من `finish_package_lifecycle`).
- `--mode process_voice_queue`: يستخدم `get_due_holds`، وقبل أي توليد يعمل `probe_tts_available()`؛
  لو الصوت مش متاح → يخرج بصمت (exit 0) من غير أي نداء LLM (توفير الحصة).
- `--mode preflight`: يضيف مفتاح `tts` في نتيجة الفحص (`probe_tts_available`).

### الاختبارات
- `test_156`: (أ) مفيش سقف محاولات: 10 محاولات فاشلة تفضل `waiting_voice`؛ (ب) التأخير التصاعدي بيتقفل
  على 120 دقيقة؛ (ج) `hold_deadline_at` = +72 ساعة؛ (د) `expire_hold` بيمسح المسودة، بيرجّع الفكرة للمخزون،
  بيحرّر رقم الحلقة، وبيبعت رسالة واحدة + audit؛ (هـ) `classify_voice_failure` بيفرّق انقطاع المزوّد عن
  خطأ محلي؛ (و) `probe_tts_available` بيستخدم الكاش (نداء واحد في 10 دقايق)؛ (ز) التشغيل المجدول بيتخطى
  بصمت لو tts مش متاح.
- تحديث `test_50`/`test_53` اللي لسه بتفترض `voice_retries_exhausted`.

---

## (٤) هولد الميديا
- `MediaSourceOutageError` في `core/errors.py` (PackageLevelError): لما كل المصادر ترفع 429/blocked/سقف/
  مفاتيح ناقصة/شبكة.
- `MediaSceneEmptyError`: فشل حزمة عادي (مش هولد).
- نفس محرك الهولد بـ`reason="media"` وحالة `pending_media` (نفس `hold_deadline_at`/backoff/expire).
- سقوف لكل مصدر في `memory/media_quota.json` مع الاحتفاظ بالسقف العام؛ الأرقام من توثيق كل مزوّد وقت
  التنفيذ (Pexels/Pixabay) — تتقرأ من التوثيق مش من التخمين.
- ممنوع أي بديل «صور بحركة زوم» وقت الانقطاع.

## (٦) الـ13 موعد
13 سلوت (توقيت القاهرة): 10 كارت، 11 كاروسيل، 12 ريل، 13 بوست نصي، 14 كارت، 15 كاروسيل، 16 ريل،
17 كارت، 18 ريل، 19 كاروسيل، 20 ريل، 21 ستوري، 22 ريل. `DAILY_MIN_POSTS=13`، `CAIRO_SLOT_GRACE_MIN=25`،
`resolve_active_daily_slot` تطابق الساعة بالظبط، `pick_scheduled_format` من غير فروع morning/evening/text_post،
والوركفلو كرون واحد `7 * * * *` و`resolve_active_daily_slot` تقرر.

## (٥) التنبيهات
(أ) `get_last_successful_publish_info` للواتش دوج. (ب) تنبيه الـ8 يتحول لسطر تفسيري في الملخص.
(ج) استثناء الراوي المكرر لما عدد الأصوات الناجحة = 1. (د) طابور إعادة النشر تأخير تصاعدي 3600→43200 و5 دورات.
(هـ) رسالة فشل واحدة لكل حزمة. (و) `protected_pkg_ids` تضم مفاتيح الهولد.

## (٧) ميت
`deps_check` في `choices` (main.py) + `'0 6 * * 1'` في شرط `control_and_check_job`؛ شيل فرع `RATE_LIMIT_KV`
من `worker.js:13` و`859-867` وحقول `/health` (الـRateLimiterDO شغال ومربوط).

## (٨) living_archive
تمسح الصيغة كلها (brain.py 2628-2634 و3567-3610، main.py 481 و1203-1204، worker.js 999 و1023، التسميات)؛
يسيب `mark_living_archive_completed` (عدّاد الحصاد).

## (٩) مسار المدة القديم
احذف `plan_duration_retry` (video_studio 376-421) و`plan_extension`/`fine_speed_for` (duration_guard 93-150)،
صحّح docs/OPERATIONS.md:427 و541-542، وأعد كتابة test_139 وtest_147 على إعادة التوليد الحقيقية.

## (٣) فضاءات المتجهات
مخزن v2 `{"version":2,"spaces":{space_key:{...}}}` بترحيل تلقائي من الصيغة القديمة؛
`EMBEDDING_SPACE_KEY = provider:model:dim`؛ عتبات لكل فضاء؛ المقارنة جوّه فضاء الفكرة الجديدة بس؛
جسر لفظي `rapidfuzz token_set_ratio>=88` على title+core_concept + المحكّم للمنطقة الرمادية؛
reembed ممنوع يكتب فوق فضاء تاني؛ تعديل `scripts/migrate_state.py` و`safe_restore_memory.py` و
`merge_memory_state.py` و`calibrate_embeddings.py`.

## (١٠) فحص الموديلات كل يومين
لكل مزوّد: `/models` + حالة التسعير → إيه اللي لسه مجاني وشغال؛ ممنوع انتقال لموديل بفلوس؛ وممنوع أي انتقال
قبل نداء حقيقي يتأكد إن الرد عربي سليم؛ لو موديل اتحوّل لفلوس/اتلغى → انتقال لمجاني + رسالة واحدة لعبدالله.

---

## قواعد التسليم (لكل مرحلة)
- السويت كامل في الوضعين + هارنس طويل + أعطال متعمدة قبل الزيب النهائي.
- `APP_VERSION` = 4.63، `worker.js` 4.63، `memory/` فيه `.gitkeep` بس.
- كل ادعاء بـ[كود قرأته]/[تشغيل فعلي]، وممنوع «اتصلح» من غير اختبار بيثبت.
