import base64
import io
from typing import Any, Dict, List, Tuple

import numpy as np
from PIL import Image

try:
    from paddleocr import PaddleOCR  # type: ignore[import-untyped]
except Exception:  # pragma: no cover
    PaddleOCR = None


_OCR_INSTANCE = None
_OCR_INIT_ERROR = None


def _get_ocr():
    global _OCR_INSTANCE, _OCR_INIT_ERROR
    if _OCR_INSTANCE is not None:
        return _OCR_INSTANCE, None
    if _OCR_INIT_ERROR is not None:
        return None, _OCR_INIT_ERROR
    if PaddleOCR is None:
        _OCR_INIT_ERROR = "paddleocr_not_installed"
        return None, _OCR_INIT_ERROR
    try:
        _OCR_INSTANCE = PaddleOCR(use_angle_cls=True, lang="ch")
        return _OCR_INSTANCE, None
    except Exception as exc:  # pragma: no cover
        _OCR_INIT_ERROR = str(exc)
        return None, _OCR_INIT_ERROR


def _normalize_clip_bbox(clip_bbox):
    if not isinstance(clip_bbox, (list, tuple)) or len(clip_bbox) < 4:
        return None
    try:
        x, y, w, h = [int(round(float(value))) for value in clip_bbox[:4]]
    except Exception:
        return None
    if w <= 0 or h <= 0:
        return None
    return [max(0, x), max(0, y), max(1, w), max(1, h)]


def _decode_image(screenshot_base64: str, clip_bbox=None):
    if not screenshot_base64:
        return None
    image_bytes = base64.b64decode(screenshot_base64)
    image: Any = Image.open(io.BytesIO(image_bytes))
    clip_bbox = _normalize_clip_bbox(clip_bbox)
    if clip_bbox:
        left, top, width, height = clip_bbox
        right = left + width
        bottom = top + height
        image = image.crop((left, top, right, bottom))
    return np.asarray(image.convert("RGB"))


def _polygon_to_bbox(points: List[List[float]]) -> List[int]:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    min_x = int(round(min(xs))) if xs else 0
    min_y = int(round(min(ys))) if ys else 0
    max_x = int(round(max(xs))) if xs else 0
    max_y = int(round(max(ys))) if ys else 0
    return [max(0, min_x), max(0, min_y), max(0, max_x - min_x), max(0, max_y - min_y)]


def extract_ocr_blocks(screenshot_base64: str, clip_bbox=None) -> Tuple[List[Dict[str, Any]], str]:
    if not screenshot_base64:
        return [], "missing_screenshot"

    ocr, init_error = _get_ocr()
    if init_error:
        return [], init_error

    try:
        image = _decode_image(screenshot_base64, clip_bbox=clip_bbox)
        if image is None:
            return [], "missing_screenshot"
        result = ocr.ocr(image, cls=True)
    except Exception as exc:
        return [], str(exc)

    blocks = []
    for line_group in result or []:
        for line in line_group or []:
            if not isinstance(line, list) or len(line) < 2:
                continue
            polygon = line[0]
            content = line[1]
            if not isinstance(content, (list, tuple)) or len(content) < 2:
                continue
            text = str(content[0] or "").strip()
            confidence = float(content[1] or 0)
            if not text:
                continue
            blocks.append(
                {
                    "text": text,
                    "bbox": _polygon_to_bbox(polygon or []),
                    "confidence": round(confidence, 4),
                    "polygon": polygon,
                }
            )
    return blocks, ""
