"""Candidate-arbitration and non-releasing multimodal review contract."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.structure_arbitration"

COMPARISON_STATUS = [
    "DUAL_OCSR_EXACT_PASS",
    "DUAL_OCSR_ISOMORPHIC_PASS",
    "DUAL_OCSR_CONFLICT",
    "SINGLE_VALID_CANDIDATE",
    "OCSR_BOTH_FAILED",
    "STEREO_CONFLICT",
    "CROP_GATE_REVIEW",
    "RDKIT_UNAVAILABLE",
    "REVIEW_REQUIRED",
]

AI_REVIEW_STATUS = [
    "NOT_REQUESTED",
    "AI_SELECTED_A",
    "AI_SELECTED_B",
    "AI_BOTH_EQUIVALENT",
    "AI_NEITHER_MATCHES",
    "AI_PROPOSED_CANDIDATE",
    "AI_EVIDENCE_INSUFFICIENT",
    "AI_REVIEW_CONFLICT",
]

BACKRENDER_STATUS = ["NOT_REQUESTED", "BACKRENDER_REVIEW_PASS", "BACKRENDER_REVIEW_FAILED", "STEREO_UNRESOLVED", "HUMAN_REVIEW_REQUIRED"]

AI_REVIEW_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["structure_id", "review_status", "used_for_release", "candidate_labels", "action", "confidence", "visible_evidence", "mismatch_locations", "notes", "review_image_path"],
    "properties": {
        "structure_id": {"type": "string", "minLength": 1},
        "review_status": {"enum": AI_REVIEW_STATUS},
        "used_for_release": {"const": False},
        "candidate_labels": {"type": "object", "required": ["A", "B"], "properties": {"A": {"type": ["string", "null"]}, "B": {"type": ["string", "null"]}}, "additionalProperties": False},
        "action": {"type": ["string", "null"]},
        "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "visible_evidence": {"type": "array", "items": {"type": "string"}},
        "mismatch_locations": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": ["string", "null"]},
        "review_image_path": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

BACKRENDER_REVIEW_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["structure_id", "review_status", "checks", "stereo_unresolved", "notes", "review_image_path"],
    "properties": {
        "structure_id": {"type": "string", "minLength": 1},
        "review_status": {"enum": BACKRENDER_STATUS},
        "checks": {"type": ["object", "null"]},
        "stereo_unresolved": {"type": "boolean"},
        "notes": {"type": ["string", "null"]},
        "review_image_path": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

REVIEW_QUEUE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["structure_id", "segment_id", "reason", "crop_status", "candidate_a_id", "candidate_b_id", "allowed_actions", "review_package", "release_to_final"],
    "properties": {
        "structure_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "reason": {"type": "string", "minLength": 1},
        "crop_status": {"type": ["string", "null"]},
        "candidate_a_id": {"type": ["string", "null"]},
        "candidate_b_id": {"type": ["string", "null"]},
        "allowed_actions": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "review_package": {"type": "object"},
        "release_to_final": {"const": False},
    },
    "additionalProperties": False,
}

RESOLVED_STRUCTURE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "structure_id",
        "segment_id",
        "compound_label",
        "reaction_role",
        "candidate_a_id",
        "candidate_b_id",
        "comparison_status",
        "selected_candidate_id",
        "selected_smiles",
        "canonical_smiles",
        "selection_source",
        "rdkit_parse_pass",
        "connectivity_pass",
        "stereo_status",
        "ai_review_status",
        "backrender_review_status",
        "human_review_status",
        "release_to_final",
        "evidence_refs",
        "decision_reasons",
    ],
    "properties": {
        "structure_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "compound_label": {"type": ["string", "null"]},
        "reaction_role": {"enum": ["reactant", "product", "unknown"]},
        "candidate_a_id": {"type": ["string", "null"]},
        "candidate_b_id": {"type": ["string", "null"]},
        "comparison_status": {"enum": COMPARISON_STATUS},
        "selected_candidate_id": {"type": ["string", "null"]},
        "selected_smiles": {"type": ["string", "null"]},
        "canonical_smiles": {"type": ["string", "null"]},
        "selection_source": {"enum": ["DUAL_OCSR", "AI_SELECTED", "AI_PROPOSED", "NONE"]},
        "rdkit_parse_pass": {"type": "boolean"},
        "connectivity_pass": {"type": "boolean"},
        "stereo_status": {"enum": ["MATCH", "CONFLICT", "UNRESOLVED", "NOT_EVALUATED"]},
        "ai_review_status": {"enum": AI_REVIEW_STATUS},
        "backrender_review_status": {"enum": BACKRENDER_STATUS},
        "human_review_status": {"enum": ["NOT_REVIEWED", "HUMAN_REVIEW_REQUIRED", "APPROVED", "REJECTED"]},
        "release_to_final": {"type": "boolean"},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "decision_reasons": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}

STRUCTURE_ARBITRATION_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_crop_qc_path",
            "source_segments_path",
            "source_ocsr_candidates_path",
            "source_topology_path",
            "source_mapping_path",
            "source_symbol_definitions_path",
            "source_symbol_observations_path",
            "outputs",
            "rdkit_backend",
            "resolved_structures",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_crop_qc_path": {"type": ["string", "null"]},
            "source_segments_path": {"type": ["string", "null"]},
            "source_ocsr_candidates_path": {"type": ["string", "null"]},
            "source_topology_path": {"type": ["string", "null"]},
            "source_mapping_path": {"type": ["string", "null"]},
            "source_symbol_definitions_path": {"type": ["string", "null"]},
            "source_symbol_observations_path": {"type": ["string", "null"]},
            "outputs": {
                "type": "object",
                "required": ["structure_arbitration", "ai_structure_review", "backrender_review", "resolved_structures", "review_queue"],
                "properties": {
                    "structure_arbitration": {"type": "string", "minLength": 1},
                    "ai_structure_review": {"type": "string", "minLength": 1},
                    "backrender_review": {"type": "string", "minLength": 1},
                    "resolved_structures": {"type": "string", "minLength": 1},
                    "review_queue": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "rdkit_backend": {"type": "object"},
            "resolved_structures": {"type": "array", "items": RESOLVED_STRUCTURE_ITEM_SCHEMA},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["ARBITRATION_COMPLETE", "REVIEW_REQUIRED", "RDKIT_UNAVAILABLE", "NO_STRUCTURES"]},
        },
        "additionalProperties": False,
    },
)
