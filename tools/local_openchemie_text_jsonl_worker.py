"""Persistent UTF-8 JSONL boundary for candidate-only OpenChemIE text inference.

The worker loads ChemNER and ChemRxnExtractor once, emits a ``READY`` record,
then returns the untouched candidate entities/relations for each input block.
It deliberately cannot emit reaction records, roles, conditions, or SMILES.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from local_openchemie_text_runner import OpenChemIETextEngine


def _emit(value: dict[str, object]) -> None:
    print(json.dumps(value, ensure_ascii=False), flush=True)


def main() -> int:
    sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    sys.stdout.reconfigure(encoding="utf-8", errors="strict")
    parser = argparse.ArgumentParser(description="Persistent OpenChemIE candidate-only text worker")
    parser.add_argument("--chemrxn-model-dir", type=Path, required=True)
    parser.add_argument("--chemner-model", type=Path, default=None)
    parser.add_argument("--chemner-tokenizer-dir", type=Path, default=None)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    try:
        engine = OpenChemIETextEngine(
            chemrxn_model_dir=args.chemrxn_model_dir,
            chemner_model=args.chemner_model,
            chemner_tokenizer_dir=args.chemner_tokenizer_dir,
            device=args.device,
        )
        _emit({"status": "READY", "runtime": engine.runtime})
    except Exception as exc:
        _emit({"status": "WORKER_START_FAILED", "runtime": {"error_type": type(exc).__name__, "message": str(exc)[:500]}})
        return 0
    for line in sys.stdin:
        try:
            payload = json.loads(line)
            if not isinstance(payload, dict):
                raise ValueError("REQUEST_NOT_OBJECT")
            response = engine.extract(payload)
            _emit(response)
        except Exception as exc:
            _emit({"status": "MODEL_INFERENCE_FAILED", "entities": [], "relations": [], "runtime": {"error_type": type(exc).__name__, "message": str(exc)[:500]}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
