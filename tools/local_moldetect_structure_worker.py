"""Persistent local OpenChemIE MolDetect worker for bounded Scope-card crops.

The worker deliberately reuses the existing MolDetect preparation and region
decoder from ``local_openchemie_topology_runner``.  It changes only process
lifespan and the UTF-8 JSONL transport: one loaded checkpoint can serve many
card-region requests.  It returns geometry candidates only and never infers a
label, role, topology, SMILES, or release state.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _topology_helpers() -> Any:
    runner = Path(__file__).with_name("local_openchemie_topology_runner.py")
    spec = importlib.util.spec_from_file_location("chem_workflow_local_topology_runner", runner)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load local OpenChemIE topology helper module.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _request_regions(*, helper: Any, detector: Any, image_path: Path) -> tuple[list[dict[str, object]], dict[str, object]]:
    with Image.open(image_path) as source:
        image = source.convert("RGB")
    normalized_regions, runtime = helper._moldetect_regions(detector, image)
    regions: list[dict[str, object]] = []
    for row in normalized_regions:
        normalized = row.get("bbox") if isinstance(row, dict) else None
        if not isinstance(normalized, list) or len(normalized) != 4:
            continue
        try:
            bbox = [float(normalized[0]) * image.width, float(normalized[1]) * image.height, float(normalized[2]) * image.width, float(normalized[3]) * image.height]
        except (TypeError, ValueError):
            continue
        if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            continue
        regions.append({
            "bbox": [round(value, 4) for value in bbox],
            "confidence": float(row.get("raw_score", 0.0) or 0.0),
            "detector_class": "MOLECULAR_REGION",
            "coordinate_system": "CROP_IMAGE_PX_TOP_LEFT",
            "source": "OpenChemIE-MolDetect",
            "normalized_bbox": normalized,
        })
    return regions, dict(runtime) if isinstance(runtime, dict) else {"status": "INVALID_OUTPUT"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--moldetect-model", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    model_path = args.moldetect_model.resolve()
    if not model_path.is_file():
        raise SystemExit(f"MolDetect checkpoint is missing: {model_path}")
    helper = _topology_helpers()
    load_started = time.monotonic()
    detector = helper._prepare_moldetect(model_path, str(args.device))
    model_load_seconds = time.monotonic() - load_started
    detector_version = f"OpenChemIE-MolDetect:{_sha256(model_path)}"
    for raw in sys.stdin.buffer:
        started = time.monotonic()
        try:
            request = json.loads(raw.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            # No request_id can be trusted from an invalid payload.
            continue
        if not isinstance(request, dict):
            continue
        request_id = str(request.get("request_id") or "")
        image_value = request.get("image_path")
        if not request_id or not isinstance(image_value, str) or not Path(image_value).is_file():
            response: dict[str, object] = {
                "request_id": request_id, "status": "INPUT_MISSING", "structure_regions": [],
                "detector_version": detector_version,
                "runtime": {"model_load_seconds": model_load_seconds, "inference_seconds": time.monotonic() - started},
            }
        else:
            try:
                regions, raw_response = _request_regions(helper=helper, detector=detector, image_path=Path(image_value))
                response = {
                    "request_id": request_id, "status": "CANDIDATES_AVAILABLE", "structure_regions": regions,
                    "detector_version": detector_version,
                    "runtime": {"model_load_seconds": model_load_seconds, "inference_seconds": time.monotonic() - started},
                    "raw_response": raw_response,
                }
            except Exception as exc:  # Keep the worker alive for independent tasks.
                response = {
                    "request_id": request_id, "status": "FAILED", "structure_regions": [],
                    "detector_version": detector_version,
                    "runtime": {"model_load_seconds": model_load_seconds, "inference_seconds": time.monotonic() - started},
                    "error": {"exception_type": type(exc).__name__, "message": str(exc)[:500]},
                }
        sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
