"""Contracts for generic Figure/Scheme label evidence and global matching.

The label resolver is deliberately a visual-evidence stage.  It can describe
and uniquely bind a printed label, but it never creates a structure identity,
SMILES, graph node, or release decision.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.figure_labels"
FIGURE_LAYOUT_SCHEMA_NAME = "chem_workflow.figure_layout"
STRUCTURE_LABEL_MAPPING_SCHEMA_NAME = "chem_workflow.structure_label_mapping"
LABEL_REVIEW_QUEUE_SCHEMA_NAME = "chem_workflow.label_review_queue"
LABEL_RESOLUTION_REPORT_SCHEMA_NAME = "chem_workflow.label_resolution_report"
FIGURE_TEXT_LINES_SCHEMA_NAME = "chem_workflow.figure_text_lines"
RESULT_LINE_TOKENS_SCHEMA_NAME = "chem_workflow.result_line_tokens"
SCOPE_CARDS_SCHEMA_NAME = "chem_workflow.scope_cards"
SCOPE_CARD_CENSUS_SCHEMA_NAME = "chem_workflow.scope_card_census"
SCOPE_CARD_REGIONS_SCHEMA_NAME = "chem_workflow.scope_card_regions"
STRUCTURE_REDETECTION_TASKS_SCHEMA_NAME = "chem_workflow.structure_redetection_tasks"
STRUCTURE_REDETECTION_RESULTS_SCHEMA_NAME = "chem_workflow.structure_redetection_results"
SCOPE_RESOLUTION_REPORT_SCHEMA_NAME = "chem_workflow.scope_resolution_report"
CARD_REGION_GEOMETRY_REPORT_SCHEMA_NAME = "chem_workflow.card_region_geometry_report"
CARD_REGION_REBUILDS_SCHEMA_NAME = "chem_workflow.card_region_rebuilds"
STRUCTURE_REDETECTION_CROP_QC_SCHEMA_NAME = "chem_workflow.structure_redetection_crop_qc"
STRUCTURE_CROP_CANDIDATES_SCHEMA_NAME = "chem_workflow.structure_crop_candidates"
STRUCTURE_CROP_QC_SCHEMA_NAME = "chem_workflow.structure_crop_qc"
STRUCTURE_CROP_REVIEW_QUEUE_SCHEMA_NAME = "chem_workflow.structure_crop_review_queue"
SELECTED_STRUCTURE_CROPS_SCHEMA_NAME = "chem_workflow.selected_structure_crops"
STRUCTURE_CROP_REFINEMENT_REPORT_SCHEMA_NAME = "chem_workflow.structure_crop_refinement_report"
STRUCTURE_ROI_MASKS_SCHEMA_NAME = "chem_workflow.structure_roi_masks"
CROP_MASK_PROJECTIONS_SCHEMA_NAME = "chem_workflow.crop_mask_projections"
MASK_AWARE_CROP_QC_SCHEMA_NAME = "chem_workflow.mask_aware_crop_qc"
SAFE_EXPANSION_PLANS_SCHEMA_NAME = "chem_workflow.safe_expansion_plans"
TARGET_SHAPE_EXTRACTION_SCHEMA_NAME = "chem_workflow.target_shape_extraction"
ADAPTIVE_CROP_ITERATIONS_SCHEMA_NAME = "chem_workflow.adaptive_crop_iterations"
PIXELWISE_MASK_METRICS_SCHEMA_NAME = "chem_workflow.pixelwise_mask_metrics"
ADAPTIVE_CROP_ACTIONS_SCHEMA_NAME = "chem_workflow.adaptive_crop_actions"
FINAL_SAFE_CROP_SCHEMA_NAME = "chem_workflow.final_safe_crop"
SOURCE_EXTENT_RESOLUTION_SCHEMA_NAME = "chem_workflow.source_extent_resolution"
PARENT_SOURCE_RECROPS_SCHEMA_NAME = "chem_workflow.parent_source_recrops"
SOURCE_COORDINATE_TRANSFORMS_SCHEMA_NAME = "chem_workflow.source_coordinate_transforms"
TARGET_MASK_RECOVERY_SCHEMA_NAME = "chem_workflow.target_mask_recovery"
BOUNDARY_DIAGNOSTICS_SCHEMA_NAME = "chem_workflow.boundary_diagnostics"
DIAGNOSTIC_OCSR_RESULTS_SCHEMA_NAME = "chem_workflow.diagnostic_ocsr_results"

BBOX_SCHEMA: dict[str, Any] = {
    "type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4
}

EVIDENCE_STATUS = [
    "DIRECT_OCR_CONFIRMED",
    "MULTIVARIANT_OCR_CONFIRMED",
    "GEOMETRY_CONFIRMED",
    "SEQUENCE_INFERRED_CANDIDATE",
    "VISUAL_REVIEW_CONFIRMED",
    "LABEL_UNRESOLVED",
    "LABEL_CONFLICT",
]
LABEL_TYPES = [
    "COMPOUND_LABEL", "PRODUCT_LABEL", "REACTANT_LABEL", "INTERMEDIATE_LABEL",
    "CATALYST_LABEL", "LIGAND_LABEL", "STEP_LABEL", "YIELD_TEXT", "EE_TEXT",
    "RESULT_TEXT", "CONDITION_TEXT", "ATOM_LABEL", "STRUCTURE_TEXT", "UNKNOWN_TEXT",
]
MAPPING_STATUS = ["MAPPING_CONFIRMED", "MAPPING_REVIEW_REQUIRED", "MAPPING_CONFLICT"]
RESULT_LINE_TYPES = ["INSTANCE_RESULT_LINE", "TEMPLATE_LABEL_LINE", "CONDITION_LINE", "FOOTNOTE_LINE", "DUPLICATE_RESULT_LINE", "OCR_FRAGMENT", "UNKNOWN_LINE"]
RESULT_TOKEN_TYPES = ["compound_label_token", "yield_token", "ee_token", "dr_token", "er_token", "rr_token", "footnote_token", "unknown_result_token"]
SCOPE_CARD_STATUS = ["INSTANCE_CONFIRMED", "INSTANCE_REVIEW_REQUIRED", "LABEL_CONFLICT", "STRUCTURE_MISSING", "RESULT_LINE_UNRESOLVED"]

OCR_CANDIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["raw_text", "normalized_text", "ocr_confidence", "preprocess_variant", "roi_path", "roi_sha256", "rule_match", "rejection_reason"],
    "properties": {
        "raw_text": {"type": "string"}, "normalized_text": {"type": ["string", "null"]},
        "ocr_confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "preprocess_variant": {"type": "string", "minLength": 1},
        "roi_path": {"type": "string", "minLength": 1}, "roi_sha256": {"type": "string", "minLength": 16},
        "rule_match": {"type": "string", "minLength": 1}, "rejection_reason": {"type": ["string", "null"]},
        "bbox": {"anyOf": [BBOX_SCHEMA, {"type": "null"}]},
    },
    "additionalProperties": False,
}

LABEL_OBSERVATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "label_id", "figure_id", "page_number", "raw_text", "normalized_text", "label_type", "bbox",
        "coordinate_system", "ocr_candidates", "evidence_status", "confidence", "evidence_refs",
        # Compatibility keys remain audit aliases; all new consumers use the fields above.
        "label_observation_id", "label_raw", "label_normalized", "source", "roi_bbox", "status",
    ],
    "properties": {
        "label_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1},
        "page_number": {"type": "integer", "minimum": 1}, "raw_text": {"type": "string", "minLength": 1},
        "normalized_text": {"type": ["string", "null"]}, "label_type": {"enum": LABEL_TYPES}, "bbox": BBOX_SCHEMA,
        "coordinate_system": {"const": "FIGURE_IMAGE_PX_TOP_LEFT"}, "ocr_candidates": {"type": "array", "items": OCR_CANDIDATE_SCHEMA},
        "evidence_status": {"enum": EVIDENCE_STATUS}, "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "label_observation_id": {"type": "string", "minLength": 1}, "label_raw": {"type": "string", "minLength": 1},
        "label_normalized": {"type": ["string", "null"]}, "source": {"enum": ["PDF_NATIVE_GLYPH", "GLOBAL_FIGURE_OCR", "LOCAL_LABEL_OCR"]},
        "roi_bbox": {"anyOf": [BBOX_SCHEMA, {"type": "null"}]}, "status": {"enum": EVIDENCE_STATUS},
        "candidate_structure_ids": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}

LABEL_BINDING_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "structure_object_id", "label_id", "compound_label", "reaction_role", "matching_score",
        "competing_label_ids", "uniqueness_status", "mapping_status", "evidence_refs",
        # Compatibility aliases used by established non-releasing consumers.
        "binding_id", "figure_id", "label_observation_id", "label_raw", "label_normalized", "segment_id",
        "figure_object_id", "binding_candidates", "binding_score", "score_margin", "status",
    ],
    "properties": {
        "structure_object_id": {"type": "string", "minLength": 1}, "label_id": {"type": "string", "minLength": 1},
        "compound_label": {"type": "string", "minLength": 1}, "reaction_role": {"enum": ["REACTANT", "PRODUCT", "UNKNOWN"]},
        "matching_score": {"type": "number", "minimum": 0, "maximum": 1}, "competing_label_ids": {"type": "array", "items": {"type": "string"}},
        "uniqueness_status": {"enum": ["UNIQUE", "AMBIGUOUS", "DUPLICATE_LABEL", "DUPLICATE_ROI"]}, "mapping_status": {"enum": MAPPING_STATUS},
        "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "binding_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1},
        "label_observation_id": {"type": "string", "minLength": 1}, "label_raw": {"type": "string", "minLength": 1},
        "label_normalized": {"type": ["string", "null"]}, "segment_id": {"type": ["string", "null"]},
        "figure_object_id": {"type": ["string", "null"]}, "binding_candidates": {"type": "array", "items": {"type": "object"}},
        "binding_score": {"type": "number", "minimum": 0, "maximum": 1}, "score_margin": {"type": ["number", "null"], "minimum": 0},
        "status": {"enum": EVIDENCE_STATUS},
    },
    "additionalProperties": False,
}

FIGURE_LAYOUT_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "figures"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1},
        "figures": {"type": "array", "items": {"type": "object", "required": ["figure_id", "layout_type", "objects", "regions"], "properties": {
            "figure_id": {"type": "string", "minLength": 1}, "layout_type": {"type": "string", "minLength": 1},
            "objects": {"type": "array", "items": {"type": "object"}}, "regions": {"type": "object"},
        }, "additionalProperties": False}},
    }, "additionalProperties": False,
}

STRUCTURE_LABEL_MAPPING_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "mappings", "unresolved_objects", "release_to_scope"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1},
        "mappings": {"type": "array", "items": LABEL_BINDING_SCHEMA}, "unresolved_objects": {"type": "array", "items": {"type": "object"}},
        "release_to_scope": {"type": "boolean"},
    }, "additionalProperties": False,
}

LABEL_REVIEW_QUEUE_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "review_items", "test_only"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "review_items": {"type": "array", "items": {"type": "object"}}, "test_only": {"const": False}},
    "additionalProperties": False,
}

LABEL_RESOLUTION_REPORT_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "summary", "formal_mapping_count", "review_required_count"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "summary": {"type": "object"}, "formal_mapping_count": {"type": "integer", "minimum": 0}, "review_required_count": {"type": "integer", "minimum": 0}},
    "additionalProperties": False,
}

FIGURE_LAYOUT_SCHEMA = artifact_schema(FIGURE_LAYOUT_SCHEMA_NAME, FIGURE_LAYOUT_DATA)
STRUCTURE_LABEL_MAPPING_SCHEMA = artifact_schema(STRUCTURE_LABEL_MAPPING_SCHEMA_NAME, STRUCTURE_LABEL_MAPPING_DATA)
LABEL_REVIEW_QUEUE_SCHEMA = artifact_schema(LABEL_REVIEW_QUEUE_SCHEMA_NAME, LABEL_REVIEW_QUEUE_DATA)
LABEL_RESOLUTION_REPORT_SCHEMA = artifact_schema(LABEL_RESOLUTION_REPORT_SCHEMA_NAME, LABEL_RESOLUTION_REPORT_DATA)

FIGURE_TEXT_LINES_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "lines"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1},
        "lines": {"type": "array", "items": {"type": "object", "required": ["line_id", "figure_id", "page_number", "raw_text", "bbox", "coordinate_system", "line_type", "ocr_confidence", "preprocess_variant", "source", "image_sha256", "evidence_refs", "token_ids", "compound_label", "label_rule"], "properties": {
            "line_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "page_number": {"type": "integer", "minimum": 1}, "raw_text": {"type": "string", "minLength": 1},
            "bbox": BBOX_SCHEMA, "coordinate_system": {"const": "FIGURE_IMAGE_PX_TOP_LEFT"}, "line_type": {"enum": RESULT_LINE_TYPES}, "ocr_confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "preprocess_variant": {"type": "string", "minLength": 1}, "source": {"enum": ["PDF_NATIVE_GLYPH", "GLOBAL_FIGURE_OCR", "LOCAL_LABEL_OCR"]}, "image_sha256": {"type": "string"},
            "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "token_ids": {"type": "array", "items": {"type": "string"}}, "compound_label": {"type": ["string", "null"]}, "label_rule": {"type": "string", "minLength": 1},
        }, "additionalProperties": False}},
    }, "additionalProperties": False,
}

RESULT_LINE_TOKENS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "tokens"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1},
        "tokens": {"type": "array", "items": {"type": "object", "required": ["token_id", "parent_line_id", "figure_id", "raw_text", "normalized_text", "bbox", "coordinate_system", "token_type", "ocr_confidence", "preprocess_variant", "source", "image_sha256", "bbox_provenance", "evidence_refs", "token_index"], "properties": {
            "token_id": {"type": "string", "minLength": 1}, "parent_line_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "raw_text": {"type": "string", "minLength": 1}, "normalized_text": {"type": ["string", "null"]},
            "bbox": BBOX_SCHEMA, "coordinate_system": {"const": "FIGURE_IMAGE_PX_TOP_LEFT"}, "token_type": {"enum": RESULT_TOKEN_TYPES}, "ocr_confidence": {"type": "number", "minimum": 0, "maximum": 1}, "preprocess_variant": {"type": "string", "minLength": 1}, "source": {"enum": ["PDF_NATIVE_GLYPH", "GLOBAL_FIGURE_OCR", "LOCAL_LABEL_OCR"]}, "image_sha256": {"type": "string"}, "bbox_provenance": {"enum": ["LINE_PROPORTIONAL", "OCR_WORD_BBOX"]}, "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "token_index": {"type": "integer", "minimum": 0},
        }, "additionalProperties": False}},
    }, "additionalProperties": False,
}

SCOPE_CARD_CENSUS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "lines"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1},
        "lines": {"type": "array", "items": {"type": "object", "required": ["census_id", "figure_id", "raw_text", "normalized_text", "bbox", "line_type", "source", "image_sha256", "parent_text_box", "row_id", "column_id", "parsed_line_id", "duplicate_of", "evidence_refs"], "properties": {
            "census_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "raw_text": {"type": "string", "minLength": 1}, "normalized_text": {"type": "string"}, "bbox": BBOX_SCHEMA,
            "line_type": {"enum": RESULT_LINE_TYPES}, "source": {"type": "string", "minLength": 1}, "image_sha256": {"type": "string"}, "parent_text_box": {"type": ["string", "null"]},
            "row_id": {"type": ["string", "null"]}, "column_id": {"type": ["string", "null"]}, "parsed_line_id": {"type": ["string", "null"]}, "duplicate_of": {"type": ["string", "null"]}, "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        }, "additionalProperties": False}},
    }, "additionalProperties": False,
}

SCOPE_CARD_REGIONS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "regions"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1},
        "regions": {"type": "array", "items": {"type": "object", "required": ["card_region_id", "figure_id", "result_line_id", "bbox", "coordinate_system", "generation_basis", "neighboring_result_line_ids", "overlap_status", "overlap_exclusion_bboxes", "region_sha256"], "properties": {
            "card_region_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "result_line_id": {"type": "string", "minLength": 1}, "bbox": BBOX_SCHEMA, "structure_search_band": BBOX_SCHEMA, "result_line_region": BBOX_SCHEMA, "coordinate_system": {"const": "FIGURE_IMAGE_PX_TOP_LEFT"},
            "generation_basis": {"type": "object"}, "neighboring_result_line_ids": {"type": "array", "items": {"type": "string"}}, "overlap_status": {"type": "string", "minLength": 1}, "overlap_exclusion_bboxes": {"type": "array", "items": BBOX_SCHEMA}, "region_sha256": {"type": "string", "minLength": 16}, "crop_path": {"type": "string", "minLength": 1},
        }, "additionalProperties": False}},
    }, "additionalProperties": False,
}

STRUCTURE_REDETECTION_TASKS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "tasks", "detector_preflight"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "tasks": {"type": "array", "items": {"type": "object"}}, "detector_preflight": {"type": "object"}}, "additionalProperties": False,
}

STRUCTURE_REDETECTION_RESULTS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "results", "detector_preflight"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "results": {"type": "array", "items": {"type": "object"}}, "detector_preflight": {"type": "object"}}, "additionalProperties": False,
}

CARD_REGION_GEOMETRY_REPORT_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "regions"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "regions": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

CARD_REGION_REBUILDS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "rebuilds"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "rebuilds": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

STRUCTURE_REDETECTION_CROP_QC_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "crops"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "crops": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

STRUCTURE_CROP_CANDIDATES_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "candidates"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "candidates": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

STRUCTURE_CROP_QC_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "records"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "records": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

STRUCTURE_CROP_REVIEW_QUEUE_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "review_items", "test_only"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "review_items": {"type": "array", "items": {"type": "object"}}, "test_only": {"const": True}}, "additionalProperties": False,
}

SELECTED_STRUCTURE_CROPS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "selected_crops", "release_to_scope", "release_to_graph", "release_to_csv"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "selected_crops": {"type": "array", "items": {"type": "object"}}, "release_to_scope": {"const": False}, "release_to_graph": {"const": False}, "release_to_csv": {"const": False}}, "additionalProperties": False,
}

STRUCTURE_CROP_REFINEMENT_REPORT_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "task_count", "candidate_count", "crop_qc_pass_count", "review_required_count", "false_release_count"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "task_count": {"type": "integer", "minimum": 0}, "candidate_count": {"type": "integer", "minimum": 0}, "crop_qc_pass_count": {"type": "integer", "minimum": 0}, "review_required_count": {"type": "integer", "minimum": 0}, "false_release_count": {"type": "integer", "minimum": 0}}, "additionalProperties": False,
}

STRUCTURE_ROI_MASKS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "masks"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "masks": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

CROP_MASK_PROJECTIONS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "projections"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "projections": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

MASK_AWARE_CROP_QC_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "records"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "records": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

SAFE_EXPANSION_PLANS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "plans"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "plans": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

TARGET_SHAPE_EXTRACTION_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "targets"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "targets": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

ADAPTIVE_CROP_ITERATIONS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "iterations"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "iterations": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

PIXELWISE_MASK_METRICS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "records"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "records": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

ADAPTIVE_CROP_ACTIONS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "actions"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "actions": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

FINAL_SAFE_CROP_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "crops", "release_to_scope", "release_to_graph", "release_to_csv"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "crops": {"type": "array", "items": {"type": "object"}}, "release_to_scope": {"const": False}, "release_to_graph": {"const": False}, "release_to_csv": {"const": False}}, "additionalProperties": False,
}

SOURCE_EXTENT_RESOLUTION_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "records"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "records": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

PARENT_SOURCE_RECROPS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "recrops"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "recrops": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

SOURCE_COORDINATE_TRANSFORMS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "transforms"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "transforms": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

TARGET_MASK_RECOVERY_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "records"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "records": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

BOUNDARY_DIAGNOSTICS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "records"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "records": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": False,
}

DIAGNOSTIC_OCSR_RESULTS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "refiner_version", "results", "test_only", "release_to_scope", "release_to_graph", "release_to_csv"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "refiner_version": {"type": "string", "minLength": 1}, "results": {"type": "array", "items": {"type": "object"}}, "test_only": {"const": True}, "release_to_scope": {"const": False}, "release_to_graph": {"const": False}, "release_to_csv": {"const": False}}, "additionalProperties": False,
}

SCOPE_RESOLUTION_REPORT_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "detected_text_line_count", "valid_instance_line_count", "duplicate_line_count", "rejected_non_instance_count", "confirmed_card_count", "structure_missing_count", "unresolved_result_line_count", "conflict_count", "detector_backend", "false_release_count"],
    "properties": {"document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "detected_text_line_count": {"type": "integer", "minimum": 0}, "valid_instance_line_count": {"type": "integer", "minimum": 0}, "duplicate_line_count": {"type": "integer", "minimum": 0}, "rejected_non_instance_count": {"type": "integer", "minimum": 0}, "confirmed_card_count": {"type": "integer", "minimum": 0}, "structure_missing_count": {"type": "integer", "minimum": 0}, "unresolved_result_line_count": {"type": "integer", "minimum": 0}, "conflict_count": {"type": "integer", "minimum": 0}, "geometry_invalid_count": {"type": "integer", "minimum": 0}, "card_region_rebuild_count": {"type": "integer", "minimum": 0}, "crop_qc_failed_count": {"type": "integer", "minimum": 0}, "structure_detector_invoked_count": {"type": "integer", "minimum": 0}, "detector_backend": {"type": "object"}, "false_release_count": {"type": "integer", "minimum": 0}}, "additionalProperties": False,
}

SCOPE_CARDS_DATA: dict[str, Any] = {
    "type": "object", "required": ["document_id", "resolver_version", "cards", "redetection_tasks", "release_to_scope"],
    "properties": {
        "document_id": {"type": "string", "minLength": 1}, "resolver_version": {"type": "string", "minLength": 1}, "release_to_scope": {"type": "boolean"}, "redetection_tasks": {"type": "array", "items": {"type": "object"}},
        "cards": {"type": "array", "items": {"type": "object", "required": ["scope_card_id", "figure_id", "structure_object_id", "result_line_id", "compound_label", "yield", "ee", "dr", "er", "rr", "footnotes", "row_id", "column_id", "local_group_id", "structure_region", "result_line_region", "result_metrics", "matching_score", "score_margin", "candidate_structure_ids", "matching_status", "mapping_status", "card_region_id", "card_region", "ready_for_structure_extraction", "release_to_scope", "release_to_graph", "release_to_csv", "evidence_refs", "reason"], "properties": {
            "scope_card_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "structure_object_id": {"type": ["string", "null"]}, "result_line_id": {"type": "string", "minLength": 1}, "compound_label": {"type": ["string", "null"]},
            "yield": {"type": ["number", "null"]}, "ee": {"type": ["number", "null"]}, "dr": {"type": ["number", "null"]}, "er": {"type": ["number", "null"]}, "rr": {"type": ["number", "null"]}, "footnotes": {"type": "array", "items": {"type": "string"}}, "row_id": {"type": ["string", "null"]}, "column_id": {"type": ["string", "null"]}, "local_group_id": {"type": ["string", "null"]}, "structure_region": {"anyOf": [BBOX_SCHEMA, {"type": "null"}]}, "structure_search_band": BBOX_SCHEMA, "result_line_region": BBOX_SCHEMA, "result_metrics": {"type": "object"}, "matching_score": {"type": "number", "minimum": 0, "maximum": 1}, "score_margin": {"type": ["number", "null"], "minimum": 0}, "candidate_structure_ids": {"type": "array", "items": {"type": "string"}}, "matching_status": {"enum": SCOPE_CARD_STATUS}, "mapping_status": {"enum": SCOPE_CARD_STATUS}, "card_region_id": {"type": "string", "minLength": 1}, "card_region": BBOX_SCHEMA, "card_region_sha256": {"type": "string", "minLength": 16}, "ready_for_structure_extraction": {"type": "boolean"}, "release_to_scope": {"const": False}, "release_to_graph": {"const": False}, "release_to_csv": {"const": False}, "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "reason": {"type": "string", "minLength": 1}, "redetection_task_id": {"type": "string", "minLength": 1},
        }, "additionalProperties": False}},
    }, "additionalProperties": False,
}

FIGURE_TEXT_LINES_SCHEMA = artifact_schema(FIGURE_TEXT_LINES_SCHEMA_NAME, FIGURE_TEXT_LINES_DATA)
RESULT_LINE_TOKENS_SCHEMA = artifact_schema(RESULT_LINE_TOKENS_SCHEMA_NAME, RESULT_LINE_TOKENS_DATA)
SCOPE_CARD_CENSUS_SCHEMA = artifact_schema(SCOPE_CARD_CENSUS_SCHEMA_NAME, SCOPE_CARD_CENSUS_DATA)
SCOPE_CARD_REGIONS_SCHEMA = artifact_schema(SCOPE_CARD_REGIONS_SCHEMA_NAME, SCOPE_CARD_REGIONS_DATA)
STRUCTURE_REDETECTION_TASKS_SCHEMA = artifact_schema(STRUCTURE_REDETECTION_TASKS_SCHEMA_NAME, STRUCTURE_REDETECTION_TASKS_DATA)
STRUCTURE_REDETECTION_RESULTS_SCHEMA = artifact_schema(STRUCTURE_REDETECTION_RESULTS_SCHEMA_NAME, STRUCTURE_REDETECTION_RESULTS_DATA)
SCOPE_RESOLUTION_REPORT_SCHEMA = artifact_schema(SCOPE_RESOLUTION_REPORT_SCHEMA_NAME, SCOPE_RESOLUTION_REPORT_DATA)
CARD_REGION_GEOMETRY_REPORT_SCHEMA = artifact_schema(CARD_REGION_GEOMETRY_REPORT_SCHEMA_NAME, CARD_REGION_GEOMETRY_REPORT_DATA)
CARD_REGION_REBUILDS_SCHEMA = artifact_schema(CARD_REGION_REBUILDS_SCHEMA_NAME, CARD_REGION_REBUILDS_DATA)
STRUCTURE_REDETECTION_CROP_QC_SCHEMA = artifact_schema(STRUCTURE_REDETECTION_CROP_QC_SCHEMA_NAME, STRUCTURE_REDETECTION_CROP_QC_DATA)
STRUCTURE_CROP_CANDIDATES_SCHEMA = artifact_schema(STRUCTURE_CROP_CANDIDATES_SCHEMA_NAME, STRUCTURE_CROP_CANDIDATES_DATA)
STRUCTURE_CROP_QC_SCHEMA = artifact_schema(STRUCTURE_CROP_QC_SCHEMA_NAME, STRUCTURE_CROP_QC_DATA)
STRUCTURE_CROP_REVIEW_QUEUE_SCHEMA = artifact_schema(STRUCTURE_CROP_REVIEW_QUEUE_SCHEMA_NAME, STRUCTURE_CROP_REVIEW_QUEUE_DATA)
SELECTED_STRUCTURE_CROPS_SCHEMA = artifact_schema(SELECTED_STRUCTURE_CROPS_SCHEMA_NAME, SELECTED_STRUCTURE_CROPS_DATA)
STRUCTURE_CROP_REFINEMENT_REPORT_SCHEMA = artifact_schema(STRUCTURE_CROP_REFINEMENT_REPORT_SCHEMA_NAME, STRUCTURE_CROP_REFINEMENT_REPORT_DATA)
STRUCTURE_ROI_MASKS_SCHEMA = artifact_schema(STRUCTURE_ROI_MASKS_SCHEMA_NAME, STRUCTURE_ROI_MASKS_DATA)
CROP_MASK_PROJECTIONS_SCHEMA = artifact_schema(CROP_MASK_PROJECTIONS_SCHEMA_NAME, CROP_MASK_PROJECTIONS_DATA)
MASK_AWARE_CROP_QC_SCHEMA = artifact_schema(MASK_AWARE_CROP_QC_SCHEMA_NAME, MASK_AWARE_CROP_QC_DATA)
SAFE_EXPANSION_PLANS_SCHEMA = artifact_schema(SAFE_EXPANSION_PLANS_SCHEMA_NAME, SAFE_EXPANSION_PLANS_DATA)
TARGET_SHAPE_EXTRACTION_SCHEMA = artifact_schema(TARGET_SHAPE_EXTRACTION_SCHEMA_NAME, TARGET_SHAPE_EXTRACTION_DATA)
ADAPTIVE_CROP_ITERATIONS_SCHEMA = artifact_schema(ADAPTIVE_CROP_ITERATIONS_SCHEMA_NAME, ADAPTIVE_CROP_ITERATIONS_DATA)
PIXELWISE_MASK_METRICS_SCHEMA = artifact_schema(PIXELWISE_MASK_METRICS_SCHEMA_NAME, PIXELWISE_MASK_METRICS_DATA)
ADAPTIVE_CROP_ACTIONS_SCHEMA = artifact_schema(ADAPTIVE_CROP_ACTIONS_SCHEMA_NAME, ADAPTIVE_CROP_ACTIONS_DATA)
FINAL_SAFE_CROP_SCHEMA = artifact_schema(FINAL_SAFE_CROP_SCHEMA_NAME, FINAL_SAFE_CROP_DATA)
SOURCE_EXTENT_RESOLUTION_SCHEMA = artifact_schema(SOURCE_EXTENT_RESOLUTION_SCHEMA_NAME, SOURCE_EXTENT_RESOLUTION_DATA)
PARENT_SOURCE_RECROPS_SCHEMA = artifact_schema(PARENT_SOURCE_RECROPS_SCHEMA_NAME, PARENT_SOURCE_RECROPS_DATA)
SOURCE_COORDINATE_TRANSFORMS_SCHEMA = artifact_schema(SOURCE_COORDINATE_TRANSFORMS_SCHEMA_NAME, SOURCE_COORDINATE_TRANSFORMS_DATA)
TARGET_MASK_RECOVERY_SCHEMA = artifact_schema(TARGET_MASK_RECOVERY_SCHEMA_NAME, TARGET_MASK_RECOVERY_DATA)
BOUNDARY_DIAGNOSTICS_SCHEMA = artifact_schema(BOUNDARY_DIAGNOSTICS_SCHEMA_NAME, BOUNDARY_DIAGNOSTICS_DATA)
DIAGNOSTIC_OCSR_RESULTS_SCHEMA = artifact_schema(DIAGNOSTIC_OCSR_RESULTS_SCHEMA_NAME, DIAGNOSTIC_OCSR_RESULTS_DATA)
SCOPE_CARDS_SCHEMA = artifact_schema(SCOPE_CARDS_SCHEMA_NAME, SCOPE_CARDS_DATA)

FIGURE_LABELS_SCHEMA = artifact_schema(
    SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "document_id", "source_layout_path", "source_topology_path", "source_segments_path", "resolver_version", "ocr_backend",
            "figure_layout_path", "figure_text_lines_path", "result_line_tokens_path", "scope_card_census_path", "scope_card_regions_path", "structure_redetection_tasks_path", "structure_redetection_results_path", "scope_resolution_report_path", "scope_cards_path", "structure_label_mapping_path", "label_review_queue_path", "label_resolution_report_path", "figure_label_resolution_report_path",
            "labels", "bindings", "unresolved_objects", "visualization_paths", "status_summary", "document_status",
        ],
        "properties": {
            "document_id": {"type": "string", "minLength": 1}, "source_layout_path": {"type": "string", "minLength": 1},
            "source_topology_path": {"type": "string", "minLength": 1}, "source_segments_path": {"type": ["string", "null"]},
            "resolver_version": {"type": "string", "minLength": 1}, "ocr_backend": {"type": "object"},
            "figure_layout_path": {"type": "string", "minLength": 1}, "structure_label_mapping_path": {"type": "string", "minLength": 1},
            "figure_text_lines_path": {"type": "string", "minLength": 1}, "result_line_tokens_path": {"type": "string", "minLength": 1}, "scope_card_census_path": {"type": "string", "minLength": 1}, "scope_card_regions_path": {"type": "string", "minLength": 1}, "structure_redetection_tasks_path": {"type": "string", "minLength": 1}, "structure_redetection_results_path": {"type": "string", "minLength": 1}, "scope_resolution_report_path": {"type": "string", "minLength": 1}, "scope_cards_path": {"type": "string", "minLength": 1}, "label_review_queue_path": {"type": "string", "minLength": 1}, "label_resolution_report_path": {"type": "string", "minLength": 1}, "figure_label_resolution_report_path": {"type": "string", "minLength": 1},
            "labels": {"type": "array", "items": LABEL_OBSERVATION_SCHEMA}, "bindings": {"type": "array", "items": LABEL_BINDING_SCHEMA},
            "unresolved_objects": {"type": "array", "items": {"type": "object"}}, "visualization_paths": {"type": "array", "items": {"type": "string"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
            "document_status": {"enum": ["LABELS_RESOLVED", "REVIEW_REQUIRED", "NO_LABELS_DETECTED", "OCR_UNAVAILABLE"]},
        },
        "additionalProperties": False,
    },
)
