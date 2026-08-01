"""JSON boundary to a pinned RDKit runtime used for candidate comparison."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol

from chem_workflow.subprocess_utils import utf8_subprocess_env


@dataclass(frozen=True)
class RdkitComparisonResult:
    status: str
    rdkit_version: str | None
    candidates: list[dict[str, Any]]
    pair_comparison: dict[str, Any] | None
    error_code: str | None
    error_message: str | None


class RdkitCandidateComparator(Protocol):
    def compare(self, candidates: list[dict[str, Any]]) -> RdkitComparisonResult: ...

    def provenance_config(self) -> dict[str, object]: ...


class JsonCommandRdkitComparator:
    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("RDKit command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        return {"command": list(self.command), "timeout_seconds": self.timeout_seconds}

    def compare(self, candidates: list[dict[str, Any]]) -> RdkitComparisonResult:
        request = {"candidates": [{"candidate_id": item.get("candidate_id"), "raw_smiles": item.get("raw_smiles")} for item in candidates]}
        try:
            completed = subprocess.run(list(self.command), input=json.dumps(request, ensure_ascii=False).encode("utf-8"), capture_output=True, text=False, check=False, timeout=self.timeout_seconds, env=utf8_subprocess_env())
        except subprocess.TimeoutExpired:
            return RdkitComparisonResult("TIMEOUT", None, [], None, "RDKIT_TIMEOUT", f"RDKit comparison exceeded {self.timeout_seconds} seconds.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"RDKit runner failed.").decode("utf-8", errors="replace").strip()[:500]
            return RdkitComparisonResult("FAILED", None, [], None, "RDKIT_RUNNER_FAILED", message)
        try:
            value = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            value = None
        if not isinstance(value, dict) or value.get("status") != "SUCCESS" or not isinstance(value.get("candidates"), list):
            return RdkitComparisonResult("FAILED", None, [], None, "RDKIT_INVALID_OUTPUT", "RDKit runner did not return a valid comparison result.")
        pair = value.get("pair_comparison")
        return RdkitComparisonResult("SUCCESS", value.get("rdkit_version") if isinstance(value.get("rdkit_version"), str) else None, [item for item in value["candidates"] if isinstance(item, dict)], pair if isinstance(pair, dict) else None, None, None)


class DisabledRdkitComparator:
    def provenance_config(self) -> dict[str, object]:
        return {"command": [], "status": "NOT_CONFIGURED"}

    def compare(self, candidates: list[dict[str, Any]]) -> RdkitComparisonResult:
        del candidates
        return RdkitComparisonResult("FAILED", None, [], None, "RDKIT_NOT_CONFIGURED", "No fixed RDKit command was configured; candidate arbitration is withheld.")
