# assets/lexicon — قايمة الكلمات العربية (V4.52 بند 3)

- `ar_words.txt`: أعلى 150 ألف كلمة عربية بتكرارها (من FrequencyWords/OpenSubtitles — التفاصيل
  والترخيص في `LICENSE_FrequencyWords.txt`). بيتقرا مرة واحدة عند أول فحص (كاش في الذاكرة).
- `ar_allow.txt`: قايمة مسموحة يدوية لمفردات المحتوى (أسماء كتب/أعلام/أماكن/كلمات معرّبة/عامية
  مفهومة) عشان مايحصلش أي إيجابية كاذبة عليها.
- الكلمات اللي بتتعلم من الحكم اللغوي بتتخزن في `memory/word_lexicon.json` (حالة بتتكوميت مع memory/).

إعادة التوليد (بتحتاج إنترنت وقت التوليد بس، مش وقت التشغيل):

```
python scripts/build_lexicon.py --top 150000
```

الفحص نفسه في `core/word_integrity.py`، وبيتنادى من `brain.generate_content` (قبل بوابات النشر)
ومن `main._enforce_generation_guards` قبل الرندر/النشر.
