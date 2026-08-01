"""Contracts for source-only Codex evidence recovery.

Recovery is deliberately separated from structure generation and Universal
Review.  Requests contain source files and missing evidence categories, but no
candidate structure, OCSR output, prior decision, or release state.
"""
from __future__ import annotations

from chem_workflow.schemas.common import artifact_schema


REQUESTS_SCHEMA_NAME = "chem_workflow.source_evidence_recovery_requests"
REQUESTS_VERSION = "source-evidence-recovery-planner-1.0.0"

RECOVERY_CATEGORIES = [
    "compound_label",
    "formula_hrms",
    "name_scaffold_substitution",
    "protecting_group_lifecycle",
    "stereochemistry",
    "cross_page_identity",
    "reaction_context",
    "abbreviation_definitions",
]

SOURCE_FILE_SCHEMA = {
    "type": "object",
    "required": ["role", "path", "sha256"],
    "properties": {
        "role": {"enum": ["SOURCE_CROP", "MAIN_ARTICLE", "SUPPORTING_INFORMATION", "SOURCE_CONTEXT"]},
        "path": {"type": "string", "minLength": 1},
        "sha256": {"type": "string", "minLength": 64, "maxLength": 64},
    },
    "additionalProperties": False,
}

RECOVERY_REQUEST_SCHEMA = {
    "type": "object",
    "required": [
        "request_contract", "document_id", "structure_id", "segment_id",
        "missing_evidence_categories", "source_files",
        "required_response_contract", "source_only_rules", "release_authority",
    ],
    "properties": {
        "request_contract": {"const": "chem_workflow.ai_source_evidence_recovery_request/v1"},
        "document_id": {"type": "string", "minLength": 1},
        "structure_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "missing_evidence_categories": {
            "type": "array", "minItems": 1, "uniqueItems": True,
            "items": {"enum": RECOVERY_CATEGORIES},
        },
        "source_files": {"type": "array", "minItems": 1, "items": SOURCE_FILE_SCHEMA},
        "required_response_contract": {"const": "chem_workflow.ai_source_evidence_recovery_response/v1"},
        "source_only_rules": {
            "type": "object",
            "required": [
                "candidate_structures_withheld", "ocsr_outputs_withheld",
                "prior_reviews_withheld", "release_state_withheld",
                "exact_source_locations_required",
            ],
            "properties": {
                "candidate_structures_withheld": {"const": True},
                "ocsr_outputs_withheld": {"const": True},
                "prior_reviews_withheld": {"const": True},
                "release_state_withheld": {"const": True},
                "exact_source_locations_required": {"const": True},
            },
            "additionalProperties": False,
        },
        "release_authority": {"const": "NONE"},
    },
    "additionalProperties": False,
}

SOURCE_EVIDENCE_RECOVERY_REQUESTS_SCHEMA = artifact_schema(
    REQUESTS_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "planner_version", "source_paths", "source_documents",
            "requests", "status_summary", "document_status",
            "release_authority", "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "planner_version": {"const": REQUESTS_VERSION},
            "source_paths": {"type": "object", "additionalProperties": {"type": "string"}},
            "source_documents": {"type": "array", "items": SOURCE_FILE_SCHEMA},
            "requests": {"type": "array", "items": RECOVERY_REQUEST_SCHEMA},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["REQUESTS_READY", "NO_RECOVERY_REQUIRED", "SOURCE_UNAVAILABLE"]},
            "release_authority": {"const": "NONE"},
            "outputs": {
                "type": "object",
                "required": ["request_bundle", "request_dir", "planning_report"],
                "properties": {
                    "request_bundle": {"type": "string", "minLength": 1},
                    "request_dir": {"type": "string", "minLength": 1},
                    "planning_report": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
)
