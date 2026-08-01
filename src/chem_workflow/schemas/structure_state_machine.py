"""Fail-closed structure extraction state-machine contract.

The contract records a deterministic routing decision, never a model-selected
release.  Generator and reviewer responses are imported as separate,
hash-bound evidence before a later state-machine pass can advance a record.
"""
from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.structure_state_machine"
STATE_MACHINE_VERSION = "structure-state-machine-1.6.0"

STATES = [
    "MOLSCRIBE_PENDING", "PROGRAM_VALIDATION_PENDING", "AI_GENERATION_REQUIRED",
    "AI_GENERATION_VALIDATION_PENDING", "UNIVERSAL_REVIEW_REQUIRED",
    "LOCAL_REPAIR_REQUIRED", "REGENERATION_REQUIRED", "MANUAL_REVIEW_REQUIRED",
    "FORMAL_RELEASE_ELIGIBLE", "INSUFFICIENT_EVIDENCE",
]
REVIEW_DECISIONS = ["PASS", "REPAIR", "REJECT", "INSUFFICIENT_EVIDENCE", "NOT_RECEIVED"]
CHECK_NAMES = [
    "rdkit_chemistry", "formula_hrms", "name_scaffold_substitution", "abbreviations",
    "reaction_continuity", "protecting_group_lifecycle", "stereochemistry", "cross_page_identity",
]
FIELD_STATUS_NAMES = [
    "crop_status", "rdkit_status", "connectivity_status", "substitution_status",
    "attachment_status", "formula_status", "reaction_mapping_status",
    "role_assignment_status", "stereo_status", "source_conflict_status",
    "ai_universal_review_status", "provenance_status",
]
FIELD_STATUS_VALUES = ["PASS", "FAIL", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE"]

STRUCTURE_STATE_MACHINE_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "state_machine_version", "source_paths", "retry_policy",
            "records", "generator_requests", "universal_reviewer_requests", "review_queue",
            "formal_release_eligible_count", "formal_release", "status_summary", "document_status", "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "state_machine_version": {"const": STATE_MACHINE_VERSION},
            "source_paths": {"type": "object", "additionalProperties": {"type": "string"}},
            "retry_policy": {
                "type": "object", "required": ["max_local_repairs", "max_regenerations"],
                "properties": {"max_local_repairs": {"const": 2}, "max_regenerations": {"const": 1}},
                "additionalProperties": False,
            },
            "records": {
                "type": "array", "items": {
                    "type": "object", "required": [
                        "structure_id", "segment_id", "state", "candidate_origin", "selected_smiles",
                        "program_checks", "check_authorities", "field_statuses", "universal_review_decision", "repair_attempts", "regeneration_attempts",
                        "source_evidence_recovery_status", "formal_release_eligible", "blocking_reasons", "evidence_refs", "history",
                    ],
                    "properties": {
                        "structure_id": {"type": "string", "minLength": 1},
                        "segment_id": {"type": "string", "minLength": 1},
                        "state": {"enum": STATES},
                        "candidate_origin": {"enum": ["MOLSCRIBE", "AI_STRUCTURE_GENERATOR", "LOCAL_REPAIR", "UNKNOWN"]},
                        "selected_smiles": {"type": ["string", "null"]},
                        "program_checks": {"type": "object", "required": CHECK_NAMES, "additionalProperties": {"enum": ["PASS", "FAIL", "NOT_EVALUATED", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE", "CONFLICT"]}},
                        "check_authorities": {"type": "object", "required": CHECK_NAMES, "additionalProperties": {"enum": ["PROGRAM", "CODEX_REVIEWER", "PROGRAM_AND_CODEX", "NOT_EVALUATED"]}},
                        "field_statuses": {
                            "type": "object",
                            "required": FIELD_STATUS_NAMES,
                            "properties": {name: {"enum": FIELD_STATUS_VALUES} for name in FIELD_STATUS_NAMES},
                            "additionalProperties": False,
                        },
                        "universal_review_decision": {"enum": REVIEW_DECISIONS},
                        "source_evidence_recovery_status": {
                            "enum": [
                                "NOT_REQUESTED", "COMPLETE", "PARTIAL", "CONFLICT",
                                "NOT_FOUND", "SOURCE_UNREADABLE",
                            ]
                        },
                        "repair_attempts": {"type": "integer", "minimum": 0, "maximum": 2},
                        "regeneration_attempts": {"type": "integer", "minimum": 0, "maximum": 1},
                        "formal_release_eligible": {"type": "boolean"},
                        "blocking_reasons": {"type": "array", "items": {"type": "string"}},
                        "evidence_refs": {"type": "array", "items": {"type": "string"}},
                        "history": {"type": "array", "items": {"type": "object"}},
                    }, "additionalProperties": False,
                },
            },
            "generator_requests": {"type": "array", "items": {"type": "object"}},
            "universal_reviewer_requests": {"type": "array", "items": {"type": "object"}},
            "review_queue": {"type": "array", "items": {"type": "object"}},
            "formal_release_eligible_count": {"type": "integer", "minimum": 0},
            # Only the deterministic state-machine may set this to true.  AI
            # receipts are evidence inputs, never release authorities.
            "formal_release": {"type": "boolean"},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["STATE_MACHINE_COMPLETE", "REVIEW_REQUIRED", "NO_STRUCTURES"]},
            "outputs": {"type": "object", "required": ["state_machine", "generator_requests", "universal_reviewer_requests", "review_queue"], "properties": {"state_machine": {"type": "string"}, "generator_requests": {"type": "string"}, "universal_reviewer_requests": {"type": "string"}, "review_queue": {"type": "string"}}, "additionalProperties": False},
        }, "additionalProperties": False,
    },
)
