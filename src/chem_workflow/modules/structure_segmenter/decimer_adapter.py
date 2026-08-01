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
from pathlib import Path
from typing import Protocol

from chem_workflow.io import sha256_file
from chem_workflow.modules._persistent_jsonl import (
    PersistentJsonlWorker,
    PersistentWorkerTransportError,
    command_fingerprint,
)
from chem_workflow.subprocess_utils import utf8_subprocess_env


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


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdefABCDEF" for character in value)


def _validate_response(payload: dict[str, object], request: dict[str, object]) -> tuple[str, list[dict[str, object]]]:
    status = payload.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("DECIMER response requires an explicit non-empty status string.")
    expected_request_id = request.get("request_id")
    response_request_id = payload.get("request_id")
    if not isinstance(expected_request_id, str) or not expected_request_id.strip():
        raise ValueError("DECIMER request requires a non-empty request_id.")
    if not isinstance(response_request_id, str) or response_request_id != expected_request_id:
        raise ValueError("DECIMER response request_id does not exactly match the request.")
    runtime = payload.get("runtime")
    if not isinstance(runtime, dict):
        raise ValueError("DECIMER response requires a runtime object.")
    raw_instances = payload.get("instances")
    if not isinstance(raw_instances, list) or any(not isinstance(item, dict) for item in raw_instances):
        raise ValueError("DECIMER response instances must be an array of objects.")
    expected_image_sha256 = request.get("image_sha256")
    response_image_sha256 = payload.get("image_sha256")
    if not _is_sha256(expected_image_sha256):
        raise ValueError("DECIMER request requires a valid image_sha256.")
    if not isinstance(response_image_sha256, str) or response_image_sha256 != expected_image_sha256:
        raise ValueError("DECIMER response image_sha256 does not exactly match the request.")
    return status, [dict(item) for item in raw_instances]


class JsonCommandDecimerSegmentationAdapter:
    """Run a pinned local JSON stdin/stdout segmentation worker once per Figure."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 300) -> None:
        if not command:
            raise ValueError("DECIMER segmentation command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        digest, artifacts = command_fingerprint(self.command)
        return {
            "name": "DECIMER-Image-Segmentation-OneShot",
            "worker_mode": "ONE_SHOT_COMPATIBILITY",
            "command": list(self.command),
            "command_fingerprint": digest,
            "command_artifact_sha256": artifacts,
            "adapter_source_sha256": sha256_file(Path(__file__).resolve()),
            "timeout_seconds": self.timeout_seconds,
        }

    def extract(self, request: dict[str, object]) -> DecimerSegmentationCandidateResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                text=False,
                env=utf8_subprocess_env(),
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
        try:
            status, instances = _validate_response(payload, request)
        except ValueError as exc:
            return self._failure("INVALID_OUTPUT", "DECIMER_SEGMENTATION_INVALID_OUTPUT", str(exc))
        if status not in {"CANDIDATES_AVAILABLE", "NO_STRUCTURES"}:
            return self._failure(
                status,
                "DECIMER_SEGMENTATION_NO_RESULT",
                "DECIMER segmentation runner returned an explicit non-success status.",
                {"runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}},
            )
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


class PersistentJsonlDecimerSegmentationAdapter:
    """One fingerprinted DECIMER segmentation worker for a whole stage."""

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        model_paths: tuple[Path, ...],
        startup_timeout_seconds: int = 360,
        inference_timeout_seconds: int = 300,
    ) -> None:
        self.worker = PersistentJsonlWorker(
            name="DECIMER-Image-Segmentation",
            command=command,
            model_paths=model_paths,
            startup_timeout_seconds=startup_timeout_seconds,
            inference_timeout_seconds=inference_timeout_seconds,
        )

    def provenance_config(self) -> dict[str, object]:
        return {
            **self.worker.provenance_config(),
            "adapter_source_sha256": sha256_file(Path(__file__).resolve()),
        }

    def extract(self, request: dict[str, object]) -> DecimerSegmentationCandidateResult:
        try:
            payload = self.worker.request(request)
        except PersistentWorkerTransportError as exc:
            status = "TIMEOUT" if "TIMEOUT" in exc.code else "MODEL_INFERENCE_FAILED"
            return self._failure(
                status,
                f"DECIMER_SEGMENTATION_{exc.code}",
                str(exc),
                {"stderr_tail": exc.stderr_tail[-1000:], "worker": self.worker.provenance_config()},
            )
        try:
            status, instances = _validate_response(payload, request)
        except ValueError as exc:
            return self._failure(
                "INVALID_OUTPUT",
                "DECIMER_SEGMENTATION_INVALID_OUTPUT",
                str(exc),
                {"worker": self.worker.provenance_config()},
            )
        runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        if status not in {"CANDIDATES_AVAILABLE", "NO_STRUCTURES"}:
            return self._failure(
                status,
                "DECIMER_SEGMENTATION_NO_RESULT",
                str(payload.get("message") or payload.get("error_message") or "DECIMER segmentation worker returned an explicit non-success status.")[:500],
                {"runtime": runtime, "stderr_tail": self.worker.stderr_tail[-1000:]},
            )
        if status == "CANDIDATES_AVAILABLE" and not instances:
            return self._failure(
                "INVALID_OUTPUT",
                "DECIMER_SEGMENTATION_EMPTY_SUCCESS",
                "DECIMER worker reported candidates but returned no instances.",
                {"runtime": runtime},
            )
        return DecimerSegmentationCandidateResult(
            status=status,
            backend={
                "name": "DECIMER-Image-Segmentation",
                "status": status,
                "worker_mode": "JSONL_PERSISTENT",
                "command_fingerprint": self.worker.command_fingerprint,
                "model_fingerprint": self.worker.model_fingerprint,
                "runtime": runtime,
            },
            instances=instances,
            issues=[],
        )

    def close(self) -> None:
        self.worker.close()

    def _failure(
        self,
        status: str,
        code: str,
        message: str,
        details: dict[str, object] | None = None,
    ) -> DecimerSegmentationCandidateResult:
        return DecimerSegmentationCandidateResult(
            status=status,
            backend={
                "name": "DECIMER-Image-Segmentation",
                "status": status,
                "worker_mode": "JSONL_PERSISTENT",
                "command_fingerprint": self.worker.command_fingerprint,
                "model_fingerprint": self.worker.model_fingerprint,
                "worker": self.worker.provenance_config(),
            },
            instances=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": details or {}}],
        )
