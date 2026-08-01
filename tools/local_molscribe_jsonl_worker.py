"""Persistent UTF-8 JSONL worker for one immutable MolScribe checkpoint.

Stdout is reserved exclusively for one READY record and one response per
request.  The parent adapter binds every response to the submitted request ID.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def _emit(value: dict[str, object]) -> None:
    print(json.dumps(value, ensure_ascii=False), flush=True)


def _image_bytes(payload: dict[str, object]) -> bytes:
    encoded = payload.get("image_base64")
    if isinstance(encoded, str):
        return base64.b64decode(encoded, validate=True)
    path = Path(str(payload.get("image_path") or "")).resolve()
    if not path.is_file():
        raise FileNotFoundError("IMAGE_PATH_NOT_FOUND")
    return path.read_bytes()


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    sys.stdout.reconfigure(encoding="utf-8", errors="strict")
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument(
        "--compact-output",
        action="store_true",
        help="Omit atom/bond coordinate payloads while retaining the unmodified MolScribe SMILES candidate.",
    )
    args = parser.parse_args()
    checkpoint = args.checkpoint.resolve()
    if not checkpoint.is_file():
        raise SystemExit(f"MolScribe checkpoint does not exist: {checkpoint}")
    load_started = time.perf_counter()
    from molscribe import MolScribe
    model = MolScribe(str(checkpoint), device=args.device)
    model_load_seconds = round(time.perf_counter() - load_started, 6)
    # MolScribe materialises its inference graph while loading the checkpoint;
    # no synthetic molecule or altered input is used as a warmup request.
    runtime = {"model_load_seconds": model_load_seconds, "warmup_seconds": 0.0}
    _emit({"status": "READY", "model_version": "1.1.1", "runtime": runtime})
    for line in sys.stdin:
        request_id = "unknown"
        started = time.perf_counter()
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("REQUEST_NOT_OBJECT")
            request_id = str(payload.get("request_id") or "")
            if not request_id:
                raise ValueError("REQUEST_ID_MISSING")
            image_bytes = _image_bytes(payload)
            with Image.open(io.BytesIO(image_bytes)) as image:
                image.load()
                # Preserve source-image atom/bond coordinates as immutable
                # model provenance; they are never a repaired structure or a
                # release decision.
                raw: Any = model.predict_image(np.asarray(image.convert("RGB")), return_confidence=True, return_atoms_bonds=True)
            if not isinstance(raw, dict) or not isinstance(raw.get("smiles"), str) or not raw["smiles"].strip():
                _emit({"request_id": request_id, "status": "MODEL_INFERENCE_FAILED", "error_code": "MODEL_EMPTY_OUTPUT", "error_message": "MolScribe returned no SMILES.", "runtime": {**runtime, "inference_seconds": round(time.perf_counter() - started, 6)}})
                continue
            confidence = raw.get("confidence")
            atoms = raw.get("atoms") if isinstance(raw.get("atoms"), list) else []
            bonds = raw.get("bonds") if isinstance(raw.get("bonds"), list) else []
            response_runtime = {**runtime, "inference_seconds": round(time.perf_counter() - started, 6)}
            if not args.compact_output:
                response_runtime["source_graph"] = {
                    "coordinate_frame": "MOLSCRIBE_INPUT_IMAGE",
                    "atoms": atoms,
                    "bonds": bonds,
                }
            _emit({"request_id": request_id, "status": "SUCCESS", "raw_smiles": raw["smiles"].strip(), "model_confidence": confidence if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) else None, "model_version": "1.1.1", "runtime": response_runtime})
        except Exception as exc:
            _emit({"request_id": request_id, "status": "MODEL_INFERENCE_FAILED", "error_code": "MODEL_INFERENCE_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500], "runtime": {**runtime, "inference_seconds": round(time.perf_counter() - started, 6)}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
