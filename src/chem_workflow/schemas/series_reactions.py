"""Public, non-releasing contract for deterministic substrate-scope pairing."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.series_reactions"

PAIR_STATUS = ["EXPLICIT_REACTION_PAIR", "SERIES_TEMPLATE_INFERRED_PAIR", "UNRESOLVED_PAIR"]

SERIES_PAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "series_pair_id",
        "figure_id",
        "topology_reaction_id",
        "template_reaction_id",
        "reactant_label",
        "product_label",
        "reactant_structure_id",
        "product_structure_id",
        "relationship_status",
        "reaction_delta",
        "validation",
        "evidence_refs",
        "status",
    ],
    "properties": {
        "series_pair_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "topology_reaction_id": {"type": ["string", "null"]},
        "template_reaction_id": {"type": ["string", "null"]},
        "reactant_label": {"type": ["string", "null"]},
        "product_label": {"type": ["string", "null"]},
        "reactant_structure_id": {"type": ["string", "null"]},
        "product_structure_id": {"type": ["string", "null"]},
        "relationship_status": {"enum": PAIR_STATUS},
        "reaction_delta": {"type": ["object", "null"]},
        "validation": {"type": "object"},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": PAIR_STATUS},
    },
    "additionalProperties": False,
}

SERIES_REACTIONS_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_layout_path",
            "source_semantics_path",
            "source_topology_path",
        "source_figure_labels_path",
        "source_scope_semantics_path",
        "source_validated_structures_path",
            "resolver_version",
            "template_relations",
            "series_pairs",
            "unresolved_objects",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_layout_path": {"type": "string", "minLength": 1},
            "source_semantics_path": {"type": "string", "minLength": 1},
            "source_topology_path": {"type": "string", "minLength": 1},
        "source_figure_labels_path": {"type": "string", "minLength": 1},
        "source_scope_semantics_path": {"type": ["string", "null"]},
            "source_validated_structures_path": {"type": ["string", "null"]},
            "resolver_version": {"type": "string", "minLength": 1},
            "template_relations": {"type": "array", "items": {"type": "object"}},
            "series_pairs": {"type": "array", "items": SERIES_PAIR_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["SERIES_PAIRS_CONFIRMED", "REVIEW_REQUIRED", "NO_SERIES_EVIDENCE"]},
        },
        "additionalProperties": False,
    },
)
