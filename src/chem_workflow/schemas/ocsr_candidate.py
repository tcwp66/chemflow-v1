"""Candidate-only OCSR handoff contract.

This schema deliberately preserves the unmodified strings returned by each
recognition model.  It does not contain canonical SMILES, a winner, or any
chemistry-derived repair: those belong to later validation and resolution
stages.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.ocsr_candidates"

MODEL_NAMES = ["MolScribe", "DECIMER_IMAGE_TRANSFORMER"]
PREPROCESS_VARIANTS = ["RGB", "GRAY", "DENOISE"]
CANDIDATE_STATUS = ["SUCCESS", "FAILED", "TIMEOUT", "SKIPPED"]
INPUT_STATUS = ["OCSR_INPUT_ACCEPTED", "OCSR_INPUT_REJECTED", "SKIPPED_CROP_GATE"]
AGGREGATE_STATUS = [
    "DUAL_CANDIDATES_AVAILABLE",
    "SINGLE_CANDIDATE_AVAILABLE",
    "OCSR_FAILED",
    "OCSR_INPUT_REJECTED",
    "SKIPPED_CROP_GATE",
    "REVIEW_REQUIRED",
]

OCSR_RUN_MODES = ["molscribe_only_with_human_review", "single_primary", "single_primary_with_escalation", "strict_dual"]
SECONDARY_MODEL_STATUS = ["NOT_REQUESTED", "SECONDARY_MODEL_AVAILABLE", "SECONDARY_MODEL_UNAVAILABLE", "SECONDARY_MODEL_DISABLED_BY_POLICY"]

CANDIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "candidate_id",
        "provenance_id",
        "model_name",
        "model_version",
        "checkpoint_path",
        "checkpoint_hash",
        "preprocess_variant",
        "input_image_path",
        "input_image_hash",
        "raw_smiles",
        "model_confidence",
        "status",
        "runtime_seconds",
        "error_code",
        "error_message",
        "attempt_count",
    ],
    "properties": {
        "candidate_id": {"type": "string", "minLength": 1},
        "provenance_id": {"type": "string", "minLength": 1},
        "model_name": {"enum": MODEL_NAMES},
        "model_version": {"type": ["string", "null"]},
        "checkpoint_path": {"type": ["string", "null"]},
        "checkpoint_hash": {"type": ["string", "null"]},
        "preprocess_variant": {"enum": PREPROCESS_VARIANTS},
        "input_image_path": {"type": "string", "minLength": 1},
        "input_image_hash": {"type": "string", "minLength": 64, "maxLength": 64},
        "raw_smiles": {"type": ["string", "null"]},
        "model_confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "status": {"enum": CANDIDATE_STATUS},
        "runtime_seconds": {"type": "number", "minimum": 0},
        "worker_runtime": {"type": ["object", "null"]},
        "denoise_topology_check": {"type": "object"},
        "error_code": {"type": ["string", "null"]},
        "error_message": {"type": ["string", "null"]},
        "attempt_count": {"type": "integer", "minimum": 0},
    },
    "additionalProperties": False,
}

TARGET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "target_id",
        "segment_id",
        "figure_object_id",
        "reaction_id",
        "reaction_role",
        "compound_label",
        "selected_crop_path",
        "input_image_hash",
        "input_status",
        "input_rejection_reason",
        "candidates",
        "model_statuses",
        "raw_string_match",
        "output_comparison_status",
        "aggregate_status",
        "checkpoint_status",
        "provenance_ids",
        "run_mode",
        "secondary_escalation_required",
        "secondary_escalation_reasons",
        "secondary_model_status",
        "input_quality",
        "input_plan",
    ],
    "properties": {
        "target_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "figure_object_id": {"type": ["string", "null"]},
        "reaction_id": {"type": ["string", "null"]},
        "reaction_role": {"enum": ["reactant", "product", "unknown"]},
        "reaction_participations": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["reaction_id", "reaction_role", "evidence_refs"],
                "properties": {
                    "reaction_id": {"type": "string", "minLength": 1},
                    "reaction_role": {"enum": ["reactant", "product", "unknown"]},
                    "evidence_refs": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "additionalProperties": False,
            },
        },
        "compound_label": {"type": ["string", "null"]},
        "selected_crop_path": {"type": ["string", "null"]},
        "input_image_hash": {"type": ["string", "null"]},
        "input_status": {"enum": INPUT_STATUS},
        "input_rejection_reason": {"type": ["string", "null"]},
        "candidates": {"type": "array", "items": CANDIDATE_SCHEMA},
        "model_statuses": {
            "type": "array",
            "items": {
                "enum": [
                    "MOLSCRIBE_SUCCESS",
                    "MOLSCRIBE_FAILED",
                    "DECIMER_SUCCESS",
                    "DECIMER_FAILED",
                    "OCSR_TIMEOUT",
                    "OCSR_FAILED",
                ]
            },
        },
        "raw_string_match": {"type": ["boolean", "null"]},
        "output_comparison_status": {"enum": ["NOT_COMPARED", "RAW_OUTPUT_IDENTICAL", "RAW_OUTPUT_DIFFERENT"]},
        "aggregate_status": {"enum": AGGREGATE_STATUS},
        "checkpoint_status": {"enum": ["HIT", "MISS", "NOT_APPLICABLE"]},
        "provenance_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "run_mode": {"enum": OCSR_RUN_MODES},
        "secondary_escalation_required": {"type": "boolean"},
        "secondary_escalation_reasons": {"type": "array", "items": {"type": "string"}},
        "secondary_model_status": {"enum": SECONDARY_MODEL_STATUS},
        "input_quality": {"type": "object"},
        "input_plan": {"type": "object"},
    },
    "additionalProperties": False,
}

OCSR_CANDIDATE_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_segments_path",
            "source_crop_qc_path",
            "ocsr_output_path",
            "ocsr_version",
            "execution_config",
            "targets",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_segments_path": {"type": ["string", "null"]},
            "source_crop_qc_path": {"type": ["string", "null"]},
            "ocsr_output_path": {"type": ["string", "null"]},
            "ocsr_version": {"type": "string", "minLength": 1},
            "execution_config": {"type": "object"},
            "targets": {"type": "array", "items": TARGET_SCHEMA},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["DUAL_CANDIDATES_AVAILABLE", "PARTIAL", "OCSR_FAILED", "REVIEW_REQUIRED", "NO_ELIGIBLE_CROPS"]},
        },
        "additionalProperties": False,
    },
)
