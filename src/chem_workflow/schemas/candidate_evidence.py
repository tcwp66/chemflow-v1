"""Schemas for candidate-local evidence bundles and the candidate store."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCHEMA_NAME = "chem_workflow.candidate_evidence_bundles"
_STRING_LIST = {"type": "array", "items": {"type": "string"}}

STRUCTURE_CANDIDATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "candidate_id", "compound_entity_id", "raw_smiles", "normalized_smiles", "isomeric_smiles", "model",
        "model_version", "preprocess_variant", "crop_id", "crop_hash", "model_confidence", "rdkit_status",
        "visual_status", "connectivity_status", "stereo_status", "supporting_evidence_ids", "contradicting_evidence_ids",
        "source_candidate_ids", "deduplication_status", "release_to_graph",
    ],
    "properties": {
        "candidate_id": {"type": "string", "minLength": 1},
        "compound_entity_id": {"type": "string", "minLength": 1},
        "raw_smiles": {"type": ["string", "null"]},
        "normalized_smiles": {"type": ["string", "null"]},
        "isomeric_smiles": {"type": ["string", "null"]},
        "model": {"type": "string", "minLength": 1},
        "model_version": {"type": ["string", "null"]},
        "preprocess_variant": {"type": ["string", "null"]},
        "crop_id": {"type": "string", "minLength": 1},
        "crop_hash": {"type": ["string", "null"]},
        "model_confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
        "rdkit_status": {"enum": ["NOT_EVALUATED", "VALID", "INVALID", "UNAVAILABLE"]},
        "visual_status": {"enum": ["NOT_EVALUATED", "SUPPORTED", "CONTRADICTED"]},
        "connectivity_status": {"enum": ["CONNECTIVITY_CANDIDATE", "CONNECTIVITY_SUPPORTED", "CONNECTIVITY_VALIDATED", "CONNECTIVITY_CONTRADICTED"]},
        "stereo_status": {"enum": ["STEREO_NOT_APPLICABLE", "STEREO_UNSPECIFIED", "STEREO_CANDIDATE", "STEREO_SUPPORTED", "STEREO_VALIDATED", "STEREO_CONTRADICTED"]},
        "supporting_evidence_ids": _STRING_LIST,
        "contradicting_evidence_ids": _STRING_LIST,
        "source_candidate_ids": _STRING_LIST,
        "deduplication_status": {"enum": ["RAW_STRING_UNIQUE", "RAW_STRING_MERGED", "NO_RAW_SMILES"]},
        "release_to_graph": {"type": "boolean"},
    },
    "additionalProperties": False,
}

EVIDENCE_BUNDLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "compound_entity_id", "target_crop", "ocr_labels", "ocsr_candidates", "text_evidence", "caption_evidence",
        "table_evidence", "si_evidence", "symbol_definitions", "reaction_context", "stereo_evidence",
        "retrieval_manifest", "evidence_bundle_path", "status",
    ],
    "properties": {
        "compound_entity_id": {"type": "string", "minLength": 1},
        "target_crop": {"type": ["object", "null"]},
        "ocr_labels": _STRING_LIST,
        "ocsr_candidates": _STRING_LIST,
        "text_evidence": _STRING_LIST,
        "caption_evidence": _STRING_LIST,
        "table_evidence": _STRING_LIST,
        "si_evidence": _STRING_LIST,
        "symbol_definitions": _STRING_LIST,
        "reaction_context": {"type": "object"},
        "stereo_evidence": _STRING_LIST,
        "retrieval_manifest": {"type": "object"},
        "evidence_bundle_path": {"type": "string", "minLength": 1},
        "status": {"enum": ["BUNDLE_READY", "BUNDLE_WITH_GAPS"]},
    },
    "additionalProperties": False,
}

CANDIDATE_EVIDENCE_DATA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "document_id", "source_paper_evidence_index_path", "source_crop_qc_path", "source_ocsr_candidates_path",
        "bundle_version", "structure_candidate_store", "bundles", "outputs", "status_summary", "document_status",
    ],
    "properties": {
        "document_id": {"type": "string", "minLength": 1},
        "source_paper_evidence_index_path": {"type": "string", "minLength": 1},
        "source_crop_qc_path": {"type": "string", "minLength": 1},
        "source_ocsr_candidates_path": {"type": "string", "minLength": 1},
        "bundle_version": {"type": "string", "minLength": 1},
        "structure_candidate_store": {"type": "array", "items": STRUCTURE_CANDIDATE_SCHEMA},
        "bundles": {"type": "array", "items": EVIDENCE_BUNDLE_SCHEMA},
        "outputs": {
            "type": "object",
            "required": ["candidate_evidence_bundles_json", "structure_candidate_store_json", "evidence_bundle_root"],
            "properties": {
                "candidate_evidence_bundles_json": {"type": "string", "minLength": 1},
                "structure_candidate_store_json": {"type": "string", "minLength": 1},
                "evidence_bundle_root": {"type": "string", "minLength": 1},
            },
            "additionalProperties": False,
        },
        "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "document_status": {"enum": ["BUNDLES_READY", "NO_STRUCTURE_TARGETS"]},
    },
    "additionalProperties": False,
}

CANDIDATE_EVIDENCE_SCHEMA = artifact_schema(SCHEMA_NAME, CANDIDATE_EVIDENCE_DATA_SCHEMA)
