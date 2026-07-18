"""Narrow, non-authoritative boundary for OpenChemIE text candidates.

OpenChemIE output is retained as auditable candidate material.  The deterministic
parser never accepts a model relation or role without independently matching text
rules and evidence blocks.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class OpenChemIECandidateResult:
    status: str
    backend: dict[str, object]
    candidates: list[dict[str, object]]
    issues: list[dict[str, object]]


class OpenChemIETextCandidateProvider(Protocol):
    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult: ...


class DisabledOpenChemIETextAdapter:
    """Default adapter until a pinned OpenChemIE runner is supplied."""

    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult:
        del block_id, text
        return OpenChemIECandidateResult(
            status="NOT_CONFIGURED",
            backend={"name": "OpenChemIE", "status": "NOT_CONFIGURED"},
            candidates=[],
            issues=[],
        )


class JsonCommandOpenChemIETextAdapter:
    """Adapter for a pinned local OpenChemIE runner using a JSON stdin/stdout contract.

    Input is ``{"block_id": ..., "text": ...}``.  Output must be one JSON object
    with optional ``entities`` and ``relations`` arrays.  This adapter deliberately
    does not know any model-specific Python API, which keeps the workflow stable
    across OpenChemIE package releases and isolates the candidate-only boundary.
    """

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 120) -> None:
        if not command:
            raise ValueError("OpenChemIE candidate command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult:
        request = json.dumps({"block_id": block_id, "text": text}, ensure_ascii=False)
        try:
            completed = subprocess.run(
                list(self.command),
                input=request,
                capture_output=True,
                text=True,
                check=False,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return OpenChemIECandidateResult(
                status="TIMEOUT",
                backend={"name": "OpenChemIE", "status": "TIMEOUT", "command": list(self.command)},
                candidates=[],
                issues=[{"code": "OPENCHEMIE_CANDIDATE_TIMEOUT", "message": "OpenChemIE candidate runner timed out.", "severity": "WARNING", "details": {}}],
            )
        if completed.returncode != 0:
            return OpenChemIECandidateResult(
                status="FAILED",
                backend={"name": "OpenChemIE", "status": "FAILED", "command": list(self.command)},
                candidates=[],
                issues=[
                    {
                        "code": "OPENCHEMIE_CANDIDATE_FAILED",
                        "message": (completed.stderr or completed.stdout or "OpenChemIE runner failed.").strip()[:500],
                        "severity": "WARNING",
                        "details": {"returncode": completed.returncode},
                    }
                ],
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            payload = None
        if not isinstance(payload, dict):
            return OpenChemIECandidateResult(
                status="INVALID_OUTPUT",
                backend={"name": "OpenChemIE", "status": "INVALID_OUTPUT", "command": list(self.command)},
                candidates=[],
                issues=[{"code": "OPENCHEMIE_CANDIDATE_INVALID", "message": "OpenChemIE runner did not return a JSON object.", "severity": "WARNING", "details": {}}],
            )
        runner_status = payload.get("status", "CANDIDATES_AVAILABLE")
        if runner_status != "CANDIDATES_AVAILABLE":
            runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
            return OpenChemIECandidateResult(
                status=str(runner_status),
                backend={"name": "OpenChemIE", "status": str(runner_status), "command": list(self.command)},
                candidates=[],
                issues=[
                    {
                        "code": "OPENCHEMIE_CANDIDATE_NO_RESULT",
                        "message": "OpenChemIE runner returned an explicit non-success status.",
                        "severity": "WARNING",
                        "details": {"runtime": runtime},
                    }
                ],
            )
        candidates: list[dict[str, object]] = []
        for key in ("entities", "relations"):
            values = payload.get(key, [])
            if isinstance(values, list):
                candidate_type = "entity" if key == "entities" else "relation"
                candidates.extend({"candidate_type": candidate_type, "value": item, "source_block_id": block_id} for item in values)
        return OpenChemIECandidateResult(
            status="CANDIDATES_AVAILABLE",
            backend={"name": "OpenChemIE", "status": "CANDIDATES_AVAILABLE", "command": list(self.command)},
            candidates=candidates,
            issues=[],
        )
