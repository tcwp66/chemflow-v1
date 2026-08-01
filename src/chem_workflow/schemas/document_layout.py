from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.document_layout"

BBOX_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

SOURCE_LOCATOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["raw_file", "entry_index", "raw_block_id"],
    "properties": {
        "raw_file": {"type": ["string", "null"]},
        "entry_index": {"type": ["integer", "null"], "minimum": 0},
        "raw_page_index": {"type": ["integer", "null"], "minimum": 0},
        "raw_type": {"type": ["string", "null"]},
        "raw_block_id": {"type": ["string", "integer", "null"]},
    },
    "additionalProperties": False,
}

BLOCK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "block_id",
        "block_type",
        "page_number",
        "bbox",
        "raw_bbox",
        "raw_coordinate_space",
        "reading_order_index",
        "confidence",
        "source_type",
        "source_locator",
        "content",
        "image_path",
        "payload_status",
    ],
    "properties": {
        "block_id": {"type": "string", "minLength": 1},
        "block_type": {"enum": ["TEXT", "FIGURE", "TABLE", "CAPTION"]},
        "page_number": {"type": "integer", "minimum": 1},
        "bbox": BBOX_SCHEMA,
        "raw_bbox": BBOX_SCHEMA,
        "raw_coordinate_space": {
            "enum": ["MINERU_PAGE", "MINERU_CONTENT_LIST_CANVAS_1000", "NORMALIZED_0_1", "UNKNOWN"]
        },
        "reading_order_index": {"type": "integer", "minimum": 0},
        "confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "source_type": {"enum": ["MINERU_CONTENT_LIST", "MINERU_MIDDLE_JSON", "MINERU_MODEL_JSON"]},
        "source_locator": SOURCE_LOCATOR_SCHEMA,
        "content": {"type": ["string", "null"]},
        "image_path": {"type": ["string", "null"]},
        "payload_status": {"enum": ["PRESENT", "MISSING"]},
        "raw_type": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

CAPTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": BLOCK_SCHEMA["required"] + ["associated_block_ids", "association_method", "association_status"],
    "properties": {
        **BLOCK_SCHEMA["properties"],
        "associated_block_ids": {"type": "array", "items": {"type": "string"}},
        "association_method": {
            "enum": ["RAW_REFERENCE", "READING_ORDER_PRECEDING", "SPATIAL_NEAREST", "SCHEME_GROUP_SPATIAL", "UNASSOCIATED"]
        },
        "association_status": {"enum": ["MATCHED", "UNMATCHED", "AMBIGUOUS"]},
    },
    "additionalProperties": False,
}

COORDINATE_SYSTEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "canonical_units",
        "origin",
        "raw_coordinate_space",
        "raw_to_canonical",
        "canonical_to_rendered",
    ],
    "properties": {
        "canonical_units": {"const": "MINERU_PAGE"},
        "origin": {"const": "TOP_LEFT"},
        "raw_coordinate_space": {
            "enum": ["MINERU_PAGE", "MINERU_CONTENT_LIST_CANVAS_1000", "NORMALIZED_0_1", "UNKNOWN"]
        },
        "raw_to_canonical": {
            "type": "object",
            "required": ["scale_x", "scale_y"],
            "properties": {"scale_x": {"type": "number"}, "scale_y": {"type": "number"}},
            "additionalProperties": False,
        },
        "canonical_to_rendered": {
            "type": "object",
            "required": ["scale_x", "scale_y"],
            "properties": {"scale_x": {"type": "number"}, "scale_y": {"type": "number"}},
            "additionalProperties": False,
        },
    },
    "additionalProperties": False,
}

PAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "page_number",
        "raw_page_index",
        "width",
        "height",
        "rendered_image_path",
        "rendered_image_sha256",
        "rendered_width",
        "rendered_height",
        "visualization_path",
        "coordinate_system",
        "text_blocks",
        "figure_blocks",
        "table_blocks",
        "captions",
        "unlocated_blocks",
        "reading_order",
    ],
    "properties": {
        "page_number": {"type": "integer", "minimum": 1},
        "raw_page_index": {"type": "integer", "minimum": 0},
        "width": {"type": "number", "exclusiveMinimum": 0},
        "height": {"type": "number", "exclusiveMinimum": 0},
        "rendered_image_path": {"type": ["string", "null"]},
        "rendered_image_sha256": {"type": ["string", "null"]},
        "rendered_width": {"type": ["integer", "null"], "minimum": 1},
        "rendered_height": {"type": ["integer", "null"], "minimum": 1},
        "visualization_path": {"type": ["string", "null"]},
        "coordinate_system": COORDINATE_SYSTEM_SCHEMA,
        "text_blocks": {"type": "array", "items": BLOCK_SCHEMA},
        "figure_blocks": {"type": "array", "items": BLOCK_SCHEMA},
        "table_blocks": {"type": "array", "items": BLOCK_SCHEMA},
        "captions": {"type": "array", "items": CAPTION_SCHEMA},
        "unlocated_blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["source_type", "source_locator", "raw_type", "content", "image_path", "reason"],
                "properties": {
                    "source_type": {"enum": ["MINERU_CONTENT_LIST", "MINERU_MIDDLE_JSON", "MINERU_MODEL_JSON"]},
                    "source_locator": SOURCE_LOCATOR_SCHEMA,
                    "raw_type": {"type": ["string", "null"]},
                    "content": {"type": ["string", "null"]},
                    "image_path": {"type": ["string", "null"]},
                    "reason": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        "reading_order": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}

RAW_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["kind", "path", "sha256", "format_version", "mineru_version", "parse_mode"],
    "properties": {
        "kind": {"enum": ["CONTENT_LIST", "MIDDLE_JSON", "MODEL_JSON"]},
        "path": {"type": "string"},
        "sha256": {"type": "string"},
        "format_version": {"type": "string", "minLength": 1},
        "mineru_version": {"type": ["string", "null"]},
        "parse_mode": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

DOCUMENT_LAYOUT_DATA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "document_id",
        "source_file",
        "source_sha256",
        "source_size_bytes",
        "raw_mineru_outputs",
        "page_selection",
        "normalizer_version",
        "layout_json_path",
        "normalizer_unmapped_blocks_path",
        "normalizer_unmapped_blocks_sha256",
        "normalization",
        "pages",
    ],
    "properties": {
        "document_id": {"type": "string", "minLength": 1},
        "source_file": {"type": ["string", "null"]},
        "source_sha256": {"type": ["string", "null"]},
        "source_size_bytes": {"type": ["integer", "null"], "minimum": 0},
        "raw_mineru_outputs": {"type": "array", "items": RAW_OUTPUT_SCHEMA},
        "page_selection": {"type": "array", "items": {"type": "integer", "minimum": 1}},
        "normalizer_version": {"type": "string", "minLength": 1},
        "layout_json_path": {"type": ["string", "null"]},
        "normalizer_unmapped_blocks_path": {"type": ["string", "null"]},
        "normalizer_unmapped_blocks_sha256": {"type": ["string", "null"]},
        "normalization": {
            "type": "object",
            "required": [
                "content_list_adapter",
                "content_list_format",
                "mineru_version",
                "parse_mode",
                "raw_valid_counts",
                "normalized_counts",
                "unmapped_block_count",
            ],
            "properties": {
                "content_list_adapter": {"type": "string", "minLength": 1},
                "content_list_format": {"type": "string", "minLength": 1},
                "mineru_version": {"type": ["string", "null"]},
                "parse_mode": {"type": ["string", "null"]},
                "raw_valid_counts": {
                    "type": "object",
                    "required": ["text", "image"],
                    "properties": {
                        "text": {"type": "integer", "minimum": 0},
                        "image": {"type": "integer", "minimum": 0},
                    },
                    "additionalProperties": False,
                },
                "normalized_counts": {
                    "type": "object",
                    "required": ["text", "image", "table", "caption"],
                    "properties": {
                        "text": {"type": "integer", "minimum": 0},
                        "image": {"type": "integer", "minimum": 0},
                        "table": {"type": "integer", "minimum": 0},
                        "caption": {"type": "integer", "minimum": 0},
                    },
                    "additionalProperties": False,
                },
                "unmapped_block_count": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
        "pages": {"type": "array", "items": PAGE_SCHEMA},
        "parse_backend": {"type": "object"},
    },
    "additionalProperties": False,
}

DOCUMENT_LAYOUT_SCHEMA = artifact_schema(SCHEMA_NAME, DOCUMENT_LAYOUT_DATA_SCHEMA)
