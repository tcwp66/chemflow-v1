"""File-based, blinded handoff for an independent visual reviewer.

The workflow never invokes a conversational model from this module.  It makes
an immutable, portable review package, validates a returned observation-only
response, and supplies that response to :class:`VisualStructureReviewer` on a
later deterministic run.  The response has no authority to alter a SMILES or
the graph-release flag; those remain controlled by the visual gate.
"""

from __future__ import annotations

import copy
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, sha256_file, sha256_value
from chem_workflow.modules.visual_reviewer.adapters import VisualReviewerResult, contains_forbidden_review_key
from chem_workflow.modules.visual_reviewer.topology_validator import (
    CONNECTIVITY_REVIEW_STATUS,
    DEPICTION_EQUIVALENCE_STATUS,
    STEREO_REVIEW_STATUS,
    TOPOLOGY_REVIEW_CONTRACT,
    is_orientation_only_reason,
    validate_topology_review,
)


FILE_REVIEW_PROTOCOL = "chem_workflow.file_visual_review"
FILE_REVIEW_PROTOCOL_VERSION = "1.3.0"
REQUEST_FILENAME = "visual_review_request.json"
RESPONSE_TEMPLATE_FILENAME = "visual_review_response.template.json"
RECEIPT_SCHEMA = "chem_workflow.file_visual_review_receipt"
REGISTRY_SCHEMA = "chem_workflow.file_visual_review_import_registry"

_IMAGE_ROLES = ("original_figure", "context_crop", "structure_crop", "rdkit_render")
_REVIEW_KEYS = {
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
_RESPONSE_KEYS = {
    "protocol",
    "protocol_version",
    "request_id",
    "bundle_sha256",
    "image_hashes",
    "reviewer_id",
    "reviewed_at",
    "review",
}
_BUNDLE_REQUIRED_KEYS = {
    "bundle_schema",
    "bundle_version",
    "review_id",
    "structure_id",
    "structure_context",
    "images",
    "symbol_definitions",
    "validation_summary",
    "arbitration_summary",
    "required_checks",
    "review_output_contract",
    "source_observation_task",
    "candidate_comparison_task",
    "topology_reference",
}
_BUNDLE_OPTIONAL_KEYS = {"crop_qc_summary", "visible_abbreviation_reference", "semantic_evidence"}
_DISALLOWED_BUNDLE_KEYS = {
    "smiles",
    "raw_smiles",
    "canonical_smiles",
    "canonical_smiles_isomeric",
    "candidate_id",
    "candidate_ids",
    "selection_source",
    "decision_reasons",
    "release_to_graph",
}


class FileReviewProtocolError(ValueError):
    """A file-review exchange did not satisfy its fail-closed contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _contains_disallowed_bundle_key(value: object) -> bool:
    """Bundle-specific scan that permits neutral symbol metadata.

    ``allow_dummy_atom_in_smiles`` and ``arbitration_summary`` are intentional
    evidence/context keys, not structure or decision payloads.  Response
    validation is stricter because a reviewer may not send either kind of key.
    """
    if isinstance(value, dict):
        return any(
            str(key).casefold() in _DISALLOWED_BUNDLE_KEYS or _contains_disallowed_bundle_key(nested)
            for key, nested in value.items()
        )
    if isinstance(value, list):
        return any(_contains_disallowed_bundle_key(item) for item in value)
    return False


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _load_object(path: Path, *, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileReviewProtocolError("FILE_NOT_FOUND", f"{label} does not exist: {path}")
    try:
        # Desktop review tools commonly save JSON as UTF-8 with a BOM.  It is
        # still JSON text, and accepting it here keeps the portable handoff
        # independent of a reviewer's editor without weakening any hash or
        # schema validation below.
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise FileReviewProtocolError("JSON_INVALID", f"Could not read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise FileReviewProtocolError("JSON_ROOT_INVALID", f"{label} must be a JSON object: {path}")
    return value


def _image_hash_map(bundle: dict[str, Any]) -> dict[str, str]:
    images = bundle.get("images")
    if not isinstance(images, list):
        raise FileReviewProtocolError("BUNDLE_IMAGES_INVALID", "Blind review bundle images must be a list.")
    result: dict[str, str] = {}
    for image in images:
        if not isinstance(image, dict):
            raise FileReviewProtocolError("BUNDLE_IMAGE_INVALID", "Blind review bundle contains a non-object image entry.")
        role = image.get("role")
        digest = image.get("sha256")
        if not isinstance(role, str) or role not in _IMAGE_ROLES or not isinstance(digest, str) or len(digest) != 64:
            raise FileReviewProtocolError("BUNDLE_IMAGE_INVALID", "Every review image must have a known role and SHA-256.")
        if role in result:
            raise FileReviewProtocolError("BUNDLE_IMAGE_DUPLICATE", f"Blind review bundle duplicates image role {role!r}.")
        result[role] = digest
    if set(result) != set(_IMAGE_ROLES):
        raise FileReviewProtocolError("BUNDLE_IMAGE_SET_INVALID", "Blind review bundle must contain exactly the four required review images.")
    return result


def _validate_semantic_evidence(value: object) -> None:
    """Keep paper/SI context read-only, bounded, and free of model state."""

    if value is None:
        return
    if not isinstance(value, list) or len(value) > 8:
        raise FileReviewProtocolError("BUNDLE_SEMANTIC_EVIDENCE_INVALID", "semantic_evidence must be a bounded list of at most eight source records.")
    allowed = {
        "evidence_id", "evidence_type", "document_role", "page", "bbox", "text", "text_sha256",
        "compound_labels", "reaction_labels", "confidence",
    }
    for row in value:
        if not isinstance(row, dict) or set(row) != allowed:
            raise FileReviewProtocolError("BUNDLE_SEMANTIC_EVIDENCE_INVALID", "A semantic evidence entry has missing or non-source fields.")
        if (
            not isinstance(row["evidence_id"], str)
            or not row["evidence_id"]
            or not isinstance(row["evidence_type"], str)
            or not row["evidence_type"]
            or not isinstance(row["document_role"], str)
            or not row["document_role"]
            or not isinstance(row["text"], str)
            or not row["text"]
            or len(row["text"]) > 1_200
            or not isinstance(row["text_sha256"], str)
            or len(row["text_sha256"]) != 64
            or not isinstance(row["compound_labels"], list)
            or not isinstance(row["reaction_labels"], list)
            or any(not isinstance(item, str) or not item for item in [*row["compound_labels"], *row["reaction_labels"]])
        ):
            raise FileReviewProtocolError("BUNDLE_SEMANTIC_EVIDENCE_INVALID", "A semantic evidence entry is malformed.")
        if row["page"] is not None and (not isinstance(row["page"], int) or isinstance(row["page"], bool) or row["page"] < 1):
            raise FileReviewProtocolError("BUNDLE_SEMANTIC_EVIDENCE_INVALID", "Semantic evidence page must be a positive integer or null.")
        if row["bbox"] is not None and (
            not isinstance(row["bbox"], list)
            or len(row["bbox"]) != 4
            or any(not isinstance(item, (int, float)) or isinstance(item, bool) for item in row["bbox"])
        ):
            raise FileReviewProtocolError("BUNDLE_SEMANTIC_EVIDENCE_INVALID", "Semantic evidence bbox must be a numeric four-value array or null.")
        if row["confidence"] is not None and (
            not isinstance(row["confidence"], (int, float))
            or isinstance(row["confidence"], bool)
            or not 0 <= row["confidence"] <= 1
        ):
            raise FileReviewProtocolError("BUNDLE_SEMANTIC_EVIDENCE_INVALID", "Semantic evidence confidence must be in [0, 1] or null.")


def _validate_blind_bundle(bundle: dict[str, Any]) -> None:
    if not _BUNDLE_REQUIRED_KEYS <= set(bundle) or set(bundle) - (_BUNDLE_REQUIRED_KEYS | _BUNDLE_OPTIONAL_KEYS):
        unknown = sorted(set(bundle) - (_BUNDLE_REQUIRED_KEYS | _BUNDLE_OPTIONAL_KEYS))
        missing = sorted(_BUNDLE_REQUIRED_KEYS - set(bundle))
        raise FileReviewProtocolError("BUNDLE_SCHEMA_INVALID", f"Blind review bundle has unknown={unknown} missing={missing} fields.")
    if bundle.get("bundle_schema") != "chem_workflow.visual_review_bundle":
        raise FileReviewProtocolError("BUNDLE_SCHEMA_INVALID", "Blind review bundle schema name is invalid.")
    if bundle.get("bundle_version") != TOPOLOGY_REVIEW_CONTRACT:
        raise FileReviewProtocolError(
            "BUNDLE_VERSION_INVALID",
            f"Blind review bundle must use the current structural-audit contract {TOPOLOGY_REVIEW_CONTRACT!r}.",
        )
    if not isinstance(bundle.get("structure_id"), str) or not bundle["structure_id"]:
        raise FileReviewProtocolError("BUNDLE_STRUCTURE_INVALID", "Blind review bundle structure_id is missing.")
    if _contains_disallowed_bundle_key(bundle):
        raise FileReviewProtocolError("BUNDLE_SCOPE_VIOLATION", "Blind review bundle contains a structure/candidate/release field.")
    _validate_semantic_evidence(bundle.get("semantic_evidence"))
    _image_hash_map(bundle)


def portable_review_request(bundle: dict[str, Any]) -> dict[str, Any]:
    """Build a path-free, hash-bound request from a current blind bundle."""

    _validate_blind_bundle(bundle)
    portable = copy.deepcopy(bundle)
    portable_images: list[dict[str, str]] = []
    for image in bundle["images"]:
        portable_images.append({"role": str(image["role"]), "sha256": str(image["sha256"])})
    portable["images"] = portable_images
    bundle_sha256 = sha256_value(portable)
    image_hashes = _image_hash_map(bundle)
    topology_anchors = bundle.get("topology_reference", {}).get("anchors", [])
    allowed_anchor_ids = [
        str(anchor["anchor_id"])
        for anchor in topology_anchors
        if isinstance(anchor, dict) and isinstance(anchor.get("anchor_id"), str)
    ]
    request_id = "vfr_" + sha256_value(
        {
            "protocol": FILE_REVIEW_PROTOCOL,
            "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
            "bundle_sha256": bundle_sha256,
            "image_hashes": image_hashes,
        }
    )[:24]
    return {
        "protocol": FILE_REVIEW_PROTOCOL,
        "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        "request_id": request_id,
        "bundle_sha256": bundle_sha256,
        "structure_id": str(bundle["structure_id"]),
        "prompt_version": str(bundle["bundle_version"]),
        "blind_bundle": portable,
        "image_hashes": image_hashes,
        "reviewer_instructions": [
            "First inspect only original_figure, context_crop, and structure_crop; record source aromaticity, source-anchor, and wedge/hash evidence before viewing RDKit output.",
            "Use blind_bundle.semantic_evidence only as label-bound paper/SI corroboration. It may expose a contradiction in ring size, chain continuation, aryl attachment position, named ester group, or reported stereochemistry, but it never authorizes a molecular graph, SMILES, candidate selection, or release decision.",
            "Then compare the frozen source observation with the RDKit render and topology reference.",
            "Do not generate, alter, select, or return a SMILES string or molecular graph.",
            "Do not return a release decision; report only the required visual checks.",
            "Ignore global rotation, translation, ring orientation, and non-stereo mirror layouts. A mismatch must state an anchor-based connection, bond-order, ring, atom/charge, or stereo relation.",
            "A six-membered outline, bromine, or chemistry expectation is not aromaticity evidence. Use AROMATICITY_UNRESOLVED when bond orders are unclear.",
            "If blind_bundle.visible_abbreviation_reference is present, a display label that is visibly present in the source and exactly listed there may be compared to its fixed visual expansion. Use CONTROLLED_ABBREVIATION_REFERENCE for that limited aromaticity evidence. Do not infer any abbreviation absent from the source or the reference.",
            "If aromaticity mismatches, report the visible double-bond count and positions in source_aromaticity_observations.",
            "For every visible ring, count drawn vertices and trace each exterior attachment before comparing the RDKit render. For every carbonyl, trace the next atom so a one-carbon chain difference cannot be hidden by a similar overall silhouette.",
            "A CONNECTIVITY_VISUAL_PASS must include MATCH anchor_comparisons for every component, unique heteroatom, ring system, and ring-substitution point listed in blind_bundle.topology_reference. State ring vertex count and the attachment relationship in each relevant description; a generic whole-component assertion is insufficient.",
            "Return exactly one semantic_evidence_assessments entry for every blind_bundle.semantic_evidence record. A contradiction in a named ring size, chain continuation, aryl locant, ester group, or reported stereochemistry must be reported as CONTRADICTION_WITH_RENDER and cannot accompany CONNECTIVITY_VISUAL_PASS.",
            "Each source_anchor_observations entry must use an exact anchor_id from response_contract.allowed_anchor_ids and a direct [x1, y1, x2, y2] source_region array; do not invent source-prefixed identifiers or wrap the bbox in another object.",
            "When reporting source_aromaticity_observations, each entry needs ring_id, visible_double_bond_count, double_bond_position_evidence, aromaticity_observation, aromaticity_evidence_kind, and evidence. If bond order cannot be observed, use visible_double_bond_count=null, AROMATICITY_UNRESOLVED, and aromaticity_evidence_kind=NONE. An empty list is allowed only when no ring observation is being asserted.",
            "For each RDKit stereo anchor, report source_region, render_region, source_mark, render_mark, and a local SAME_CONFIGURATION or OPPOSITE_CONFIGURATION relation in stereo_geometry_observations. A solid-versus-hashed wedge alone is not a mismatch after a valid redraw.",
            "If evidence is insufficient, use CONNECTIVITY_EVIDENCE_INSUFFICIENT or STEREO_EVIDENCE_INSUFFICIENT as appropriate.",
            "A confidence value never substitutes for a required anchor comparison. If any required anchor cannot be compared, return CONNECTIVITY_EVIDENCE_INSUFFICIENT.",
        ],
        "response_contract": {
            "connectivity_statuses": sorted(CONNECTIVITY_REVIEW_STATUS),
            "stereo_statuses": sorted(STEREO_REVIEW_STATUS),
            "depiction_statuses": sorted(DEPICTION_EQUIVALENCE_STATUS),
            "required_review_fields": sorted(_REVIEW_KEYS),
            "allowed_anchor_ids": allowed_anchor_ids,
            "source_anchor_observation_schema": {"anchor_id": "one allowed_anchor_ids value", "source_region": "[x1, y1, x2, y2]", "observed_feature": "non-empty anchor-based observation", "confidence": "number in [0,1]"},
            "source_aromaticity_observation_schema": {"ring_id": "non-empty string", "visible_double_bond_count": "non-negative integer or null", "double_bond_position_evidence": "non-empty list[str]", "aromaticity_observation": "AROMATIC|NON_AROMATIC|AROMATICITY_UNRESOLVED", "aromaticity_evidence_kind": "ALTERNATING_DOUBLE_BONDS|AROMATIC_CIRCLE|EXPLICIT_TEXT_DEFINITION|CONTROLLED_ABBREVIATION_REFERENCE|NONE", "evidence": "non-empty list[str]"},
            "semantic_evidence_assessment_schema": {"evidence_id": "one exact blind_bundle.semantic_evidence evidence_id", "status": "CONSISTENT_WITH_RENDER|CONTRADICTION_WITH_RENDER|NOT_STRUCTURE_DETERMINATIVE|EVIDENCE_INSUFFICIENT", "source_text_observation": "non-empty source-text observation", "comparison_rationale": "non-empty image/text comparison rationale", "confidence": "number in [0,1]"},
            "forbidden": ["SMILES", "candidate selection", "arbitration decision", "release decision", "structure modification"],
        },
    }


def _safe_image_filename(role: str, source: Path) -> str:
    suffix = source.suffix.casefold()
    if suffix not in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}:
        suffix = ".png"
    return f"{role}{suffix}"


def _response_template(request: dict[str, Any]) -> dict[str, Any]:
    topology = request.get("blind_bundle", {}).get("topology_reference", {})
    anchors = topology.get("anchors", []) if isinstance(topology, dict) else []
    anchor_comparisons = [
        {
            "anchor_id": str(anchor["anchor_id"]),
            "source_region": [1, 1, 2, 2],
            "render_region": [1, 1, 2, 2],
            "local_relationship_description": "No valid local source-to-render comparison was recorded.",
            "comparison_status": "UNRESOLVED",
            "confidence": 0.0,
        }
        for anchor in anchors
        if isinstance(anchor, dict) and isinstance(anchor.get("anchor_id"), str)
    ]
    stereo_geometry_observations = [
        {
            "anchor_id": str(anchor["anchor_id"]),
            "status": "UNRESOLVED",
            "geometry_type": "WEDGE_HASH",
            "source_region": [1, 1, 2, 2],
            "render_region": [1, 1, 2, 2],
            "source_mark": "SOLID_WEDGE",
            "render_mark": "SOLID_WEDGE",
            "configuration_relation": "UNRESOLVED",
            "local_relationship_description": "No valid source-to-render stereo geometry comparison was recorded.",
            "confidence": 0.0,
        }
        for anchor in anchors
        if isinstance(anchor, dict) and anchor.get("anchor_type") == "STEREO_CENTER_OR_BOND" and isinstance(anchor.get("anchor_id"), str)
    ]
    return {
        "protocol": FILE_REVIEW_PROTOCOL,
        "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        "request_id": request["request_id"],
        "bundle_sha256": request["bundle_sha256"],
        "image_hashes": request["image_hashes"],
        "reviewer_id": "",
        "reviewed_at": "",
        "review": {
            "connectivity_review_status": "CONNECTIVITY_EVIDENCE_INSUFFICIENT",
            "stereo_review_status": "STEREO_UNRESOLVED" if stereo_geometry_observations else "STEREO_NOT_APPLICABLE",
            "depiction_equivalence_status": "DEPICTION_COMPARISON_UNRESOLVED",
            "mismatch_categories": [],
            "anchor_comparisons": anchor_comparisons,
            "subgraph_equivalence": {"subgraph_equivalence_status": "UNRESOLVED", "exchangeable_subgraph_pairs": [], "non_equivalent_subgraph_conflicts": []},
            "mismatch_evidence": [],
            "source_aromaticity_observations": [],
            "source_anchor_observations": [],
            "stereo_geometry_observations": stereo_geometry_observations,
            "semantic_evidence_assessments": [],
            "missing_in_render": [],
            "extra_in_render": [],
            "unexplained_differences": [],
            "confidence": None,
            "reviewer_model": "",
            "prompt_version": request["prompt_version"],
        },
    }


class FileVisualReviewExporter:
    """Create a portable, blinded file package from an existing review bundle."""

    def export(self, *, bundle_path: Path, package_root: Path) -> dict[str, Any]:
        bundle_path = bundle_path.resolve()
        bundle = _load_object(bundle_path, label="review bundle")
        _validate_blind_bundle(bundle)
        request = portable_review_request(bundle)
        package_dir = (package_root.resolve() / request["request_id"]).resolve()
        if package_dir.exists():
            raise FileReviewProtocolError("PACKAGE_ALREADY_EXISTS", f"Review package already exists: {package_dir}")
        package_dir.mkdir(parents=True, exist_ok=False)
        images_dir = package_dir / "images"
        images_dir.mkdir()
        image_files: list[dict[str, Any]] = []
        try:
            for image in bundle["images"]:
                source_value = image.get("path")
                source = Path(source_value) if isinstance(source_value, str) else None
                if source is None or not source.is_file():
                    raise FileReviewProtocolError("SOURCE_IMAGE_MISSING", f"Review image for {image.get('role')!r} is unavailable.")
                actual_hash = sha256_file(source)
                if actual_hash != image["sha256"]:
                    raise FileReviewProtocolError("SOURCE_IMAGE_HASH_MISMATCH", f"Review image hash changed for {image['role']!r}.")
                destination = images_dir / _safe_image_filename(str(image["role"]), source)
                shutil.copy2(source, destination)
                image_files.append({"role": image["role"], "file": str(destination.relative_to(package_dir)).replace("\\", "/"), "sha256": actual_hash})
            request["images"] = sorted(image_files, key=lambda item: str(item["role"]))
            atomic_write_json(package_dir / REQUEST_FILENAME, request)
            atomic_write_json(package_dir / RESPONSE_TEMPLATE_FILENAME, _response_template(request))
        except Exception:
            # Keep an incomplete package visible rather than silently deleting
            # evidence.  Its missing request file prevents it from being used.
            raise
        return {
            "status": "EXPORTED",
            "package_dir": str(package_dir),
            "request_path": str((package_dir / REQUEST_FILENAME).resolve()),
            "response_template_path": str((package_dir / RESPONSE_TEMPLATE_FILENAME).resolve()),
            "request_id": request["request_id"],
            "bundle_sha256": request["bundle_sha256"],
            "image_hashes": request["image_hashes"],
        }


def _require_exact_keys(value: dict[str, Any], expected: set[str], *, code: str, label: str) -> None:
    if set(value) != expected:
        raise FileReviewProtocolError(code, f"{label} has unknown={sorted(set(value) - expected)} missing={sorted(expected - set(value))} fields.")


def _validate_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise FileReviewProtocolError("REVIEWED_AT_INVALID", "Review response needs a nonempty reviewed_at timestamp.")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise FileReviewProtocolError("REVIEWED_AT_INVALID", "reviewed_at must be ISO-8601.") from exc
    return value


def _is_bbox(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 4
        and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)
        and value[0] < value[2]
        and value[1] < value[3]
    )


def _valid_source_anchor_observations(items: object, known_anchor_ids: set[str]) -> bool:
    if not isinstance(items, list) or not items:
        return False
    for item in items:
        if not isinstance(item, dict) or item.get("anchor_id") not in known_anchor_ids:
            return False
        if not _is_bbox(item.get("source_region")):
            return False
        observed = item.get("observed_feature")
        if not isinstance(observed, str) or not observed.strip() or is_orientation_only_reason(observed):
            return False
        confidence = item.get("confidence")
        if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
            return False
    return True


def _validate_review(
    review: object,
    *,
    prompt_version: str,
    topology_reference: dict[str, Any],
    stereo_expected: bool,
    allow_controlled_abbreviation_reference: bool,
) -> dict[str, Any]:
    if not isinstance(review, dict):
        raise FileReviewProtocolError("REVIEW_INVALID", "Review response review must be an object.")
    _require_exact_keys(review, _REVIEW_KEYS, code="REVIEW_SCHEMA_INVALID", label="Review object")
    if contains_forbidden_review_key(review):
        raise FileReviewProtocolError("REVIEW_SCOPE_VIOLATION", "Review response attempted to return structure, candidate, arbitration, or release data.")
    if review.get("connectivity_review_status") not in CONNECTIVITY_REVIEW_STATUS:
        raise FileReviewProtocolError("CONNECTIVITY_REVIEW_STATUS_INVALID", "connectivity_review_status is invalid.")
    if review.get("stereo_review_status") not in STEREO_REVIEW_STATUS:
        raise FileReviewProtocolError("STEREO_REVIEW_STATUS_INVALID", "stereo_review_status is invalid.")
    if review.get("depiction_equivalence_status") not in DEPICTION_EQUIVALENCE_STATUS:
        raise FileReviewProtocolError("DEPICTION_EQUIVALENCE_STATUS_INVALID", "depiction_equivalence_status is invalid.")
    observations = review["source_aromaticity_observations"]
    if not isinstance(observations, list) or not _valid_source_aromaticity_observations(observations, allow_controlled_abbreviation_reference=allow_controlled_abbreviation_reference):
        raise FileReviewProtocolError("SOURCE_AROMATICITY_INVALID", "source_aromaticity_observations is missing or invalid.")
    if review["connectivity_review_status"] == "BOND_ORDER_MISMATCH" and not review["mismatch_evidence"]:
        raise FileReviewProtocolError("BOND_ORDER_MISMATCH_EVIDENCE_REQUIRED", "A bond-order mismatch needs typed mismatch evidence.")
    known_anchor_ids = {
        str(item.get("anchor_id"))
        for item in topology_reference.get("anchors", [])
        if isinstance(item, dict) and isinstance(item.get("anchor_id"), str)
    }
    if not _valid_source_anchor_observations(review["source_anchor_observations"], known_anchor_ids):
        raise FileReviewProtocolError("SOURCE_ANCHORS_INVALID", "source_anchor_observations must be a list.")
    if not isinstance(review["anchor_comparisons"], list) or not isinstance(review["mismatch_evidence"], list):
        raise FileReviewProtocolError("TOPOLOGY_EVIDENCE_INVALID", "anchor_comparisons and mismatch_evidence must be lists.")
    if not isinstance(review["subgraph_equivalence"], dict):
        raise FileReviewProtocolError("SUBGRAPH_EQUIVALENCE_INVALID", "subgraph_equivalence must be an object.")
    if not isinstance(review["mismatch_categories"], list) or not all(isinstance(value, str) for value in review["mismatch_categories"]):
        raise FileReviewProtocolError("MISMATCH_CATEGORIES_INVALID", "mismatch_categories must be a list of strings.")
    for field in ("missing_in_render", "extra_in_render", "unexplained_differences"):
        if not isinstance(review[field], list) or not all(isinstance(item, str) for item in review[field]):
            raise FileReviewProtocolError("REVIEW_LIST_INVALID", f"{field} must be a list of strings.")
    confidence = review["confidence"]
    if confidence is not None and (not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1):
        raise FileReviewProtocolError("REVIEW_CONFIDENCE_INVALID", "confidence must be a number from 0 to 1 or null.")
    if not isinstance(review["reviewer_model"], str) or not review["reviewer_model"]:
        raise FileReviewProtocolError("REVIEWER_MODEL_INVALID", "reviewer_model must be declared.")
    if review["prompt_version"] != prompt_version:
        raise FileReviewProtocolError("PROMPT_VERSION_MISMATCH", "Review response prompt_version does not match the blinded request.")
    validation = validate_topology_review(
        review,
        topology=topology_reference,
        stereo_expected=stereo_expected,
    )
    if validation.status == "DEPICTION_ORIENTATION_REASON_REJECTED":
        raise FileReviewProtocolError(
            "DEPICTION_ORIENTATION_REASON_REJECTED",
            "A mismatch reason based only on screen orientation cannot be accepted as structural evidence.",
        )
    if validation.status != "VALID" or validation.normalized_review is None:
        raise FileReviewProtocolError(
            "TOPOLOGY_REVIEW_VALIDATION_FAILED",
            f"Review does not satisfy the topology-first contract: {', '.join(validation.issues) or validation.status}",
        )
    return copy.deepcopy(validation.normalized_review)


def _valid_source_aromaticity_observations(items: list[object], *, allow_controlled_abbreviation_reference: bool = False) -> bool:
    for item in items:
        if not isinstance(item, dict):
            return False
        required = {"ring_id", "visible_double_bond_count", "double_bond_position_evidence", "aromaticity_observation", "evidence"}
        if not required <= set(item):
            return False
        if not isinstance(item["ring_id"], str) or not item["ring_id"]:
            return False
        count = item["visible_double_bond_count"]
        if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
            return False
        if not isinstance(item["double_bond_position_evidence"], list) or not all(isinstance(value, str) and value for value in item["double_bond_position_evidence"]):
            return False
        observation = item["aromaticity_observation"]
        if observation not in {"AROMATIC", "NON_AROMATIC", "AROMATICITY_UNRESOLVED"}:
            return False
        evidence_kind = item.get("aromaticity_evidence_kind", "ALTERNATING_DOUBLE_BONDS" if count is not None else "NONE")
        if evidence_kind not in {"ALTERNATING_DOUBLE_BONDS", "AROMATIC_CIRCLE", "EXPLICIT_TEXT_DEFINITION", "CONTROLLED_ABBREVIATION_REFERENCE", "NONE"}:
            return False
        if evidence_kind == "CONTROLLED_ABBREVIATION_REFERENCE" and not allow_controlled_abbreviation_reference:
            return False
        if observation == "AROMATIC" and not (count == 3 or evidence_kind in {"AROMATIC_CIRCLE", "EXPLICIT_TEXT_DEFINITION", "CONTROLLED_ABBREVIATION_REFERENCE"}):
            return False
        if observation == "AROMATICITY_UNRESOLVED" and (count is not None or evidence_kind != "NONE"):
            return False
        if not isinstance(item["evidence"], list) or not all(isinstance(value, str) and value for value in item["evidence"]):
            return False
    return True


def _has_aromaticity_mismatch_evidence(items: list[dict[str, Any]]) -> bool:
    return any(item.get("visible_double_bond_count") is not None and bool(item.get("double_bond_position_evidence")) for item in items)


def _load_registry(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"registry_schema": REGISTRY_SCHEMA, "protocol_version": FILE_REVIEW_PROTOCOL_VERSION, "imports": {}}
    value = _load_object(path, label="file-review import registry")
    if value.get("registry_schema") != REGISTRY_SCHEMA or value.get("protocol_version") != FILE_REVIEW_PROTOCOL_VERSION or not isinstance(value.get("imports"), dict):
        raise FileReviewProtocolError("IMPORT_REGISTRY_INVALID", "Import registry does not match the file-review protocol.")
    return value


class FileVisualReviewImporter:
    """Validate a review response and record one immutable import receipt."""

    def import_response(
        self,
        *,
        package_dir: Path,
        response_path: Path,
        receipt_path: Path,
        registry_path: Path,
    ) -> dict[str, Any]:
        package_dir = package_dir.resolve()
        request = _load_object(package_dir / REQUEST_FILENAME, label="file-review request")
        _require_exact_keys(
            request,
            {
                "protocol", "protocol_version", "request_id", "bundle_sha256", "structure_id", "prompt_version", "blind_bundle",
                "image_hashes", "reviewer_instructions", "response_contract", "images",
            },
            code="REQUEST_SCHEMA_INVALID",
            label="File-review request",
        )
        if request.get("protocol") != FILE_REVIEW_PROTOCOL or request.get("protocol_version") != FILE_REVIEW_PROTOCOL_VERSION:
            raise FileReviewProtocolError("REQUEST_PROTOCOL_INVALID", "File-review request protocol does not match this importer.")
        if not isinstance(request.get("blind_bundle"), dict):
            raise FileReviewProtocolError("REQUEST_BUNDLE_INVALID", "File-review request lacks a portable blind bundle.")
        _validate_blind_bundle(request["blind_bundle"])
        derived = portable_review_request(request["blind_bundle"])
        for field in ("request_id", "bundle_sha256", "structure_id", "prompt_version", "image_hashes"):
            if request.get(field) != derived.get(field):
                raise FileReviewProtocolError("REQUEST_HASH_INVALID", f"File-review request {field} does not match its blind bundle.")
        image_files = request.get("images")
        if not isinstance(image_files, list) or {item.get("role") for item in image_files if isinstance(item, dict)} != set(_IMAGE_ROLES):
            raise FileReviewProtocolError("REQUEST_IMAGES_INVALID", "File-review request image manifest is incomplete.")
        for item in image_files:
            if not isinstance(item, dict) or not isinstance(item.get("file"), str) or not isinstance(item.get("sha256"), str):
                raise FileReviewProtocolError("REQUEST_IMAGES_INVALID", "File-review request has an invalid image manifest item.")
            image_path = (package_dir / item["file"]).resolve()
            if package_dir not in image_path.parents or not image_path.is_file() or sha256_file(image_path) != item["sha256"]:
                raise FileReviewProtocolError("REQUEST_IMAGE_HASH_INVALID", f"Portable review image does not match its manifest: {item.get('role')!r}.")

        response = _load_object(response_path.resolve(), label="file-review response")
        _require_exact_keys(response, _RESPONSE_KEYS, code="RESPONSE_SCHEMA_INVALID", label="File-review response")
        if contains_forbidden_review_key(response):
            raise FileReviewProtocolError("RESPONSE_SCOPE_VIOLATION", "File-review response attempted to alter structure/candidate/arbitration/release data.")
        for field in ("protocol", "protocol_version", "request_id", "bundle_sha256", "image_hashes"):
            if response.get(field) != request.get(field):
                raise FileReviewProtocolError("RESPONSE_BINDING_MISMATCH", f"File-review response {field} does not match its request.")
        if not isinstance(response.get("reviewer_id"), str) or not response["reviewer_id"]:
            raise FileReviewProtocolError("REVIEWER_ID_INVALID", "Review response needs a declared reviewer_id.")
        reviewed_at = _validate_timestamp(response.get("reviewed_at"))
        bundle_topology = request["blind_bundle"].get("topology_reference")
        if not isinstance(bundle_topology, dict):
            raise FileReviewProtocolError("REQUEST_TOPOLOGY_REFERENCE_INVALID", "File-review request does not contain a valid topology reference.")
        validation_summary = request["blind_bundle"].get("validation_summary")
        stereo_expected = bool(validation_summary.get("stereo_present")) if isinstance(validation_summary, dict) else False
        review = _validate_review(
            response.get("review"),
            prompt_version=str(request["prompt_version"]),
            topology_reference=bundle_topology,
            stereo_expected=stereo_expected,
            allow_controlled_abbreviation_reference=isinstance(request["blind_bundle"].get("visible_abbreviation_reference"), dict),
        )
        response_sha256 = sha256_file(response_path.resolve())
        registry_path = registry_path.resolve()
        registry = _load_registry(registry_path)
        imports = registry["imports"]
        request_id = str(request["request_id"])
        if request_id in imports:
            prior = imports[request_id]
            prior_hash = prior.get("response_sha256") if isinstance(prior, dict) else None
            code = "RESPONSE_ALREADY_IMPORTED" if prior_hash == response_sha256 else "REQUEST_ALREADY_HAS_RESPONSE"
            raise FileReviewProtocolError(code, f"Review request {request_id} already has an accepted import.")
        receipt = {
            "receipt_schema": RECEIPT_SCHEMA,
            "protocol": FILE_REVIEW_PROTOCOL,
            "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
            "status": "ACCEPTED",
            "request_id": request_id,
            "bundle_sha256": request["bundle_sha256"],
            "structure_id": request["structure_id"],
            "prompt_version": request["prompt_version"],
            "image_hashes": request["image_hashes"],
            "reviewer_id": response["reviewer_id"],
            "reviewed_at": reviewed_at,
            "imported_at": _now(),
            "response_sha256": response_sha256,
            "review": review,
        }
        if receipt_path.exists():
            raise FileReviewProtocolError("RECEIPT_ALREADY_EXISTS", f"Receipt destination already exists: {receipt_path}")
        atomic_write_json(receipt_path.resolve(), receipt)
        imports[request_id] = {
            "bundle_sha256": request["bundle_sha256"],
            "response_sha256": response_sha256,
            "receipt_path": str(receipt_path.resolve()),
            "imported_at": receipt["imported_at"],
        }
        atomic_write_json(registry_path, registry)
        return receipt


class ImportedFileVisualReviewer:
    """Replay one or more validated receipts against their exact blind bundles.

    Each received bundle is routed solely by ``structure_id`` and then checked
    against the complete hash-bound receipt.  A missing or duplicate receipt
    affects only that bundle; it cannot cause another reviewed structure to
    inherit an observation or a release recommendation.
    """

    def __init__(self, receipt_paths: Path | tuple[Path, ...] | list[Path]) -> None:
        paths = (receipt_paths,) if isinstance(receipt_paths, Path) else tuple(receipt_paths)
        if not paths:
            raise ValueError("At least one accepted file-review receipt is required.")
        self.receipt_paths = tuple(path.resolve() for path in paths)

    def _matching_receipt(self, expected: dict[str, Any]) -> dict[str, Any] | VisualReviewerResult:
        matches: list[dict[str, Any]] = []
        for receipt_path in self.receipt_paths:
            try:
                receipt = _load_object(receipt_path, label="accepted file-review receipt")
            except FileReviewProtocolError as exc:
                return VisualReviewerResult("INVALID", None, exc.code, str(exc))
            if receipt.get("structure_id") == expected.get("structure_id"):
                matches.append(receipt)
        if not matches:
            return VisualReviewerResult(
                "INVALID",
                None,
                "RECEIPT_NOT_AVAILABLE_FOR_STRUCTURE",
                "No accepted file-review receipt is available for the current blinded structure bundle.",
            )
        if len(matches) != 1:
            return VisualReviewerResult(
                "INVALID",
                None,
                "RECEIPT_DUPLICATE_FOR_STRUCTURE",
                "More than one accepted file-review receipt targets the current structure; review evidence is ambiguous.",
            )
        return matches[0]

    def provenance_config(self) -> dict[str, object]:
        if len(self.receipt_paths) == 1:
            return {
                "kind": "file_visual_review_receipt",
                "receipt_path": str(self.receipt_paths[0]),
                "protocol": FILE_REVIEW_PROTOCOL,
                "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
            }
        return {
            "kind": "file_visual_review_receipts",
            "receipt_paths": [str(path) for path in self.receipt_paths],
            "protocol": FILE_REVIEW_PROTOCOL,
            "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        }

    def review(self, bundle: dict[str, Any]) -> VisualReviewerResult:
        try:
            expected = portable_review_request(bundle)
            receipt = self._matching_receipt(expected)
            if isinstance(receipt, VisualReviewerResult):
                return receipt
            expected_keys = {
                "receipt_schema", "protocol", "protocol_version", "status", "request_id", "bundle_sha256", "structure_id",
                "prompt_version", "image_hashes", "reviewer_id", "reviewed_at", "imported_at", "response_sha256", "review",
            }
            _require_exact_keys(receipt, expected_keys, code="RECEIPT_SCHEMA_INVALID", label="Accepted file-review receipt")
            if receipt.get("receipt_schema") != RECEIPT_SCHEMA or receipt.get("protocol") != FILE_REVIEW_PROTOCOL or receipt.get("protocol_version") != FILE_REVIEW_PROTOCOL_VERSION or receipt.get("status") != "ACCEPTED":
                raise FileReviewProtocolError("RECEIPT_PROTOCOL_INVALID", "Accepted file-review receipt is not valid for this protocol.")
            for field in ("request_id", "bundle_sha256", "structure_id", "prompt_version", "image_hashes"):
                if receipt.get(field) != expected.get(field):
                    raise FileReviewProtocolError("RECEIPT_BINDING_MISMATCH", f"Accepted receipt {field} does not bind to the current blind bundle.")
            topology = bundle.get("topology_reference")
            if not isinstance(topology, dict):
                raise FileReviewProtocolError("RECEIPT_TOPOLOGY_REFERENCE_INVALID", "Current blind bundle lacks a topology reference.")
            validation_summary = bundle.get("validation_summary")
            stereo_expected = bool(validation_summary.get("stereo_present")) if isinstance(validation_summary, dict) else False
            review = _validate_review(
                receipt.get("review"),
                prompt_version=str(expected["prompt_version"]),
                topology_reference=topology,
                stereo_expected=stereo_expected,
                allow_controlled_abbreviation_reference=isinstance(bundle.get("visible_abbreviation_reference"), dict),
            )
            return VisualReviewerResult("SUCCESS", review, None, None)
        except FileReviewProtocolError as exc:
            return VisualReviewerResult("INVALID", None, exc.code, str(exc))
        except Exception as exc:
            return VisualReviewerResult("INVALID", None, "RECEIPT_INVALID", f"{type(exc).__name__}: {exc}")
