"""V5.25 (بند ٣٣٠): محرك التشكيل الأساسي — text2tashkeel (ONNX محلي، Apache 2.0، بلا شبكة/مفاتيح).
لو التسطيب/التحميل فشل في Actions ⇒ fallback للقواعد الحتمية + القاموس مع سطر TASHKEEL_ENGINE."""
from __future__ import annotations

_DIAC = {"obj": None, "tried": False}


def _get():
    if _DIAC["tried"]:
        return _DIAC["obj"]
    _DIAC["tried"] = True
    try:
        from text2tashkeel import Diacritizer  # type: ignore
        _DIAC["obj"] = Diacritizer()
    except Exception:  # noqa: BLE001
        _DIAC["obj"] = None
    return _DIAC["obj"]


def engine_name() -> str:
    return "text2tashkeel" if _get() is not None else "rules"


def diacritize(text: str) -> str | None:
    """يرجّع النص مشكّلًا بالمحرك، أو None لو المحرك مش متاح."""
    d = _get()
    if d is None:
        return None
    try:
        out = d.diacritize(str(text or ""))
        return str(out) if out else None
    except Exception:  # noqa: BLE001
        return None
