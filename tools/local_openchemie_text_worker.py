"""Persistent UTF-8 JSONL worker for bounded OpenChemIE text inference.

The worker loads the configured models once, writes a ``READY`` record, then
accepts one JSON request per line.  It is candidate-only: no response contains
SMILES, release flags, or a reaction graph record.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback

from local_openchemie_text_runner import OpenChemIETextEngine


def _emit(value: dict[str, object]) -> None:
    sys.stdout.buffer.write((json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description="Persistent OpenChemIE candidate-only text worker")
    parser.add_argument("--chemrxn-model-dir", required=True)
    parser.add_argument("--chemner-model", default=None)
    parser.add_argument("--chemner-tokenizer-dir", default=None)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    started = time.perf_counter()
    try:
        engine = OpenChemIETextEngine.from_values(
            chemrxn_model_dir=args.chemrxn_model_dir,
            chemner_model=args.chemner_model,
            chemner_tokenizer_dir=args.chemner_tokenizer_dir,
            device=args.device,
        )
    except Exception as exc:
        _emit({"status": "WORKER_START_FAILED", "runtime": {"error_type": type(exc).__name__, "message": str(exc)[:500]}})
        return 1
    _emit({"status": "READY", "runtime": {"model_load_seconds": round(time.perf_counter() - started, 6), **engine.runtime}})
    for raw_line in sys.stdin.buffer:
        request_started = time.perf_counter()
        request: dict[str, object] | None = None
        try:
            request = json.loads(raw_line.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("request must be a JSON object")
            result = engine.extract(request)
            runtime = result.setdefault("runtime", {})
            if isinstance(runtime, dict):
                runtime["request_seconds"] = round(time.perf_counter() - request_started, 6)
            _emit(result)
        except Exception as exc:
            block_id = request.get("block_id") if isinstance(request, dict) else None
            _emit(
                {
                    "status": "MODEL_INFERENCE_FAILED",
                    "block_id": block_id,
                    "entities": [],
                    "relations": [],
                    "runtime": {
                        "error_type": type(exc).__name__,
                        "message": str(exc)[:500],
                        "traceback": traceback.format_exc(limit=20),
                        "request_seconds": round(time.perf_counter() - request_started, 6),
                    },
                }
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
