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
        "reaction_events",
        "text_reactions",
        "symbol_definitions",
        "status_summary",
        "document_status",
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
        "reaction_events": {"type": "array", "items": REACTION_EVENT_SCHEMA},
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
            ]
        },
        "model_candidates": {"type": "array", "items": {"type": "object"}},
    },
    "additionalProperties": False,
}

CHEMICAL_SEMANTICS_SCHEMA = artifact_schema(SCHEMA_NAME, CHEMICAL_SEMANTICS_DATA_SCHEMA)
