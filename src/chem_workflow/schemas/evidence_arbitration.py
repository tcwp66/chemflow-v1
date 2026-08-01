"""Schema for deterministic, non-releasing candidate evidence arbitration."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.evidence_arbitration"
_STRING_LIST = {"type": "array", "items": {"type": "string"}}

RANKED_CANDIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["candidate_id", "rank", "status", "supporting_evidence_ids", "missing_evidence", "contradicting_evidence_ids", "elimination_reason"],
    "properties": {
        "candidate_id": {"type": "string", "minLength": 1},
        "rank": {"type": "integer", "minimum": 1},
        "status": {"enum": ["CANDIDATE", "SUPPORTED", "VALIDATED", "ELIMINATED", "UNRESOLVED"]},
        "supporting_evidence_ids": _STRING_LIST,
        "missing_evidence": _STRING_LIST,
        "contradicting_evidence_ids": _STRING_LIST,
        "elimination_reason": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

ARBITRATION_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "compound_entity_id", "selected_candidate_id", "crop_status", "identity_status", "connectivity_status", "stereo_status",
        "evidence_status", "release_tier", "supporting_evidence_ids", "missing_evidence", "contradicting_evidence_ids",
        "candidate_ranking", "tie_or_unresolved", "formal_release_eligible", "evidence_bundle_path", "reasons",
    ],
    "properties": {
        "compound_entity_id": {"type": "string", "minLength": 1},
        "selected_candidate_id": {"type": ["string", "null"]},
        "crop_status": {"enum": ["CROP_PASS", "CROP_LOW_RESOLUTION", "CROP_CONTAMINATED", "CROP_TARGET_UNRESOLVED"]},
        "identity_status": {"enum": ["LABEL_ONLY", "IMAGE_ONLY", "IMAGE_TEXT_LINKED", "SI_DEFINED", "IDENTITY_CONTRADICTED"]},
        "connectivity_status": {"enum": ["CONNECTIVITY_CANDIDATE", "CONNECTIVITY_SUPPORTED", "CONNECTIVITY_VALIDATED", "CONNECTIVITY_CONTRADICTED"]},
        "stereo_status": {"enum": ["STEREO_NOT_APPLICABLE", "STEREO_UNSPECIFIED", "STEREO_CANDIDATE", "STEREO_SUPPORTED", "STEREO_VALIDATED", "STEREO_CONTRADICTED"]},
        "evidence_status": {"enum": ["EVIDENCE_SPARSE", "EVIDENCE_PARTIAL", "EVIDENCE_SUPPORTED", "EVIDENCE_STRONG", "EVIDENCE_CONTRADICTED"]},
        "release_tier": {"enum": ["VALIDATED", "SUPPORTED_CANDIDATE", "UNRESOLVED", "CONTRADICTED"]},
        "supporting_evidence_ids": _STRING_LIST,
        "missing_evidence": _STRING_LIST,
        "contradicting_evidence_ids": _STRING_LIST,
        "candidate_ranking": {"type": "array", "items": RANKED_CANDIDATE_SCHEMA},
        "tie_or_unresolved": {"type": "boolean"},
        "formal_release_eligible": {"type": "boolean"},
        "evidence_bundle_path": {"type": "string", "minLength": 1},
        "reasons": _STRING_LIST,
    },
    "additionalProperties": False,
}

EVIDENCE_ARBITRATION_DATA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["document_id", "source_candidate_evidence_path", "arbitrator_version", "decisions", "outputs", "status_summary", "document_status"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1},
        "source_candidate_evidence_path": {"type": "string", "minLength": 1},
        "arbitrator_version": {"type": "string", "minLength": 1},
        "decisions": {"type": "array", "items": ARBITRATION_DECISION_SCHEMA},
        "outputs": {
            "type": "object",
            "required": ["final_validated_dataset_csv", "supported_candidate_dataset_csv", "unresolved_review_queue_csv", "contradicted_records_jsonl", "compound_candidates_jsonl"],
            "properties": {
                "final_validated_dataset_csv": {"type": "string", "minLength": 1},
                "supported_candidate_dataset_csv": {"type": "string", "minLength": 1},
                "unresolved_review_queue_csv": {"type": "string", "minLength": 1},
                "contradicted_records_jsonl": {"type": "string", "minLength": 1},
                "compound_candidates_jsonl": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "document_status": {"enum": ["ARBITRATION_COMPLETE", "NO_CANDIDATES"]},
    },
    "additionalProperties": False,
}

EVIDENCE_ARBITRATION_SCHEMA = artifact_schema(SCHEMA_NAME, EVIDENCE_ARBITRATION_DATA_SCHEMA)
