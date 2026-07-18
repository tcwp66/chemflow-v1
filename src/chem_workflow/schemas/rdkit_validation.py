"""Contracts for deterministic RDKit validation outputs.

This is deliberately a validation-only boundary.  It retains the selected raw
SMILES and derived diagnostics, but has no field that can overwrite a selected
candidate or author a new molecular graph.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.rdkit_validation"

BBOX_SCHEMA: dict[str, Any] = {
    "type": ["array", "null"],
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

VALIDATION_STATUS = [
    "STRUCTURE_VALID",
    "STRUCTURE_PARTIAL",
    "NO_SELECTED_SMILES",
    "REVIEW_NOT_COMPLETED",
    "PARSE_FAILED",
    "SANITIZE_FAILED",
    "MARKUSH_OR_DUMMY",
    "ABNORMAL_ELEMENT",
    "METAL_COMPLEX_REVIEW",
    "UNEXPECTED_FRAGMENTATION",
    "REVIEW_REQUIRED",
]

CONNECTIVITY_STATUS = [
    "CONNECTIVITY_VALID",
    "CONNECTIVITY_INVALID",
    "CONNECTIVITY_PARTIAL_VALIDATION",
    "CONNECTIVITY_NOT_EVALUATED",
]

STEREO_STATUS = [
    "STEREO_VALID",
    "STEREO_MISSING",
    "STEREO_CONFLICT",
    "STEREO_UNRESOLVED",
    "AXIAL_STEREO_EXTERNAL_EVIDENCE_REQUIRED",
    "STEREO_NOT_APPLICABLE",
    "STEREO_NOT_EVALUATED",
]

COMPONENT_TYPE = [
    "SINGLE_COMPONENT",
    "VALID_SALT",
    "VALID_ION_PAIR",
    "VALID_MULTICOMPONENT",
    "METAL_COMPLEX",
    "UNEXPECTED_FRAGMENTATION",
    "NOT_EVALUATED",
]

SANITIZE_STEP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["step", "status", "error_code", "message"],
    "properties": {
        "step": {"type": "string", "minLength": 1},
        "status": {"enum": ["PASS", "FAILED", "NOT_RUN"]},
        "error_code": {"type": ["string", "null"]},
        "message": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

VALIDATED_STRUCTURE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "structure_id",
        "segment_id",
        "compound_label",
        "selected_candidate_id",
        "original_smiles",
        "source_arbitration_status",
        "source_review_status",
        "input_gate_status",
        "validation_status",
        "canonical_smiles_isomeric",
        "canonical_smiles_connectivity",
        "molecular_formula",
        "inchi",
        "inchikey",
        "formal_charge",
        "heavy_atom_count",
        "fragment_count",
        "element_counts",
        "parse_pass",
        "sanitize_pass",
        "sanitize_steps",
        "connectivity_status",
        "stereo_status",
        "component_type",
        "validation_messages",
        "release_connectivity",
        "release_stereo",
        "release_to_graph",
        "evidence_refs",
        "provenance",
    ],
    "properties": {
        "structure_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "compound_label": {"type": ["string", "null"]},
        "selected_candidate_id": {"type": ["string", "null"]},
        "original_smiles": {"type": ["string", "null"]},
        "source_arbitration_status": {"type": ["string", "null"]},
        "source_review_status": {"type": ["string", "null"]},
        "input_gate_status": {"enum": ["ACCEPTED", "REVIEW_NOT_COMPLETED", "NO_SELECTED_SMILES"]},
        "validation_status": {"enum": VALIDATION_STATUS},
        "canonical_smiles_isomeric": {"type": ["string", "null"]},
        "canonical_smiles_connectivity": {"type": ["string", "null"]},
        "molecular_formula": {"type": ["string", "null"]},
        "inchi": {"type": ["string", "null"]},
        "inchikey": {"type": ["string", "null"]},
        "formal_charge": {"type": ["integer", "null"]},
        "heavy_atom_count": {"type": ["integer", "null"], "minimum": 0},
        "fragment_count": {"type": ["integer", "null"], "minimum": 0},
        "element_counts": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "parse_pass": {"type": "boolean"},
        "sanitize_pass": {"type": "boolean"},
        "sanitize_steps": {"type": "array", "items": SANITIZE_STEP_SCHEMA},
        "connectivity_status": {"enum": CONNECTIVITY_STATUS},
        "stereo_status": {"enum": STEREO_STATUS},
        "component_type": {"enum": COMPONENT_TYPE},
        "validation_messages": {"type": "array", "items": {"type": "object"}},
        "release_connectivity": {"type": "boolean"},
        "release_stereo": {"type": "boolean"},
        "release_to_graph": {"type": "boolean"},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "provenance": {"type": "object"},
    },
    "additionalProperties": False,
}

REACTION_STATUS = [
    "REACTION_STRUCTURE_VALID",
    "REACTION_STRUCTURE_PARTIAL",
    "REACTION_STRUCTURE_CONFLICT",
    "REACTANT_MISSING",
    "PRODUCT_MISSING",
    "MAPPING_FAILED",
    "EXCESSIVE_SCAFFOLD_CHANGE",
    "REVIEW_REQUIRED",
]

REACTION_TYPE_STATUS = ["REACTION_TYPE_COMPATIBLE", "REACTION_TYPE_INCOMPATIBLE", "REACTION_TYPE_NOT_AVAILABLE"]

VALIDATED_REACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "reaction_id",
        "reactant_structure_ids",
        "product_structure_ids",
        "mapped_atom_fraction",
        "mcs_atom_count",
        "bonds_broken",
        "bonds_formed",
        "bond_order_changes",
        "atoms_added",
        "atoms_removed",
        "heavy_atom_delta",
        "reaction_type",
        "reaction_type_compatibility",
        "structure_consistency_status",
        "validation_messages",
        "release_to_graph",
        "evidence_refs",
        "provenance",
    ],
    "properties": {
        "reaction_id": {"type": "string", "minLength": 1},
        "reactant_structure_ids": {"type": "array", "items": {"type": "string"}},
        "product_structure_ids": {"type": "array", "items": {"type": "string"}},
        "mapped_atom_fraction": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "mcs_atom_count": {"type": ["integer", "null"], "minimum": 0},
        "bonds_broken": {"type": "array", "items": {"type": "object"}},
        "bonds_formed": {"type": "array", "items": {"type": "object"}},
        "bond_order_changes": {"type": "array", "items": {"type": "object"}},
        "atoms_added": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "atoms_removed": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "heavy_atom_delta": {"type": "object", "additionalProperties": {"type": "integer"}},
        "reaction_type": {"type": ["string", "null"]},
        "reaction_type_compatibility": {"enum": REACTION_TYPE_STATUS},
        "structure_consistency_status": {"enum": REACTION_STATUS},
        "validation_messages": {"type": "array", "items": {"type": "object"}},
        "release_to_graph": {"type": "boolean"},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "provenance": {"type": "object"},
        "aho_fields": {"type": "object"},
    },
    "additionalProperties": False,
}

RDKIT_VALIDATION_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_resolved_structures_path",
            "source_reaction_topology_path",
            "source_multimodal_mapping_path",
            "source_chemical_semantics_path",
            "source_symbol_definitions_path",
            "validator_version",
            "rdkit_backend",
            "outputs",
            "validated_structures",
            "validated_reactions",
            "review_queue",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_resolved_structures_path": {"type": "string", "minLength": 1},
            "source_reaction_topology_path": {"type": "string", "minLength": 1},
            "source_multimodal_mapping_path": {"type": "string", "minLength": 1},
            "source_chemical_semantics_path": {"type": "string", "minLength": 1},
            "source_symbol_definitions_path": {"type": ["string", "null"]},
            "validator_version": {"type": "string", "minLength": 1},
            "rdkit_backend": {"type": "object"},
            "outputs": {
                "type": "object",
                "required": ["validated_structures", "validated_reactions", "rdkit_validation_report", "validation_review_queue"],
                "properties": {
                    "validated_structures": {"type": "string", "minLength": 1},
                    "validated_reactions": {"type": "string", "minLength": 1},
                    "rdkit_validation_report": {"type": "string", "minLength": 1},
                    "validation_review_queue": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "validated_structures": {"type": "array", "items": VALIDATED_STRUCTURE_SCHEMA},
            "validated_reactions": {"type": "array", "items": VALIDATED_REACTION_SCHEMA},
            "review_queue": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["VALIDATION_COMPLETE", "REVIEW_REQUIRED", "RDKIT_UNAVAILABLE", "NO_STRUCTURES"]},
        },
        "additionalProperties": False,
    },
)
