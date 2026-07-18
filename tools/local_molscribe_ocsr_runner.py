"""One-shot JSON runner for a pinned local MolScribe environment.

Use a long-running HTTP worker for batches.  This runner exists for bounded
offline diagnostics and returns one model candidate only; it does not validate
or alter the emitted SMILES.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    checkpoint = args.checkpoint.resolve()
    if not checkpoint.is_file():
        raise SystemExit(f"MolScribe checkpoint does not exist: {checkpoint}")
    payload = json.loads(sys.stdin.read())
    image_bytes = _read_image_bytes(payload)
    from molscribe import MolScribe

    model = MolScribe(str(checkpoint), device=args.device)
    with Image.open(io.BytesIO(image_bytes)) as image:
        image.load()
        raw: Any = model.predict_image(np.asarray(image.convert("RGB")), return_confidence=True)
    if not isinstance(raw, dict) or not isinstance(raw.get("smiles"), str) or not raw["smiles"].strip():
        print(json.dumps({"status": "MODEL_INFERENCE_FAILED", "error_code": "MODEL_EMPTY_OUTPUT", "error_message": "MolScribe returned no SMILES."}))
        return 0
    confidence = raw.get("confidence")
    print(json.dumps({"status": "SUCCESS", "raw_smiles": raw["smiles"], "model_confidence": confidence if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) else None, "model_version": "1.1.1"}, ensure_ascii=False))
    return 0


def _read_image_bytes(payload: dict[str, Any]) -> bytes:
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
