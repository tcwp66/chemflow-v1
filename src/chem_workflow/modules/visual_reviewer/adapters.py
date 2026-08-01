"""Declared JSON boundaries for rendering and independent visual review."""

from __future__ import annotations

import base64
import binascii
import json
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol

from chem_workflow.modules.visual_reviewer.topology_validator import TOPOLOGY_REVIEW_CONTRACT


@dataclass(frozen=True)
class RenderResult:
    status: str
    png_bytes: bytes | None
    rdkit_version: str | None
    audit_summary: dict[str, Any] | None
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
                input=json.dumps(request, ensure_ascii=False),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
                text=True,
                encoding="utf-8",
                errors="strict",
            )
        except subprocess.TimeoutExpired:
            return RenderResult("FAILED", None, None, None, "RDKIT_RENDER_TIMEOUT", f"RDKit rendering exceeded {self.timeout_seconds} seconds.")
        except UnicodeError as exc:
            return RenderResult("FAILED", None, None, None, "RDKIT_RENDER_UTF8_DECODE_FAILED", f"RDKit renderer output was not strict UTF-8: {type(exc).__name__}.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "RDKit render runner failed.").strip()[:500]
            return RenderResult("FAILED", None, None, None, "RDKIT_RENDER_RUNNER_FAILED", message)
        try:
            payload = json.loads(completed.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return RenderResult("FAILED", None, None, None, "RDKIT_RENDER_INVALID_OUTPUT", "RDKit renderer did not return a JSON object.")
        if payload.get("status") != "SUCCESS":
            return RenderResult(
                "FAILED",
                None,
                payload.get("rdkit_version") if isinstance(payload.get("rdkit_version"), str) else None,
                None,
                str(payload.get("error_code") or "RDKIT_RENDER_FAILED"),
                str(payload.get("error_message") or "RDKit rendering returned an explicit failure."),
            )
        encoded = payload.get("png_base64")
        if not isinstance(encoded, str):
            return RenderResult("FAILED", None, None, None, "RDKIT_RENDER_INVALID_OUTPUT", "RDKit renderer returned no png_base64 field.")
        try:
            image = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            image = b""
        if not image:
            return RenderResult("FAILED", None, None, None, "RDKIT_RENDER_INVALID_OUTPUT", "RDKit renderer returned invalid PNG bytes.")
        audit_summary = payload.get("audit_summary")
        if not isinstance(audit_summary, dict):
            return RenderResult("FAILED", None, None, None, "RDKIT_AUDIT_SUMMARY_MISSING", "RDKit renderer returned no deterministic audit summary.")
        return RenderResult(
            "SUCCESS",
            image,
            payload.get("rdkit_version") if isinstance(payload.get("rdkit_version"), str) else None,
            audit_summary,
            None,
            None,
        )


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
_ALLOWED_TOPOLOGY_RESPONSE_KEYS = {
    "connectivity_review_status",
    "stereo_review_status",
    "depiction_equivalence_status",
    "mismatch_categories",
    "anchor_comparisons",
    "subgraph_equivalence",
    "mismatch_evidence",
    "missing_in_render",
    "extra_in_render",
    "unexplained_differences",
    "confidence",
    "reviewer_model",
    "prompt_version",
    "source_aromaticity_observations",
    "source_anchor_observations",
    "stereo_geometry_observations",
    "semantic_evidence_assessments",
}
_SOURCE_STEREO_MARKS = {"SOLID_WEDGE", "HASHED_WEDGE", "PLAIN_DOUBLE_BOND", "CROSSED_DOUBLE_BOND"}


def _is_bbox(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)
        and value[0] < value[2]
        and value[1] < value[3]
    )


def _valid_source_stereo_observations(items: object) -> bool:
    """Check a source-only wedge/hash observation before render comparison."""

    if not isinstance(items, list):
        return False
    for item in items:
        if not isinstance(item, dict) or set(item) != {"source_region", "source_mark", "observed_feature", "confidence"}:
            return False
        if not _is_bbox(item.get("source_region")) or item.get("source_mark") not in _SOURCE_STEREO_MARKS:
            return False
        observed = item.get("observed_feature")
        confidence = item.get("confidence")
        if not isinstance(observed, str) or not observed.strip() or not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
            return False
    return True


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
        return {"command": list(self.command), "timeout_seconds": self.timeout_seconds, "contract": TOPOLOGY_REVIEW_CONTRACT}

    def review(self, bundle: dict[str, Any]) -> VisualReviewerResult:
        if bundle.get("bundle_version") != TOPOLOGY_REVIEW_CONTRACT:
            return VisualReviewerResult(
                "INVALID",
                None,
                "VISUAL_REVIEW_CONTRACT_VERSION_MISMATCH",
                f"Visual review bundle must use {TOPOLOGY_REVIEW_CONTRACT}.",
            )
        source_task = bundle.get("source_observation_task")
        comparison_task = bundle.get("candidate_comparison_task")
        if not isinstance(source_task, dict) or not isinstance(comparison_task, dict):
            return VisualReviewerResult("INVALID", None, "SOURCE_FIRST_TASK_MISSING", "Visual review bundle must define source and comparison tasks.")
        source_request = {
            "operation": "visual_source_observation",
            "prompt_version": TOPOLOGY_REVIEW_CONTRACT,
            "instructions": [
                "Inspect original source images and the supplied label-bound paper/SI evidence only. Do not view a render, structure string, candidate, or graph summary.",
                "Paper/SI evidence is corroboration only: use it to flag a visible contradiction in ring size, chain continuation, aryl attachment position, named ester group, or reported stereochemistry. It does not authorize reconstructing a molecular graph or a SMILES.",
                "Record anchors by local chemical feature, ring/chain membership, bond endpoint, or stereo mark. Never use left/right/up/down as an anchor identity.",
                "For every visible wedge, hashed wedge, or stereogenic double-bond mark, record source_region, source_mark, local attachment evidence, and confidence. Do not infer R/S from pixels.",
                "Record visible double-bond count and positions for each ring. A six-membered outline, bromine, or chemical expectation is not aromaticity evidence.",
                "For every visible ring, count its drawn vertices and identify each visible exterior attachment. For every carbonyl, trace whether the adjacent atom continues a chain or belongs to a ring. These are source observations, not a SMILES reconstruction.",
                "Do not generate, modify, select, or return a SMILES string.",
            ],
            "task": source_task,
            "semantic_evidence": bundle.get("semantic_evidence", []),
            "images": [image for image in bundle.get("images", []) if isinstance(image, dict) and image.get("role") in {"original_figure", "context_crop", "structure_crop"}],
        }
        source_payload = self._invoke(source_request)
        if isinstance(source_payload, VisualReviewerResult):
            return source_payload
        if source_payload.get("status") != "SUCCESS":
            return VisualReviewerResult("INVALID", None, str(source_payload.get("error_code") or "SOURCE_OBSERVATION_FAILED"), str(source_payload.get("error_message") or "Source observation must return status=SUCCESS."))
        source_observation = source_payload.get("source_aromaticity_observations")
        source_anchors = source_payload.get("source_anchor_observations")
        source_stereo = source_payload.get("source_stereo_observations")
        if not isinstance(source_observation, list) or not isinstance(source_anchors, list) or not _valid_source_stereo_observations(source_stereo) or contains_forbidden_review_key(source_payload):
            return VisualReviewerResult("SCOPE_VIOLATION" if contains_forbidden_review_key(source_payload) else "INVALID", None, "SOURCE_OBSERVATION_INVALID", "Source observation must be a visual-only list and may not contain structure authority.")
        comparison_request = {
            "operation": "visual_structure_comparison",
            "prompt_version": TOPOLOGY_REVIEW_CONTRACT,
            "instructions": [
                "Compare the frozen source observation against the supplied RDKit render and topology reference.",
                "Do not generate, modify, select, or return a SMILES string.",
                "Do not return a release decision; report visual observations only.",
                "Return connectivity_review_status, stereo_review_status, depiction_equivalence_status, anchor_comparisons, subgraph_equivalence, and mismatch_evidence. A screen orientation or layout difference is not a structural mismatch.",
                "Bind each stereo_geometry_observation to a frozen source wedge/hash. A source solid wedge and a render hashed wedge may be SAME_CONFIGURATION when their local attachment relationships agree.",
                "A connectivity pass is valid only when every component, unique heteroatom, ring-system, and ring-substitution anchor in topology_reference has a source-to-render MATCH comparison. State ring vertex count and attachment relationship; a whole-component assertion is insufficient.",
                "For every supplied semantic_evidence record, return one semantic_evidence_assessments entry. If a named ring size, chain length, aryl locant, ester group, or reported stereochemistry conflicts with the visible source and RDKit render, mark CONTRADICTION_WITH_RENDER and do not claim a connectivity pass.",
                "Confidence never substitutes for a required anchor comparison. If an anchor cannot be verified, return CONNECTIVITY_EVIDENCE_INSUFFICIENT.",
            ],
            "source_aromaticity_observations": source_observation,
            "source_anchor_observations": source_anchors,
            "source_stereo_observations": source_stereo,
            "task": comparison_task,
            "bundle": bundle,
        }
        payload = self._invoke(comparison_request)
        if isinstance(payload, VisualReviewerResult):
            return payload
        if contains_forbidden_review_key(payload):
            return VisualReviewerResult("SCOPE_VIOLATION", None, "REVIEWER_SCOPE_VIOLATION", "Visual reviewer attempted to return a structure or release field.")
        if payload.get("status") != "SUCCESS" or not isinstance(payload.get("review"), dict):
            return VisualReviewerResult("INVALID", None, str(payload.get("error_code") or "REVIEWER_INVALID_OUTPUT"), str(payload.get("error_message") or "Visual reviewer must return status=SUCCESS and review object."))
        review = dict(payload["review"])
        unknown = set(review) - _ALLOWED_TOPOLOGY_RESPONSE_KEYS
        if unknown:
            return VisualReviewerResult("INVALID", None, "REVIEWER_OUTPUT_FIELD_NOT_ALLOWED", f"Visual reviewer returned fields outside the topology observation contract: {sorted(unknown)}")
        if "source_aromaticity_observations" in review and review["source_aromaticity_observations"] != source_observation:
            return VisualReviewerResult("INVALID", None, "SOURCE_OBSERVATION_REWRITTEN", "Comparison may not overwrite the source-first observation.")
        if "source_anchor_observations" in review and review["source_anchor_observations"] != source_anchors:
            return VisualReviewerResult("INVALID", None, "SOURCE_ANCHOR_OBSERVATION_REWRITTEN", "Comparison may not overwrite the source-first anchor observation.")
        geometry_observations = review.get("stereo_geometry_observations")
        if not isinstance(geometry_observations, list):
            return VisualReviewerResult("INVALID", None, "STEREO_GEOMETRY_OBSERVATIONS_MISSING", "Comparison must return stereo_geometry_observations.")
        frozen_source_marks = {
            (tuple(item["source_region"]), item["source_mark"])
            for item in source_stereo
            if isinstance(item, dict)
        }
        for item in geometry_observations:
            if not isinstance(item, dict):
                return VisualReviewerResult("INVALID", None, "STEREO_GEOMETRY_OBSERVATION_INVALID", "A stereo geometry observation must be an object.")
            source_region = item.get("source_region")
            source_mark = item.get("source_mark")
            if (not isinstance(source_region, list) or (tuple(source_region), source_mark) not in frozen_source_marks):
                return VisualReviewerResult("INVALID", None, "SOURCE_STEREO_OBSERVATION_REWRITTEN", "Stereo comparison must bind to a frozen source wedge/hash observation.")
        review["source_aromaticity_observations"] = source_observation
        review["source_anchor_observations"] = source_anchors
        return VisualReviewerResult("SUCCESS", review, None, None)

    def _invoke(self, request: dict[str, Any]) -> dict[str, Any] | VisualReviewerResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
                text=True,
                encoding="utf-8",
                errors="strict",
            )
        except subprocess.TimeoutExpired:
            return VisualReviewerResult("TIMEOUT", None, "REVIEWER_TIMEOUT", f"Visual reviewer exceeded {self.timeout_seconds} seconds.")
        except UnicodeError as exc:
            return VisualReviewerResult("INVALID", None, "REVIEWER_UTF8_DECODE_FAILED", f"Visual reviewer output was not strict UTF-8: {type(exc).__name__}.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "Visual reviewer failed.").strip()[:500]
            return VisualReviewerResult("FAILED", None, "REVIEWER_FAILED", message)
        try:
            payload = json.loads(completed.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return VisualReviewerResult("INVALID", None, "REVIEWER_INVALID_OUTPUT", "Visual reviewer did not return a JSON object.")
        return payload


class DisabledVisualReviewer:
    """Safe default: no external visual evidence means no graph release."""

    def provenance_config(self) -> dict[str, object]:
        return {"status": "NOT_CONFIGURED", "contract": TOPOLOGY_REVIEW_CONTRACT}

    def review(self, bundle: dict[str, Any]) -> VisualReviewerResult:
        del bundle
        return VisualReviewerResult("NOT_CONFIGURED", None, "REVIEWER_NOT_CONFIGURED", "No independent multimodal visual-review command was configured.")
