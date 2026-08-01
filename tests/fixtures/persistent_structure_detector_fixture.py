"""Minimal JSONL detector fixture used only by adapter contract tests."""

from __future__ import annotations

import json
import sys


for raw in sys.stdin.buffer:
    request = json.loads(raw.decode("utf-8", errors="strict"))
    response = {
        "request_id": request["request_id"],
        "status": "CANDIDATES_AVAILABLE",
        "detector_version": "fixture-real-protocol-v1",
        "structure_regions": [{"bbox": [2, 3, 17, 19], "confidence": 0.91, "detector_class": "MOLECULAR_REGION"}],
        "runtime": {"model_load_seconds": 0.25, "inference_seconds": 0.01},
        "raw_response": {"fixture": True},
    }
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()
