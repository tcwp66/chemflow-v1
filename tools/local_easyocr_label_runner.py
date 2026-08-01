"""One bounded EasyOCR call for a Figure label ROI.

The worker accepts a Figure image plus one requested ROI. It crops before OCR
and returns word boxes in original Figure coordinates. It cannot inspect a PDF
or emit chemistry/SMILES. Model download is deliberately disabled.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image


def _bbox(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _main(request: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    image_path = Path(str(request.get("image_path") or ""))
    roi = _bbox(request.get("roi_bbox"))
    factor = request.get("resize_factor", 4)
    factor = int(factor) if isinstance(factor, (int, float)) else 4
    if not image_path.is_file() or roi is None or not 1 <= factor <= 8:
        return {"status": "INVALID_REQUEST", "engine": "EasyOCR", "words": [], "runtime": {"seconds": round(time.perf_counter() - started, 4)}}
    model_dir = Path(str(request.get("model_storage_directory") or Path(__file__).resolve().parents[1] / "var" / "models" / "EasyOCR"))
    if not (model_dir / "craft_mlt_25k.pth").is_file() or not (model_dir / "english_g2.pth").is_file():
        return {"status": "MODEL_MISSING", "engine": "EasyOCR", "words": [], "runtime": {"seconds": round(time.perf_counter() - started, 4)}}
    try:
        with Image.open(image_path) as raw:
            image = raw.convert("RGB")
    except OSError:
        return {"status": "IMAGE_DECODE_FAILED", "engine": "EasyOCR", "words": [], "runtime": {"seconds": round(time.perf_counter() - started, 4)}}
    x0, y0, x1, y1 = roi
    bounds = (max(0, int(x0)), max(0, int(y0)), min(image.width, int(x1 + 0.999)), min(image.height, int(y1 + 0.999)))
    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        return {"status": "INVALID_REQUEST", "engine": "EasyOCR", "words": [], "runtime": {"seconds": round(time.perf_counter() - started, 4)}}
    crop = image.crop(bounds)
    enlarged = crop.resize((crop.width * factor, crop.height * factor), Image.Resampling.LANCZOS)
    try:
        import easyocr
        import numpy as np

        reader = easyocr.Reader(["en"], gpu=False, model_storage_directory=str(model_dir), download_enabled=False, verbose=False)
        output = reader.readtext(np.asarray(enlarged), detail=1, paragraph=False)
    except Exception as exc:
        return {"status": "OCR_FAILED", "engine": "EasyOCR", "words": [], "runtime": {"seconds": round(time.perf_counter() - started, 4)}, "error": f"{type(exc).__name__}: {exc}"[:500]}
    words: list[dict[str, object]] = []
    for item in output:
        if not isinstance(item, (list, tuple)) or len(item) != 3 or not isinstance(item[1], str):
            continue
        polygon = item[0]
        try:
            xs = [float(point[0]) for point in polygon]
            ys = [float(point[1]) for point in polygon]
        except (TypeError, ValueError, IndexError):
            continue
        words.append({"text": item[1], "bbox": [round(bounds[0] + min(xs) / factor, 4), round(bounds[1] + min(ys) / factor, 4), round(bounds[0] + max(xs) / factor, 4), round(bounds[1] + max(ys) / factor, 4)], "confidence": round(float(item[2]), 6), "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT"})
    return {"status": "CANDIDATES_AVAILABLE" if words else "NO_TEXT", "engine": "EasyOCR", "words": words, "runtime": {"seconds": round(time.perf_counter() - started, 4), "resize_factor": factor, "roi_bbox": list(roi)}}


if __name__ == "__main__":
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("request must be a JSON object")
        response = _main(payload)
    except Exception as exc:
        response = {"status": "INVALID_REQUEST", "engine": "EasyOCR", "words": [], "error": f"{type(exc).__name__}: {exc}"[:500]}
    # The parent workflow validates this subprocess boundary as UTF-8 JSON.
    # ``sys.stdout`` can otherwise inherit the Windows GBK code page and
    # fail after a successful OCR call when the recognized text contains a
    # character outside that code page.
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8"))
