"""Frozen schemas for the paper-local, non-releasing evidence index."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.paper_evidence_index"

_BBOX = {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 4, "maxItems": 4}
_STRING_LIST = {"type": "array", "items": {"type": "string"}}

EVIDENCE_TYPES = [
    "COMPOUND_LABEL", "COMPOUND_NAME", "STRUCTURE_REGION", "LABEL_STRUCTURE_LINK",
    "REACTION_RELATION", "REACTION_ROLE", "GENERAL_REACTION_TEMPLATE", "GENERAL_CONDITION",
    "ENTRY_SPECIFIC_CONDITION", "ABBREVIATION_DEFINITION", "R_GROUP_DEFINITION", "LIGAND_DEFINITION",
    "CATALYST_DEFINITION", "STEREO_STATEMENT", "YIELD_EE_RESULT", "FIGURE_CAPTION", "TABLE_ROW",
    "SI_SYNTHESIS_RECORD", "TEXT_BLOCK",
]

PAPER_EVIDENCE_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "evidence_id", "evidence_type", "document_role", "document_id", "page", "bbox", "text_span",
        "normalized_content", "compound_labels", "reaction_labels", "extractor", "confidence", "content_hash", "provenance",
    ],
    "properties": {
        "evidence_id": {"type": "string", "minLength": 1},
        "evidence_type": {"enum": EVIDENCE_TYPES},
        "document_role": {"enum": ["main_text", "caption", "table", "scheme", "figure", "SI"]},
        "document_id": {"type": "string", "minLength": 1},
        "page": {"type": ["integer", "null"], "minimum": 1},
        "bbox": _BBOX,
        "text_span": {"type": ["string", "null"]},
        "normalized_content": {"type": "object"},
        "compound_labels": _STRING_LIST,
        "reaction_labels": _STRING_LIST,
        "extractor": {"type": "string", "minLength": 1},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "content_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "provenance": {"type": "object"},
    },
    "additionalProperties": False,
}

COMPOUND_ENTITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "compound_entity_id", "labels", "names", "structure_regions", "smiles_candidates", "roles",
        "reaction_memberships", "definition_evidence_ids", "status",
    ],
    "properties": {
        "compound_entity_id": {"type": "string", "minLength": 1},
        "labels": _STRING_LIST,
        "names": _STRING_LIST,
        "structure_regions": _STRING_LIST,
        "smiles_candidates": _STRING_LIST,
        "roles": _STRING_LIST,
        "reaction_memberships": _STRING_LIST,
        "definition_evidence_ids": _STRING_LIST,
        "status": {"enum": ["LABEL_ONLY", "TEXT_LINKED", "IMAGE_LINKED", "SI_DEFINED", "CONFLICT"]},
    },
    "additionalProperties": False,
}

REACTION_ENTITY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "reaction_entity_id", "reactant_entities", "product_entities", "condition_evidence_ids", "scene_id",
        "general_template_id", "status",
    ],
    "properties": {
        "reaction_entity_id": {"type": "string", "minLength": 1},
        "reactant_entities": _STRING_LIST,
        "product_entities": _STRING_LIST,
        "condition_evidence_ids": _STRING_LIST,
        "scene_id": {"type": ["string", "null"]},
        "general_template_id": {"type": ["string", "null"]},
        "status": {"enum": ["TEXT_CONFIRMED", "TEXT_PARTIAL", "TOPOLOGY_SUPPORTED", "CONTRADICTED"]},
    },
    "additionalProperties": False,
}

REGISTRY_ENTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["registry_id", "value", "evidence_ids", "status"],
    "properties": {
        "registry_id": {"type": "string", "minLength": 1},
        "value": {"type": "string", "minLength": 1},
        "evidence_ids": _STRING_LIST,
        "status": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

PAPER_EVIDENCE_INDEX_DATA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "document_id", "source_document_layout_path", "source_chemical_semantics_path", "source_si_layout_paths", "index_version",
        "evidence_records", "compound_registry", "reaction_registry", "abbreviation_registry", "condition_registry",
        "outputs", "status_summary", "document_status",
    ],
    "properties": {
        "document_id": {"type": "string", "minLength": 1},
        "source_document_layout_path": {"type": "string", "minLength": 1},
        "source_chemical_semantics_path": {"type": "string", "minLength": 1},
        "source_si_layout_paths": _STRING_LIST,
        "index_version": {"type": "string", "minLength": 1},
        "evidence_records": {"type": "array", "items": PAPER_EVIDENCE_RECORD_SCHEMA},
        "compound_registry": {"type": "array", "items": COMPOUND_ENTITY_SCHEMA},
        "reaction_registry": {"type": "array", "items": REACTION_ENTITY_SCHEMA},
        "abbreviation_registry": {"type": "array", "items": REGISTRY_ENTRY_SCHEMA},
        "condition_registry": {"type": "array", "items": REGISTRY_ENTRY_SCHEMA},
        "outputs": {
            "type": "object",
            "required": ["paper_evidence_index_jsonl", "compound_registry_json", "reaction_registry_json", "abbreviation_registry_json", "condition_registry_json", "index_manifest_json"],
            "properties": {
                "paper_evidence_index_jsonl": {"type": "string", "minLength": 1},
                "compound_registry_json": {"type": "string", "minLength": 1},
                "reaction_registry_json": {"type": "string", "minLength": 1},
                "abbreviation_registry_json": {"type": "string", "minLength": 1},
                "condition_registry_json": {"type": "string", "minLength": 1},
                "index_manifest_json": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "document_status": {"enum": ["INDEXED", "NO_EVIDENCE"]},
    },
    "additionalProperties": False,
}

PAPER_EVIDENCE_INDEX_SCHEMA = artifact_schema(SCHEMA_NAME, PAPER_EVIDENCE_INDEX_DATA_SCHEMA)
