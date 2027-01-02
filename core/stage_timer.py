"""V5.28 (بند ٣٧٢): تجميع زمن المراحل في مكان واحد.

قبل كده `STAGE_TIME` كان بيتطبع في اللوج بس، فمفيش طريقة تقارن تشغيلة بتشغيلة أو تعرف
المرحلة اللي أكلت الوقت من غير ما تقرا اللوج كله. دلوقتي كل مرحلة بتتسجّل هنا،
و`build_report["stage_times"]` بياخد snapshot في نهاية الحزمة.
"""

from __future__ import annotations

_STAGES: dict[str, float] = {}


def record(name: str, seconds: float) -> None:
    try:
        key = str(name or "").strip()
        if not key:
            return
        val = round(float(seconds), 1)
        # المرحلة اللي بتتكرر (زي render_scenes لكل مشهد) بنجمعها
        _STAGES[key] = round(float(_STAGES.get(key, 0.0)) + val, 1)
    except Exception:  # noqa: BLE001
        pass


def snapshot() -> dict:
    return dict(sorted(_STAGES.items(), key=lambda kv: kv[1], reverse=True))


def reset() -> None:
    _STAGES.clear()


def total() -> float:
    return round(sum(_STAGES.values()), 1)
