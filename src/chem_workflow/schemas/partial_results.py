"""Frozen contracts for non-formal, field-level partial verification output.

Partial records make already verified observations visible while preserving the
strict topology / graph / formal CSV boundary.  They contain no SMILES and are
not inputs to the formal release stages.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


VERIFIED_PARTIAL_RECORDS_SCHEMA_NAME = "chem_workflow.verified_partial_records"
PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA_NAME = "chem_workflow.partial_verified_results_report"


FIELD_STATUS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["value", "status", "reason", "evidence_refs"],
    "properties": {
        "value": {},
        "status": {"enum": ["VERIFIED", "UNRESOLVED", "CONFLICT", "NOT_OBSERVED"]},
        "reason": {"type": ["string", "null"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


PARTIAL_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "record_id", "document_id", "figure_id", "scope_card_id", "scope_card_status",
        "figure_status", "structure_object_id", "compound_label", "yield", "ee", "dr", "er",
        "footnotes", "reaction_direction", "confirmed_fields", "unresolved_fields",
        "field_statuses", "blocking_scope", "evidence_refs", "record_status",
        "release_to_partial", "release_to_graph", "release_to_csv_formal",
    ],
    "properties": {
        "record_id": {"type": "string", "minLength": 1},
        "document_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "scope_card_id": {"type": "string", "minLength": 1},
        "scope_card_status": {"type": "string", "minLength": 1},
        "figure_status": {"type": "string", "minLength": 1},
        "structure_object_id": {"type": ["string", "null"]},
        "compound_label": {"type": ["string", "null"]},
        "yield": {"type": ["number", "null"]},
        "ee": {"type": ["number", "null"]},
        "dr": {"type": ["string", "number", "null"]},
        "er": {"type": ["string", "number", "null"]},
        "footnotes": {"type": "array", "items": {"type": "string"}},
        "reaction_direction": {"type": ["string", "null"]},
        "confirmed_fields": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "unresolved_fields": {"type": "array", "items": {"type": "string"}},
        "field_statuses": {"type": "object", "additionalProperties": FIELD_STATUS_SCHEMA},
        "blocking_scope": {"type": "object"},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "record_status": {"const": "PARTIAL_VERIFIED"},
        "release_to_partial": {"const": True},
        "release_to_graph": {"const": False},
        "release_to_csv_formal": {"const": False},
    },
    "additionalProperties": False,
}


VERIFIED_PARTIAL_RECORDS_SCHEMA = artifact_schema(
    VERIFIED_PARTIAL_RECORDS_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "resolver_version", "records", "figure_statuses",
            "record_status_summary", "excluded_scope_card_count", "confirmed_structure_pool_count",
            "release_to_partial", "release_to_graph", "release_to_csv_formal", "false_release_count", "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "resolver_version": {"type": "string", "minLength": 1},
            "records": {"type": "array", "items": PARTIAL_RECORD_SCHEMA},
            "figure_statuses": {"type": "array", "items": {"type": "object"}},
            "record_status_summary": {"type": "object"},
            "excluded_scope_card_count": {"type": "integer", "minimum": 0},
            "confirmed_structure_pool_count": {"type": "integer", "minimum": 0},
            "release_to_partial": {"type": "boolean"},
            "release_to_graph": {"const": False},
            "release_to_csv_formal": {"const": False},
            "false_release_count": {"const": 0},
            "outputs": {"type": "object"},
        },
        "additionalProperties": False,
    },
)


PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA = artifact_schema(
    PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "resolver_version", "csv_path", "csv_sha256", "row_count",
            "source_artifacts", "release_to_partial", "release_to_graph", "release_to_csv_formal",
            "false_release_count",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "resolver_version": {"type": "string", "minLength": 1},
            "csv_path": {"type": "string", "minLength": 1},
            "csv_sha256": {"type": "string", "minLength": 16},
            "row_count": {"type": "integer", "minimum": 0},
            "source_artifacts": {"type": "object"},
            "release_to_partial": {"type": "boolean"},
            "release_to_graph": {"const": False},
            "release_to_csv_formal": {"const": False},
            "false_release_count": {"const": 0},
        },
        "additionalProperties": False,
    },
)
