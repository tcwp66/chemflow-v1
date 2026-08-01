"""Persistent EasyOCR worker for bounded Figure text detection.

It accepts JSON Lines on stdin when invoked with ``--serve``.  The EasyOCR
reader is constructed exactly once for the process, then each request is a
bounded image region supplied by the FigureLabelResolver.  The resolver now
uses a single masked whole-Figure region for fallback text detection.  This
worker never opens a PDF and never creates chemical structures or SMILES.
"""

from __future__ import annotations

import argparse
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


class FigureLabelOCRWorker:
    def __init__(self, model_dir: Path) -> None:
        self.model_dir = model_dir.resolve()
        self.reader: Any | None = None
        self.load_count = 0

    def _reader(self) -> Any:
        if self.reader is None:
            if not (self.model_dir / "craft_mlt_25k.pth").is_file() or not (self.model_dir / "english_g2.pth").is_file():
                raise FileNotFoundError("EasyOCR detector or English recognizer weight is missing.")
            import easyocr

            self.reader = easyocr.Reader(["en"], gpu=False, model_storage_directory=str(self.model_dir), download_enabled=False, verbose=False)
            self.load_count += 1
        return self.reader

    def process(self, request: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        request_id = request.get("request_id")
        image_path = Path(str(request.get("image_path") or ""))
        # Figure-label resolution always supplies a bounded ROI.  The public
        # SymbolVisualObserver, however, supplies an already bounded context
        # crop and deliberately has no reason to manufacture a second ROI.
        # Treat that declared crop as its own full-image ROI rather than
        # rejecting the observation.  This only changes OCR coordinates; it
        # does not create symbols, bindings, or molecular structure evidence.
        roi = _bbox(request.get("roi_bbox"))
        factor = request.get("resize_factor", 4)
        factor = int(factor) if isinstance(factor, (int, float)) else 4
        allowlist = request.get("allowlist")
        allowlist = str(allowlist) if isinstance(allowlist, str) and allowlist else None
        base = {"request_id": request_id, "engine": "EasyOCR", "runtime": {"model_load_count": self.load_count}}
        if not image_path.is_file() or not 1 <= factor <= 8:
            return {**base, "status": "INVALID_REQUEST", "words": []}
        try:
            with Image.open(image_path) as raw:
                image = raw.convert("RGB")
            if roi is None:
                roi = (0.0, 0.0, float(image.width), float(image.height))
            x0, y0, x1, y1 = roi
            bounds = (max(0, int(x0)), max(0, int(y0)), min(image.width, int(x1 + 0.999)), min(image.height, int(y1 + 0.999)))
            if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                return {**base, "status": "INVALID_REQUEST", "words": []}
            crop = image.crop(bounds)
            enlarged = crop.resize((crop.width * factor, crop.height * factor), Image.Resampling.LANCZOS)
            import numpy as np

            output = self._reader().readtext(np.asarray(enlarged), detail=1, paragraph=False, allowlist=allowlist)
            words: list[dict[str, object]] = []
            for item in output:
                if not isinstance(item, (list, tuple)) or len(item) != 3 or not isinstance(item[1], str):
                    continue
                try:
                    xs = [float(point[0]) for point in item[0]]
                    ys = [float(point[1]) for point in item[0]]
                except (TypeError, ValueError, IndexError):
                    continue
                words.append({"text": item[1], "bbox": [round(min(xs) / factor, 4), round(min(ys) / factor, 4), round(max(xs) / factor, 4), round(max(ys) / factor, 4)], "confidence": round(float(item[2]), 6), "coordinate_system": "CROP_IMAGE_PX_TOP_LEFT"})
            return {"request_id": request_id, "status": "CANDIDATES_AVAILABLE" if words else "NO_TEXT", "engine": "EasyOCR", "words": words, "runtime": {"seconds": round(time.perf_counter() - started, 4), "resize_factor": factor, "roi_bbox": list(roi), "allowlist": allowlist, "model_load_count": self.load_count}}
        except Exception as exc:
            return {"request_id": request_id, "status": "OCR_FAILED", "engine": "EasyOCR", "words": [], "error": f"{type(exc).__name__}: {exc}"[:500], "runtime": {"seconds": round(time.perf_counter() - started, 4), "model_load_count": self.load_count}}


def _serve(worker: FigureLabelOCRWorker) -> int:
    for raw in sys.stdin.buffer:
        try:
            request = json.loads(raw.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("request must be an object")
            if request.get("command") == "shutdown":
                break
            response = worker.process(request)
        except Exception as exc:
            response = {"request_id": None, "status": "INVALID_REQUEST", "engine": "EasyOCR", "words": [], "error": f"{type(exc).__name__}: {exc}"[:500]}
        sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--model-storage-directory", type=Path, default=Path(__file__).resolve().parents[1] / "var" / "models" / "EasyOCR")
    args = parser.parse_args()
    worker = FigureLabelOCRWorker(args.model_storage_directory)
    if not args.serve:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        response = worker.process(payload if isinstance(payload, dict) else {})
        sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8"))
        return 0
    return _serve(worker)


if __name__ == "__main__":
    raise SystemExit(main())
