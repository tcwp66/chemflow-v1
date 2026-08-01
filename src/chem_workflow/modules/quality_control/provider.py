from __future__ import annotations

import json
import subprocess
from typing import Any

from chem_workflow.subprocess_utils import utf8_subprocess_env


class JsonCommandQualityProvider:
    def __init__(self, command: tuple[str, ...], *, timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("A fixed RDKit quality-control command is required.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        return {
            "command": list(self.command),
            "timeout_seconds": self.timeout_seconds,
            "operation": "structure_features_reaction_mapping_and_cip",
        }

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
                env=utf8_subprocess_env(),
            )
        except subprocess.TimeoutExpired:
            return {
                "status": "FAILED",
                "error_code": "RDKIT_QUALITY_TIMEOUT",
                "error_message": f"RDKit quality control exceeded {self.timeout_seconds} seconds.",
            }
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"RDKit quality control failed.").decode(
                "utf-8", errors="replace"
            ).strip()[:1000]
            return {"status": "FAILED", "error_code": "RDKIT_QUALITY_RUNNER_FAILED", "error_message": message}
        try:
            value = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            value = None
        if not isinstance(value, dict) or value.get("status") not in {"SUCCESS", "FAILED"}:
            return {
                "status": "FAILED",
                "error_code": "RDKIT_QUALITY_INVALID_OUTPUT",
                "error_message": "RDKit quality runner returned an invalid JSON object.",
            }
        return value
