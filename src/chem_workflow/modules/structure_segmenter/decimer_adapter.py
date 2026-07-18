"""Candidate-only boundary for DECIMER-Image-Segmentation.

The adapter accepts opaque masks emitted by a pinned local runner.  It does
not interpret chemical identity or manufacture detections when DECIMER cannot
run.  Mask images cross the process boundary as PNG base64 so the workflow
itself remains responsible for all artifact paths and provenance.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class DecimerSegmentationCandidateResult:
    status: str
    backend: dict[str, object]
    instances: list[dict[str, object]]
    issues: list[dict[str, object]]


class DecimerSegmentationCandidateProvider(Protocol):
    def extract(self, request: dict[str, object]) -> DecimerSegmentationCandidateResult: ...


class DisabledDecimerSegmentationAdapter:
    def extract(self, request: dict[str, object]) -> DecimerSegmentationCandidateResult:
        del request
        return DecimerSegmentationCandidateResult(
            status="NOT_CONFIGURED",
            backend={"name": "DECIMER-Image-Segmentation", "status": "NOT_CONFIGURED"},
            instances=[],
            issues=[
                {
                    "code": "DECIMER_SEGMENTATION_NOT_CONFIGURED",
                    "message": "No DECIMER-Image-Segmentation command was configured; no structure instances were fabricated.",
                    "severity": "WARNING",
                    "details": {},
                }
            ],
        )


class JsonCommandDecimerSegmentationAdapter:
    """Run a pinned local JSON stdin/stdout segmentation worker once per Figure."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 300) -> None:
        if not command:
            raise ValueError("DECIMER segmentation command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def extract(self, request: dict[str, object]) -> DecimerSegmentationCandidateResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                text=False,
                check=False,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return self._failure("TIMEOUT", "DECIMER_SEGMENTATION_TIMEOUT", "DECIMER-Image-Segmentation runner timed out.")
        if completed.returncode != 0:
            return self._failure(
                "MODEL_INFERENCE_FAILED",
                "DECIMER_SEGMENTATION_RUNNER_FAILED",
                (completed.stderr or completed.stdout or b"DECIMER segmentation runner failed.").decode("utf-8", errors="replace").strip()[:500],
                {"returncode": completed.returncode},
            )
        try:
            payload = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return self._failure("INVALID_OUTPUT", "DECIMER_SEGMENTATION_INVALID_OUTPUT", "DECIMER segmentation runner did not return a JSON object.")
        status = str(payload.get("status") or "CANDIDATES_AVAILABLE")
        if status not in {"CANDIDATES_AVAILABLE", "NO_STRUCTURES"}:
            return self._failure(
                status,
                "DECIMER_SEGMENTATION_NO_RESULT",
                "DECIMER segmentation runner returned an explicit non-success status.",
                {"runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}},
            )
        raw_instances = payload.get("instances", [])
        instances = [dict(item) for item in raw_instances if isinstance(item, dict)] if isinstance(raw_instances, list) else []
        if status == "CANDIDATES_AVAILABLE" and not instances:
            return self._failure("INVALID_OUTPUT", "DECIMER_SEGMENTATION_EMPTY_SUCCESS", "DECIMER runner reported candidates but returned no instances.")
        return DecimerSegmentationCandidateResult(
            status=status,
            backend={
                "name": "DECIMER-Image-Segmentation",
                "status": status,
                "command": list(self.command),
                "runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {},
            },
            instances=instances,
            issues=[],
        )

    def _failure(
        self,
        status: str,
        code: str,
        message: str,
        details: dict[str, object] | None = None,
    ) -> DecimerSegmentationCandidateResult:
        return DecimerSegmentationCandidateResult(
            status=status,
            backend={"name": "DECIMER-Image-Segmentation", "status": status, "command": list(self.command)},
            instances=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": details or {}}],
        )
