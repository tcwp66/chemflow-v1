"""Evidence-bound DECIMER-Image-Segmentation artifact contract.

The artifact carries visual instances and crop candidates only.  It deliberately
contains neither molecular graphs nor inferred chemical identities.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.structure_segment"

BBOX_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

ALIGNMENT_CANDIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["figure_object_id", "score", "iou", "center_distance"],
    "properties": {
        "figure_object_id": {"type": "string", "minLength": 1},
        "score": {"type": "number", "minimum": 0, "maximum": 1},
        "iou": {"type": "number", "minimum": 0, "maximum": 1},
        "center_distance": {"type": "number", "minimum": 0},
    },
    "additionalProperties": False,
}

CONTEXT_REGION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["region_id", "kind", "bbox", "source"],
    "properties": {
        "region_id": {"type": "string", "minLength": 1},
        "kind": {"enum": ["ARROW", "CONDITION", "LABEL", "MINERU_TEXT"]},
        "bbox": BBOX_SCHEMA,
        "source": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

REACTION_PARTICIPATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["reaction_id", "reaction_role", "evidence_refs"],
    "properties": {
        "reaction_id": {"type": "string", "minLength": 1},
        "reaction_role": {"enum": ["reactant", "product", "unknown"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}

SEGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "segment_id",
        "figure_id",
        "page_number",
        "figure_object_id",
        "reaction_id",
        "reaction_role",
        "compound_label",
        "raw_mask_path",
        "expanded_mask_path",
        "bbox_crop_path",
        "structure_crop_path",
        "context_crop_path",
        "candidate_crop_paths",
        "metadata_path",
        "bbox_figure",
        "bbox_page",
        "raw_mask_bbox_figure",
        "expanded_mask_bbox_figure",
        "coordinate_system",
        "detection_score",
        "alignment_confidence",
        "alignment_status",
        "alignment_candidates",
        "context_regions",
        "classifier_hints",
        "segment_status",
        "provenance_ids",
    ],
    "properties": {
        "segment_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "figure_object_id": {"type": ["string", "null"]},
        "reaction_id": {"type": ["string", "null"]},
        "reaction_role": {"enum": ["reactant", "product", "unknown"]},
        "reaction_participations": {
            "type": "array",
            "items": REACTION_PARTICIPATION_SCHEMA,
        },
        "compound_label": {"type": ["string", "null"]},
        "raw_mask_path": {"type": "string", "minLength": 1},
        "expanded_mask_path": {"type": "string", "minLength": 1},
        "bbox_crop_path": {"type": "string", "minLength": 1},
        "structure_crop_path": {"type": "string", "minLength": 1},
        "context_crop_path": {"type": "string", "minLength": 1},
        "candidate_crop_paths": {
            "type": "object",
            "required": ["raw_masked", "expanded_masked", "bbox"],
            "properties": {
                "raw_masked": {"type": "string", "minLength": 1},
                "expanded_masked": {"type": "string", "minLength": 1},
                "bbox": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "metadata_path": {"type": "string", "minLength": 1},
        "bbox_figure": BBOX_SCHEMA,
        "bbox_page": BBOX_SCHEMA,
        "raw_mask_bbox_figure": BBOX_SCHEMA,
        "expanded_mask_bbox_figure": BBOX_SCHEMA,
        "coordinate_system": {"const": "FIGURE_IMAGE_PX_TOP_LEFT"},
        "detection_score": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "alignment_confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "alignment_status": {"enum": ["OBJECT_ALIGNMENT_CONFIRMED", "AI_SCENE_GEOMETRY_CONFIRMED", "OBJECT_ALIGNMENT_CONFLICT"]},
        "alignment_candidates": {"type": "array", "items": ALIGNMENT_CANDIDATE_SCHEMA},
        "context_regions": {"type": "array", "items": CONTEXT_REGION_SCHEMA},
        "classifier_hints": {"type": "array", "items": {"type": "string"}},
        "segment_status": {"enum": ["SEGMENT_DETECTED", "OBJECT_ALIGNMENT_CONFIRMED", "AI_SCENE_GEOMETRY_CONFIRMED", "OBJECT_ALIGNMENT_CONFLICT", "REVIEW_REQUIRED"]},
        "provenance_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

STRUCTURE_SEGMENT_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_layout_path",
            "source_topology_path",
            "source_mapping_path",
            "source_reaction_scene_path",
            "source_ai_scene_plan_path",
            "segment_output_path",
            "segmenter_version",
            "candidate_backend",
            "figures",
            "segments",
            "unresolved_objects",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_layout_path": {"type": ["string", "null"]},
            "source_topology_path": {"type": ["string", "null"]},
            "source_mapping_path": {"type": ["string", "null"]},
            "source_reaction_scene_path": {"type": ["string", "null"]},
            "source_ai_scene_plan_path": {"type": ["string", "null"]},
            "segment_output_path": {"type": ["string", "null"]},
            "segmenter_version": {"type": "string", "minLength": 1},
            "candidate_backend": {"type": "object"},
            "figures": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["figure_id", "page_number", "image_path", "image_sha256", "image_width", "image_height", "page_bbox", "image_origin"],
                    "properties": {
                        "figure_id": {"type": "string", "minLength": 1},
                        "page_number": {"type": "integer", "minimum": 1},
                        "image_path": {"type": "string", "minLength": 1},
                        "image_sha256": {"type": "string", "minLength": 1},
                        "image_width": {"type": "integer", "minimum": 1},
                        "image_height": {"type": "integer", "minimum": 1},
                        "page_bbox": BBOX_SCHEMA,
                        "image_origin": {"enum": ["MINERU_FIGURE_IMAGE", "PAGE_BBOX_CROP"]},
                    },
                    "additionalProperties": False,
                },
            },
            "segments": {"type": "array", "items": SEGMENT_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["SEGMENT_CLEAN", "REVIEW_REQUIRED", "NO_SEGMENTS"]},
        },
        "additionalProperties": False,
    },
)
