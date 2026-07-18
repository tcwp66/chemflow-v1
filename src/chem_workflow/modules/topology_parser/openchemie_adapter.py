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


def _as_candidate_list(payload: dict[str, object], key: str) -> list[dict[str, object]]:
    value = payload.get(key, [])
    return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []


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

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False),
                capture_output=True,
                text=True,
                check=False,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return self._failure("TIMEOUT", "OPENCHEMIE_IMAGE_CANDIDATE_TIMEOUT", "OpenChemIE image runner timed out.")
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
        status = str(payload.get("status") or "CANDIDATES_AVAILABLE")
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


class OpenChemIEMolDetectHttpAdapter:
    """Adapter for the existing local ``/locate`` MolDetect service.

    It is intentionally partial: a response only supplies structure-region
    candidates.  Callers receive explicit capability issues for arrows,
    conditions and local labels rather than invented topology information.
    """

    def __init__(self, endpoint: str, timeout_seconds: int = 180) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        image_path_value = request.get("image_path")
        if not isinstance(image_path_value, str) or not Path(image_path_value).is_file():
            return self._failure("INPUT_MISSING", "FIGURE_IMAGE_MISSING", "Figure image required by OpenChemIE MolDetect is missing.")
        image_path = Path(image_path_value)
        raw = image_path.read_bytes()
        payload = {
            "request_id": request.get("request_id"),
            "image": {"base64": base64.b64encode(raw).decode("ascii"), "sha256": sha256_file(image_path)},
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
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            return self._failure("FAILED", "OPENCHEMIE_MOLDETECT_FAILED", f"OpenChemIE MolDetect request failed: {type(exc).__name__}: {exc}")
        if not isinstance(response_payload, dict):
            return self._failure("INVALID_OUTPUT", "OPENCHEMIE_MOLDETECT_INVALID", "MolDetect response is not a JSON object.")
        regions = _as_candidate_list(response_payload, "regions")
        return OpenChemIEImageCandidateResult(
            status="CANDIDATES_PARTIAL",
            backend={
                "name": "OpenChemIE-MolDetect",
                "status": "CANDIDATES_PARTIAL",
                "endpoint": self.endpoint,
                "engine": response_payload.get("engine"),
                "engine_version": response_payload.get("engine_version"),
                "checkpoint_sha256": response_payload.get("checkpoint_sha256"),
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
            backend={"name": "OpenChemIE-MolDetect", "status": status, "endpoint": self.endpoint},
            structure_regions=[],
            arrows=[],
            condition_regions=[],
            label_observations=[],
            reaction_candidates=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": {}}],
        )
