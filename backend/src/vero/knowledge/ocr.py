"""Text recognition (OCR) for scanned PDF pages and photos of documents.

Runs locally with RapidOCR (ONNX models shipped inside the Python package): page
images never leave the machine. Only ever called inside the parser child process
(see parse.py), which has its own time limit, so a hostile image can't stall the API.
"""

from __future__ import annotations

import importlib.util
import io
from functools import lru_cache
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL.Image import Image

# Pillow refuses images above this many pixels (decompression bombs); larger images
# are scaled down to MAX_SIDE before recognition.
MAX_PIXELS = 80_000_000
MAX_SIDE = 3000
MIN_SIDE = 32


def ocr_available() -> bool:
    return importlib.util.find_spec("rapidocr_onnxruntime") is not None


@lru_cache(maxsize=1)
def _engine() -> Any:
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def ocr_pil(img: Image) -> str:
    import numpy as np
    from PIL import ImageOps

    img = ImageOps.exif_transpose(img) or img
    img = img.convert("RGB")
    if min(img.size) < MIN_SIDE:
        return ""
    if max(img.size) > MAX_SIDE:
        img.thumbnail((MAX_SIDE, MAX_SIDE))
    bgr = np.asarray(img)[:, :, ::-1].copy()
    result, _elapsed = _engine()(bgr)
    # Each item: [box, text, score]; RapidOCR returns lines in reading order.
    return "\n".join(str(r[1]) for r in (result or []) if r[1] and float(r[2]) >= 0.5)


def open_image(data: bytes) -> Image:
    from PIL import Image as PILImage

    PILImage.MAX_IMAGE_PIXELS = MAX_PIXELS
    img = PILImage.open(io.BytesIO(data))
    w, h = img.size
    if w * h > MAX_PIXELS:
        raise ValueError("image too large")
    img.load()
    return img


def ocr_bytes(data: bytes) -> str:
    return ocr_pil(open_image(data))
