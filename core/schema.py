"""
V4.62 (بند 14): تحقق من JSON الموديل قبل ما يوصل للرندر — بـpydantic بدل ما نكتشف النقص
في نص الرندر أو بعد ما نحرق محاولة كاملة.

الفلسفة: النموذج صارم في الحقول الحرجة (scenes / narration / stock_query) ومتساهل في الباقي
(extra="allow") عشان أي حقل إضافي من الموديل مايفشّلش الحزمة.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

# حدود معقولة — نفس حدود المشروع، مش أرقام جديدة.
MIN_SCENES = 3
# الحد الأعلى هنا متساهل عن قصد: القص لـMAX_REEL_SCENES بيحصل بعدين في المسار
# (‎_cap_scenes_preserving_ending) — التحقق هنا بيرفض الرد الفاضي/الناقص مش الزيادة.
MAX_SCENES = 40
MAX_NARRATION_CHARS = 1200


class SceneModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    # V4.62: النص الفاضي **مش** خطأ هنا — التنظيف في brain هو اللي بيعدّ المشاهد الفارغة
    # ويرمي رسالة دقيقة بعددها. التحقق هنا للشكل والنوع والطول، مش للمحتوى.
    narration: str = Field(default="", max_length=MAX_NARRATION_CHARS)
    narration_tts: str = ""
    stock_query: str = ""
    mood: str = ""
    sfx: str = ""


class ReelScriptModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    scenes: list[SceneModel] = Field(min_length=MIN_SCENES, max_length=MAX_SCENES)
    title: str = ""
    hook_candidates: list[str] = Field(default_factory=list)
    cover_hook: str = ""

    @field_validator("hook_candidates")
    @classmethod
    def _hooks_are_strings(cls, v: list) -> list:
        return [str(x) for x in (v or []) if str(x).strip()]


class CardModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    title: str = Field(min_length=1, max_length=300)
    core_concept: str = ""
    quote: str = ""
    reflection: str = ""
    source_reference: str = ""


def validate_reel_script(raw: dict) -> tuple[bool, list[str]]:
    """(صالح؟، قائمة أخطاء عربية قصيرة) — بلا رمي استثناء."""
    try:
        ReelScriptModel.model_validate(raw or {})
        return True, []
    except ValidationError as exc:
        issues = []
        for err in exc.errors()[:6]:
            loc = ".".join(str(p) for p in err.get("loc") or ())
            issues.append(f"{loc or 'الملف'}: {err.get('msg', '')}")
        return False, issues


def validate_card(raw: dict) -> tuple[bool, list[str]]:
    try:
        CardModel.model_validate(raw or {})
        return True, []
    except ValidationError as exc:
        return False, [f"{'.'.join(str(p) for p in (e.get('loc') or ())) or 'الملف'}: {e.get('msg', '')}"
                       for e in exc.errors()[:6]]
