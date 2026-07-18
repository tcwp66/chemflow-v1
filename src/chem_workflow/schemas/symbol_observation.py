"""Public contract for deterministic visual symbol observations.

This schema holds OCR and image-geometry evidence only.  It intentionally has
no semantic definition, molecular graph, or corrected SMILES field.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.symbol_observations"

BBOX_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 4,
    "maxItems": 4,
}

GEOMETRY_STATUS = [
    "STEREOCENTER_MARKER",
    "OPEN_CONNECTION_SYMBOL",
    "ANNOTATION_SYMBOL",
    "GEOMETRY_REQUIRED",
]

SYMBOL_OBSERVATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "observation_id",
        "figure_id",
        "page_number",
        "segment_id",
        "symbol_text",
        "normalized_symbol",
        "bbox",
        "coordinate_system",
        "ocr_confidence",
        "nearest_structure_id",
        "nearest_bond_id",
        "distance_to_structure",
        "distance_to_bond_endpoint",
        "endpoint_margin",
        "is_connected_to_bond",
        "is_at_bond_endpoint",
        "has_open_valence_evidence",
        "near_stereocenter",
        "near_wedge_or_hash_bond",
        "inside_structure_bbox",
        "possible_annotation",
        "possible_footnote_marker",
        "geometry_status",
        "source_image_path",
        "source_image_sha256",
        "evidence_images",
        "geometry_evidence",
    ],
    "properties": {
        "observation_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1},
        "segment_id": {"type": "string", "minLength": 1},
        "symbol_text": {"type": "string", "minLength": 1},
        "normalized_symbol": {"type": "string", "minLength": 1},
        "bbox": BBOX_SCHEMA,
        "coordinate_system": {"const": "FIGURE_IMAGE_PX_TOP_LEFT"},
        "ocr_confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "nearest_structure_id": {"type": ["string", "null"]},
        "nearest_bond_id": {"type": ["string", "null"]},
        "distance_to_structure": {"type": "number", "minimum": 0},
        "distance_to_bond_endpoint": {"type": "number", "minimum": 0},
        "endpoint_margin": {"type": ["number", "null"], "minimum": 0},
        "is_connected_to_bond": {"type": "boolean"},
        "is_at_bond_endpoint": {"type": "boolean"},
        "has_open_valence_evidence": {"type": "boolean"},
        "near_stereocenter": {"type": "boolean"},
        "near_wedge_or_hash_bond": {"type": "boolean"},
        "inside_structure_bbox": {"type": "boolean"},
        "possible_annotation": {"type": "boolean"},
        "possible_footnote_marker": {"type": "boolean"},
        "geometry_status": {"enum": GEOMETRY_STATUS},
        "source_image_path": {"type": "string", "minLength": 1},
        "source_image_sha256": {"type": "string", "minLength": 1},
        "evidence_images": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "geometry_evidence": {
            "type": "object",
            "required": ["threshold_px", "endpoint_count", "image_width", "image_height", "ocr_backend"],
            "properties": {
                "threshold_px": {"type": "number", "minimum": 0},
                "endpoint_count": {"type": "integer", "minimum": 0},
                "image_width": {"type": "integer", "minimum": 1},
                "image_height": {"type": "integer", "minimum": 1},
                "ocr_backend": {"type": "string", "minLength": 1},
                "endpoint_candidates": {"type": "array", "items": {"type": "object"}},
            },
            "additionalProperties": False,
        },
    },
    "additionalProperties": False,
}

SYMBOL_OBSERVATIONS_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id",
            "source_segments_path",
            "observer_version",
            "ocr_backend",
            "observations",
            "unresolved_objects",
            "status_summary",
            "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_segments_path": {"type": "string", "minLength": 1},
            "observer_version": {"type": "string", "minLength": 1},
            "ocr_backend": {"type": "object"},
            "observations": {"type": "array", "items": SYMBOL_OBSERVATION_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["GEOMETRY_CONFIRMED", "REVIEW_REQUIRED", "NO_SYMBOLS_DETECTED", "OCR_UNAVAILABLE"]},
        },
        "additionalProperties": False,
    },
)
