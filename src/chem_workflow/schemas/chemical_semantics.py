"""Schema for deterministic, evidence-bound text chemical semantics.

This contract intentionally represents text claims only.  It has no structure,
image topology, or SMILES fields.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema
from chem_workflow.schemas.symbol_definitions import SYMBOL_DEFINITION_SCHEMA

SCHEMA_NAME = "chem_workflow.chemical_semantics"

BBOX_SCHEMA: dict[str, Any] = {
    "type": ["array", "null"],
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

FIELD_CONFIDENCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["confidence", "status", "evidence_refs"],
    "properties": {
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {
            "enum": [
                "RULE_CONFIRMED",
                "MODEL_CANDIDATE",
                "INHERITED_STANDARD_CONDITION",
                "NOT_FOUND",
                "UNRESOLVED",
                "CONFLICT",
            ]
        },
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

EVIDENCE_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "evidence_id",
        "source_block_id",
        "page_number",
        "bbox",
        "block_type",
        "source_type",
        "text",
        "selection_reasons",
    ],
    "properties": {
        "evidence_id": {"type": "string", "minLength": 1},
        "source_block_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "bbox": BBOX_SCHEMA,
        "block_type": {"type": "string", "minLength": 1},
        "source_type": {"type": "string", "minLength": 1},
        "text": {"type": "string", "minLength": 1},
        "selection_reasons": {"type": "array", "items": {"type": "string"}},
        "text_window_char_span": {"type": "array", "items": {"type": "integer", "minimum": 0}, "minItems": 2, "maxItems": 2},
        # Preserve the source form alongside a presentation-normalized rule
        # form when a semantic adapter needs to inspect mathematical markup.
        "raw_text": {"type": "string"},
        "normalized_text": {"type": "string"},
    },
    "additionalProperties": False,
}

MENTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["mention_text", "source_block_id", "evidence_ref", "confidence", "status"],
    "properties": {
        "mention_text": {"type": "string", "minLength": 1},
        "source_block_id": {"type": "string", "minLength": 1},
        "evidence_ref": {"type": "string", "minLength": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {"enum": ["RESOLVED", "COREFERENCE_UNRESOLVED", "CANDIDATE"]},
    },
    "additionalProperties": False,
}

ENTITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "entity_id",
        "label",
        "normalized_label",
        "entity_type",
        "mentions",
        "source_refs",
        "confidence",
        "status",
    ],
    "properties": {
        "entity_id": {"type": "string", "minLength": 1},
        "label": {"type": "string", "minLength": 1},
        "normalized_label": {"type": "string", "minLength": 1},
        "entity_type": {
            "enum": [
                "COMPOUND_LABEL",
                "METAL",
                "CATALYST",
                "LIGAND",
                "SOLVENT",
                "ADDITIVE",
                "GAS",
                "REACTION_TYPE",
                "CHEMICAL_NAME_CANDIDATE",
            ]
        },
        "mentions": {"type": "array", "items": MENTION_SCHEMA},
        "source_refs": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {"enum": ["RESOLVED", "CANDIDATE", "ROLE_UNRESOLVED"]},
    },
    "additionalProperties": False,
}

COMPOUND_REGISTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["compound_label", "mentions", "source_blocks", "evidence_refs", "status"],
    "properties": {
        "compound_label": {"type": "string", "minLength": 1},
        "mentions": {"type": "array", "items": MENTION_SCHEMA},
        "source_blocks": {"type": "array", "items": {"type": "string"}},
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
        "status": {"enum": ["RESOLVED", "COREFERENCE_UNRESOLVED", "CONFLICT"]},
    },
    "additionalProperties": False,
}

MEASUREMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["value", "unit", "raw_text", "evidence_refs", "confidence"],
    "properties": {
        "label": {"type": ["string", "null"]},
        "value": {"type": "number"},
        "unit": {"type": "string", "minLength": 1},
        "raw_text": {"type": "string", "minLength": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}

CONDITIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "temperature_c",
        "pressure_atm",
        "time_h",
        "equivalents",
        "mol_percent",
        "yield_percent",
        "ee_percent",
        "dr",
        "inherited_from",
    ],
    "properties": {
        "temperature_c": {"type": ["number", "null"]},
        "pressure_atm": {"type": ["number", "null"]},
        "time_h": {"type": ["number", "null"]},
        "equivalents": {"type": "array", "items": MEASUREMENT_SCHEMA},
        "mol_percent": {"type": "array", "items": MEASUREMENT_SCHEMA},
        "yield_percent": {"type": ["number", "null"]},
        "ee_percent": {"type": ["number", "null"]},
        "dr": {"type": ["string", "null"]},
        "inherited_from": {"type": ["string", "null"]},
        "substrate_catalyst_ratio": {"type": ["number", "null"], "exclusiveMinimum": 0},
    },
    "additionalProperties": False,
}

REACTION_EVENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "event_id",
        "source_blocks",
        "reactant_labels",
        "product_labels",
        "reaction_type",
        "metal",
        "catalysts",
        "ligand",
        "solvents",
        "additives",
        "gases",
        "conditions",
        "figure_refs",
        "table_refs",
        "entry_refs",
        "field_confidences",
        "evidence_refs",
        "coreference_status",
        "status",
    ],
    "properties": {
        "event_id": {"type": "string", "minLength": 1},
        "object_type": {"enum": ["EXPLICIT_REACTION_EVENT"]},
        "source_blocks": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "reactant_labels": {"type": "array", "items": {"type": "string"}},
        "product_labels": {"type": "array", "items": {"type": "string"}},
        "reaction_type": {"type": ["string", "null"]},
        "metal": {"type": "array", "items": {"type": "string"}},
        "catalysts": {"type": "array", "items": {"type": "string"}},
        "ligand": {"type": "array", "items": {"type": "string"}},
        "solvents": {"type": "array", "items": {"type": "string"}},
        "additives": {"type": "array", "items": {"type": "string"}},
        "gases": {"type": "array", "items": {"type": "string"}},
        "conditions": CONDITIONS_SCHEMA,
        "figure_refs": {"type": "array", "items": {"type": "string"}},
        "table_refs": {"type": "array", "items": {"type": "string"}},
        "entry_refs": {"type": "array", "items": {"type": "string"}},
        "field_confidences": {"type": "object", "additionalProperties": FIELD_CONFIDENCE_SCHEMA},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "coreference_status": {"enum": ["NOT_APPLICABLE", "RESOLVED", "COREFERENCE_UNRESOLVED"]},
        "status": {
            "enum": [
                "TEXT_CONFIRMED",
                "TEXT_PARTIAL",
                "COREFERENCE_UNRESOLVED",
                "TEXT_RELATION_CONFLICT",
                "ROLE_UNRESOLVED",
                "NO_REACTION_EVIDENCE",
            ]
        },
    },
    "additionalProperties": False,
}

# These records preserve article-level experimental semantics that do not fit a
# single successful reaction arrow.  A screening outcome can state that a
# labelled reagent variant suppresses a reaction or changes selectivity while
# never redrawing the product.  It is therefore deliberately non-releasing and
# distinct from REACTION_EVENT_SCHEMA.
REACTION_FAMILY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "reaction_family_id",
        "object_type",
        "base_event_id",
        "model_reactant_labels",
        "base_reagent_label",
        "target_product_label",
        "reaction_type",
        "figure_refs",
        "table_refs",
        "evidence_refs",
        "status",
        "release_to_graph",
        "release_to_csv",
    ],
    "properties": {
        "reaction_family_id": {"type": "string", "minLength": 1},
        "object_type": {"const": "TEXT_REACTION_FAMILY"},
        "base_event_id": {"type": "string", "minLength": 1},
        "model_reactant_labels": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "base_reagent_label": {"type": "string", "minLength": 1},
        "target_product_label": {"type": "string", "minLength": 1},
        "reaction_type": {"type": ["string", "null"]},
        "figure_refs": {"type": "array", "items": {"type": "string"}},
        "table_refs": {"type": "array", "items": {"type": "string"}},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "status": {"const": "REACTION_FAMILY_CONFIRMED"},
        "release_to_graph": {"const": False},
        "release_to_csv": {"const": False},
    },
    "additionalProperties": False,
}

SCREENING_REACTION_VARIANT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "variant_id",
        "object_type",
        "reaction_family_id",
        "base_event_id",
        "model_reactant_labels",
        "base_reagent_label",
        "variant_reagent_label",
        "variant_descriptor",
        "target_product_label",
        "product_relation",
        "variant_axis",
        "outcome_status",
        "outcome_text",
        "source_blocks",
        "figure_refs",
        "table_refs",
        "entry_refs",
        "evidence_refs",
        "status",
        "release_to_graph",
        "release_to_csv",
    ],
    "properties": {
        "variant_id": {"type": "string", "minLength": 1},
        "object_type": {"const": "SCREENING_REACTION_VARIANT"},
        "reaction_family_id": {"type": "string", "minLength": 1},
        "base_event_id": {"type": "string", "minLength": 1},
        "model_reactant_labels": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "base_reagent_label": {"type": "string", "minLength": 1},
        "variant_reagent_label": {"type": ["string", "null"]},
        "variant_descriptor": {"type": ["string", "null"]},
        "target_product_label": {"type": "string", "minLength": 1},
        "product_relation": {"const": "MODEL_TARGET_INHERITED_NOT_OBSERVED"},
        "variant_axis": {"enum": ["COUNTERION", "DUMMY_LIGAND", "OTHER_REAGENT_VARIANT", "UNSPECIFIED"]},
        "outcome_status": {
            "enum": [
                "REACTION_SUPPRESSED",
                "REACTIVE_HIGH_SELECTIVITY",
                "SIMILAR_REACTIVITY",
                "DECREASED_YIELD_AND_SELECTIVITY",
                "OUTCOME_UNRESOLVED",
            ]
        },
        "outcome_text": {"type": "string", "minLength": 1},
        "source_blocks": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "figure_refs": {"type": "array", "items": {"type": "string"}},
        "table_refs": {"type": "array", "items": {"type": "string"}},
        "entry_refs": {"type": "array", "items": {"type": "string"}},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "status": {"enum": ["VARIANT_SEMANTICS_CONFIRMED", "VARIANT_LABEL_UNRESOLVED"]},
        "release_to_graph": {"const": False},
        "release_to_csv": {"const": False},
    },
    "additionalProperties": False,
}

COMPOUND_MENTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["compound_label", "mention_text", "source_block_id", "page_number", "char_span", "evidence_ref", "confidence", "status"],
    "properties": {
        "compound_label": {"type": "string", "minLength": 1},
        "mention_text": {"type": "string", "minLength": 1},
        "source_block_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "char_span": {"type": "array", "items": {"type": "integer", "minimum": 0}, "minItems": 2, "maxItems": 2},
        "evidence_ref": {"type": "string", "minLength": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "status": {"enum": ["RULE_CONFIRMED"]},
    },
    "additionalProperties": False,
}

TEMPLATE_PROVENANCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["evidence_ref", "source_block_id", "page_number"],
    "properties": {
        "evidence_ref": {"type": "string", "minLength": 1},
        "source_block_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
    },
    "additionalProperties": False,
}

METAL_SOURCE_MENTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["raw_text", "normalized_metal", "evidence_refs", "confidence"],
    "properties": {
        "raw_text": {"type": "string", "minLength": 1},
        "normalized_metal": {"type": "string", "minLength": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}


# The condition evidence graph is deliberately text-only.  It preserves the
# relation between a literal condition agent and its quantity before any
# downstream registry can consider an external structure reference.
CONDITION_CONTEXT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["context_id", "source_block_id", "page_number", "context_type", "raw_text", "normalized_text", "evidence_refs", "status"],
    "properties": {
        "context_id": {"type": "string", "minLength": 1},
        "source_block_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "context_label": {"type": ["string", "null"]},
        "context_type": {"enum": ["TABLE_FOOTNOTE", "TABLE_CONDITION", "FIGURE_CAPTION", "STANDARD_CONDITION", "INLINE_CONDITION"]},
        "raw_text": {"type": "string", "minLength": 1},
        "normalized_text": {"type": "string", "minLength": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "status": {"const": "CONTEXT_CONFIRMED"},
    },
    "additionalProperties": False,
}

CONDITION_AGENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["agent_id", "context_id", "raw_name", "normalized_name", "role_candidates", "role_status", "source_char_span", "evidence_refs"],
    "properties": {
        "agent_id": {"type": "string", "minLength": 1},
        "context_id": {"type": "string", "minLength": 1},
        "raw_name": {"type": "string", "minLength": 1},
        "normalized_name": {"type": "string", "minLength": 1},
        "role_candidates": {"type": "array", "items": {"enum": ["CATALYST", "LIGAND", "SOLVENT", "ADDITIVE", "REAGENT"]}, "uniqueItems": True},
        "role_status": {"enum": ["ROLE_CONFIRMED", "ROLE_UNRESOLVED"]},
        "source_char_span": {"type": ["array", "null"], "items": {"type": "integer", "minimum": 0}, "minItems": 2, "maxItems": 2},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}

CONDITION_QUANTITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["value", "unit", "raw_text", "quantity_kind", "evidence_refs"],
    "properties": {
        "value": {"type": "number"},
        "unit": {"type": "string", "minLength": 1},
        "raw_text": {"type": "string", "minLength": 1},
        "quantity_kind": {"enum": ["LOADING", "STOICHIOMETRY", "AMOUNT"]},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}

CONDITION_RELATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["relation_id", "context_id", "agent_id", "relation_type", "quantity", "role_candidates", "status", "evidence_refs"],
    "properties": {
        "relation_id": {"type": "string", "minLength": 1},
        "context_id": {"type": "string", "minLength": 1},
        "agent_id": {"type": "string", "minLength": 1},
        "relation_type": {"enum": ["AGENT_HAS_LOADING", "AGENT_HAS_QUANTITY"]},
        "quantity": CONDITION_QUANTITY_SCHEMA,
        "role_candidates": CONDITION_AGENT_SCHEMA["properties"]["role_candidates"],
        "status": {"enum": ["AGENT_QUANTITY_CONFIRMED", "LOADING_ROLE_UNRESOLVED"]},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}

DERIVED_CONDITION_FIELD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["derived_field_id", "context_id", "field", "value", "unit", "derivation_status", "rule_id", "formula", "depends_on_relation_ids", "evidence_refs"],
    "properties": {
        "derived_field_id": {"type": "string", "minLength": 1},
        "context_id": {"type": "string", "minLength": 1},
        "field": {"enum": ["substrate_catalyst_ratio"]},
        "value": {"type": "number", "exclusiveMinimum": 0},
        "unit": {"const": "ratio"},
        "derivation_status": {"const": "DERIVED_FROM_EXPLICIT_STOICHIOMETRY"},
        "rule_id": {"type": "string", "minLength": 1},
        "formula": {"type": "string", "minLength": 1},
        "depends_on_relation_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}

CONDITION_BINDING_ISSUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["context_id", "agent_id", "relation_id", "status", "evidence_refs"],
    "properties": {
        "context_id": {"type": "string", "minLength": 1},
        "agent_id": {"type": ["string", "null"]},
        "relation_id": {"type": ["string", "null"]},
        "status": {"enum": ["LOADING_ROLE_UNRESOLVED", "CATALYST_LOADING_AMBIGUOUS"]},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}

CONDITION_EVIDENCE_GRAPH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["graph_version", "contexts", "agents", "relations", "derived_fields", "unresolved_bindings"],
    "properties": {
        "graph_version": {"type": "string", "minLength": 1},
        "contexts": {"type": "array", "items": CONDITION_CONTEXT_SCHEMA},
        "agents": {"type": "array", "items": CONDITION_AGENT_SCHEMA},
        "relations": {"type": "array", "items": CONDITION_RELATION_SCHEMA},
        "derived_fields": {"type": "array", "items": DERIVED_CONDITION_FIELD_SCHEMA},
        "unresolved_bindings": {"type": "array", "items": CONDITION_BINDING_ISSUE_SCHEMA},
    },
    "additionalProperties": False,
}

CONDITION_TEMPLATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "condition_template_id", "object_type", "source_blocks", "figure_refs", "table_refs", "applicable_source_labels",
        "metal", "metal_source_mentions", "catalysts", "ligand", "solvents", "additives", "gases", "conditions",
        "field_confidences", "evidence_refs", "provenance", "status",
    ],
    "properties": {
        "condition_template_id": {"type": "string", "minLength": 1},
        "object_type": {"enum": ["CONDITION_TEMPLATE"]},
        "source_blocks": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "figure_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 1},
        "table_refs": {"type": "array", "items": {"type": "string"}},
        "applicable_source_labels": {"type": "array", "items": {"type": "string"}},
        "metal": {"type": "array", "items": {"type": "string"}},
        "metal_source_mentions": {"type": "array", "items": METAL_SOURCE_MENTION_SCHEMA},
        "catalysts": {"type": "array", "items": {"type": "string"}},
        "ligand": {"type": "array", "items": {"type": "string"}},
        "solvents": {"type": "array", "items": {"type": "string"}},
        "additives": {"type": "array", "items": {"type": "string"}},
        "gases": {"type": "array", "items": {"type": "string"}},
        "conditions": CONDITIONS_SCHEMA,
        "condition_context_id": {"type": ["string", "null"]},
        "derived_condition_fields": {"type": "array", "items": DERIVED_CONDITION_FIELD_SCHEMA},
        "field_confidences": {"type": "object", "additionalProperties": FIELD_CONFIDENCE_SCHEMA},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "provenance": {"type": "array", "items": TEMPLATE_PROVENANCE_SCHEMA, "minItems": 1},
        "status": {"enum": ["CONDITION_TEMPLATE_CONFIRMED"]},
    },
    "additionalProperties": False,
}

SCOPE_RELATION_TEMPLATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "scope_relation_template_id", "object_type", "source_series", "product_series", "scope_type", "reaction_type",
        "applicable_conditions", "product_label_mentions", "figure_refs", "source_blocks", "evidence_refs", "provenance", "status",
    ],
    "properties": {
        "scope_relation_template_id": {"type": "string", "minLength": 1},
        "object_type": {"enum": ["SCOPE_RELATION_TEMPLATE"]},
        "source_series": {"type": "string", "pattern": "^[0-9]{1,3}$"},
        "product_series": {"type": "string", "pattern": "^[0-9]{1,3}$"},
        "scope_type": {"enum": ["SUBSTRATE_SCOPE"]},
        "reaction_type": {"type": ["string", "null"]},
        "applicable_conditions": {"type": "array", "items": {"type": "string"}},
        "product_label_mentions": {"type": "array", "items": COMPOUND_MENTION_SCHEMA, "minItems": 1},
        "figure_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 1},
        "source_blocks": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "provenance": {"type": "array", "items": TEMPLATE_PROVENANCE_SCHEMA, "minItems": 1},
        "status": {"enum": ["SCOPE_RELATION_TEMPLATE_CONFIRMED"]},
    },
    "additionalProperties": False,
}

MODEL_WINDOW_FAILURE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "failure_id", "status", "source_block_id", "page_number", "input_window", "input_sha256", "backend_status",
        "exception_type", "message", "traceback", "evidence_ref",
    ],
    "properties": {
        "failure_id": {"type": "string", "minLength": 1},
        "status": {"enum": ["MODEL_WINDOW_FAILED"]},
        "source_block_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "input_window": {"type": "string", "minLength": 1},
        "input_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "backend_status": {"type": "string", "minLength": 1},
        "exception_type": {"type": "string", "minLength": 1},
        "message": {"type": "string"},
        "traceback": {"type": "string"},
        "evidence_ref": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

TEXT_REACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["mention_id", "reactant_entity_ids", "product_entity_ids", "conditions", "confidence", "source_refs"],
    "properties": {
        "mention_id": {"type": "string"},
        "reactant_entity_ids": {"type": "array", "items": {"type": "string"}},
        "product_entity_ids": {"type": "array", "items": {"type": "string"}},
        "conditions": {"type": "object"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "source_refs": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}

CHEMICAL_SEMANTICS_DATA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "document_id",
        "source_layout_path",
        "source_layout_sha256",
        "semantic_output_path",
        "parser_version",
        "candidate_backend",
        "retrieved_blocks",
        "evidence_records",
        "entities",
        "compound_registry",
        "compound_mentions",
        "reaction_events",
        "explicit_reaction_events",
        "condition_templates",
        "scope_relation_templates",
        "text_reactions",
        "symbol_definitions",
        "status_summary",
        "document_status",
        "model_window_failures",
    ],
    "properties": {
        "document_id": {"type": "string", "minLength": 1},
        "source_layout_path": {"type": ["string", "null"]},
        "source_layout_sha256": {"type": ["string", "null"]},
        "semantic_output_path": {"type": ["string", "null"]},
        "parser_version": {"type": "string", "minLength": 1},
        "candidate_backend": {"type": "object"},
        "retrieved_blocks": {"type": "array", "items": {"type": "string"}},
        "evidence_records": {"type": "array", "items": EVIDENCE_RECORD_SCHEMA},
        "entities": {"type": "array", "items": ENTITY_SCHEMA},
        "compound_registry": {"type": "array", "items": COMPOUND_REGISTRY_SCHEMA},
        "compound_mentions": {"type": "array", "items": COMPOUND_MENTION_SCHEMA},
        "reaction_events": {"type": "array", "items": REACTION_EVENT_SCHEMA},
        "explicit_reaction_events": {"type": "array", "items": REACTION_EVENT_SCHEMA},
        "reaction_families": {"type": "array", "items": REACTION_FAMILY_SCHEMA},
        "screening_reaction_variants": {"type": "array", "items": SCREENING_REACTION_VARIANT_SCHEMA},
        "condition_templates": {"type": "array", "items": CONDITION_TEMPLATE_SCHEMA},
        "scope_relation_templates": {"type": "array", "items": SCOPE_RELATION_TEMPLATE_SCHEMA},
        "text_reactions": {"type": "array", "items": TEXT_REACTION_SCHEMA},
        "symbol_definitions": {"type": "array", "items": SYMBOL_DEFINITION_SCHEMA},
        "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "document_status": {
            "enum": [
                "TEXT_CONFIRMED",
                "TEXT_PARTIAL",
                "COREFERENCE_UNRESOLVED",
                "TEXT_RELATION_CONFLICT",
                "ROLE_UNRESOLVED",
                "NO_REACTION_EVIDENCE",
                "SEMANTIC_TEMPLATES_CONFIRMED",
            ]
        },
        "model_candidates": {"type": "array", "items": {"type": "object"}},
        "model_window_failures": {"type": "array", "items": MODEL_WINDOW_FAILURE_SCHEMA},
        "condition_evidence_graph": CONDITION_EVIDENCE_GRAPH_SCHEMA,
    },
    "additionalProperties": False,
}

CHEMICAL_SEMANTICS_SCHEMA = artifact_schema(SCHEMA_NAME, CHEMICAL_SEMANTICS_DATA_SCHEMA)
