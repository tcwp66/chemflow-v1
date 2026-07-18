"""One-shot JSON runner for DECIMER Image Transformer (not segmentation)."""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=Path, required=True, help="Pinned DECIMER SavedModel marker file used for provenance preflight")
    args = parser.parse_args()
    checkpoint = args.checkpoint.resolve()
    if not checkpoint.is_file():
        raise SystemExit(f"DECIMER checkpoint marker does not exist: {checkpoint}")
    payload = json.loads(sys.stdin.read())
    image_bytes = _read_image_bytes(payload)
    # TensorFlow is imported by DECIMER.  Keep its initialization logs off stdout
    # because stdout is reserved for the one JSON result.
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
    import DECIMER

    with Image.open(io.BytesIO(image_bytes)) as image:
        image.load()
        smiles = DECIMER.predict_SMILES(np.asarray(image.convert("RGB")))
    if not isinstance(smiles, str) or not smiles.strip():
        print(json.dumps({"status": "MODEL_INFERENCE_FAILED", "error_code": "MODEL_EMPTY_OUTPUT", "error_message": "DECIMER returned no SMILES."}))
        return 0
    print(json.dumps({"status": "SUCCESS", "raw_smiles": smiles, "model_confidence": None, "model_version": getattr(DECIMER, "__version__", None)}, ensure_ascii=False))
    return 0


def _read_image_bytes(payload: dict[str, object]) -> bytes:
    encoded = payload.get("image_base64")
    if isinstance(encoded, str):
        try:
            return base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise SystemExit("image_base64 is invalid") from exc
    image_path = Path(str(payload.get("image_path") or "")).resolve()
    if not image_path.is_file():
        raise SystemExit("image_path does not exist")
    return image_path.read_bytes()


if __name__ == "__main__":
    raise SystemExit(main())
