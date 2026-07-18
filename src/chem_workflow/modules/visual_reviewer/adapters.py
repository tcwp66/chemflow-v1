"""Declared JSON boundaries for rendering and independent visual review."""

from __future__ import annotations

import base64
import binascii
import json
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class RenderResult:
    status: str
    png_bytes: bytes | None
    rdkit_version: str | None
    error_code: str | None
    error_message: str | None


class StructureRenderer(Protocol):
    def render(self, canonical_smiles: str) -> RenderResult: ...

    def provenance_config(self) -> dict[str, object]: ...


class JsonCommandRdkitStructureRenderer:
    """Run a pinned RDKit JSON worker. It has no SMILES-rewrite operation."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("RDKit render command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        return {"command": list(self.command), "timeout_seconds": self.timeout_seconds, "operation": "render_structure"}

    def render(self, canonical_smiles: str) -> RenderResult:
        request = {"operation": "render_structure", "canonical_smiles": canonical_smiles, "width": 900, "height": 650}
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return RenderResult("FAILED", None, None, "RDKIT_RENDER_TIMEOUT", f"RDKit rendering exceeded {self.timeout_seconds} seconds.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"RDKit render runner failed.").decode("utf-8", errors="replace").strip()[:500]
            return RenderResult("FAILED", None, None, "RDKIT_RENDER_RUNNER_FAILED", message)
        try:
            payload = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return RenderResult("FAILED", None, None, "RDKIT_RENDER_INVALID_OUTPUT", "RDKit renderer did not return a JSON object.")
        if payload.get("status") != "SUCCESS":
            return RenderResult(
                "FAILED",
                None,
                payload.get("rdkit_version") if isinstance(payload.get("rdkit_version"), str) else None,
                str(payload.get("error_code") or "RDKIT_RENDER_FAILED"),
                str(payload.get("error_message") or "RDKit rendering returned an explicit failure."),
            )
        encoded = payload.get("png_base64")
        if not isinstance(encoded, str):
            return RenderResult("FAILED", None, None, "RDKIT_RENDER_INVALID_OUTPUT", "RDKit renderer returned no png_base64 field.")
        try:
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            image = b""
        if not image:
            return RenderResult("FAILED", None, None, "RDKIT_RENDER_INVALID_OUTPUT", "RDKit renderer returned invalid PNG bytes.")
        return RenderResult("SUCCESS", image, payload.get("rdkit_version") if isinstance(payload.get("rdkit_version"), str) else None, None, None)


@dataclass(frozen=True)
class VisualReviewerResult:
    status: str
    review: dict[str, Any] | None
    error_code: str | None
    error_message: str | None


class VisualReviewer(Protocol):
    def review(self, bundle: dict[str, Any]) -> VisualReviewerResult: ...

    def provenance_config(self) -> dict[str, object]: ...


_FORBIDDEN_RESPONSE_KEYS = {
    "smiles",
    "new_smiles",
    "proposed_smiles",
    "selected_smiles",
    "canonical_smiles",
    "candidate_selection",
    "selected_candidate_id",
    "release_to_graph",
}

_FORBIDDEN_RESPONSE_KEY_FRAGMENTS = (
    "smiles",
    "candidate",
    "arbitration",
    "release",
)


def contains_forbidden_review_key(value: object) -> bool:
    """Reject any attempt to return structure/arbitration/release authority.

    The exact-key list keeps the historic command adapter compatible, while
    fragments close common bypasses such as ``candidate_id`` and
    ``release_status``.  ``reviewer_model`` deliberately remains allowed.
    """
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = str(key).casefold()
            if (
                normalized in _FORBIDDEN_RESPONSE_KEYS
                or any(fragment in normalized for fragment in _FORBIDDEN_RESPONSE_KEY_FRAGMENTS)
                or contains_forbidden_review_key(nested)
            ):
                return True
    elif isinstance(value, list):
        return any(contains_forbidden_review_key(item) for item in value)
    return False


class JsonCommandVisualReviewer:
    """A bounded independent multimodal task with a schema-limited response.

    The command is intentionally supplied by deployment.  This package does
    not call a conversational assistant or infer a result when no reviewer is
    configured.  The command receives a blinded review bundle only.
    """

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 180) -> None:
        if not command:
            raise ValueError("Visual-review command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        return {"command": list(self.command), "timeout_seconds": self.timeout_seconds, "contract": "visual-review-v1-blinded"}

    def review(self, bundle: dict[str, Any]) -> VisualReviewerResult:
        request = {
            "operation": "visual_structure_review",
            "prompt_version": "visual-review-v1-blinded",
            "instructions": [
                "Compare images and supplied symbol evidence only.",
                "Do not generate, modify, select, or return a SMILES string.",
                "Do not return a release decision; report visual observations only.",
            ],
            "bundle": bundle,
        }
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return VisualReviewerResult("TIMEOUT", None, "REVIEWER_TIMEOUT", f"Visual reviewer exceeded {self.timeout_seconds} seconds.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"Visual reviewer failed.").decode("utf-8", errors="replace").strip()[:500]
            return VisualReviewerResult("FAILED", None, "REVIEWER_FAILED", message)
        try:
            payload = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return VisualReviewerResult("INVALID", None, "REVIEWER_INVALID_OUTPUT", "Visual reviewer did not return a JSON object.")
        if contains_forbidden_review_key(payload):
            return VisualReviewerResult("SCOPE_VIOLATION", None, "REVIEWER_SCOPE_VIOLATION", "Visual reviewer attempted to return a structure or release field.")
        if payload.get("status") != "SUCCESS" or not isinstance(payload.get("review"), dict):
            return VisualReviewerResult("INVALID", None, str(payload.get("error_code") or "REVIEWER_INVALID_OUTPUT"), str(payload.get("error_message") or "Visual reviewer must return status=SUCCESS and review object."))
        return VisualReviewerResult("SUCCESS", payload["review"], None, None)


class DisabledVisualReviewer:
    """Safe default: no external visual evidence means no graph release."""

    def provenance_config(self) -> dict[str, object]:
        return {"status": "NOT_CONFIGURED", "contract": "visual-review-v1-blinded"}

    def review(self, bundle: dict[str, Any]) -> VisualReviewerResult:
        del bundle
        return VisualReviewerResult("NOT_CONFIGURED", None, "REVIEWER_NOT_CONFIGURED", "No independent multimodal visual-review command was configured.")
