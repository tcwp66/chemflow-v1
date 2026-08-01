from __future__ import annotations

import json
from pathlib import Path

import pytest

from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.modules.reaction_scene import ReactionSceneBuilder, ReactionSceneSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact
from chem_workflow.statuses.common import ModuleStatus


def _write_json(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def _recovery_bundle(
    tmp_path: Path,
    *,
    document_id: str = "recovered-scene-paper",
    display_refs: tuple[str, ...] = ("Scheme 1",),
    captions: tuple[str, ...] = ("Scheme 1. Synthetic route.",),
    scene_ids: tuple[str, ...] = ("scheme:1",),
    explicit_events: tuple[dict, ...] = (),
) -> tuple[ReactionSceneSettings, dict[str, Path], dict]:
    layout_path = _write_json(
        tmp_path / "layout.json",
        {"document_id": document_id, "pages": []},
    )
    semantics = {
        "document_id": document_id,
        "source_layout_path": str(layout_path.resolve()),
        "source_layout_sha256": sha256_file(layout_path),
        "explicit_reaction_events": list(explicit_events),
        "reaction_events": [],
        "scope_relation_templates": [],
    }
    semantics_path = _write_json(tmp_path / "semantics.json", semantics)
    topology = {
        "document_id": document_id,
        "figures": [
            {
                "figure_id": f"scheme-{index}",
                "page_number": index,
                "figure_refs": [display_ref],
                "caption_text": [captions[index - 1]],
                "evidence_refs": [f"topology-scheme-{index}"],
                "page_bbox": [0, 0, 10, 10],
            }
            for index, display_ref in enumerate(display_refs, start=1)
        ],
        "structure_objects": [
            {"structure_object_id": f"object-{index}", "figure_id": f"scheme-{index}"}
            for index in range(1, len(display_refs) + 1)
        ],
    }
    mapping = {"document_id": document_id, "mappings": []}
    topology_path = _write_json(tmp_path / "topology.json", topology)
    mapping_path = _write_json(tmp_path / "mapping.json", mapping)

    evidence_records = []
    reaction_registry = []
    for index, scene_id in enumerate(scene_ids, start=1):
        evidence_id = f"source-reaction-{index}"
        display_ref = display_refs[index - 1]
        normalized = {
            "display_refs": [display_ref],
            "reaction_relations": [{
                "reactants": [str(index * 2 + 1)],
                "products": [str(index * 2 + 2)],
                "display_refs": [display_ref],
                "display_binding_status": "EXPLICIT_SENTENCE_DISPLAY_REF",
            }],
        }
        evidence_records.append({
            "evidence_id": evidence_id,
            "evidence_type": "REACTION_RELATION",
            "document_role": "scheme",
            "document_id": document_id,
            "page": index,
            "bbox": [0, 0, 10, 10],
            "text_span": f"{display_ref}. Compound {index * 2 + 1} afforded {index * 2 + 2}.",
            "normalized_content": normalized,
            "compound_labels": [str(index * 2 + 1), str(index * 2 + 2)],
            "reaction_labels": [f"evidence-recovered-{index}"],
            "extractor": "reaction-scene-test-fixture",
            "confidence": 1.0,
            "content_hash": sha256_value({"evidence_id": evidence_id, "normalized": normalized}),
            "provenance": {"source_block_id": f"block-{index}"},
        })
        reaction_registry.append({
            "reaction_entity_id": f"evidence-recovered-{index}",
            "reactant_entities": [f"cmp_{index * 2 + 1:03d}"],
            "product_entities": [f"cmp_{index * 2 + 2:03d}"],
            "condition_evidence_ids": [evidence_id],
            "scene_id": scene_id,
            "general_template_id": None,
            "status": "TEXT_PARTIAL",
        })

    output_paths = {
        "paper_evidence_index_jsonl": str((tmp_path / "paper_evidence_index.jsonl").resolve()),
        "compound_registry_json": str((tmp_path / "compound_registry.json").resolve()),
        "reaction_registry_json": str((tmp_path / "reaction_registry.json").resolve()),
        "abbreviation_registry_json": str((tmp_path / "abbreviation_registry.json").resolve()),
        "condition_registry_json": str((tmp_path / "condition_registry.json").resolve()),
        "index_manifest_json": str((tmp_path / "index_manifest.json").resolve()),
    }
    manifest = {
        "index_version": "paper-evidence-index-1.2.0",
        "document_id": document_id,
        "source_artifacts": {
            "document_layout": {
                "path": str(layout_path.resolve()),
                "sha256": sha256_file(layout_path),
            },
            "chemical_semantics": {
                "path": str(semantics_path.resolve()),
                "sha256": sha256_file(semantics_path),
            },
            "supporting_information_layouts": [],
        },
        "record_counts": {"REACTION_RELATION": len(evidence_records)},
        "recovered_reaction_count": len(reaction_registry),
        "content_hash": sha256_value({
            "evidence_records": evidence_records,
            "compound_registry": [],
            "reaction_registry": reaction_registry,
            "abbreviation_registry": [],
            "condition_registry": [],
        }),
    }
    _write_json(Path(output_paths["index_manifest_json"]), manifest)
    paper_index = {
        "document_id": document_id,
        "source_document_layout_path": str(layout_path.resolve()),
        "source_chemical_semantics_path": str(semantics_path.resolve()),
        "source_si_layout_paths": [],
        "index_version": "paper-evidence-index-1.2.0",
        "evidence_records": evidence_records,
        "compound_registry": [],
        "reaction_registry": reaction_registry,
        "abbreviation_registry": [],
        "condition_registry": [],
        "outputs": output_paths,
        "status_summary": {"REACTION_RELATION": len(evidence_records)},
        "document_status": "INDEXED",
    }
    paper_index_path = _write_json(tmp_path / "paper_index.json", paper_index)
    paths = {
        "layout": layout_path,
        "semantics": semantics_path,
        "topology": topology_path,
        "mapping": mapping_path,
        "paper_index": paper_index_path,
        "manifest": Path(output_paths["index_manifest_json"]),
    }
    return (
        ReactionSceneSettings(semantics_path, topology_path, mapping_path, paper_index_path),
        paths,
        paper_index,
    )


def test_scene_builder_routes_text_and_caption_semantics_before_segmentation(tmp_path, default_config) -> None:
    semantics = {
        "document_id": "scene-paper",
        "explicit_reaction_events": [
            {
                "event_id": "event-1",
                "status": "TEXT_CONFIRMED",
                "reactant_labels": ["1a", "2a"],
                "product_labels": ["3a"],
                "figure_refs": ["Scheme 1"],
                "table_refs": [],
                "evidence_refs": ["semantic-event-1"],
            }
        ],
        "scope_relation_templates": [],
    }
    topology = {
        "document_id": "scene-paper",
        "figures": [
            {"figure_id": "scheme", "page_number": 1, "figure_refs": ["Scheme 1"], "caption_text": [], "evidence_refs": ["topology-scheme"], "page_bbox": [0, 0, 1, 1]},
            {"figure_id": "scope", "page_number": 2, "figure_refs": ["Table 2"], "caption_text": ["Table 2. Scope of N-aryl amide substrates."], "evidence_refs": ["topology-scope"], "page_bbox": [0, 0, 1, 1]},
            {"figure_id": "mechanism", "page_number": 3, "figure_refs": ["Figure 1"], "caption_text": ["Figure 1. Proposed catalytic cycles with DFT free energy profile."], "evidence_refs": ["topology-mechanism"], "page_bbox": [0, 0, 1, 1]},
            {"figure_id": "derivatization", "page_number": 4, "figure_refs": ["Scheme 2"], "caption_text": ["Scheme 2. Large-scale reaction and synthetic transformations."], "evidence_refs": ["topology-derivatization"], "page_bbox": [0, 0, 1, 1]},
            {"figure_id": "unknown", "page_number": 4, "figure_refs": ["Figure 2"], "caption_text": ["Figure 2. Control data."], "evidence_refs": ["topology-unknown"], "page_bbox": [0, 0, 1, 1]},
        ],
        "structure_objects": [
            {"structure_object_id": "scheme-1", "figure_id": "scheme"},
            {"structure_object_id": "scope-1", "figure_id": "scope"},
            {"structure_object_id": "mechanism-1", "figure_id": "mechanism"},
            {"structure_object_id": "derivatization-1", "figure_id": "derivatization"},
            {"structure_object_id": "unknown-1", "figure_id": "unknown"},
        ],
    }
    mapping = {"document_id": "scene-paper", "mappings": []}
    paths = {name: tmp_path / f"{name}.json" for name in ("semantics", "topology", "mapping")}
    for path, value in zip(paths.values(), (semantics, topology, mapping)):
        path.write_text(json.dumps(value), encoding="utf-8")
    result = ReactionSceneBuilder(
        ReactionSceneSettings(paths["semantics"], paths["topology"], paths["mapping"])
    ).run(context=RunContext("scene", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    rows = {row["figure_id"]: row for row in result.artifact["data"]["figures"]}
    assert rows["scheme"]["scene_kind"] == "REACTION_SCENE"
    assert rows["scheme"]["selected_structure_object_ids"] == ["scheme-1"]
    assert rows["scope"]["scene_kind"] == "SCOPE_SCENE"
    assert rows["mechanism"]["selection_status"] == "EXCLUDED_FROM_SEGMENTATION"
    assert rows["mechanism"]["ocsr_eligible"] is False
    assert rows["derivatization"]["scene_kind"] == "REACTION_SCENE"
    assert rows["derivatization"]["decision_reasons"] == ["TRANSFORMATION_CAPTION_SEMANTICS"]
    assert rows["unknown"]["selection_status"] == "REVIEW_REQUIRED"


def test_scene_builder_routes_evidence_index_recovery_without_releasing_it(
    tmp_path, default_config
) -> None:
    settings, _, _ = _recovery_bundle(tmp_path)
    result = ReactionSceneBuilder(settings).run(
        context=RunContext("recovered-scene", tmp_path / "recovered-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    row = result.artifact["data"]["figures"][0]
    assert row["selection_status"] == "SELECTED_FOR_SEGMENTATION"
    assert row["selected_structure_object_ids"] == ["object-1"]
    assert row["semantic_event_ids"] == ["evidence-recovered-1"]
    assert row["decision_reasons"] == [
        "EVIDENCE_INDEX_REACTION_RECOVERY",
        "NON_RELEASING_RECOVERY_REQUIRES_REVIEW",
    ]
    assert result.artifact["data"]["unresolved_figures"][0]["reason"] == "EVIDENCE_INDEX_RECOVERY_REQUIRES_REVIEW"
    assert "release" not in json.dumps(row).casefold()


def test_explicit_display_event_completely_wins_over_recovered_fallback(
    tmp_path, default_config
) -> None:
    explicit = {
        "event_id": "explicit-event-1",
        "status": "TEXT_CONFIRMED",
        "reactant_labels": ["3"],
        "product_labels": ["4"],
        "figure_refs": ["Scheme 1"],
        "table_refs": [],
        "evidence_refs": ["explicit-evidence-1"],
    }
    settings, _, _ = _recovery_bundle(tmp_path, explicit_events=(explicit,))
    result = ReactionSceneBuilder(settings).run(
        context=RunContext("explicit-wins", tmp_path / "explicit-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["figures"][0]
    assert row["semantic_event_ids"] == ["explicit-event-1"]
    assert "source-reaction-1" not in row["evidence_refs"]
    assert result.artifact["data"]["unresolved_figures"] == []
    assert all(
        item["source_type"] != "EVIDENCE_INDEX_RECOVERY_ROUTING"
        for item in result.artifact["provenance"]
    )


@pytest.mark.parametrize(
    ("caption", "expected_kind"),
    [
        ("Scheme 1. Proposed mechanism and catalytic cycle.", "MECHANISTIC_SCENE"),
        ("Scheme 1. X-ray crystal structure and ORTEP ellipsoid.", "CRYSTAL_OR_XRD_SCENE"),
    ],
)
def test_caption_exclusion_wins_before_evidence_index_recovery(
    tmp_path, default_config, caption: str, expected_kind: str
) -> None:
    settings, _, _ = _recovery_bundle(tmp_path, captions=(caption,))
    result = ReactionSceneBuilder(settings).run(
        context=RunContext("excluded-recovery", tmp_path / "excluded-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.NO_DATA
    row = result.artifact["data"]["figures"][0]
    assert row["scene_kind"] == expected_kind
    assert row["selection_status"] == "EXCLUDED_FROM_SEGMENTATION"
    assert row["semantic_event_ids"] == []
    assert "source-reaction-1" not in row["evidence_refs"]
    assert result.artifact["data"]["unresolved_figures"] == []
    assert all(
        item["source_type"] != "EVIDENCE_INDEX_RECOVERY_ROUTING"
        for item in result.artifact["provenance"]
    )


def test_external_paper_index_must_satisfy_full_frozen_schema(
    tmp_path, default_config
) -> None:
    settings, paths, paper_index = _recovery_bundle(tmp_path)
    paper_index.pop("outputs")
    _write_json(paths["paper_index"], paper_index)

    result = ReactionSceneBuilder(settings).run(
        context=RunContext("invalid-index", tmp_path / "invalid-index-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.FAILED
    assert "frozen schema" in result.artifact["issues"][0]["message"]


def test_persisted_manifest_rejects_source_modified_after_index_creation(
    tmp_path, default_config
) -> None:
    settings, paths, _ = _recovery_bundle(tmp_path)
    semantics = json.loads(paths["semantics"].read_text(encoding="utf-8"))
    semantics["post_index_mutation"] = True
    _write_json(paths["semantics"], semantics)

    result = ReactionSceneBuilder(settings).run(
        context=RunContext("stale-index", tmp_path / "stale-index-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.FAILED
    assert "hash no longer matches" in result.artifact["issues"][0]["message"]


@pytest.mark.parametrize(
    "failure_mode",
    ["missing_manifest", "tampered_records", "tampered_reaction_registry"],
)
def test_paper_index_manifest_is_required_and_binds_evidence_records(
    tmp_path, default_config, failure_mode: str
) -> None:
    settings, paths, paper_index = _recovery_bundle(tmp_path)
    if failure_mode == "missing_manifest":
        paths["manifest"].unlink()
    elif failure_mode == "tampered_reaction_registry":
        paper_index["reaction_registry"][0]["product_entities"] = ["cmp_999"]
        _write_json(paths["paper_index"], paper_index)
    else:
        paper_index["evidence_records"][0]["text_span"] = "Tampered after indexing."
        _write_json(paths["paper_index"], paper_index)

    result = ReactionSceneBuilder(settings).run(
        context=RunContext(
            f"manifest-{failure_mode}",
            tmp_path / f"manifest-{failure_mode}-run",
            default_config,
        ),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.FAILED
    message = result.artifact["issues"][0]["message"]
    if failure_mode == "missing_manifest":
        assert "does not exist" in message
    else:
        assert "content_hash" in message


def test_paper_index_manifest_rejects_si_layout_modified_after_index_creation(
    tmp_path, default_config
) -> None:
    settings, paths, paper_index = _recovery_bundle(tmp_path)
    si_source_hash = "9" * 64
    si_layout = {
        "document_id": "doc-" + si_source_hash[:16],
        "source_file": "fixture://supporting-information.pdf",
        "source_sha256": si_source_hash,
        "pages": [],
    }
    si_path = _write_json(tmp_path / "si-layout.json", si_layout)
    paper_index["source_si_layout_paths"] = [str(si_path.resolve())]
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    manifest["source_artifacts"]["supporting_information_layouts"] = [{
        "path": str(si_path.resolve()),
        "sha256": sha256_file(si_path),
        "source_document_id": si_layout["document_id"],
        "source_sha256": si_source_hash,
        "source_file": si_layout["source_file"],
        "association_authority": "EXPLICIT_CLI_SI_ASSOCIATION",
    }]
    _write_json(paths["manifest"], manifest)
    _write_json(paths["paper_index"], paper_index)

    si_layout["pages"] = [{"page_number": 1, "text_blocks": []}]
    _write_json(si_path, si_layout)
    result = ReactionSceneBuilder(settings).run(
        context=RunContext("stale-si", tmp_path / "stale-si-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.FAILED
    assert "SI row 1 hash no longer matches" in result.artifact["issues"][0]["message"]


def test_dependency_paper_index_is_bound_to_the_current_semantics_payload(
    tmp_path, default_config
) -> None:
    _, paths, paper_index = _recovery_bundle(tmp_path)
    semantics = json.loads(paths["semantics"].read_text(encoding="utf-8"))
    semantics["dependency_only_mutation"] = True
    topology = json.loads(paths["topology"].read_text(encoding="utf-8"))
    mapping = json.loads(paths["mapping"].read_text(encoding="utf-8"))
    paper_index_artifact = make_artifact(
        schema_name="chem_workflow.paper_evidence_index",
        run_id="dependency-index",
        stage_id="paper_evidence_index",
        status=ModuleStatus.SUCCESS,
        data=paper_index,
    )

    with pytest.raises(ValueError, match="different chemical_semantics data"):
        ReactionSceneBuilder(ReactionSceneSettings()).execute(
            RunContext("dependency-binding", tmp_path / "dependency-run", default_config),
            {
                "semantic_parser": {"data": semantics},
                "topology_parser": {"data": topology},
                "multimodal_mapper": {"data": mapping},
                "paper_evidence_index": paper_index_artifact,
            },
        )


def test_display_suffixes_remain_distinct_in_recovered_scene_routing(
    tmp_path, default_config
) -> None:
    settings, _, _ = _recovery_bundle(
        tmp_path,
        display_refs=("Scheme 1a", "Scheme 1b"),
        captions=("Scheme 1a. First route.", "Scheme 1b. Second route."),
        scene_ids=("scheme:1a", "scheme:1b"),
    )
    result = ReactionSceneBuilder(settings).run(
        context=RunContext("suffix-routing", tmp_path / "suffix-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    rows = {row["figure_refs"][0]: row for row in result.artifact["data"]["figures"]}
    assert rows["Scheme 1a"]["semantic_event_ids"] == ["evidence-recovered-1"]
    assert rows["Scheme 1b"]["semantic_event_ids"] == ["evidence-recovered-2"]
