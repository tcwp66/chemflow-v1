"""Contract for evidence-bound text-to-figure label mappings.

The mapping stage binds only already-observed labels.  It cannot create an
identity from a structure depiction or from chemistry plausibility.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.multimodal_mapping"

MAPPING_STATUS = ["MULTIMODAL_CONFIRMED", "LABEL_UNRESOLVED", "LABEL_MAPPING_CONFLICT", "REVIEW_REQUIRED"]

OBJECT_MAPPING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "figure_object_id",
        "compound_label",
        "reaction_role",
        "text_event_id",
        "mapping_evidence",
        "confidence",
        "status",
    ],
    "properties": {
        "figure_object_id": {"type": "string", "minLength": 1},
        "compound_label": {"type": ["string", "null"]},
        "reaction_role": {"enum": ["REACTANT", "PRODUCT", "UNKNOWN"]},
        "text_event_id": {"type": ["string", "null"]},
        "mapping_evidence": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {"enum": MAPPING_STATUS},
    },
    "additionalProperties": False,
}

MAPPED_REACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "provisional_reaction_id",
        "text_event_id",
        "topology_reaction_id",
        "figure_id",
        "reactant_bindings",
        "product_bindings",
        "conditions",
        "confidence",
        "provenance_ids",
        "status",
    ],
    "properties": {
        "provisional_reaction_id": {"type": "string", "minLength": 1},
        "text_event_id": {"type": ["string", "null"]},
        "topology_reaction_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "reactant_bindings": {"type": "array", "items": OBJECT_MAPPING_SCHEMA},
        "product_bindings": {"type": "array", "items": OBJECT_MAPPING_SCHEMA},
        "conditions": {"type": "object"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "provenance_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": MAPPING_STATUS},
    },
    "additionalProperties": False,
}

MULTIMODAL_MAPPING_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_semantics_path",
            "source_topology_path",
            "mapping_output_path",
            "mapper_version",
            "mappings",
            "provisional_reactions",
            "unresolved_objects",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_semantics_path": {"type": ["string", "null"]},
            "source_topology_path": {"type": ["string", "null"]},
            "mapping_output_path": {"type": ["string", "null"]},
            "mapper_version": {"type": "string", "minLength": 1},
            "mappings": {"type": "array", "items": OBJECT_MAPPING_SCHEMA},
            "provisional_reactions": {"type": "array", "items": MAPPED_REACTION_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": MAPPING_STATUS},
        },
        "additionalProperties": False,
    },
)
