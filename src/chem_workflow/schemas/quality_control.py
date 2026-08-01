"""Contracts for deterministic post-OCSR chemistry quality controls."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema
from chem_workflow.schemas.structure_arbitration import RESOLVED_STRUCTURE_ITEM_SCHEMA


GENERATOR_IMPORT_SCHEMA_NAME = "chem_workflow.generator_candidate_import"
STRUCTURE_DELTA_SCHEMA_NAME = "chem_workflow.structure_delta_validation"
REACTION_MAPPING_SCHEMA_NAME = "chem_workflow.reaction_atom_mapping_validation"
COVERAGE_AUDIT_SCHEMA_NAME = "chem_workflow.coverage_audit"

QUALITY_STATUS = ["PASS", "FAIL", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE"]

GENERATOR_CANDIDATE_IMPORT_SCHEMA = artifact_schema(
    GENERATOR_IMPORT_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "importer_version", "source_paths", "rdkit_backend",
            "candidate_store", "resolved_structures", "status_summary",
            "document_status", "release_authority", "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "importer_version": {"type": "string", "minLength": 1},
            "source_paths": {"type": "object", "additionalProperties": {"type": "string"}},
            "rdkit_backend": {"type": "object"},
            "candidate_store": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": [
                        "structure_id", "segment_id", "request_sha256",
                        "receipt_sha256", "source_crop", "source_crop_sha256",
                        "candidates", "resolution_status", "selected_candidate_id",
                    ],
                    "properties": {
                        "structure_id": {"type": "string", "minLength": 1},
                        "segment_id": {"type": "string", "minLength": 1},
                        "request_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                        "receipt_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                        "source_crop": {"type": "string", "minLength": 1},
                        "source_crop_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                        "candidates": {
                            "type": "array", "minItems": 1, "maxItems": 3,
                            "items": {
                                "type": "object",
                                "required": [
                                    "candidate_id", "candidate_origin", "raw_smiles",
                                    "raw_smiles_sha256", "rdkit_analysis",
                                    "candidate_status", "release_authority",
                                ],
                                "properties": {
                                    "candidate_id": {"type": "string", "minLength": 1},
                                    "candidate_origin": {"enum": ["AI_STRUCTURE_GENERATOR", "LOCAL_REPAIR"]},
                                    "raw_smiles": {"type": "string", "minLength": 1},
                                    "raw_smiles_sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                                    "rdkit_analysis": {"type": "object"},
                                    "candidate_status": {"enum": ["RDKIT_VALID", "RDKIT_INVALID"]},
                                    "release_authority": {"const": "NONE"},
                                },
                                "additionalProperties": False,
                            },
                        },
                        "resolution_status": {
                            "enum": [
                                "SINGLE_VALID_CANDIDATE",
                                "EQUIVALENT_VALID_CANDIDATES",
                                "CANDIDATE_GRAPH_CONFLICT",
                                "NO_VALID_CANDIDATE",
                                "IMPORT_REJECTED",
                            ]
                        },
                        "selected_candidate_id": {"type": ["string", "null"]},
                    },
                    "additionalProperties": False,
                },
            },
            "resolved_structures": {"type": "array", "items": RESOLVED_STRUCTURE_ITEM_SCHEMA},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["IMPORT_COMPLETE", "REVIEW_REQUIRED", "NO_RECEIPTS"]},
            "release_authority": {"const": "NONE"},
            "outputs": {
                "type": "object",
                "required": ["candidate_store", "resolved_structures", "import_report"],
                "properties": {
                    "candidate_store": {"type": "string", "minLength": 1},
                    "resolved_structures": {"type": "string", "minLength": 1},
                    "import_report": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
)
STRUCTURE_DELTA_VALIDATION_SCHEMA = artifact_schema(
    STRUCTURE_DELTA_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "validator_version", "source_paths", "rdkit_backend",
            "records", "status_summary", "document_status", "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "validator_version": {"type": "string", "minLength": 1},
            "source_paths": {"type": "object", "additionalProperties": {"type": "string"}},
            "rdkit_backend": {"type": "object"},
            "records": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": [
                        "structure_id", "segment_id", "compound_label", "candidate_smiles",
                        "computed_features", "text_constraints", "comparisons",
                        "issue_codes", "overall_status", "evidence_refs",
                    ],
                    "properties": {
                        "structure_id": {"type": "string", "minLength": 1},
                        "segment_id": {"type": "string", "minLength": 1},
                        "compound_label": {"type": ["string", "null"]},
                        "candidate_smiles": {"type": ["string", "null"]},
                        "computed_features": {"type": "object"},
                        "text_constraints": {"type": "array", "items": {"type": "object"}},
                        "comparisons": {"type": "object"},
                        "issue_codes": {"type": "array", "items": {"type": "string"}},
                        "overall_status": {"enum": QUALITY_STATUS},
                        "evidence_refs": {"type": "array", "items": {"type": "string"}},
                    },
                    "additionalProperties": False,
                },
            },
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["VALIDATION_COMPLETE", "REVIEW_REQUIRED", "NO_STRUCTURES", "RDKIT_UNAVAILABLE"]},
            "outputs": {
                "type": "object",
                "required": ["structure_delta_validation", "review_queue"],
                "properties": {
                    "structure_delta_validation": {"type": "string", "minLength": 1},
                    "review_queue": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
)

REACTION_ATOM_MAPPING_VALIDATION_SCHEMA = artifact_schema(
    REACTION_MAPPING_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "validator_version", "source_paths", "rdkit_backend",
            "records", "status_summary", "document_status", "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "validator_version": {"type": "string", "minLength": 1},
            "source_paths": {"type": "object", "additionalProperties": {"type": "string"}},
            "rdkit_backend": {"type": "object"},
            "records": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["VALIDATION_COMPLETE", "REVIEW_REQUIRED", "NO_REACTIONS", "RDKIT_UNAVAILABLE"]},
            "outputs": {
                "type": "object",
                "required": ["reaction_atom_mapping_validation", "review_queue"],
                "properties": {
                    "reaction_atom_mapping_validation": {"type": "string", "minLength": 1},
                    "review_queue": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
)

COVERAGE_AUDIT_SCHEMA = artifact_schema(
    COVERAGE_AUDIT_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "auditor_version", "source_paths", "classes",
            "totals", "unaccounted_target_ids", "unexpected_record_ids",
            "status_summary", "document_status", "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "auditor_version": {"type": "string", "minLength": 1},
            "source_paths": {"type": "object", "additionalProperties": {"type": "string"}},
            "classes": {"type": "array", "items": {"type": "object"}},
            "totals": {"type": "object"},
            "unaccounted_target_ids": {"type": "array", "items": {"type": "string"}},
            "unexpected_record_ids": {"type": "array", "items": {"type": "string"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["COVERAGE_COMPLETE", "COVERAGE_INCOMPLETE", "NO_TARGETS"]},
            "outputs": {
                "type": "object",
                "required": ["coverage_audit", "coverage_gaps"],
                "properties": {
                    "coverage_audit": {"type": "string", "minLength": 1},
                    "coverage_gaps": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
)
