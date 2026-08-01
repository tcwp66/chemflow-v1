"""Contract for the append-only stereochemistry evidence gate.

The stage records what the current paper actually supports about stereochemistry.
It is deliberately separate from OCSR, arbitration, and the Reaction Graph: its
release fields are *recommendations for a downstream consumer*, never writes to
an upstream structure record.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.stereo_evidence"

STEREO_TYPE = ["TETRAHEDRAL", "DOUBLE_BOND", "AXIAL", "COORDINATION", "NONE", "UNKNOWN"]
EVIDENCE_TYPE = [
    "EXPLICIT_TEXT_R", "EXPLICIT_TEXT_S", "EXPLICIT_TEXT_E", "EXPLICIT_TEXT_Z",
    "EXPLICIT_TEXT_RA", "EXPLICIT_TEXT_SA", "XRAY_CONFIRMED", "SI_SYSTEMATIC_NAME",
    "IMAGE_WEDGE_HASH", "IMAGE_DOUBLE_BOND_GEOMETRY", "OPTICAL_ROTATION_ONLY",
    "EE_ONLY", "DR_ONLY", "KNOWN_COMPOUND_COMPARISON", "INFERRED_FROM_REACTION", "NO_STEREO_EVIDENCE",
]
BINDING_STATUS = ["STEREO_LABEL_BOUND", "STEREO_LABEL_BINDING_AMBIGUOUS", "NO_STEREO_LABEL_BINDING"]
EVIDENCE_STATUS = ["EVIDENCE_CONFIRMED", "EVIDENCE_INSUFFICIENT", "EVIDENCE_CONFLICT", "NO_EVIDENCE"]
STEREO_STATUS = [
    "STEREO_CONFIRMED", "STEREO_TEXT_CONFIRMED", "STEREO_IMAGE_CONFIRMED", "STEREO_TEXT_IMAGE_CONFIRMED",
    "STEREO_DESCRIPTOR_CONFLICT", "STEREO_MISSING_IN_SMILES", "STEREO_EXTRA_IN_SMILES",
    "STEREO_LABEL_BINDING_AMBIGUOUS", "IMAGE_STEREO_UNRESOLVED", "EE_ONLY_INSUFFICIENT",
    "OPTICAL_ROTATION_INSUFFICIENT", "AXIAL_STEREO_CONFIRMED",
    "AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED", "STEREO_UNRESOLVED", "HUMAN_REVIEW_REQUIRED",
    "STEREO_NOT_APPLICABLE", "STEREO_XRAY_CONFIRMED", "COORDINATION_STEREO_UNRESOLVED",
    "STEREO_LOCANT_MAPPING_REQUIRED",
]
REVIEW_STATUS = [
    "NOT_REQUESTED", "REVIEW_PACKAGE_CREATED", "STEREO_EVIDENCE_CONFIRMS", "STEREO_EVIDENCE_CONFLICT",
    "CONNECTIVITY_ONLY_CONFIRMED", "IMAGE_STEREO_UNRESOLVED", "TEXT_BINDING_AMBIGUOUS",
    "AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED", "HUMAN_REVIEW_REQUIRED",
]
EVIDENCE_CLASSIFICATION = [
    "X_RAY_CONFIRMED", "TEXT_DIRECT_CONFIRMED", "ANALOGY_SUPPORTED",
    "RELATIVE_STEREO_ONLY", "STEREOGENIC_UNASSIGNED", "INVALID_STEREO_TAG",
    "STEREO_CONFLICT", "NOT_APPLICABLE",
]

EVIDENCE_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["evidence_type", "source_type", "source_ref", "page", "block_id", "bbox", "evidence_text", "descriptor", "confidence", "binding"],
    "properties": {
        "evidence_type": {"enum": EVIDENCE_TYPE},
        "source_type": {"type": "string", "minLength": 1},
        "source_ref": {"type": "string", "minLength": 1},
        "page": {"type": ["integer", "null"], "minimum": 1},
        "block_id": {"type": ["string", "null"]},
        "bbox": {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
        "evidence_text": {"type": ["string", "null"]},
        "descriptor": {"type": ["string", "null"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "binding": {"enum": BINDING_STATUS},
        "assignments": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["source_locant", "descriptor"],
                "properties": {
                    "source_locant": {"type": "string", "minLength": 1},
                    "descriptor": {"enum": ["R", "S", "E", "Z", "RA", "SA"]},
                },
                "additionalProperties": False,
            },
        },
    },
    "additionalProperties": False,
}

STEREO_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "structure_id", "segment_id", "compound_label", "stereo_type", "text_evidence", "image_evidence", "si_evidence", "xray_evidence",
        "document_descriptor", "rdkit_descriptor", "rdkit_descriptors", "descriptor_match", "potential_stereocenter_count", "assigned_stereocenter_count",
        "unassigned_stereocenter_count", "rdkit_stereo_audit", "binding_status", "evidence_status", "evidence_classification", "stereo_status", "confidence",
        "document_stereo_assignments", "rdkit_stereo_assignments", "assignment_mapping_status",
        "evidence_refs", "rdkit_atom_index_render_path", "review_package_path", "review_status", "release_connectivity", "release_stereo", "release_to_graph", "release_to_csv", "reasons",
    ],
    "properties": {
        "structure_id": {"type": "string", "minLength": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "compound_label": {"type": ["string", "null"]},
        "stereo_type": {"enum": STEREO_TYPE},
        "text_evidence": {"type": "array", "items": EVIDENCE_ITEM_SCHEMA},
        "image_evidence": {"type": "array", "items": EVIDENCE_ITEM_SCHEMA},
        "si_evidence": {"type": "array", "items": EVIDENCE_ITEM_SCHEMA},
        "xray_evidence": {"type": "array", "items": EVIDENCE_ITEM_SCHEMA},
        "document_descriptor": {"type": ["string", "null"]},
        "rdkit_descriptor": {"type": ["string", "null"]},
        "rdkit_descriptors": {"type": "array", "items": {"type": "string"}},
        "descriptor_match": {"type": ["boolean", "null"]},
        "potential_stereocenter_count": {"type": "integer", "minimum": 0},
        "assigned_stereocenter_count": {"type": "integer", "minimum": 0},
        "unassigned_stereocenter_count": {"type": "integer", "minimum": 0},
        "rdkit_stereo_audit": {"type": "object"},
        "document_stereo_assignments": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["source_locant", "descriptor", "evidence_ref"],
                "properties": {
                    "source_locant": {"type": "string", "minLength": 1},
                    "descriptor": {"enum": ["R", "S", "E", "Z", "RA", "SA"]},
                    "evidence_ref": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "rdkit_stereo_assignments": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["atom_index", "descriptor"],
                "properties": {
                    "atom_index": {"type": "integer", "minimum": 0},
                    "descriptor": {"enum": ["R", "S", "E", "Z"]},
                },
                "additionalProperties": False,
            },
        },
        "assignment_mapping_status": {
            "enum": [
                "NOT_APPLICABLE",
                "UNIQUE_SINGLE_CENTER_MATCH",
                "EXPLICIT_LOCANT_ATOM_MAP_MATCH",
                "EXPLICIT_LOCANT_ATOM_MAP_CONFLICT",
                "LOCANT_ATOM_MAP_REQUIRED",
            ]
        },
        "binding_status": {"enum": BINDING_STATUS},
        "evidence_status": {"enum": EVIDENCE_STATUS},
        "evidence_classification": {"enum": EVIDENCE_CLASSIFICATION},
        "stereo_status": {"enum": STEREO_STATUS},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "rdkit_atom_index_render_path": {"type": ["string", "null"]},
        "review_package_path": {"type": ["string", "null"]},
        "review_status": {"enum": REVIEW_STATUS},
        "release_connectivity": {"type": "boolean"},
        "release_stereo": {"type": "boolean"},
        "release_to_graph": {"type": "boolean"},
        "release_to_csv": {"type": "boolean"},
        "reasons": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}

STEREO_EVIDENCE_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "source_document_layout_path", "source_chemical_semantics_path", "source_multimodal_mapping_path",
            "source_resolved_structures_path", "source_validated_structures_path", "source_visual_structure_review_path",
            "source_reaction_topology_path", "source_scope_semantics_path", "source_si_document_layout_paths", "source_si_text_paths", "resolver_version", "rdkit_backend", "outputs",
            "records", "review_queue", "status_summary", "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_document_layout_path": {"type": "string", "minLength": 1},
            "source_chemical_semantics_path": {"type": "string", "minLength": 1},
            "source_multimodal_mapping_path": {"type": "string", "minLength": 1},
            "source_resolved_structures_path": {"type": "string", "minLength": 1},
            "source_validated_structures_path": {"type": "string", "minLength": 1},
            "source_visual_structure_review_path": {"type": "string", "minLength": 1},
            "source_reaction_topology_path": {"type": ["string", "null"]},
            "source_scope_semantics_path": {"type": ["string", "null"]},
            "source_si_document_layout_paths": {"type": "array", "items": {"type": "string"}},
            "source_si_text_paths": {"type": "array", "items": {"type": "string"}},
            "resolver_version": {"type": "string", "minLength": 1},
            "rdkit_backend": {"type": "object"},
            "outputs": {
                "type": "object", "required": ["stereo_evidence", "stereo_review_queue", "review_bundles_dir", "stereo_renders_dir"],
                "properties": {
                    "stereo_evidence": {"type": "string", "minLength": 1}, "stereo_review_queue": {"type": "string", "minLength": 1},
                    "review_bundles_dir": {"type": "string", "minLength": 1}, "stereo_renders_dir": {"type": "string", "minLength": 1},
                }, "additionalProperties": False,
            },
            "records": {"type": "array", "items": STEREO_RECORD_SCHEMA},
            "review_queue": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["STEREO_EVIDENCE_COMPLETE", "REVIEW_REQUIRED", "NO_STEREO_TARGETS", "RDKIT_UNAVAILABLE"]},
        },
        "additionalProperties": False,
    },
)
