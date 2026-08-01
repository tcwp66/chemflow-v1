"""Frozen contracts for deterministic field-level condition structuring."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


CONDITION_OBSERVATIONS_SCHEMA_NAME = "chem_workflow.condition_observations"
CONDITION_STRUCTURING_SCHEMA_NAME = "chem_workflow.condition_structuring"

CONDITION_STATUSES = [
    "EXPLICIT",
    "CALCULATED",
    "INHERITED",
    "NOT_FOUND",
    "NOT_APPLICABLE",
    "SOURCE_CONFLICT",
    "PARTIAL_EVIDENCE",
]

SOURCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["source_ref", "source_excerpt"],
    "properties": {
        "source_ref": {"type": "string", "minLength": 1},
        "source_excerpt": {"type": "string"},
        "source_image_sha256": {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
        },
        "source_pdf_sha256": {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
        },
        "page": {"type": ["integer", "null"], "minimum": 1},
        "bbox": {
            "type": ["array", "null"],
            "items": {"type": "number"},
            "minItems": 4,
            "maxItems": 4,
        },
    },
    "anyOf": [
        {"required": ["source_image_sha256"]},
        {"required": ["source_pdf_sha256"]},
    ],
    "additionalProperties": False,
}

SELECTOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "all_records",
        "reaction_ids",
        "product_labels",
        "figure_ids",
        "record_classes",
    ],
    "properties": {
        "all_records": {"type": "boolean"},
        "reaction_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
        "product_labels": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
        "figure_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
        "record_classes": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
        },
    },
    "additionalProperties": False,
}

INVENTORY_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["reaction_id", "record_class", "source_figure_id"],
    "properties": {
        "reaction_id": {"type": "string", "minLength": 1},
        "record_class": {"type": "string", "minLength": 1},
        "source_figure_id": {"type": ["string", "null"]},
        "product_label": {"type": ["string", "null"]},
        "scheme": {"type": ["string", "null"]},
        "source_record_sha256": {
            "type": ["string", "null"],
            "pattern": "^[0-9a-f]{64}$",
        },
    },
    "additionalProperties": False,
}

OBSERVATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "observation_id",
        "field",
        "value",
        "evidence_status",
        "layer",
        "applies_to",
        "excludes",
        "applies_as_override",
        "sources",
        "raw_text",
        "note",
    ],
    "properties": {
        "observation_id": {"type": "string", "minLength": 1},
        "field": {"type": "string", "minLength": 1},
        "value": {},
        "evidence_status": {
            "enum": [
                "EXPLICIT",
                "CALCULATED",
                "NOT_APPLICABLE",
                "PARTIAL_EVIDENCE",
            ]
        },
        "layer": {
            "enum": [
                "PAPER_DEFAULT",
                "FIGURE_TEMPLATE",
                "RECORD_OVERRIDE",
                "OPTIMIZATION_ROW",
            ]
        },
        "applies_to": SELECTOR_SCHEMA,
        "excludes": SELECTOR_SCHEMA,
        "applies_as_override": {"type": "boolean"},
        "sources": {"type": "array", "items": SOURCE_SCHEMA},
        "raw_text": {"type": "string"},
        "note": {"type": "string"},
        "calculation": {"type": ["object", "null"]},
    },
    "additionalProperties": False,
}

CONDITION_OBSERVATIONS_SCHEMA = artifact_schema(
    CONDITION_OBSERVATIONS_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "contract_version",
            "reaction_inventory_sha256",
            "reaction_inventory",
            "observations",
            "release_authority",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "contract_version": {"const": "condition-observations-1.0.0"},
            "reaction_inventory_sha256": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
            },
            "reaction_inventory": {
                "type": "array",
                "items": INVENTORY_RECORD_SCHEMA,
            },
            "observations": {
                "type": "array",
                "items": OBSERVATION_SCHEMA,
            },
            "release_authority": {"const": "NONE"},
        },
        "additionalProperties": False,
    },
)

COMPILED_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "reaction_id",
        "record_class",
        "source_figure_id",
        "product_label",
        "source_record_sha256",
        "condition_details",
        "result_details",
        "applied_observation_ids",
        "unresolved_observation_ids",
    ],
    "properties": {
        "reaction_id": {"type": "string", "minLength": 1},
        "record_class": {"type": "string", "minLength": 1},
        "source_figure_id": {"type": ["string", "null"]},
        "product_label": {"type": ["string", "null"]},
        "source_record_sha256": {
            "type": ["string", "null"],
            "pattern": "^[0-9a-f]{64}$",
        },
        "condition_details": {"type": "object"},
        "result_details": {"type": "object"},
        "applied_observation_ids": {
            "type": "array",
            "items": {"type": "string"},
            "uniqueItems": True,
        },
        "unresolved_observation_ids": {
            "type": "array",
            "items": {"type": "string"},
            "uniqueItems": True,
        },
    },
    "additionalProperties": False,
}

CONDITION_STRUCTURING_SCHEMA = artifact_schema(
    CONDITION_STRUCTURING_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "compiler_version",
            "source_paths",
            "reaction_inventory_sha256",
            "records",
            "optimization_records",
            "conflicts",
            "selector_issues",
            "status_summary",
            "document_status",
            "missing_conditions_block_nonformal_output",
            "release_authority",
            "outputs",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "compiler_version": {"type": "string", "minLength": 1},
            "source_paths": {
                "type": "object",
                "additionalProperties": {"type": "string"},
            },
            "reaction_inventory_sha256": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
            },
            "records": {"type": "array", "items": COMPILED_RECORD_SCHEMA},
            "optimization_records": {
                "type": "array",
                "items": COMPILED_RECORD_SCHEMA,
            },
            "conflicts": {"type": "array", "items": {"type": "object"}},
            "selector_issues": {"type": "array", "items": {"type": "object"}},
            "status_summary": {
                "type": "object",
                "additionalProperties": {"type": "integer", "minimum": 0},
            },
            "document_status": {
                "enum": [
                    "STRUCTURED_COMPLETE",
                    "STRUCTURED_WITH_GAPS",
                    "REVIEW_REQUIRED",
                    "NO_RECORDS",
                ]
            },
            "missing_conditions_block_nonformal_output": {"const": False},
            "release_authority": {"const": "NONE"},
            "outputs": {
                "type": "object",
                "required": [
                    "condition_structuring",
                    "condition_conflicts",
                    "condition_coverage",
                ],
                "properties": {
                    "condition_structuring": {"type": "string", "minLength": 1},
                    "condition_conflicts": {"type": "string", "minLength": 1},
                    "condition_coverage": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "additionalProperties": False,
    },
)
