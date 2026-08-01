"""Narrow candidate-only boundary for OpenChemIE image tooling.

OpenChemIE's locally installed MolDetect capability currently returns molecular
region candidates only.  It does *not* expose an audited reaction-arrow or
MolCoref API in this environment.  This adapter keeps that limitation explicit:
missing arrow/condition/label candidates are never filled from structure looks.
"""

from __future__ import annotations

import base64
import json
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from chem_workflow.io import sha256_file
from chem_workflow.modules._persistent_jsonl import (
    PersistentJsonlWorker,
    PersistentWorkerTransportError,
    command_fingerprint,
)
from chem_workflow.subprocess_utils import UTF8_ENCODING, utf8_subprocess_env


@dataclass(frozen=True)
class OpenChemIEImageCandidateResult:
    status: str
    backend: dict[str, object]
    structure_regions: list[dict[str, object]]
    arrows: list[dict[str, object]]
    condition_regions: list[dict[str, object]]
    label_observations: list[dict[str, object]]
    reaction_candidates: list[dict[str, object]]
    issues: list[dict[str, object]]


class OpenChemIEImageCandidateProvider(Protocol):
    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult: ...


class DisabledOpenChemIEImageAdapter:
    """Default stage configuration: preserve figures but fabricate no detections."""

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        del request
        return OpenChemIEImageCandidateResult(
            status="NOT_CONFIGURED",
            backend={"name": "OpenChemIE", "status": "NOT_CONFIGURED"},
            structure_regions=[],
            arrows=[],
            condition_regions=[],
            label_observations=[],
            reaction_candidates=[],
            issues=[],
        )


_CANDIDATE_LIST_KEYS = (
    "structure_regions",
    "arrows",
    "condition_regions",
    "label_observations",
    "reaction_candidates",
)


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdefABCDEF" for character in value)


def _as_candidate_list(payload: dict[str, object], key: str) -> list[dict[str, object]]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"OpenChemIE response field {key!r} must be an array of objects.")
    return [dict(item) for item in value]


def _validate_candidate_response(payload: dict[str, object], request: dict[str, object]) -> str:
    status = payload.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("OpenChemIE response requires an explicit non-empty status string.")
    expected_request_id = request.get("request_id")
    response_request_id = payload.get("request_id")
    if not isinstance(expected_request_id, str) or not expected_request_id.strip():
        raise ValueError("OpenChemIE request requires a non-empty request_id.")
    if not isinstance(response_request_id, str) or response_request_id != expected_request_id:
        raise ValueError("OpenChemIE response request_id does not exactly match the request.")
    runtime = payload.get("runtime")
    if not isinstance(runtime, dict):
        raise ValueError("OpenChemIE response requires a runtime object.")
    for key in _CANDIDATE_LIST_KEYS:
        _as_candidate_list(payload, key)
    expected_image_sha256 = request.get("image_sha256")
    response_image_sha256 = payload.get("image_sha256")
    if not _is_sha256(expected_image_sha256):
        raise ValueError("OpenChemIE request requires a valid image_sha256.")
    if not isinstance(response_image_sha256, str) or response_image_sha256 != expected_image_sha256:
        raise ValueError("OpenChemIE response image_sha256 does not exactly match the request.")
    return status


def _manifest_declared_checkpoint(path: Path) -> str | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    for key in ("checkpoint_sha256", "model_fingerprint", "model_weight_sha256"):
        candidate = value.get(key)
        if _is_sha256(candidate):
            return str(candidate).lower()
    return None


class JsonCommandOpenChemIEImageAdapter:
    """Stable stdin/stdout adapter for a pinned local topology candidate runner.

    The runner receives a JSON object containing a figure image path/hash and
    only returns candidate geometry.  The accepted payload keys are
    ``structure_regions``, ``arrows``, ``condition_regions``,
    ``label_observations`` and ``reaction_candidates``.  The workflow checks
    all geometry and mapping decisions deterministically.
    """

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 180) -> None:
        if not command:
            raise ValueError("OpenChemIE image candidate command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        digest, artifacts = command_fingerprint(self.command)
        return {
            "name": "OpenChemIE-Image-OneShot",
            "worker_mode": "ONE_SHOT_COMPATIBILITY",
            "command": list(self.command),
            "command_fingerprint": digest,
            "command_artifact_sha256": artifacts,
            "adapter_source_sha256": sha256_file(Path(__file__).resolve()),
            "timeout_seconds": self.timeout_seconds,
        }

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding=UTF8_ENCODING,
                errors="strict",
                env=utf8_subprocess_env(),
                check=False,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return self._failure("TIMEOUT", "OPENCHEMIE_IMAGE_CANDIDATE_TIMEOUT", "OpenChemIE image runner timed out.")
        except UnicodeError:
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_IMAGE_CANDIDATE_INVALID_UTF8", "OpenChemIE image runner stdout was not valid UTF-8.")
        if completed.returncode != 0:
            return self._failure(
                "FAILED",
                "OPENCHEMIE_IMAGE_CANDIDATE_FAILED",
                (completed.stderr or completed.stdout or "OpenChemIE image runner failed.").strip()[:500],
                {"returncode": completed.returncode},
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            payload = None
        if not isinstance(payload, dict):
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_IMAGE_CANDIDATE_INVALID", "OpenChemIE image runner did not return a JSON object.")
        try:
            status = _validate_candidate_response(payload, request)
        except ValueError as exc:
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_IMAGE_CANDIDATE_INVALID", str(exc))
        if status not in {"CANDIDATES_AVAILABLE", "CANDIDATES_PARTIAL"}:
            return self._failure(
                status,
                "OPENCHEMIE_IMAGE_CANDIDATE_NO_RESULT",
                "OpenChemIE image runner returned an explicit non-success status.",
                {"runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}},
            )
        return OpenChemIEImageCandidateResult(
            status=status,
            backend={
                "name": "OpenChemIE",
                "status": status,
                "command": list(self.command),
                "runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {},
            },
            structure_regions=_as_candidate_list(payload, "structure_regions"),
            arrows=_as_candidate_list(payload, "arrows"),
            condition_regions=_as_candidate_list(payload, "condition_regions"),
            label_observations=_as_candidate_list(payload, "label_observations"),
            reaction_candidates=_as_candidate_list(payload, "reaction_candidates"),
            issues=[],
        )

    def _failure(self, status: str, code: str, message: str, details: dict[str, object] | None = None) -> OpenChemIEImageCandidateResult:
        return OpenChemIEImageCandidateResult(
            status=status,
            backend={"name": "OpenChemIE", "status": status, "command": list(self.command)},
            structure_regions=[],
            arrows=[],
            condition_regions=[],
            label_observations=[],
            reaction_candidates=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": details or {}}],
        )


class PersistentJsonlOpenChemIEImageAdapter:
    """Persistent UTF-8 JSONL OpenChemIE image-candidate adapter.

    The worker is shared across every Figure in one topology stage.  A
    transport interruption receives one bounded fresh-process retry; a model
    response such as ``MODEL_INFERENCE_FAILED`` is preserved as evidence and
    is never retried or converted to an empty candidate success.
    """

    def __init__(
        self,
        command: tuple[str, ...],
        *,
        model_paths: tuple[Path, ...],
        startup_timeout_seconds: int = 360,
        inference_timeout_seconds: int = 180,
    ) -> None:
        self.worker = PersistentJsonlWorker(
            name="OpenChemIE-Image",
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

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        try:
            payload = self.worker.request(request)
        except PersistentWorkerTransportError as exc:
            status = "TIMEOUT" if "TIMEOUT" in exc.code else "FAILED"
            return self._failure(
                status,
                f"OPENCHEMIE_IMAGE_{exc.code}",
                str(exc),
                {"stderr_tail": exc.stderr_tail[-1000:], "worker": self.worker.provenance_config()},
            )
        try:
            status = _validate_candidate_response(payload, request)
        except ValueError as exc:
            return self._failure(
                "INVALID_OUTPUT",
                "OPENCHEMIE_IMAGE_CANDIDATE_INVALID",
                str(exc),
                {"worker": self.worker.provenance_config()},
            )
        runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        if status not in {"CANDIDATES_AVAILABLE", "CANDIDATES_PARTIAL"}:
            return self._failure(
                status,
                "OPENCHEMIE_IMAGE_CANDIDATE_NO_RESULT",
                str(payload.get("message") or payload.get("error_message") or "OpenChemIE image worker returned an explicit non-success status.")[:500],
                {"runtime": runtime, "stderr_tail": self.worker.stderr_tail[-1000:]},
            )
        return OpenChemIEImageCandidateResult(
            status=status,
            backend={
                "name": "OpenChemIE",
                "status": status,
                "worker_mode": "JSONL_PERSISTENT",
                "command_fingerprint": self.worker.command_fingerprint,
                "model_fingerprint": self.worker.model_fingerprint,
                "runtime": runtime,
            },
            structure_regions=_as_candidate_list(payload, "structure_regions"),
            arrows=_as_candidate_list(payload, "arrows"),
            condition_regions=_as_candidate_list(payload, "condition_regions"),
            label_observations=_as_candidate_list(payload, "label_observations"),
            reaction_candidates=_as_candidate_list(payload, "reaction_candidates"),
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
    ) -> OpenChemIEImageCandidateResult:
        return OpenChemIEImageCandidateResult(
            status=status,
            backend={
                "name": "OpenChemIE",
                "status": status,
                "worker_mode": "JSONL_PERSISTENT",
                "command_fingerprint": self.worker.command_fingerprint,
                "model_fingerprint": self.worker.model_fingerprint,
                "worker": self.worker.provenance_config(),
            },
            structure_regions=[],
            arrows=[],
            condition_regions=[],
            label_observations=[],
            reaction_candidates=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": details or {}}],
        )


class OpenChemIEMolDetectHttpAdapter:
    """Adapter for the existing local ``/locate`` MolDetect service.

    It is intentionally partial: a response only supplies structure-region
    candidates.  Callers receive explicit capability issues for arrows,
    conditions and local labels rather than invented topology information.
    """

    def __init__(
        self,
        endpoint: str,
        timeout_seconds: int = 180,
        *,
        service_manifest_path: Path | None = None,
        expected_service_manifest_sha256: str | None = None,
        expected_checkpoint_sha256: str | None = None,
    ) -> None:
        if service_manifest_path is None and expected_service_manifest_sha256 is None:
            raise ValueError(
                "OpenChemIE HTTP backend requires an immutable service manifest path or manifest SHA-256."
            )
        self.endpoint = endpoint.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.service_manifest_path = service_manifest_path.resolve() if service_manifest_path is not None else None
        if self.service_manifest_path is not None and not self.service_manifest_path.is_file():
            raise ValueError(f"OpenChemIE service manifest does not exist: {self.service_manifest_path}")
        if expected_checkpoint_sha256 is not None and not _is_sha256(expected_checkpoint_sha256):
            raise ValueError("OpenChemIE expected checkpoint identity must be a 64-character SHA-256 value.")
        if expected_service_manifest_sha256 is not None and not _is_sha256(expected_service_manifest_sha256):
            raise ValueError("OpenChemIE expected service-manifest identity must be a 64-character SHA-256 value.")
        computed_manifest_sha256 = (
            sha256_file(self.service_manifest_path) if self.service_manifest_path is not None else None
        )
        normalized_manifest_sha256 = (
            expected_service_manifest_sha256.lower() if expected_service_manifest_sha256 is not None else None
        )
        if computed_manifest_sha256 is not None and normalized_manifest_sha256 is not None and computed_manifest_sha256 != normalized_manifest_sha256:
            raise ValueError("OpenChemIE service manifest file does not match the expected manifest SHA-256.")
        self.service_manifest_sha256 = computed_manifest_sha256 or normalized_manifest_sha256
        declared = _manifest_declared_checkpoint(self.service_manifest_path) if self.service_manifest_path is not None else None
        self.expected_checkpoint_sha256 = (
            expected_checkpoint_sha256.lower() if expected_checkpoint_sha256 is not None else declared
        )
        self.checkpoint_hash = self.expected_checkpoint_sha256 or self.service_manifest_sha256

    def provenance_config(self) -> dict[str, object]:
        return {
            "name": "OpenChemIE-MolDetect-HTTP",
            "worker_mode": "HTTP_PERSISTENT_SERVICE",
            "endpoint": self.endpoint,
            "timeout_seconds": self.timeout_seconds,
            "service_manifest_path": str(self.service_manifest_path) if self.service_manifest_path is not None else None,
            "service_manifest_sha256": self.service_manifest_sha256,
            "expected_checkpoint_sha256": self.expected_checkpoint_sha256,
            "checkpoint_hash": self.checkpoint_hash,
            "adapter_source_sha256": sha256_file(Path(__file__).resolve()),
        }

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            return self._failure("INVALID_INPUT", "OPENCHEMIE_MOLDETECT_REQUEST_ID_INVALID", "MolDetect request requires a non-empty string request_id.")
        image_path_value = request.get("image_path")
        if not isinstance(image_path_value, str) or not Path(image_path_value).is_file():
            return self._failure("INPUT_MISSING", "FIGURE_IMAGE_MISSING", "Figure image required by OpenChemIE MolDetect is missing.")
        image_path = Path(image_path_value)
        raw = image_path.read_bytes()
        image_sha256 = sha256_file(image_path)
        if not _is_sha256(request.get("image_sha256")) or request.get("image_sha256") != image_sha256:
            return self._failure("INPUT_HASH_MISMATCH", "OPENCHEMIE_MOLDETECT_INPUT_HASH_MISMATCH", "Figure image SHA-256 does not match the MolDetect request.")
        payload = {
            "request_id": request_id,
            "image": {"base64": base64.b64encode(raw).decode("ascii"), "sha256": image_sha256},
        }
        encoded = json.dumps(payload).encode("utf-8")
        http_request = urllib.request.Request(
            f"{self.endpoint}/locate",
            data=encoded,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(http_request, timeout=self.timeout_seconds) as response:
                raw_response = response.read().decode("utf-8")
            response_payload = json.loads(raw_response)
        except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError, OSError) as exc:
            return self._failure("FAILED", "OPENCHEMIE_MOLDETECT_FAILED", f"OpenChemIE MolDetect request failed: {type(exc).__name__}: {exc}")
        if not isinstance(response_payload, dict):
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_INVALID", "MolDetect response is not a JSON object.")
        status = response_payload.get("status")
        if not isinstance(status, str) or not status.strip():
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_INVALID", "MolDetect response requires an explicit non-empty status string.")
        response_request_id = response_payload.get("request_id")
        if not isinstance(response_request_id, str) or response_request_id != request_id:
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_REQUEST_ID_MISMATCH", "MolDetect response request_id does not exactly match the request.")
        response_image_sha256 = response_payload.get("image_sha256")
        if not isinstance(response_image_sha256, str) or response_image_sha256 != image_sha256:
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_IMAGE_HASH_MISMATCH", "MolDetect response image_sha256 does not match the request.")
        manifest_attestation = response_payload.get("service_manifest_sha256", response_payload.get("manifest_sha256"))
        if self.service_manifest_sha256 is not None and manifest_attestation != self.service_manifest_sha256:
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_MANIFEST_MISMATCH", "MolDetect response service-manifest attestation does not match the declared manifest.")
        checkpoint_attestation = response_payload.get("checkpoint_sha256")
        if self.expected_checkpoint_sha256 is not None and (
            not _is_sha256(checkpoint_attestation)
            or str(checkpoint_attestation).lower() != self.expected_checkpoint_sha256
        ):
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_CHECKPOINT_MISMATCH", "MolDetect response checkpoint SHA-256 does not match the declared identity.")
        if self.expected_checkpoint_sha256 is None and checkpoint_attestation is not None:
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_CHECKPOINT_UNBOUND", "MolDetect returned a checkpoint attestation that cannot be validated against the declared identity.")
        raw_regions = response_payload.get("regions")
        if not isinstance(raw_regions, list) or any(not isinstance(item, dict) for item in raw_regions):
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_INVALID", "MolDetect regions must be an array of objects.")
        if status not in {"CANDIDATES_AVAILABLE", "CANDIDATES_PARTIAL"}:
            return self._failure(status, "OPENCHEMIE_MOLDETECT_NO_RESULT", "MolDetect returned an explicit non-success status.")
        regions = [dict(item) for item in raw_regions]
        return OpenChemIEImageCandidateResult(
            status="CANDIDATES_PARTIAL",
            backend={
                "name": "OpenChemIE-MolDetect",
                "status": "CANDIDATES_PARTIAL",
                "endpoint": self.endpoint,
                "engine": response_payload.get("engine"),
                "engine_version": response_payload.get("engine_version"),
                "checkpoint_sha256": response_payload.get("checkpoint_sha256"),
                "service_manifest_sha256": self.service_manifest_sha256,
            },
            structure_regions=regions,
            arrows=[],
            condition_regions=[],
            label_observations=[],
            reaction_candidates=[],
            issues=[
                {
                    "code": "OPENCHEMIE_MOLDETECT_TOPOLOGY_CAPABILITY_UNAVAILABLE",
                    "message": "The local MolDetect endpoint returns structure regions only; arrows, conditions, and label observations remain unresolved.",
                    "severity": "INFO",
                    "details": {},
                }
            ],
        )

    def _failure(self, status: str, code: str, message: str) -> OpenChemIEImageCandidateResult:
        return OpenChemIEImageCandidateResult(
            status=status,
            backend={
                "name": "OpenChemIE-MolDetect",
                "status": status,
                "endpoint": self.endpoint,
                "service_manifest_sha256": self.service_manifest_sha256,
                "checkpoint_hash": self.checkpoint_hash,
            },
            structure_regions=[],
            arrows=[],
            condition_regions=[],
            label_observations=[],
            reaction_candidates=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": {}}],
        )
