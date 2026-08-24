"""OCR engine wrapper.

RapidOCR (ONNX Runtime) is the default because it installs from PyPI with no
external system binary, which matters for a Windows PoC. Tesseract would give
better Italian accuracy but needs a separate installer.
"""

from __future__ import annotations

import logging
from functools import lru_cache

logger = logging.getLogger(__name__)


class OcrUnavailable(RuntimeError):
    """Raised when no OCR engine can be loaded."""


@lru_cache(maxsize=1)
def _rapidocr():
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:  # pragma: no cover
        raise OcrUnavailable(
            "OCR engine missing. Install it with: pip install rapidocr-onnxruntime"
        ) from exc
    return RapidOCR()


def ocr_image(png_bytes: bytes, engine: str = "rapidocr") -> str:
    """Return recognised text for a rendered page image."""
    if engine != "rapidocr":
        raise OcrUnavailable(f"Unknown OCR engine: {engine!r}")
    result, _ = _rapidocr()(png_bytes)
    if not result:
        return ""
    return "\n".join(str(item[1]).strip() for item in result if len(item) > 1)


def ocr_available(engine: str = "rapidocr") -> bool:
    try:
        _rapidocr() if engine == "rapidocr" else None
    except OcrUnavailable:
        return False
    return engine == "rapidocr"
