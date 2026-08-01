"""Strict JSON boundary to the pinned RDKit validation runtime."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol

from chem_workflow.subprocess_utils import utf8_subprocess_env


@dataclass(frozen=True)
class RdkitValidationResult:
    status: str
    payload: dict[str, Any]
    rdkit_version: str | None
    error_code: str | None
    error_message: str | None


class RdkitValidationProvider(Protocol):
    def validate_structure(self, request: dict[str, Any]) -> RdkitValidationResult: ...

    def validate_reaction(self, request: dict[str, Any]) -> RdkitValidationResult: ...

    def provenance_config(self) -> dict[str, object]: ...


class JsonCommandRdkitValidationProvider:
    """Invoke only a declared JSON stdin/stdout validator command."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("RDKit validation command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        return {"command": list(self.command), "timeout_seconds": self.timeout_seconds}

    def validate_structure(self, request: dict[str, Any]) -> RdkitValidationResult:
        return self._invoke({"operation": "validate_structure", **request})

    def validate_reaction(self, request: dict[str, Any]) -> RdkitValidationResult:
        return self._invoke({"operation": "validate_reaction", **request})

    def _invoke(self, request: dict[str, Any]) -> RdkitValidationResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
                env=utf8_subprocess_env(),
            )
        except subprocess.TimeoutExpired:
            return RdkitValidationResult("FAILED", {}, None, "RDKIT_TIMEOUT", f"RDKit validation exceeded {self.timeout_seconds} seconds.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"RDKit validation runner failed.").decode("utf-8", errors="replace").strip()[:500]
            return RdkitValidationResult("FAILED", {}, None, "RDKIT_RUNNER_FAILED", message)
        try:
            payload = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return RdkitValidationResult("FAILED", {}, None, "RDKIT_INVALID_OUTPUT", "RDKit validation runner did not return a JSON object.")
        if payload.get("status") != "SUCCESS":
            return RdkitValidationResult(
                "FAILED",
                payload,
                payload.get("rdkit_version") if isinstance(payload.get("rdkit_version"), str) else None,
                str(payload.get("error_code") or "RDKIT_VALIDATION_FAILED"),
                str(payload.get("error_message") or "RDKit validation returned an explicit failure."),
            )
        return RdkitValidationResult(
            "SUCCESS",
            payload,
            payload.get("rdkit_version") if isinstance(payload.get("rdkit_version"), str) else None,
            None,
            None,
        )


class DisabledRdkitValidationProvider:
    def provenance_config(self) -> dict[str, object]:
        return {"command": [], "status": "NOT_CONFIGURED"}

    def validate_structure(self, request: dict[str, Any]) -> RdkitValidationResult:
        del request
        return RdkitValidationResult("FAILED", {}, None, "RDKIT_NOT_CONFIGURED", "No fixed RDKit validation command was configured.")

    def validate_reaction(self, request: dict[str, Any]) -> RdkitValidationResult:
        del request
        return RdkitValidationResult("FAILED", {}, None, "RDKIT_NOT_CONFIGURED", "No fixed RDKit validation command was configured.")
