"""Semantic eligibility contract for visual reaction-scene processing.

The contract intentionally decides only whether an already detected visual
scene is relevant to structure extraction.  It does not recognise a molecule,
create a label, or release a reaction.  This makes the chemistry-first text /
caption interpretation available to every later visual stage without letting
arrows or spatial proximity become a hidden role assignment mechanism.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.reaction_scene"

SCENE_KIND = [
    "REACTION_SCENE",
    "SCOPE_SCENE",
    "MECHANISTIC_SCENE",
    "CRYSTAL_OR_XRD_SCENE",
    "UNRESOLVED_CHEMICAL_SCENE",
]

SELECTION_STATUS = [
    "SELECTED_FOR_SEGMENTATION",
    "EXCLUDED_FROM_SEGMENTATION",
    "REVIEW_REQUIRED",
]

FIGURE_SCENE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "figure_id",
        "page_number",
        "figure_refs",
        "scene_kind",
        "selection_status",
        "ocsr_eligible",
        "ai_recovery_eligible",
        "selected_structure_object_ids",
        "excluded_structure_object_ids",
        "semantic_event_ids",
        "scope_template_ids",
        "evidence_refs",
        "decision_reasons",
    ],
    "properties": {
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "figure_refs": {"type": "array", "items": {"type": "string"}},
        "scene_kind": {"enum": SCENE_KIND},
        "selection_status": {"enum": SELECTION_STATUS},
        "ocsr_eligible": {"type": "boolean"},
        "ai_recovery_eligible": {"type": "boolean"},
        "selected_structure_object_ids": {"type": "array", "items": {"type": "string"}},
        "excluded_structure_object_ids": {"type": "array", "items": {"type": "string"}},
        "semantic_event_ids": {"type": "array", "items": {"type": "string"}},
        "scope_template_ids": {"type": "array", "items": {"type": "string"}},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "decision_reasons": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

REACTION_SCENE_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_chemical_semantics_path",
            "source_reaction_topology_path",
            "source_multimodal_mapping_path",
            "scene_output_path",
            "scene_version",
            "figures",
            "unresolved_figures",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_chemical_semantics_path": {"type": ["string", "null"]},
            "source_reaction_topology_path": {"type": ["string", "null"]},
            "source_multimodal_mapping_path": {"type": ["string", "null"]},
            "scene_output_path": {"type": ["string", "null"]},
            "scene_version": {"type": "string", "minLength": 1},
            "figures": {"type": "array", "items": FIGURE_SCENE_SCHEMA},
            "unresolved_figures": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["SCENE_READY", "REVIEW_REQUIRED", "NO_ELIGIBLE_SCENES"]},
        },
        "additionalProperties": False,
    },
)
