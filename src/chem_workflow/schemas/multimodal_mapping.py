"""Contract for evidence-bound text-to-figure label mappings.

The mapping stage binds only already-observed labels.  It cannot create an
identity from a structure depiction or from chemistry plausibility.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.multimodal_mapping"

MAPPING_STATUS = ["MULTIMODAL_CONFIRMED", "LABEL_UNRESOLVED", "LABEL_MAPPING_CONFLICT", "REVIEW_REQUIRED"]

# A semantic scene is the chemistry-first entrance for a reaction that has no
# reusable substrate-scope template.  It may be established from a confirmed
# text/table/caption reaction event plus unique visual label bindings.  The
# physical topology is diagnostic only: it can support or conflict with the
# scene, but it never supplies its participant roles.
SCENE_KIND = ["TOPOLOGY_ASSISTED", "SEMANTIC_SCENE"]
SEMANTIC_ROLE_STATUS = ["TEXT_REACTION_ROLE_CONFIRMED", "ROLE_UNRESOLVED"]
VISUAL_TOPOLOGY_STATUS = [
    "SUPPORTS_SEMANTIC_RELATION",
    "CONFLICTS_WITH_SEMANTIC_RELATION",
    "NOT_AVAILABLE",
    "NOT_APPLICABLE",
]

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
        "label_status",
    ],
    "properties": {
        "figure_object_id": {"type": "string", "minLength": 1},
        "compound_label": {"type": ["string", "null"]},
        "reaction_role": {"enum": ["REACTANT", "PRODUCT", "UNKNOWN"]},
        "text_event_id": {"type": ["string", "null"]},
        "mapping_evidence": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {"enum": MAPPING_STATUS},
        "label_status": {"enum": ["LABEL_PRESENT", "LABEL_NOT_PRESENT", "LABEL_NOT_APPLICABLE", "LABEL_UNRESOLVED", "LABEL_CONFLICT"]},
        "binding_basis": {"type": "array", "items": {"type": "string", "minLength": 1}},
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
        "topology_reaction_id": {"type": ["string", "null"]},
        "figure_id": {"type": "string", "minLength": 1},
        "reactant_bindings": {"type": "array", "items": OBJECT_MAPPING_SCHEMA},
        "product_bindings": {"type": "array", "items": OBJECT_MAPPING_SCHEMA},
        "conditions": {"type": "object"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "provenance_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": MAPPING_STATUS},
        "scene_kind": {"enum": SCENE_KIND},
        "semantic_scene_id": {"type": ["string", "null"]},
        "semantic_role_evidence": {
            "type": "object",
            "required": ["status", "source_event_id", "evidence_refs"],
            "properties": {
                "status": {"enum": SEMANTIC_ROLE_STATUS},
                "source_event_id": {"type": ["string", "null"]},
                "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}},
            },
            "additionalProperties": False,
        },
        "visual_topology_evidence": {
            "type": "object",
            "required": ["status", "diagnostic_topology_reaction_ids", "evidence_refs", "reason"],
            "properties": {
                "status": {"enum": VISUAL_TOPOLOGY_STATUS},
                "diagnostic_topology_reaction_ids": {"type": "array", "items": {"type": "string", "minLength": 1}},
                "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}},
                "reason": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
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
            "source_figure_labels_path": {"type": ["string", "null"]},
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
