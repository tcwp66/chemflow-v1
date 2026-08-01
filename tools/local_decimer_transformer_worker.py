"""Local persistent DECIMER Image Transformer worker.

The worker loads the DECIMER 2.x TensorFlow model once and exposes a bounded
localhost-only HTTP API.  It requires an already materialized model directory;
network downloads are disabled by an explicit pre-import filesystem check.
"""

from __future__ import annotations

import argparse
import atexit
import base64
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def _decode(payload: dict[str, Any]) -> tuple[np.ndarray, str]:
    image = payload.get("image")
    if not isinstance(image, dict):
        raise ValueError("image object is required")
    encoded = image.get("base64")
    expected = str(image.get("sha256") or "").casefold()
    if not isinstance(encoded, str) or len(expected) != 64:
        raise ValueError("image.base64 and image.sha256 are required")
    raw = base64.b64decode(encoded, validate=True)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected:
        raise ValueError("input image SHA-256 mismatch")
    return np.asarray(Image.open(io.BytesIO(raw)).convert("RGB")), actual


def _saved_model_is_complete(root: Path, *, tokenizer_name: str) -> bool:
    return all(
        path.is_file()
        for path in (
            root / "saved_model.pb",
            root / "variables" / "variables.index",
            root / "variables" / "variables.data-00000-of-00001",
            root / "assets" / tokenizer_name,
        )
    )


def _link_directory(target: Path, link: Path) -> None:
    """Expose immutable downloaded weights in DECIMER's Pystow layout."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        # Windows junctions do not require Developer Mode and do not copy or
        # mutate the model.  The staging root is temporary to this worker.
        import subprocess

        completed = subprocess.run(
            ["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if completed.returncode != 0 or not link.is_dir():
            raise RuntimeError(f"Could not create read-only DECIMER model junction for {target}: {(completed.stderr or completed.stdout).decode('utf-8', errors='replace')[:300]}")


class WorkerState:
    def __init__(self, model_root: Path, handdrawn_model_root: Path | None, device: str) -> None:
        self.model_root = model_root.resolve()
        self.handdrawn_model_root = (handdrawn_model_root or (self.model_root.parent / "DECIMER_HandDrawn_model")).resolve()
        self.device = device
        # The DECIMER 2.7 package always searches Pystow for
        # ``DECIMER-V2/DECIMER_model`` and ``DECIMER-V2/DECIMER_HandDrawn_model``.
        # The downloaded weights are accepted from explicit, independent paths
        # and made visible through temporary links only.  This blocks the
        # package's implicit Zenodo downloader without copying or rewriting a
        # checkpoint.
        if not _saved_model_is_complete(self.model_root, tokenizer_name="tokenizer_SMILES.pkl"):
            raise FileNotFoundError(f"DECIMER standard SavedModel is incomplete: {self.model_root}")
        if not _saved_model_is_complete(self.handdrawn_model_root, tokenizer_name="tokenizer_pubchem.pkl"):
            raise FileNotFoundError(f"DECIMER HandDrawn SavedModel is incomplete: {self.handdrawn_model_root}")
        self._pystow_root = Path(tempfile.mkdtemp(prefix="chemflow-decimer-pystow-")).resolve()
        staged = self._pystow_root / "DECIMER-V2"
        staged.mkdir(parents=True, exist_ok=False)
        _link_directory(self.model_root, staged / "DECIMER_model")
        _link_directory(self.handdrawn_model_root, staged / "DECIMER_HandDrawn_model")
        atexit.register(shutil.rmtree, self._pystow_root, ignore_errors=True)
        os.environ["PYSTOW_HOME"] = str(self._pystow_root)
        os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
        import DECIMER

        self.decimer = DECIMER
        self.model_load_count = 1

    def predict(self, payload: dict[str, Any]) -> dict[str, Any]:
        image, digest = _decode(payload)
        smiles = self.decimer.predict_SMILES(image)
        if not isinstance(smiles, str) or not smiles.strip():
            raise ValueError("DECIMER returned no SMILES")
        return {"request_id": payload.get("request_id"), "status": "SUCCESS", "raw_smiles": smiles.strip(), "engine": "DECIMER_IMAGE_TRANSFORMER", "engine_version": getattr(self.decimer, "__version__", None), "device": self.device, "model_root": str(self.model_root), "handdrawn_model_root": str(self.handdrawn_model_root), "model_root_sha256": _model_pair_hash(self.model_root, self.handdrawn_model_root), "input_sha256": digest, "model_load_count": self.model_load_count}


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted((item for item in root.rglob("*") if item.is_file()), key=lambda item: item.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _model_pair_hash(standard_root: Path, handdrawn_root: Path) -> str:
    digest = hashlib.sha256()
    for label, root in (("standard", standard_root), ("handdrawn", handdrawn_root)):
        digest.update(label.encode("utf-8"))
        digest.update(_tree_hash(root).encode("ascii"))
    return digest.hexdigest()


def handler(state: WorkerState):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send(200, {"status": "AVAILABLE", "worker": "DECIMER_IMAGE_TRANSFORMER", "model_load_count": state.model_load_count, "device": state.device, "model_root": str(state.model_root), "handdrawn_model_root": str(state.handdrawn_model_root), "model_root_sha256": _model_pair_hash(state.model_root, state.handdrawn_model_root)})
            else:
                self._send(404, {"status": "NOT_FOUND"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/predict":
                self._send(404, {"status": "NOT_FOUND"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 20_000_000:
                    raise ValueError("invalid request length")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("request must be an object")
                self._send(200, state.predict(payload))
            except Exception as exc:
                self._send(422, {"status": "FAILED", "error_code": "MODEL_INFERENCE_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(fmt % args, file=sys.stderr, flush=True)

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18102)
    parser.add_argument("--model-root", type=Path, required=True, help="Direct path to the standard DECIMER_model SavedModel")
    parser.add_argument("--handdrawn-model-root", type=Path, default=None, help="Direct path to the DECIMER_HandDrawn_model SavedModel")
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    state = WorkerState(args.model_root, args.handdrawn_model_root, args.device)
    server = ThreadingHTTPServer((args.host, args.port), handler(state))
    print(json.dumps({"status": "READY", "host": args.host, "port": args.port, "model_load_count": state.model_load_count}), flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
