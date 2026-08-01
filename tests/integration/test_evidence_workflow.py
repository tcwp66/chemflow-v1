from __future__ import annotations

import json
from pathlib import Path

import pytest

from chem_workflow.modules.candidate_evidence import CandidateEvidenceRetriever, CandidateEvidenceRetrieverSettings
from chem_workflow.modules.evidence_arbitration import EvidenceArbitrator, EvidenceArbitratorSettings
from chem_workflow.modules.paper_evidence_index import PaperEvidenceIndexer, PaperEvidenceIndexerSettings
from chem_workflow.modules.paper_evidence_index.indexer import _source_relation_rows
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.orchestration.run_context import RunContext


def _write(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _layout() -> dict:
    return {
        "document_id": "evidence-test-paper",
        "source_file": "fixture://main-article.pdf",
        "source_sha256": "1" * 64,
        "pages": [{
            "page_number": 1,
            "text_blocks": [{"block_id": "body-1", "block_type": "TEXT", "source_type": "NATIVE", "bbox": [1, 1, 3, 2], "content": "Compound 2a was prepared."}],
            "captions": [{"block_id": "caption-1", "block_type": "CAPTION", "source_type": "NATIVE", "bbox": [1, 3, 3, 4], "content": "Scheme 1."}],
            "table_blocks": [], "figure_blocks": [],
        }],
    }


def _si_layout() -> dict:
    return {
        "document_id": "doc-" + "2" * 16,
        "source_file": "fixture://supporting-information.pdf",
        "source_sha256": "2" * 64,
        "pages": [{
            "page_number": 1,
            "text_blocks": [{"block_id": "si-body-1", "block_type": "TEXT", "source_type": "NATIVE", "bbox": [1, 1, 3, 2], "content": "Compound 2a was isolated from the SI procedure."}],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }

def _semantics() -> dict:
    return {
        "document_id": "evidence-test-paper",
        "evidence_records": [{
            "evidence_id": "ev-body", "source_block_id": "body-1", "page_number": 1, "bbox": [1, 1, 3, 2],
            "block_type": "TEXT", "source_type": "NATIVE", "text": "Compound 2a was prepared.", "selection_reasons": ["COMPOUND_LABEL"],
        }],
        "compound_mentions": [{"compound_label": "2a", "mention_text": "2a", "source_block_id": "body-1", "page_number": 1, "char_span": [9, 11], "evidence_ref": "ev-body", "confidence": 1.0, "status": "RULE_CONFIRMED"}],
        "compound_registry": [{"compound_label": "2a", "mentions": [], "source_blocks": ["body-1"], "evidence_refs": ["ev-body"], "status": "RESOLVED"}],
        "explicit_reaction_events": [], "reaction_events": [], "condition_templates": [],
        "symbol_definitions": [{"symbol": "Ph", "evidence_refs": ["ev-body"], "status": "RESOLVED"}],
    }


def _crop() -> dict:
    return {
        "document_id": "evidence-test-paper",
        "crops": [{"segment_id": "segment-1", "figure_id": "figure-1", "status": "CROP_PASS", "release_to_ocsr": True, "selected_crop_path": "mock://crop.png", "evidence": [{"compound_label": "2a"}]}],
    }


def _ocsr(candidates: list[dict] | None = None) -> dict:
    return {
        "document_id": "evidence-test-paper",
        "targets": [{
            "segment_id": "segment-1", "compound_label": "2a", "input_image_hash": "a" * 64,
            "candidates": candidates or [{"candidate_id": "candidate-a", "raw_smiles": "CC", "model_name": "MolScribe", "preprocess_variant": "RGB", "model_confidence": 0.9, "provenance_ids": ["ocsr-a"]}],
        }],
    }


def _validated() -> dict:
    return {
        "document_id": "evidence-test-paper",
        "validated_structures": [{
            "structure_id": "structure:segment-1", "selected_candidate_id": "candidate-a", "parse_pass": True, "sanitize_pass": True,
            "validation_status": "STRUCTURE_VALID", "canonical_smiles_connectivity": "CC", "canonical_smiles_isomeric": "CC",
            "release_to_graph": True, "evidence_refs": ["rdkit-a"],
        }],
    }


def _run_index(tmp_path: Path, default_config, *, si_layout: dict | None = None) -> tuple[RunContext, Path]:
    layout_path = _write(tmp_path / "layout.json", _layout())
    semantic_path = _write(tmp_path / "semantics.json", _semantics())
    si_layout_path = _write(tmp_path / "si-layout.json", si_layout) if si_layout is not None else None
    context = RunContext("evidence-index", tmp_path / "index-run", default_config)
    result = run_external_stage(
        context=context,
        module=PaperEvidenceIndexer(PaperEvidenceIndexerSettings(layout_path, semantic_path, (si_layout_path,) if si_layout_path else ())),
        explicit_inputs={"layout": layout_path, "semantics": semantic_path, "si_layout": (si_layout_path,) if si_layout_path else ()},
    )
    assert result.status.value == "SUCCESS"
    assert result.artifact["data"]["compound_registry"][0]["compound_entity_id"] == "cmp_002a"
    assert result.artifact["data"]["abbreviation_registry"][0]["value"] == "Ph"
    return context, context.artifact_dir / "paper_evidence_index" / "paper_evidence_index.json"


def test_si_layout_is_indexed_with_its_own_role_and_provenance(tmp_path: Path, default_config) -> None:
    _, index_path = _run_index(tmp_path, default_config, si_layout=_si_layout())
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert data["source_si_layout_paths"]
    assert any(record["document_role"] == "SI" and record["evidence_type"] == "SI_SYNTHESIS_RECORD" for record in data["evidence_records"])
    assert data["compound_registry"][0]["status"] == "SI_DEFINED"
    si_record = next(record for record in data["evidence_records"] if record["document_role"] == "SI")
    assert si_record["normalized_content"]["source_document"] == {
        "source_document_id": "doc-" + "2" * 16,
        "source_sha256": "2" * 64,
        "source_file": "fixture://supporting-information.pdf",
        "association_authority": "EXPLICIT_CLI_SI_ASSOCIATION",
    }


@pytest.mark.parametrize(
    "si_layout",
    [
        {
            "document_id": "doc-" + "3" * 16,
            "source_file": "fixture://si.pdf",
            "pages": [],
        },
        {
            "document_id": "doc-" + "4" * 16,
            "source_file": "fixture://si.pdf",
            "source_sha256": "5" * 64,
            "pages": [],
        },
        {
            "document_id": "doc-" + "1" * 16,
            "source_file": "fixture://main-copy.pdf",
            "source_sha256": "1" * 64,
            "pages": [],
        },
    ],
)
def test_si_identity_is_complete_consistent_and_distinct_from_main(
    tmp_path: Path,
    default_config,
    si_layout: dict,
) -> None:
    layout_path = _write(tmp_path / "layout.json", _layout())
    semantic_path = _write(tmp_path / "semantics.json", _semantics())
    si_path = _write(tmp_path / "si.json", si_layout)

    result = PaperEvidenceIndexer(
        PaperEvidenceIndexerSettings(layout_path, semantic_path, (si_path,))
    ).run(
        context=RunContext("bad-si", tmp_path / "bad-si-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    assert result.status.value == "FAILED"
    assert result.artifact["data"]["index_version"] == "paper-evidence-index-1.2.0"


def test_evidence_index_recovers_non_releasing_reaction_universe_from_source_text(
    tmp_path: Path, default_config
) -> None:
    layout = {
        "document_id": "recovery-paper",
        "pages": [{
            "page_number": 1,
            "text_blocks": [{
                "block_id": "body-reaction",
                "block_type": "TEXT",
                "source_type": "NATIVE",
                "bbox": [1, 1, 5, 2],
                "content": "Compounds 3 and 7 delivered 26 in 82% yield (Scheme 1).",
            }],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }
    semantics = {
        "document_id": "recovery-paper",
        "evidence_records": [],
        "compound_mentions": [],
        "compound_registry": [],
        "explicit_reaction_events": [],
        "reaction_events": [],
        "condition_templates": [],
        "symbol_definitions": [],
    }
    layout_path = _write(tmp_path / "recovery-layout.json", layout)
    semantics_path = _write(tmp_path / "recovery-semantics.json", semantics)
    result = PaperEvidenceIndexer(
        PaperEvidenceIndexerSettings(layout_path, semantics_path)
    ).run(
        context=RunContext("evidence-recovery", tmp_path / "recovery-index-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    reactions = result.artifact["data"]["reaction_registry"]
    assert len(reactions) == 1
    reaction = reactions[0]
    assert reaction["reaction_entity_id"].startswith("evidence-recovered-")
    assert reaction["status"] == "TEXT_PARTIAL"
    assert reaction["scene_id"] == "scheme:1"
    entities = {row["compound_entity_id"]: row for row in result.artifact["data"]["compound_registry"]}
    assert {entities[item]["labels"][0] for item in reaction["reactant_entities"]} == {"3", "7"}
    assert {entities[item]["labels"][0] for item in reaction["product_entities"]} == {"26"}
    assert all(not row["smiles_candidates"] for row in entities.values())
    assert "release" not in json.dumps(reaction).casefold()


def test_evidence_index_does_not_invent_reaction_from_weak_numeric_text(
    tmp_path: Path, default_config
) -> None:
    layout = {
        "document_id": "weak-paper",
        "pages": [{
            "page_number": 1,
            "text_blocks": [{
                "block_id": "weak",
                "block_type": "TEXT",
                "source_type": "NATIVE",
                "bbox": [1, 1, 5, 2],
                "content": "The study used 200 mg at 27 to 30 degrees in 2025.",
            }],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }
    semantics = {
        "document_id": "weak-paper", "evidence_records": [], "compound_mentions": [],
        "compound_registry": [], "explicit_reaction_events": [], "reaction_events": [],
        "condition_templates": [], "symbol_definitions": [],
    }
    result = PaperEvidenceIndexer(PaperEvidenceIndexerSettings(
        _write(tmp_path / "weak-layout.json", layout),
        _write(tmp_path / "weak-semantics.json", semantics),
    )).run(
        context=RunContext("weak", tmp_path / "weak-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )
    assert result.artifact["data"]["reaction_registry"] == []


def test_evidence_index_does_not_recover_negated_expected_or_mechanistic_relations(
    tmp_path: Path, default_config
) -> None:
    layout = {
        "document_id": "nonfactual-paper",
        "pages": [{
            "page_number": 1,
            "text_blocks": [{
                "block_id": "nonfactual",
                "block_type": "TEXT",
                "source_type": "NATIVE",
                "bbox": [1, 1, 9, 4],
                "content": (
                    "Compound 3 did not afford product 4. "
                    "Compound 5 was expected to be converted to product 6. "
                    "In the proposed mechanism, compound 7 was converted to product 8."
                ),
            }],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }
    semantics = {
        "document_id": "nonfactual-paper", "evidence_records": [],
        "compound_mentions": [], "compound_registry": [],
        "explicit_reaction_events": [], "reaction_events": [],
        "condition_templates": [], "symbol_definitions": [],
    }
    result = PaperEvidenceIndexer(PaperEvidenceIndexerSettings(
        _write(tmp_path / "nonfactual-layout.json", layout),
        _write(tmp_path / "nonfactual-semantics.json", semantics),
    )).run(
        context=RunContext("nonfactual", tmp_path / "nonfactual-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status.value == "SUCCESS"
    assert result.artifact["data"]["reaction_registry"] == []


def test_evidence_index_binds_each_relation_to_its_local_display_span(
    tmp_path: Path, default_config
) -> None:
    layout = {
        "document_id": "local-display-paper",
        "pages": [{
            "page_number": 1,
            "text_blocks": [{
                "block_id": "two-schemes",
                "block_type": "TEXT",
                "source_type": "NATIVE",
                "bbox": [1, 1, 9, 4],
                "content": (
                    "Compound 3 afforded product 4. Scheme 1. "
                    "Compound 5 afforded product 6. Scheme 2."
                ),
            }],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }
    semantics = {
        "document_id": "local-display-paper", "evidence_records": [],
        "compound_mentions": [], "compound_registry": [],
        "explicit_reaction_events": [], "reaction_events": [],
        "condition_templates": [], "symbol_definitions": [],
    }
    result = PaperEvidenceIndexer(PaperEvidenceIndexerSettings(
        _write(tmp_path / "local-layout.json", layout),
        _write(tmp_path / "local-semantics.json", semantics),
    )).run(
        context=RunContext("local-display", tmp_path / "local-display-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    reactions = result.artifact["data"]["reaction_registry"]
    assert [row["scene_id"] for row in reactions] == ["scheme:1", "scheme:2"]
    entity_labels = {
        row["compound_entity_id"]: row["labels"][0]
        for row in result.artifact["data"]["compound_registry"]
    }
    assert [
        (
            [entity_labels[item] for item in row["reactant_entities"]],
            [entity_labels[item] for item in row["product_entities"]],
        )
        for row in reactions
    ] == [(["3"], ["4"]), (["5"], ["6"])]


def test_ambiguous_multi_display_sentence_recovers_relation_without_scene_routing(
    tmp_path: Path, default_config
) -> None:
    layout = {
        "document_id": "ambiguous-display-paper",
        "pages": [{
            "page_number": 1,
            "text_blocks": [{
                "block_id": "ambiguous",
                "block_type": "TEXT",
                "source_type": "NATIVE",
                "bbox": [1, 1, 9, 2],
                "content": "Scheme 1 and Scheme 2 show that compound 3 afforded product 4.",
            }],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }
    semantics = {
        "document_id": "ambiguous-display-paper", "evidence_records": [],
        "compound_mentions": [], "compound_registry": [],
        "explicit_reaction_events": [], "reaction_events": [],
        "condition_templates": [], "symbol_definitions": [],
    }
    result = PaperEvidenceIndexer(PaperEvidenceIndexerSettings(
        _write(tmp_path / "ambiguous-layout.json", layout),
        _write(tmp_path / "ambiguous-semantics.json", semantics),
    )).run(
        context=RunContext("ambiguous-display", tmp_path / "ambiguous-display-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    reaction = result.artifact["data"]["reaction_registry"][0]
    assert reaction["scene_id"] is None
    evidence = next(
        row for row in result.artifact["data"]["evidence_records"]
        if row["normalized_content"].get("reaction_relations")
    )
    relation = evidence["normalized_content"]["reaction_relations"][0]
    assert relation["display_binding_status"] == "AMBIGUOUS_MULTIPLE_DISPLAY_REFS"
    assert relation["display_refs"] == []


def test_evidence_index_uses_exact_relation_spans_and_only_adjacent_display_refs() -> None:
    cross_sentence = (
        "We examined the coupling reaction between ester (1a, 2 equiv.) with alcohol (2a). "
        "After screening, the conditions were fixed. "
        "The desired product (3a) was isolated in 80% yield. Table 3."
    )

    rows = _source_relation_rows(cross_sentence)

    assert len(rows) == 1
    assert rows[0]["reactant_labels"] == ["1a", "2a"]
    assert rows[0]["product_labels"] == ["3a"]
    assert rows[0]["rule"] == "CROSS_SENTENCE_REACTION_OUTCOME"
    assert len(rows[0]["source_spans"]) == 2
    assert rows[0]["display_refs"] == ["Table 3"]
    assert rows[0]["display_binding_status"] == "ADJACENT_DISPLAY_ONLY_SENTENCE"

    distant_preceding = _source_relation_rows(
        "Scheme 1. Unrelated discussion continued. Compound 5 afforded product 6."
    )
    assert distant_preceding[0]["display_refs"] == []
    assert distant_preceding[0]["display_binding_status"] == "NO_DISPLAY_REF"

    mentioned_in_prose = _source_relation_rows(
        "Compound 7 afforded product 8. This result is discussed in Scheme 2."
    )
    assert mentioned_in_prose[0]["display_refs"] == []
    assert mentioned_in_prose[0]["display_binding_status"] == "NO_DISPLAY_REF"


def test_distinct_source_observation_with_same_roles_is_not_over_deduplicated(
    tmp_path: Path, default_config
) -> None:
    layout = {
        "document_id": "same-role-paper",
        "source_file": "fixture://same-role-main.pdf",
        "source_sha256": "6" * 64,
        "pages": [{
            "page_number": 1,
            "text_blocks": [{
                "block_id": "main-reaction", "block_type": "TEXT", "source_type": "NATIVE",
                "bbox": [1, 1, 8, 2], "content": "Compound 3 afforded product 4 (Scheme 1).",
            }],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }
    semantics = {
        "document_id": "same-role-paper",
        "evidence_records": [{
            "evidence_id": "ev-main", "source_block_id": "main-reaction", "page_number": 1,
            "bbox": [1, 1, 8, 2], "block_type": "TEXT", "source_type": "NATIVE",
            "text": "Compound 3 afforded product 4 (Scheme 1).", "selection_reasons": ["REACTION_RELATION"],
        }],
        "compound_mentions": [],
        "compound_registry": [
            {"compound_label": "3", "evidence_refs": ["ev-main"]},
            {"compound_label": "4", "evidence_refs": ["ev-main"]},
        ],
        "explicit_reaction_events": [{
            "event_id": "explicit-main", "status": "TEXT_CONFIRMED",
            "reactant_labels": ["3"], "product_labels": ["4"],
            "evidence_refs": ["ev-main"],
        }],
        "reaction_events": [], "condition_templates": [], "symbol_definitions": [],
    }
    si = {
        "document_id": "doc-" + "7" * 16,
        "source_file": "fixture://same-role-si.pdf",
        "source_sha256": "7" * 64,
        "pages": [{
            "page_number": 1,
            "text_blocks": [{
                "block_id": "si-reaction", "block_type": "TEXT", "source_type": "NATIVE",
                "bbox": [1, 1, 8, 2], "content": "Compound 3 afforded product 4 (Scheme 1).",
            }],
            "captions": [], "table_blocks": [], "figure_blocks": [],
        }],
    }
    result = PaperEvidenceIndexer(PaperEvidenceIndexerSettings(
        _write(tmp_path / "same-role-layout.json", layout),
        _write(tmp_path / "same-role-semantics.json", semantics),
        (_write(tmp_path / "same-role-si.json", si),),
    )).run(
        context=RunContext("same-role", tmp_path / "same-role-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    reactions = result.artifact["data"]["reaction_registry"]
    assert len(reactions) == 2
    assert {row["reaction_entity_id"] for row in reactions} >= {"explicit-main"}
    recovered = next(row for row in reactions if row["reaction_entity_id"].startswith("evidence-recovered-"))
    # Display identifiers are document-local.  The SI's Scheme 1 must not
    # collide with the main article's Scheme 1 during scene routing.
    assert recovered["scene_id"] is None
    si_evidence = next(
        row for row in result.artifact["data"]["evidence_records"]
        if row["document_role"] == "SI" and row["normalized_content"]["reaction_relations"]
    )
    assert si_evidence["normalized_content"]["reaction_relations"][0]["display_refs"] == ["Scheme 1"]
    compounds = {row["compound_entity_id"]: row for row in result.artifact["data"]["compound_registry"]}
    assert set(compounds["cmp_003"]["roles"]) == {"REACTANT"}
    assert set(compounds["cmp_004"]["roles"]) == {"PRODUCT"}
    assert recovered["reaction_entity_id"] in compounds["cmp_003"]["reaction_memberships"]
    assert recovered["reaction_entity_id"] in compounds["cmp_004"]["reaction_memberships"]


def _run_bundle(tmp_path: Path, default_config, *, visual: dict | None = None, stereo: dict | None = None, ocsr_candidates: list[dict] | None = None) -> Path:
    index_context, index_path = _run_index(tmp_path, default_config)
    crop_path = _write(tmp_path / "crop.json", _crop())
    ocsr_path = _write(tmp_path / "ocsr.json", _ocsr(ocsr_candidates))
    validated_path = _write(tmp_path / "validated.json", _validated())
    visual_path = _write(tmp_path / "visual.json", visual) if visual is not None else None
    stereo_path = _write(tmp_path / "stereo.json", stereo) if stereo is not None else None
    context = RunContext("candidate-evidence", tmp_path / "bundle-run", default_config)
    result = run_external_stage(
        context=context,
        module=CandidateEvidenceRetriever(CandidateEvidenceRetrieverSettings(index_path, crop_path, ocsr_path, validated_path, visual_path, stereo_path)),
        explicit_inputs={"index": index_path, "crop": crop_path, "ocsr": ocsr_path, "validated": validated_path, "visual": visual_path or "", "stereo": stereo_path or ""},
    )
    assert result.status.value == "SUCCESS"
    assert result.artifact["data"]["structure_candidate_store"][0]["rdkit_status"] == "VALID"
    return context.artifact_dir / "candidate_evidence" / "candidate_evidence_bundles.json"


def test_evidence_index_bundle_and_strong_arbitration(tmp_path: Path, default_config) -> None:
    bundle_path = _run_bundle(
        tmp_path,
        default_config,
        visual={"document_id": "evidence-test-paper", "reviews": [{"structure_id": "structure:segment-1", "release_to_graph": True, "review_status": "VISUAL_REVIEW_PASS", "evidence_refs": ["visual-a"], "mismatch_categories": []}]},
        stereo={"document_id": "evidence-test-paper", "records": [{"structure_id": "structure:segment-1", "stereo_status": "STEREO_CONFIRMED", "release_stereo": True, "evidence_refs": ["stereo-a"]}]},
    )
    context = RunContext("evidence-arbitration", tmp_path / "arbitration-run", default_config)
    result = run_external_stage(context=context, module=EvidenceArbitrator(EvidenceArbitratorSettings(bundle_path)), explicit_inputs={"candidate_evidence": bundle_path})
    decision = result.artifact["data"]["decisions"][0]
    assert decision["release_tier"] == "VALIDATED"
    assert decision["formal_release_eligible"] is True
    assert Path(result.artifact["data"]["outputs"]["final_validated_dataset_csv"]).is_file()


def test_partial_evidence_is_retained_as_supported_candidate(tmp_path: Path, default_config) -> None:
    bundle_path = _run_bundle(tmp_path, default_config)
    context = RunContext("supported", tmp_path / "supported-run", default_config)
    result = run_external_stage(context=context, module=EvidenceArbitrator(EvidenceArbitratorSettings(bundle_path)), explicit_inputs={"candidate_evidence": bundle_path})
    decision = result.artifact["data"]["decisions"][0]
    assert decision["release_tier"] == "SUPPORTED_CANDIDATE"
    assert decision["selected_candidate_id"] is not None


def test_candidate_store_preserves_same_raw_smiles_from_distinct_model_observations(tmp_path: Path, default_config) -> None:
    bundle_path = _run_bundle(
        tmp_path,
        default_config,
        ocsr_candidates=[
            {"candidate_id": "candidate-a", "raw_smiles": "CC", "model_name": "MolScribe", "preprocess_variant": "RGB", "model_confidence": 0.9, "provenance_ids": ["ocsr-a"]},
            {"candidate_id": "candidate-b", "raw_smiles": "CC", "model_name": "SecondModel", "preprocess_variant": "GRAY", "model_confidence": 0.8, "provenance_ids": ["ocsr-b"]},
        ],
    )
    store = json.loads(bundle_path.read_text(encoding="utf-8"))["structure_candidate_store"]
    assert len(store) == 2
    assert {row["model"] for row in store} == {"MolScribe", "SecondModel"}
    assert {row["preprocess_variant"] for row in store} == {"RGB", "GRAY"}
    assert {row["source_candidate_ids"][0] for row in store} == {"candidate-a", "candidate-b"}


@pytest.mark.parametrize(
    ("candidates", "expected"),
    [
        ([{"candidate_id": "cand-1", "compound_entity_id": "cmp_001a", "raw_smiles": "CC", "normalized_smiles": "CC", "isomeric_smiles": None, "model": "MolScribe", "model_version": None, "preprocess_variant": "RGB", "crop_id": "segment-1", "crop_hash": None, "model_confidence": None, "rdkit_status": "VALID", "visual_status": "CONTRADICTED", "connectivity_status": "CONNECTIVITY_CONTRADICTED", "stereo_status": "STEREO_CONTRADICTED", "supporting_evidence_ids": [], "contradicting_evidence_ids": ["ev-conflict"], "source_candidate_ids": ["source-1"], "deduplication_status": "RAW_STRING_UNIQUE", "release_to_graph": False}], "CONTRADICTED"),
        ([
            {"candidate_id": "cand-1", "compound_entity_id": "cmp_001a", "raw_smiles": "CC", "normalized_smiles": "CC", "isomeric_smiles": None, "model": "MolScribe", "model_version": None, "preprocess_variant": "RGB", "crop_id": "segment-1", "crop_hash": None, "model_confidence": None, "rdkit_status": "VALID", "visual_status": "NOT_EVALUATED", "connectivity_status": "CONNECTIVITY_VALIDATED", "stereo_status": "STEREO_UNSPECIFIED", "supporting_evidence_ids": [], "contradicting_evidence_ids": [], "source_candidate_ids": ["source-1"], "deduplication_status": "RAW_STRING_UNIQUE", "release_to_graph": False},
            {"candidate_id": "cand-2", "compound_entity_id": "cmp_001a", "raw_smiles": "CO", "normalized_smiles": "CO", "isomeric_smiles": None, "model": "MolScribe", "model_version": None, "preprocess_variant": "GRAY", "crop_id": "segment-1", "crop_hash": None, "model_confidence": None, "rdkit_status": "VALID", "visual_status": "NOT_EVALUATED", "connectivity_status": "CONNECTIVITY_VALIDATED", "stereo_status": "STEREO_UNSPECIFIED", "supporting_evidence_ids": [], "contradicting_evidence_ids": [], "source_candidate_ids": ["source-2"], "deduplication_status": "RAW_STRING_UNIQUE", "release_to_graph": False},
        ], "UNRESOLVED"),
    ],
)
def test_arbitrator_separates_explicit_conflict_from_multi_candidate_uncertainty(tmp_path: Path, default_config, candidates: list[dict], expected: str) -> None:
    bundle_path = _write(tmp_path / "candidate_evidence.json", {
        "document_id": "evidence-test-paper", "structure_candidate_store": candidates,
        "bundles": [{"compound_entity_id": "cmp_001a", "target_crop": {"crop_status": "CROP_PASS"}, "ocr_labels": ["1a"], "ocsr_candidates": [row["candidate_id"] for row in candidates], "text_evidence": ["ev-text"], "caption_evidence": [], "table_evidence": [], "si_evidence": [], "symbol_definitions": [], "reaction_context": {}, "stereo_evidence": [], "retrieval_manifest": {}, "evidence_bundle_path": str((tmp_path / "bundle.json").resolve()), "status": "BUNDLE_READY"}],
    })
    _write(tmp_path / "bundle.json", {"fixture": True})
    context = RunContext("tier-case", tmp_path / "tier-run", default_config)
    result = run_external_stage(context=context, module=EvidenceArbitrator(EvidenceArbitratorSettings(bundle_path)), explicit_inputs={"candidate_evidence": bundle_path})
    assert result.artifact["data"]["decisions"][0]["release_tier"] == expected
