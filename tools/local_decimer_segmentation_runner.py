"""One-shot or persistent JSONL runner for DECIMER-Image-Segmentation 1.5.

The runner deliberately has no PDF, OCR, OCSR, OpenChemIE, or network code.
It requires an explicit local Mask R-CNN weight file and returns raw/expanded
instance masks as PNG base64 to the schema-owning workflow process.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import io
import json
import os
import sys
import time
import types
from pathlib import Path
from typing import Any


_PROTOCOL_VERSION = "chemflow-persistent-jsonl-1.0"

# DECIMER imports matplotlib through its legacy Mask R-CNN visualization
# module even though this runner never renders with it.  On this Windows
# environment the user-profile matplotlib cache can stall on font discovery.
# Keep a deterministic headless cache beside the project before importing the
# DECIMER package.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_MPL_CACHE = _PROJECT_ROOT / "var" / "cache" / "matplotlib"
_NUMBA_CACHE = _PROJECT_ROOT / "var" / "cache" / "numba"
_MPL_CACHE.mkdir(parents=True, exist_ok=True)
_NUMBA_CACHE.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("MPLBACKEND", "Agg")
os.environ.setdefault("MPLCONFIGDIR", str(_MPL_CACHE))
os.environ.setdefault("NUMBA_CACHE_DIR", str(_NUMBA_CACHE))


def _install_visualization_stubs() -> None:
    """Avoid DECIMER 1.5 importing GUI-only modules on the inference path.

    DECIMER's public package imports ``mrcnn.visualize`` and the legacy
    ``complete_structure`` plotting helper even though this runner calls only
    Mask R-CNN detection and non-debug mask expansion.  The modules are not
    used here; stubbing them prevents a Windows font/IPython initialization
    delay without changing model inference or mask expansion.
    """

    pyplot = types.ModuleType("matplotlib.pyplot")
    pyplot.rcParams = {}
    sys.modules.setdefault("matplotlib.pyplot", pyplot)
    sys.modules.setdefault("decimer_segmentation.mrcnn.visualize", types.ModuleType("decimer_segmentation.mrcnn.visualize"))


def _png_base64(mask: Any) -> str:
    from PIL import Image

    image = Image.fromarray((mask.astype("uint8") * 255), mode="L")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _mask_bbox(mask: Any) -> list[int] | None:
    import numpy as np

    ys, xs = np.where(mask)
    if not len(xs):
        return None
    return [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]


def _iou(left: Any, right: Any) -> float:
    import numpy as np

    union = np.logical_or(left, right).sum()
    return float(np.logical_and(left, right).sum() / union) if union else 0.0


def _load_explicit_model(weights: Path) -> Any:
    # Import after argument validation: importing DECIMER starts TensorFlow and
    # is expensive, while a missing model asset should fail immediately.
    _install_visualization_stubs()
    from decimer_segmentation.decimer_segmentation import InferenceConfig
    from decimer_segmentation.mrcnn import model as modellib

    model = modellib.MaskRCNN(mode="inference", model_dir=".", config=InferenceConfig())
    model.load_weights(str(weights), by_name=True)
    return model


def _sha256_value(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(
    request: dict[str, Any],
    weights: Path,
    *,
    model: Any | None = None,
    weights_sha256: str | None = None,
    model_load_seconds: float | None = None,
) -> dict[str, Any]:
    image_path_value = request.get("image_path")
    if not isinstance(image_path_value, str) or not Path(image_path_value).is_file():
        return {"status": "INPUT_MISSING", "image_sha256": request.get("image_sha256"), "instances": [], "runtime": {"reason": "FIGURE_IMAGE_MISSING"}}
    image_path = Path(image_path_value)
    expected_hash = request.get("image_sha256")
    actual_hash = _file_digest(image_path)
    if isinstance(expected_hash, str) and expected_hash and expected_hash != actual_hash:
        return {"status": "INPUT_HASH_MISMATCH", "image_sha256": expected_hash, "instances": [], "runtime": {"image_sha256": actual_hash}}
    if not weights.is_file():
        return {
            "status": "MODEL_ASSET_MISSING",
            "image_sha256": actual_hash,
            "instances": [],
            "runtime": {"reason": "DECIMER_SEGMENTATION_WEIGHTS_MISSING", "weights": str(weights)},
        }

    _install_visualization_stubs()
    import numpy as np
    from PIL import Image
    from decimer_segmentation.complete_structure import complete_structure_mask
    from decimer_segmentation.decimer_segmentation import determine_depiction_size_with_buffer

    image = np.asarray(Image.open(image_path).convert("RGB"))
    if model is None:
        model_started = time.perf_counter()
        with contextlib.redirect_stdout(sys.stderr):
            model = _load_explicit_model(weights)
        model_load_seconds = time.perf_counter() - model_started
    inference_started = time.perf_counter()
    with contextlib.redirect_stdout(sys.stderr):
        result = model.detect([image], verbose=0)[0]
    raw_masks = result["masks"].astype(bool)
    raw_rois = result["rois"]
    scores = result["scores"]
    if raw_masks.ndim != 3 or raw_masks.shape[2] == 0:
        return {
            "status": "NO_STRUCTURES",
            "image_sha256": actual_hash,
            "instances": [],
            "runtime": {
                "engine": "DECIMER-Image-Segmentation",
                "engine_version": "1.5.0",
                "weights": str(weights),
                "weights_sha256": weights_sha256 or _file_digest(weights),
                "image_sha256": actual_hash,
                "model_load_count": 1,
                "model_load_seconds": round(float(model_load_seconds or 0.0), 6),
                "inference_seconds": round(time.perf_counter() - inference_started, 6),
                "network_access": False,
            },
        }

    bboxes_yx = [tuple(int(value) for value in row) for row in raw_rois]
    with contextlib.redirect_stdout(sys.stderr):
        expanded_masks = complete_structure_mask(image, raw_masks, determine_depiction_size_with_buffer(bboxes_yx), debug=False).astype(bool)
    expanded_layers = [expanded_masks[:, :, index] for index in range(expanded_masks.shape[2])]

    rows: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    for index in range(raw_masks.shape[2]):
        raw = raw_masks[:, :, index]
        raw_bbox = _mask_bbox(raw)
        if raw_bbox is None:
            continue
        matching = max(expanded_layers, key=lambda candidate: _iou(raw, candidate), default=raw)
        expanded_bbox = _mask_bbox(matching) or raw_bbox
        rows.append(
            (
                (raw_bbox[1], raw_bbox[0], raw_bbox[3], raw_bbox[2]),
                {
                    "bbox": raw_bbox,
                    "detection_score": float(scores[index]) if index < len(scores) else None,
                    "raw_mask_png_base64": _png_base64(raw),
                    "expanded_mask_png_base64": _png_base64(matching),
                    "raw_mask_bbox": raw_bbox,
                    "expanded_mask_bbox": expanded_bbox,
                    "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                    "classifier_hints": [],
                },
            )
        )
    rows.sort(key=lambda item: item[0])
    return {
        "status": "CANDIDATES_AVAILABLE",
        "image_sha256": actual_hash,
        "instances": [row for _, row in rows],
        "runtime": {
            "engine": "DECIMER-Image-Segmentation",
            "engine_version": "1.5.0",
            "weights": str(weights),
            "weights_sha256": weights_sha256 or _file_digest(weights),
            "image_sha256": actual_hash,
            "raw_instance_count": int(raw_masks.shape[2]),
            "expanded_instance_count": int(expanded_masks.shape[2]),
            "model_load_count": 1,
            "model_load_seconds": round(float(model_load_seconds or 0.0), 6),
            "inference_seconds": round(time.perf_counter() - inference_started, 6),
            "network_access": False,
        },
    }


def _emit(payload: dict[str, Any], *, line: bool) -> None:
    suffix = b"\n" if line else b""
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + suffix)
    sys.stdout.buffer.flush()


def _serve(weights: Path) -> int:
    if not weights.is_file():
        _emit({"status": "STARTUP_FAILED", "error_code": "DECIMER_SEGMENTATION_WEIGHTS_MISSING"}, line=True)
        return 1
    weights_sha256 = _file_digest(weights)
    model_fingerprint = _sha256_value(sorted([weights_sha256]))
    started = time.perf_counter()
    try:
        with contextlib.redirect_stdout(sys.stderr):
            model = _load_explicit_model(weights)
    except Exception as exc:
        _emit({"status": "STARTUP_FAILED", "error_code": "MODEL_LOAD_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]}, line=True)
        return 1
    model_load_seconds = time.perf_counter() - started
    _emit(
        {
            "status": "READY",
            "protocol_version": _PROTOCOL_VERSION,
            "model_fingerprint": model_fingerprint,
            "runtime": {
                "engine": "DECIMER-Image-Segmentation",
                "engine_version": "1.5.0",
                "weights_sha256": weights_sha256,
                "model_load_count": 1,
                "model_load_seconds": round(model_load_seconds, 6),
                "network_access": False,
            },
        },
        line=True,
    )
    for line in sys.stdin:
        request_id: object = None
        request_image_sha256: object = None
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("request must be a JSON object")
            request_id = payload.get("request_id")
            request_image_sha256 = payload.get("image_sha256")
            result = _run(
                payload,
                weights,
                model=model,
                weights_sha256=weights_sha256,
                model_load_seconds=model_load_seconds,
            )
        except Exception as exc:
            result = {"status": "MODEL_INFERENCE_FAILED", "instances": [], "runtime": {"error": f"{type(exc).__name__}: {exc}"[:500]}}
        result["request_id"] = request_id
        result["image_sha256"] = request_image_sha256
        _emit(result, line=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--serve", action="store_true", help="Load once and serve UTF-8 JSONL requests until stdin closes")
    args = parser.parse_args()
    weights = args.weights.resolve()
    if args.serve:
        return _serve(weights)
    request_id: object = None
    request_image_sha256: object = None
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("request must be a JSON object")
        request_id = payload.get("request_id")
        request_image_sha256 = payload.get("image_sha256")
        result = _run(payload, weights)
    except Exception as exc:  # model failures must be explicit JSON, never a fake empty result
        result = {"status": "MODEL_INFERENCE_FAILED", "instances": [], "runtime": {"error": f"{type(exc).__name__}: {exc}"[:500]}}
    result["request_id"] = request_id
    result["image_sha256"] = request_image_sha256
    # The Conda Python process may default to a legacy Windows code page.
    # This boundary is explicitly UTF-8 because Figure paths can contain
    # Chinese characters and the parent adapter validates JSON as UTF-8.
    _emit(result, line=False)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    raise SystemExit(main())
