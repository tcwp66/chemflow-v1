"""Contract for an AI-proposed, geometry-only Figure scene plan.

The planner may locate a shared template and individual Scope cards, but it
never returns chemical identities, SMILES, reaction roles, or release flags.
All proposed pixels remain subject to the normal crop-QC, symbol, OCSR,
visual-review, stereo, and graph gates.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.ai_scene_plan"

BBOX_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

TEMPLATE_REGION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["region_id", "bbox", "plan_confidence", "markush_status", "evidence_refs"],
    "properties": {
        "region_id": {"type": "string", "minLength": 1},
        "bbox": BBOX_SCHEMA,
        "plan_confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "markush_status": {"enum": ["MARKUSH_OR_OPEN", "NO_MARKUSH_OBSERVED", "UNDETERMINED"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

INSTANCE_REGION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["region_id", "card_bbox", "structure_bbox", "result_bbox", "plan_confidence", "evidence_refs"],
    "properties": {
        "region_id": {"type": "string", "minLength": 1},
        "card_bbox": BBOX_SCHEMA,
        "structure_bbox": BBOX_SCHEMA,
        "result_bbox": {"anyOf": [BBOX_SCHEMA, {"type": "null"}]},
        "plan_confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

EXCLUDED_REGION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["region_id", "bbox", "reason", "evidence_refs"],
    "properties": {
        "region_id": {"type": "string", "minLength": 1},
        "bbox": BBOX_SCHEMA,
        "reason": {"type": "string", "minLength": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

FIGURE_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "figure_id", "page_number", "image_path", "image_sha256", "image_width", "image_height",
        "plan_status", "template_regions", "instance_regions", "excluded_regions", "raw_response_path",
        "raw_response_sha256", "evidence_refs", "issues",
    ],
    "properties": {
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "image_path": {"type": "string", "minLength": 1},
        "image_sha256": {"type": "string", "minLength": 1},
        "image_width": {"type": "integer", "minimum": 1},
        "image_height": {"type": "integer", "minimum": 1},
        "plan_status": {"enum": ["PLAN_CONFIRMED", "PLAN_REVIEW_REQUIRED", "PLAN_FAILED", "NOT_ELIGIBLE"]},
        "template_regions": {"type": "array", "items": TEMPLATE_REGION_SCHEMA},
        "instance_regions": {"type": "array", "items": INSTANCE_REGION_SCHEMA},
        "excluded_regions": {"type": "array", "items": EXCLUDED_REGION_SCHEMA},
        "raw_response_path": {"type": ["string", "null"]},
        "raw_response_sha256": {"type": ["string", "null"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "issues": {"type": "array", "items": {"type": "object"}},
    },
    "additionalProperties": False,
}

AI_SCENE_PLAN_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "source_reaction_scene_path", "source_reaction_topology_path", "scene_plan_output_path",
            "planner_version", "planner_backend", "figures", "unresolved_figures", "status_summary", "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_reaction_scene_path": {"type": ["string", "null"]},
            "source_reaction_topology_path": {"type": ["string", "null"]},
            "scene_plan_output_path": {"type": ["string", "null"]},
            "planner_version": {"type": "string", "minLength": 1},
            "planner_backend": {"type": "object"},
            "figures": {"type": "array", "items": FIGURE_PLAN_SCHEMA},
            "unresolved_figures": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["SCENE_PLAN_READY", "REVIEW_REQUIRED", "NO_ELIGIBLE_SCENES"]},
        },
        "additionalProperties": False,
    },
)
