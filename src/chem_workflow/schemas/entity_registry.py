"""Strict JSONL contracts for DOI-bound condition-entity identities."""

from __future__ import annotations

from typing import Any


ENTITY_TYPES = ["LIGAND", "CATALYST", "SOLVENT", "ADDITIVE"]
STRUCTURE_STATUS = ["NAME_ONLY", "EXTERNAL_STRUCTURE_REFERENCE", "DEPRECATED"]
BINDING_STATUS = ["DOI_ENTITY_VERIFIED", "DOI_ENTITY_REVIEW_REQUIRED", "DOI_ENTITY_CONFLICT", "DEPRECATED"]

ENTITY_REGISTRY_ENTRY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["entity_id", "entity_type", "canonical_name", "aliases", "canonical_smiles", "inchikey", "structure_status", "evidence_refs", "registry_version"],
    "properties": {
        "entity_id": {"type": "string", "pattern": "^(ligand|catalyst|solvent|additive):[a-z0-9][a-z0-9_-]*$"},
        "entity_type": {"enum": ENTITY_TYPES},
        "canonical_name": {"type": "string", "minLength": 1},
        "aliases": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "canonical_smiles": {"type": ["string", "null"]},
        "inchikey": {"type": ["string", "null"]},
        "structure_status": {"enum": STRUCTURE_STATUS},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "registry_version": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

DOI_ENTITY_BINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["binding_id", "entity_id", "doi", "source_label", "observed_name", "page", "figure_id", "block_id", "evidence_refs", "binding_status", "structure_signature_sha256", "reviewed_by", "binding_version"],
    "properties": {
        "binding_id": {"type": "string", "pattern": "^doi-binding:[a-z0-9_-]+$"},
        "entity_id": {"type": "string", "pattern": "^(ligand|catalyst|solvent|additive):[a-z0-9][a-z0-9_-]*$"},
        "doi": {"type": "string", "pattern": "^10\\.\\d{4,9}/[!-~]+$"},
        "source_label": {"type": "string", "minLength": 1},
        "observed_name": {"type": "string", "minLength": 1},
        "page": {"type": "integer", "minimum": 1},
        "figure_id": {"type": ["string", "null"]},
        "block_id": {"type": ["string", "null"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "binding_status": {"enum": BINDING_STATUS},
        "structure_signature_sha256": {"type": ["string", "null"], "pattern": "^[a-f0-9]{64}$"},
        "reviewed_by": {"type": ["string", "null"]},
        "binding_version": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}
