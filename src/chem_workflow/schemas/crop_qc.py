"""Deterministic crop-quality gate contract for OCSR handoff."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema

SCHEMA_NAME = "chem_workflow.crop_qc"

CROP_STATUS = [
    "CROP_PASS",
    "SEGMENT_INCOMPLETE",
    "SEGMENT_SPLIT",
    "SEGMENT_MERGED",
    "SEGMENT_CONTAMINATED",
    "SEGMENT_TEXT_LOSS",
    "VALID_MULTICOMPONENT",
    "GENERIC_SCAFFOLD",
    "OPEN_FRAGMENT",
    "REVIEW_REQUIRED",
]

QC_RECORD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "segment_id",
        "figure_id",
        "structure_complete",
        "border_touch",
        "truncated_bond_risk",
        "neighbor_contamination",
        "arrow_contamination",
        "text_contamination",
        "split_detected",
        "merge_detected",
        "special_type",
        "mask_difference_ratio",
        "selected_crop_path",
        "selected_crop_kind",
        "release_to_ocsr",
        "status",
        "reasons",
        "evidence",
        "provenance_ids",
    ],
    "properties": {
        "segment_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "structure_complete": {"type": "boolean"},
        "border_touch": {"type": "boolean"},
        "truncated_bond_risk": {"type": "boolean"},
        "neighbor_contamination": {"type": "boolean"},
        "arrow_contamination": {"type": "boolean"},
        "text_contamination": {"type": "array", "items": {"type": "string"}},
        "split_detected": {"type": "boolean"},
        "merge_detected": {"type": "boolean"},
        "special_type": {"type": ["string", "null"], "enum": [None, "VALID_MULTICOMPONENT", "METAL_COMPLEX", "GENERIC_SCAFFOLD", "OPEN_FRAGMENT"]},
        "mask_difference_ratio": {"type": "number", "minimum": 0, "maximum": 1},
        "selected_crop_path": {"type": ["string", "null"]},
        "selected_crop_kind": {"type": ["string", "null"], "enum": [None, "raw_masked", "expanded_masked", "bbox"]},
        "release_to_ocsr": {"type": "boolean"},
        "status": {"enum": CROP_STATUS},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "evidence": {"type": "array", "items": {"type": "object"}},
        "provenance_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    },
    "additionalProperties": False,
}

CROP_QC_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": ["document_id", "source_segments_path", "qc_output_path", "qc_version", "crops", "unresolved_objects", "status_summary", "document_status"],
        "properties": {
            "document_id": {"type": "string", "minLength": 1},
            "source_segments_path": {"type": ["string", "null"]},
            "qc_output_path": {"type": ["string", "null"]},
            "qc_version": {"type": "string", "minLength": 1},
            "crops": {"type": "array", "items": QC_RECORD_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": CROP_STATUS + ["NO_SEGMENTS"]},
        },
        "additionalProperties": False,
    },
)
