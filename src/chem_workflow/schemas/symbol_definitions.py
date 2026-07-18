"""Schema contracts for evidence-bound chemical symbol definitions.

The records in this module intentionally describe *what the paper says or what
was observed in a crop*.  They never replace an OCSR candidate and are not a
SMILES repair format.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.symbol_definitions"

SYMBOL_ROLE = [
    "R_GROUP_PLACEHOLDER",
    "STEREOCENTER_MARKER",
    "DUMMY_ATOM",
    "RADICAL_MARKER",
    "CHARGE_MARKER",
    "REACTION_ANNOTATION",
    "ENTITY_LABEL",
    "UNKNOWN_SYMBOL",
]

SYMBOL_STATUS = [
    "RESOLVED",
    "RESOLVED_FROM_TEXT",
    "DEFINITION_NOT_FOUND",
    "DEFINITION_CONFLICT",
    "GEOMETRY_REQUIRED",
    "UNRESOLVED",
]

BBOX_SCHEMA: dict[str, Any] = {
    "type": ["array", "null"],
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

SYMBOL_PROVENANCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["source_type", "page", "bbox", "text_bbox", "evidence_text", "evidence_ref", "reason"],
    "properties": {
        "source_type": {"type": "string", "minLength": 1},
        "page": {"type": ["integer", "null"], "minimum": 1},
        "bbox": BBOX_SCHEMA,
        "text_bbox": BBOX_SCHEMA,
        "evidence_text": {"type": ["string", "null"]},
        "evidence_ref": {"type": ["string", "null"]},
        "reason": {"type": "string", "minLength": 1},
        "source_block_id": {"type": ["string", "null"]},
        "source_crop_path": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

SYMBOL_DEFINITION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "symbol_id",
        "object_id",
        "segment_id",
        "figure_object_id",
        "symbol",
        "normalized_symbol",
        "bbox",
        "role",
        "is_molecular_atom",
        "is_bond_connected",
        "resolved_value",
        "resolved_smiles",
        "is_exact_structure_definition",
        "allow_dummy_atom_in_smiles",
        "confidence",
        "status",
        "recommended_action",
        "ocsr_wildcard_detected",
        "provenance",
    ],
    "properties": {
        "symbol_id": {"type": "string", "minLength": 1},
        "object_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": ["string", "null"]},
        "figure_object_id": {"type": ["string", "null"]},
        "symbol": {"type": "string", "minLength": 1},
        "normalized_symbol": {"type": "string", "minLength": 1},
        "bbox": BBOX_SCHEMA,
        "role": {"enum": SYMBOL_ROLE},
        "is_molecular_atom": {"type": "boolean"},
        "is_bond_connected": {"type": "boolean"},
        "resolved_value": {"type": ["string", "null"]},
        "resolved_smiles": {"type": ["string", "null"]},
        "is_exact_structure_definition": {"type": "boolean"},
        "allow_dummy_atom_in_smiles": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {"enum": SYMBOL_STATUS},
        "recommended_action": {"type": "string", "minLength": 1},
        "ocsr_wildcard_detected": {"type": "boolean"},
        "provenance": {"type": "array", "items": SYMBOL_PROVENANCE_SCHEMA, "minItems": 1},
    },
    "additionalProperties": False,
}

SYMBOL_DEFINITIONS_DATA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "document_id",
        "resolver_version",
        "source_chemical_semantics_path",
        "source_segments_path",
        "source_ocsr_candidates_path",
        "source_symbol_observations_path",
        "definitions",
        "status_summary",
        "document_status",
    ],
    "properties": {
        "document_id": {"type": "string", "minLength": 1},
        "resolver_version": {"type": "string", "minLength": 1},
        "source_chemical_semantics_path": {"type": "string", "minLength": 1},
        "source_segments_path": {"type": "string", "minLength": 1},
        "source_ocsr_candidates_path": {"type": "string", "minLength": 1},
        "source_symbol_observations_path": {"type": ["string", "null"]},
        "definitions": {"type": "array", "items": SYMBOL_DEFINITION_SCHEMA},
        "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "document_status": {"enum": ["SYMBOLS_RESOLVED", "REVIEW_REQUIRED", "NO_SYMBOLS_DETECTED"]},
    },
    "additionalProperties": False,
}

SYMBOL_DEFINITIONS_SCHEMA = artifact_schema(SCHEMA_NAME, SYMBOL_DEFINITIONS_DATA_SCHEMA)
