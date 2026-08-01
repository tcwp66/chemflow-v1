"""Public, evidence-bound image reaction-topology contract.

This schema deliberately stops before molecular recognition.  A structure object
is only a detected visual region with a page/figure locator; it is not a
molecular graph and has no SMILES field.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.reaction_topology"

BBOX_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

LABEL_CANDIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["label", "bbox", "source", "evidence_refs", "confidence"],
    "properties": {
        "label": {"type": "string", "minLength": 1},
        "bbox": BBOX_SCHEMA,
        "source": {"enum": ["MOLCOREF", "LOCAL_OCR", "RUNNER_CANDIDATE"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
    },
    "additionalProperties": False,
}

STRUCTURE_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "structure_object_id",
        "figure_id",
        "page_number",
        "bbox",
        "page_bbox",
        "coordinate_system",
        "detection_source",
        "raw_score",
        "label_candidates",
        "label_status",
        "evidence_refs",
        "status",
    ],
    "properties": {
        "structure_object_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "bbox": BBOX_SCHEMA,
        "page_bbox": BBOX_SCHEMA,
        "coordinate_system": {"const": "FIGURE_IMAGE_PX_TOP_LEFT"},
        "detection_source": {"type": "string", "minLength": 1},
        "raw_score": {"type": ["number", "null"]},
        "label_candidates": {"type": "array", "items": LABEL_CANDIDATE_SCHEMA},
        "label_status": {"enum": ["LABEL_RESOLVED", "LABEL_PRESENT", "LABEL_NOT_PRESENT", "LABEL_NOT_APPLICABLE", "LABEL_UNRESOLVED", "LABEL_CONFLICT", "LABEL_MAPPING_CONFLICT"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": ["OBJECT_DETECTED", "REVIEW_REQUIRED"]},
    },
    "additionalProperties": False,
}

ARROW_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "arrow_id",
        "figure_id",
        "page_number",
        "bbox",
        "page_bbox",
        "direction",
        "detection_source",
        "raw_score",
        "evidence_refs",
        "status",
    ],
    "properties": {
        "arrow_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "bbox": BBOX_SCHEMA,
        "page_bbox": BBOX_SCHEMA,
        "direction": {"enum": ["LEFT_TO_RIGHT", "RIGHT_TO_LEFT", "TOP_TO_BOTTOM", "BOTTOM_TO_TOP", "UNKNOWN"]},
        "detection_source": {"type": "string", "minLength": 1},
        "raw_score": {"type": ["number", "null"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": ["ARROW_DETECTED", "DIRECTION_UNRESOLVED", "ARROW_RELATION_INFERRED"]},
    },
    "additionalProperties": False,
}

CONDITION_REGION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "condition_region_id",
        "figure_id",
        "page_number",
        "bbox",
        "page_bbox",
        "detection_source",
        "text",
        "evidence_refs",
        "status",
    ],
    "properties": {
        "condition_region_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "bbox": BBOX_SCHEMA,
        "page_bbox": BBOX_SCHEMA,
        "detection_source": {"type": "string", "minLength": 1},
        "text": {"type": ["string", "null"]},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": ["CONDITION_REGION_DETECTED", "TEXT_UNAVAILABLE"]},
    },
    "additionalProperties": False,
}

FIGURE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "figure_id",
        "page_number",
        "page_bbox",
        "image_path",
        "image_sha256",
        "image_width",
        "image_height",
        "image_origin",
        "caption_block_ids",
        "caption_text",
        "figure_refs",
        "evidence_refs",
    ],
    "properties": {
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "page_bbox": BBOX_SCHEMA,
        "image_path": {"type": "string", "minLength": 1},
        "image_sha256": {"type": "string", "minLength": 1},
        "image_width": {"type": "integer", "minimum": 1},
        "image_height": {"type": "integer", "minimum": 1},
        "image_origin": {"enum": ["MINERU_FIGURE_IMAGE", "PAGE_BBOX_CROP"]},
        "caption_block_ids": {"type": "array", "items": {"type": "string"}},
        "caption_text": {"type": "array", "items": {"type": "string"}},
        "figure_refs": {"type": "array", "items": {"type": "string"}},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

REACTION_TOPOLOGY_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "reaction_id",
        "figure_id",
        "reactant_object_ids",
        "product_object_ids",
        "arrow_ids",
        "condition_region_ids",
        "direction",
        "confidence",
        "evidence_refs",
        "status",
    ],
    "properties": {
        "reaction_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "reactant_object_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "product_object_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "arrow_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "condition_region_ids": {"type": "array", "items": {"type": "string"}},
        "direction": {"enum": ["LEFT_TO_RIGHT", "RIGHT_TO_LEFT", "TOP_TO_BOTTOM", "BOTTOM_TO_TOP", "UNKNOWN"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "status": {"enum": ["TOPOLOGY_CONFIRMED", "TOPOLOGY_PARTIAL", "TOPOLOGY_CONFLICT", "REVIEW_REQUIRED"]},
    },
    "additionalProperties": False,
}

REACTION_TOPOLOGY_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_layout_path",
            "source_layout_sha256",
            "topology_output_path",
            "parser_version",
            "candidate_backend",
            "figures",
            "structure_objects",
            "arrow_objects",
            "condition_regions",
            "figure_reactions",
            "unresolved_objects",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_layout_path": {"type": ["string", "null"]},
            "source_layout_sha256": {"type": ["string", "null"]},
            "topology_output_path": {"type": ["string", "null"]},
            "parser_version": {"type": "string", "minLength": 1},
            "candidate_backend": {"type": "object"},
            "figures": {"type": "array", "items": FIGURE_SCHEMA},
            "structure_objects": {"type": "array", "items": STRUCTURE_OBJECT_SCHEMA},
            "arrow_objects": {"type": "array", "items": ARROW_OBJECT_SCHEMA},
            "condition_regions": {"type": "array", "items": CONDITION_REGION_SCHEMA},
            "figure_reactions": {"type": "array", "items": REACTION_TOPOLOGY_ITEM_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["TOPOLOGY_CONFIRMED", "TOPOLOGY_PARTIAL", "TOPOLOGY_CONFLICT", "REVIEW_REQUIRED"]},
        },
        "additionalProperties": False,
    },
)
