"""Public, non-releasing contract for substrate-scope figure semantics.

The artifact describes what a *figure* says about templates and displayed
instances.  It deliberately contains neither SMILES nor an inferred molecular
graph.  A downstream RDKit stage may use the declared template relation only
after independently validated structure candidates exist.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.scope_semantics"

SCOPE_STATUS = [
    "SCOPE_SEMANTICS_CONFIRMED",
    "SCOPE_SEMANTICS_REVIEW_REQUIRED",
    "SCOPE_SEMANTICS_CONFLICT",
    "NOT_SCOPE_FIGURE",
]

TEMPLATE_ROLE = ["REACTANT_TEMPLATE", "PRODUCT_TEMPLATE"]
INSTANCE_ROLE = ["REACTANT_INSTANCE", "PRODUCT_INSTANCE"]

TEMPLATE_MEMBER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["role", "label", "figure_object_id", "segment_id", "is_explicitly_drawn", "evidence_refs"],
    "properties": {
        "role": {"enum": TEMPLATE_ROLE},
        "label": {"type": "string", "minLength": 1},
        "figure_object_id": {"type": ["string", "null"]},
        "segment_id": {"type": ["string", "null"]},
        "is_explicitly_drawn": {"const": True},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

TEMPLATE_RELATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "scope_relation_id",
        "figure_id",
        "topology_reaction_id",
        "direction",
        "reactant_template",
        "product_template",
        "caption_scope_evidence",
        "condition_seed_evidence",
        "product_text_evidence",
        "shared_conditions",
        "evidence_refs",
        "status",
        "reason",
    ],
    "properties": {
        "scope_relation_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "topology_reaction_id": {"type": ["string", "null"]},
        "direction": {"enum": ["LEFT_TO_RIGHT", "RIGHT_TO_LEFT", "TOP_TO_BOTTOM", "BOTTOM_TO_TOP"]},
        "reactant_template": TEMPLATE_MEMBER_SCHEMA,
        "product_template": TEMPLATE_MEMBER_SCHEMA,
        "caption_scope_evidence": {"type": "array", "items": {"type": "string"}},
        "condition_seed_evidence": {"type": "array", "items": {"type": "string"}},
        "product_text_evidence": {"type": "array", "items": {"type": "string"}},
        "shared_conditions": {"type": "object"},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": SCOPE_STATUS},
        "reason": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

SCOPE_INSTANCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "scope_instance_id",
        "scope_relation_id",
        "figure_id",
        "label",
        "label_prefix",
        "label_suffix",
        "role",
        "template_role",
        "segment_id",
        "figure_object_id",
        "is_explicitly_drawn",
        "implied_counterpart_label",
        "implied_counterpart_role",
        "counterpart_is_explicitly_drawn",
        "relationship_status",
        "evidence_refs",
        "status",
    ],
    "properties": {
        "scope_instance_id": {"type": "string", "minLength": 1},
        "scope_relation_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "label": {"type": "string", "minLength": 1},
        "label_prefix": {"type": "string", "minLength": 1},
        "label_suffix": {"type": "string", "minLength": 1},
        "role": {"enum": INSTANCE_ROLE},
        "template_role": {"enum": TEMPLATE_ROLE},
        "segment_id": {"type": ["string", "null"]},
        "figure_object_id": {"type": ["string", "null"]},
        "is_explicitly_drawn": {"const": True},
        "implied_counterpart_label": {"type": ["string", "null"]},
        "implied_counterpart_role": {"enum": ["REACTANT_INSTANCE", "PRODUCT_INSTANCE"]},
        "counterpart_is_explicitly_drawn": {"const": False},
        "relationship_status": {"const": "SERIES_TEMPLATE_INFERRED_PAIR"},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": SCOPE_STATUS},
    },
    "additionalProperties": False,
}

SCOPE_SEMANTICS_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_layout_path",
            "source_semantics_path",
            "source_topology_path",
            "source_figure_labels_path",
            "source_structure_label_mapping_path",
            "resolver_version",
            "topology_fusion",
            "template_relations",
            "instance_assignments",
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
            "source_structure_label_mapping_path": {"type": ["string", "null"]},
            "resolver_version": {"type": "string", "minLength": 1},
            "topology_fusion": {
                "type": "object",
                "required": ["source_topology_status", "status", "evidence_refs", "reason"],
                "properties": {
                    "source_topology_status": {"type": "string", "minLength": 1},
                    "status": {"enum": ["TOPOLOGY_CONFIRMED", "TOPOLOGY_REVIEW_REQUIRED", "TOPOLOGY_NOT_SCOPE"]},
                    "evidence_refs": {"type": "array", "items": {"type": "string"}},
                    "reason": {"type": ["string", "null"]},
                },
                "additionalProperties": False,
            },
            "template_relations": {"type": "array", "items": TEMPLATE_RELATION_SCHEMA},
            "instance_assignments": {"type": "array", "items": SCOPE_INSTANCE_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["SCOPE_SEMANTICS_CONFIRMED", "REVIEW_REQUIRED", "NO_SCOPE_SEMANTICS"]},
        },
        "additionalProperties": False,
    },
)
