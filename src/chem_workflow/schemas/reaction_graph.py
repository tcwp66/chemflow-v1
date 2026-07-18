"""Schema for the evidence-gated reaction graph and legacy mock delivery."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import FIELD_VALUE_SCHEMA, artifact_schema


REACTION_GRAPH_SCHEMA_NAME = "chem_workflow.reaction_graph"
DELIVERY_SCHEMA_NAME = "chem_workflow.delivery_manifest"

RELATION_TYPES = [
    "REACTANT_IN",
    "PRODUCES",
    "CATALYZES",
    "USES_LIGAND",
    "USES_SOLVENT",
    "USES_ADDITIVE",
    "USES_REAGENT",
    "PRECEDES",
    "SAME_IDENTITY_AS",
    "POSSIBLE_SAME_CONNECTIVITY",
    "SUPPORTED_BY",
]

NODE_STATUS = ["FORMAL_RELEASED", "STEREO_UNRESOLVED", "PLACEHOLDER_UNRESOLVED", "TEXTUAL_ROLE_ONLY", "NODE_IDENTITY_CONFLICT"]
REACTION_SCOPE = ["TARGET_REACTION", "SUBSTRATE_SCOPE", "OPTIMIZATION", "SYNTHETIC_STEP", "CONTROL_EXPERIMENT", "MECHANISTIC", "CATALYTIC_CYCLE", "UNKNOWN"]
EXPORT_STATUS = ["READY_FOR_EXPORT", "BLOCKED_FROM_EXPORT", "REACTION_REVIEW_REQUIRED"]

CONDITION_VALUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["value", "source_type", "source_event_id", "evidence_refs", "confidence"],
    "properties": {
        "value": {},
        "source_type": {"enum": ["EXPLICIT", "INHERITED", "NOT_FOUND"]},
        "source_event_id": {"type": ["string", "null"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}

COMPOUND_NODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "node_id", "structure_id", "segment_id", "compound_label",
        "canonical_smiles_isomeric", "canonical_smiles_connectivity", "inchi", "inchikey",
        "molecular_formula", "formal_charge", "component_type", "connectivity_status",
        "stereo_status", "visual_review_status", "symbol_status", "aliases",
        "source_occurrences", "evidence_refs", "node_status", "release_to_export",
    ],
    "properties": {
        "node_id": {"type": "string", "minLength": 1},
        "structure_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": ["string", "null"]},
        "compound_label": {"type": ["string", "null"]},
        "canonical_smiles_isomeric": {"type": ["string", "null"]},
        "canonical_smiles_connectivity": {"type": ["string", "null"]},
        "inchi": {"type": ["string", "null"]},
        "inchikey": {"type": ["string", "null"]},
        "molecular_formula": {"type": ["string", "null"]},
        "formal_charge": {"type": ["integer", "null"]},
        "component_type": {"type": "string", "minLength": 1},
        "connectivity_status": {"type": "string", "minLength": 1},
        "stereo_status": {"type": "string", "minLength": 1},
        "visual_review_status": {"type": "string", "minLength": 1},
        "symbol_status": {"type": "string", "minLength": 1},
        "aliases": {"type": "array", "items": {"type": "string"}},
        "source_occurrences": {"type": "array", "items": {"type": "object"}},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "node_status": {"enum": NODE_STATUS},
        "release_to_export": {"type": "boolean"},
    },
    "additionalProperties": False,
}

PARTICIPANT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["node_id", "role", "coefficient", "mapping_source", "evidence_refs", "binding_status"],
    "properties": {
        "node_id": {"type": "string", "minLength": 1},
        "role": {"type": "string", "minLength": 1},
        "coefficient": {"type": ["number", "null"]},
        "mapping_source": {"type": "string", "minLength": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "binding_status": {"enum": ["PARTICIPANT_BINDING_CONFIRMED", "PARTICIPANT_BINDING_AMBIGUOUS", "PARTICIPANT_ROLE_CONFLICT", "PARTICIPANT_MISSING"]},
    },
    "additionalProperties": False,
}

REACTION_NODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "reaction_id", "source_reaction_ids", "reaction_scope", "reaction_type", "participants",
        "conditions", "results", "reaction_type_compatibility", "structure_consistency_status",
        "source_event_ids", "figure_ids", "evidence_refs", "validation_status", "export_status",
        "blocking_statuses",
    ],
    "properties": {
        "reaction_id": {"type": "string", "minLength": 1},
        "source_reaction_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "reaction_scope": {"enum": REACTION_SCOPE},
        "reaction_type": {"type": ["string", "null"]},
        "participants": {"type": "array", "items": PARTICIPANT_SCHEMA},
        "conditions": {
            "type": "object",
            "required": ["temperature_c", "pressure_atm", "time_h", "substrate_catalyst_ratio", "solvent_node_ids", "additive_node_ids", "catalyst_node_ids", "ligand_node_ids", "reagent_node_ids", "other_conditions", "conflicts"],
            "properties": {
                "temperature_c": CONDITION_VALUE_SCHEMA,
                "pressure_atm": CONDITION_VALUE_SCHEMA,
                "time_h": CONDITION_VALUE_SCHEMA,
                "substrate_catalyst_ratio": CONDITION_VALUE_SCHEMA,
                "solvent_node_ids": {"type": "array", "items": {"type": "string"}},
                "additive_node_ids": {"type": "array", "items": {"type": "string"}},
                "catalyst_node_ids": {"type": "array", "items": {"type": "string"}},
                "ligand_node_ids": {"type": "array", "items": {"type": "string"}},
                "reagent_node_ids": {"type": "array", "items": {"type": "string"}},
                "other_conditions": {"type": "array", "items": {"type": "object"}},
                "conflicts": {"type": "array", "items": {"type": "object"}},
            },
            "additionalProperties": False,
        },
        "results": {
            "type": "object",
            "required": ["yield_percent", "ee_percent", "dr", "ddg"],
            "properties": {"yield_percent": CONDITION_VALUE_SCHEMA, "ee_percent": CONDITION_VALUE_SCHEMA, "dr": CONDITION_VALUE_SCHEMA, "ddg": CONDITION_VALUE_SCHEMA},
            "additionalProperties": False,
        },
        "reaction_type_compatibility": {"type": "string", "minLength": 1},
        "structure_consistency_status": {"type": "string", "minLength": 1},
        "source_event_ids": {"type": "array", "items": {"type": "string"}},
        "figure_ids": {"type": "array", "items": {"type": "string"}},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "validation_status": {"type": "string", "minLength": 1},
        "export_status": {"enum": EXPORT_STATUS},
        "blocking_statuses": {"type": "array", "items": {"type": "string"}},
        "aho_fields": {"type": "object"},
    },
    "additionalProperties": False,
}

RELATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["relation_id", "source_id", "target_id", "relation_type", "evidence_refs", "status"],
    "properties": {
        "relation_id": {"type": "string", "minLength": 1},
        "source_id": {"type": "string", "minLength": 1},
        "target_id": {"type": "string", "minLength": 1},
        "relation_type": {"enum": RELATION_TYPES},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

ROUTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["route_id", "ordered_reaction_ids", "start_node_ids", "intermediate_node_ids", "end_node_ids", "route_type", "evidence_refs", "status"],
    "properties": {
        "route_id": {"type": "string", "minLength": 1},
        "ordered_reaction_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "start_node_ids": {"type": "array", "items": {"type": "string"}},
        "intermediate_node_ids": {"type": "array", "items": {"type": "string"}},
        "end_node_ids": {"type": "array", "items": {"type": "string"}},
        "route_type": {"enum": ["LINEAR", "BRANCHED", "CATALYTIC_CYCLE", "REVIEW_REQUIRED"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

# ``nodes`` and ``edges`` remain as the old mock-only projection during the
# migration.  Production code uses compound_nodes/reaction_nodes/relations.
LEGACY_NODE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["node_id", "label", "structure", "provenance_ids"],
    "properties": {"node_id": {"type": "string"}, "label": {"type": ["string", "null"]}, "structure": FIELD_VALUE_SCHEMA, "provenance_ids": {"type": "array", "items": {"type": "string"}}},
    "additionalProperties": False,
}
LEGACY_EDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["reaction_id", "reactant_node_ids", "product_node_ids", "doi", "conditions", "validation", "provenance_ids"],
    "properties": {
        "reaction_id": {"type": "string"}, "reactant_node_ids": {"type": "array", "items": {"type": "string"}}, "product_node_ids": {"type": "array", "items": {"type": "string"}},
        "doi": FIELD_VALUE_SCHEMA, "conditions": {"type": "object", "additionalProperties": FIELD_VALUE_SCHEMA}, "validation": FIELD_VALUE_SCHEMA, "provenance_ids": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}

REACTION_GRAPH_SCHEMA = artifact_schema(
    REACTION_GRAPH_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "graph_id", "document_id", "source_paths", "compound_nodes", "reaction_nodes", "relations", "routes",
            "graph_status", "graph_builder_version", "graph_provenance", "outputs", "status_summary", "nodes", "edges",
        ],
        "properties": {
            "graph_id": {"type": "string", "minLength": 1},
            "document_id": {"type": "string", "minLength": 1},
            "source_paths": {"type": "object", "additionalProperties": {"type": ["string", "null"]}},
            "compound_nodes": {"type": "array", "items": COMPOUND_NODE_SCHEMA},
            "reaction_nodes": {"type": "array", "items": REACTION_NODE_SCHEMA},
            "relations": {"type": "array", "items": RELATION_SCHEMA},
            "routes": {"type": "array", "items": ROUTE_SCHEMA},
            "graph_status": {"enum": ["GRAPH_COMPLETE", "GRAPH_PARTIAL", "NODE_IDENTITY_CONFLICT", "PROVENANCE_INCOMPLETE", "VISUAL_REVIEW_INCOMPLETE"]},
            "graph_builder_version": {"type": "string", "minLength": 1},
            "graph_provenance": {"type": "array", "items": {"type": "object"}},
            "outputs": {
                "type": "object",
                "required": ["reaction_graph", "graph_build_report", "graph_review_queue"],
                "properties": {"reaction_graph": {"type": "string", "minLength": 1}, "graph_build_report": {"type": "string", "minLength": 1}, "graph_review_queue": {"type": "string", "minLength": 1}},
                "additionalProperties": False,
            },
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "nodes": {"type": "array", "items": LEGACY_NODE_SCHEMA},
            "edges": {"type": "array", "items": LEGACY_EDGE_SCHEMA},
        },
        "additionalProperties": False,
    },
)

DELIVERY_SCHEMA = artifact_schema(
    DELIVERY_SCHEMA_NAME,
    {
        "type": "object",
        "required": ["files", "row_count", "delivery_status"],
        "properties": {
            "files": {"type": "array", "items": {"type": "object", "required": ["kind", "path", "sha256"], "properties": {"kind": {"type": "string"}, "path": {"type": "string"}, "sha256": {"type": "string"}}, "additionalProperties": False}},
            "row_count": {"type": "integer", "minimum": 0},
            "delivery_status": {"enum": ["COMPLETE", "PARTIAL", "EMPTY"]},
        },
        "additionalProperties": False,
    },
)
