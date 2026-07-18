from __future__ import annotations

import json
from pathlib import Path

from chem_workflow.modules.semantic_parser.retriever import RetrievedTextBlock
from chem_workflow.modules.semantic_parser.symbol_definitions import DefinitionExtractor, SymbolDefinitionResolver, SymbolDefinitionSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def _block(block_id: str, text: str, *, block_type: str = "TEXT", page: int = 3) -> RetrievedTextBlock:
    return RetrievedTextBlock(block_id, page, [100.0, 600.0, 300.0, 630.0], block_type, "MINERU_CONTENT_LIST", 1, text, ("SYMBOL_DEFINITION",))


def _definitions(*blocks: RetrievedTextBlock) -> list[dict]:
    return DefinitionExtractor().extract(blocks, {block.block_id: f"evidence-{block.block_id}" for block in blocks})


def _write_inputs(tmp_path: Path, definitions: list[dict], observation: dict, *, raw_smiles: str = "CCO") -> tuple[Path, Path, Path, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    semantics = tmp_path / "chemical_semantics.json"
    segments = tmp_path / "structure_segments.json"
    ocsr = tmp_path / "ocsr_candidates.json"
    observations = tmp_path / "symbol_observations.json"
    semantics.write_text(json.dumps({"document_id": "paper", "symbol_definitions": definitions}), encoding="utf-8")
    segments.write_text(json.dumps({"document_id": "paper", "segments": [{"segment_id": "seg-1", "figure_object_id": "object-1"}]}), encoding="utf-8")
    ocsr.write_text(json.dumps({"document_id": "paper", "targets": [{"segment_id": "seg-1", "candidates": [{"candidate_id": "candidate-1", "status": "SUCCESS", "raw_smiles": raw_smiles, "input_image_path": "fixture://crop.png"}]}]}), encoding="utf-8")
    observations.write_text(json.dumps({"observations": [observation]}), encoding="utf-8")
    return semantics, segments, ocsr, observations


def _run(tmp_path: Path, default_config, definitions: list[dict], observation: dict, *, raw_smiles: str = "CCO"):
    semantics, segments, ocsr, observations = _write_inputs(tmp_path, definitions, observation, raw_smiles=raw_smiles)
    return SymbolDefinitionResolver(
        SymbolDefinitionSettings(semantics, segments, ocsr, observations)
    ).run(context=RunContext("symbols", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_stereocenter_asterisk_is_not_a_dummy_atom_even_when_ocsr_has_wildcard(tmp_path, default_config) -> None:
    result = _run(
        tmp_path,
        default_config,
        [],
        {"segment_id": "seg-1", "symbol": "*", "bbox": [202, 188, 214, 204], "page_number": 3, "source_type": "source_crop", "is_bond_connected": False, "is_bond_endpoint": False, "near_stereocenter": True, "annotation_region": False, "open_valence_evidence": False},
        raw_smiles="[*]C",
    )
    row = result.artifact["data"]["definitions"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert row["role"] == "STEREOCENTER_MARKER"
    assert row["is_molecular_atom"] is False
    assert row["allow_dummy_atom_in_smiles"] is False
    assert row["resolved_smiles"] is None
    assert row["ocsr_wildcard_detected"] is True
    assert row["provenance"][0]["page"] == 3
    assert row["provenance"][0]["bbox"] == [202, 188, 214, 204]


def test_real_open_bond_endpoint_is_the_only_path_to_dummy_atom(tmp_path, default_config) -> None:
    result = _run(
        tmp_path,
        default_config,
        [],
        {"segment_id": "seg-1", "symbol": "*", "bbox": [10, 10, 16, 16], "page_number": 3, "source_type": "source_crop", "is_bond_connected": True, "is_bond_endpoint": True, "near_stereocenter": False, "annotation_region": False, "open_valence_evidence": True, "semantic_open_connection": True},
        raw_smiles="[*]C",
    )
    row = result.artifact["data"]["definitions"][0]
    assert row["role"] == "DUMMY_ATOM"
    assert row["is_molecular_atom"] is True
    assert row["allow_dummy_atom_in_smiles"] is True
    assert row["recommended_action"] == "MARKUSH_ROUTE_NO_FINAL_RELEASE"


def test_where_ar_equals_ph_is_exact_text_evidence_not_a_model_repair(tmp_path, default_config) -> None:
    definitions = _definitions(_block("caption-1", "Scheme 2. where Ar = Ph."))
    assert definitions[0]["resolved_value"] == "phenyl"
    assert definitions[0]["resolved_smiles"] == "c1ccccc1"
    assert definitions[0]["is_exact_structure_definition"] is True
    result = _run(
        tmp_path,
        default_config,
        definitions,
        {"segment_id": "seg-1", "symbol": "Ar", "bbox": [20, 20, 35, 30], "page_number": 3, "source_type": "local_ocr", "ocr_text": "Ar", "related_block_ids": ["caption-1"], "is_bond_connected": False, "is_bond_endpoint": False, "near_stereocenter": False, "annotation_region": False, "open_valence_evidence": False},
    )
    row = result.artifact["data"]["definitions"][0]
    assert row["role"] == "R_GROUP_PLACEHOLDER"
    assert row["status"] == "RESOLVED_FROM_TEXT"
    assert row["resolved_smiles"] == "c1ccccc1"
    assert row["recommended_action"] == "CONTROLLED_EXPANSION_EVIDENCE_ONLY"


def test_caption_r_group_definition_binds_to_related_structure(tmp_path, default_config) -> None:
    definitions = _definitions(_block("caption-r", "Scheme 2. R = Me.", block_type="CAPTION"))
    result = _run(
        tmp_path,
        default_config,
        definitions,
        {"segment_id": "seg-1", "symbol": "R", "bbox": [20, 20, 35, 30], "page_number": 3, "source_type": "local_ocr", "related_block_ids": ["caption-r"], "is_bond_connected": False, "is_bond_endpoint": False, "near_stereocenter": False, "annotation_region": False, "open_valence_evidence": False},
    )
    row = result.artifact["data"]["definitions"][0]
    assert row["resolved_value"] == "methyl"
    assert row["resolved_smiles"] == "[CH3]"
    assert row["provenance"][1]["source_type"] == "figure_caption"


def test_prime_r_group_is_normalized_without_any_structure_guess(tmp_path, default_config) -> None:
    definitions = _definitions(_block("caption-r-prime", "Scheme 2. R′ = Me.", block_type="CAPTION"))
    assert definitions[0]["normalized_symbol"] == "R'"
    result = _run(
        tmp_path,
        default_config,
        definitions,
        {"segment_id": "seg-1", "symbol_text": "R′", "bbox": [20, 20, 35, 30], "page_number": 3, "source_type": "SYMBOL_VISUAL_ADAPTER", "is_connected_to_bond": True, "is_at_bond_endpoint": True, "near_stereocenter": False, "possible_annotation": False, "has_open_valence_evidence": True},
    )
    row = result.artifact["data"]["definitions"][0]
    assert row["normalized_symbol"] == "R'"
    assert row["role"] == "R_GROUP_PLACEHOLDER"
    assert row["resolved_smiles"] == "[CH3]"


def test_conflicting_definitions_and_missing_ar_never_default_to_phenyl(tmp_path, default_config) -> None:
    conflicting = _definitions(_block("text-a", "where Ar = Ph."), _block("text-b", "where Ar = Me."))
    assert {row["status"] for row in conflicting} == {"DEFINITION_CONFLICT"}
    conflict = _run(
        tmp_path,
        default_config,
        conflicting,
        {"segment_id": "seg-1", "symbol": "Ar", "bbox": [20, 20, 35, 30], "page_number": 3, "source_type": "local_ocr", "is_bond_connected": False, "is_bond_endpoint": False, "near_stereocenter": False, "annotation_region": False, "open_valence_evidence": False},
    )
    assert conflict.status is ModuleStatus.REVIEW_REQUIRED
    assert conflict.artifact["data"]["definitions"][0]["status"] == "DEFINITION_CONFLICT"

    missing = _run(
        tmp_path / "missing",
        default_config,
        [],
        {"segment_id": "seg-1", "symbol": "Ar", "bbox": [20, 20, 35, 30], "page_number": 3, "source_type": "local_ocr", "is_bond_connected": False, "is_bond_endpoint": False, "near_stereocenter": False, "annotation_region": False, "open_valence_evidence": False},
    )
    row = missing.artifact["data"]["definitions"][0]
    assert row["status"] == "DEFINITION_NOT_FOUND"
    assert row["resolved_value"] is None
    assert row["resolved_smiles"] is None
