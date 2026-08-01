from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from chem_workflow.mocks import create_mock_registry
from chem_workflow.mocks.mock_document_parser import MockDocumentParser
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.orchestration.dependency_graph import STAGE_ORDER
from chem_workflow.orchestration.pipeline import Pipeline
from chem_workflow.orchestration.run_context import RunContext


def test_policy_declares_exact_invalidation_closures(default_config) -> None:
    coordinator = CacheCoordinator(config=default_config)

    assert coordinator.invalidation_plan(["pdf"])["invalidated_stages"] == list(STAGE_ORDER)
    assert coordinator.invalidation_plan(["csv_format_config"])["invalidated_stages"] == ["exporter"]
    assert coordinator.invalidation_plan(["si_text_or_layout"])["invalidated_stages"] == [
        "paper_evidence_index",
        "reaction_scene",
        "ai_scene_planner",
        "structure_segmenter",
        "crop_qc",
        "ocsr",
        "candidate_evidence",
        "evidence_arbitration",
        "structure_resolver",
        "validator",
        "visual_structure_reviewer",
        "structure_identity",
        "stereo_evidence",
        "structure_state_machine",
        "reaction_graph",
        "exporter",
    ]
    assert coordinator.invalidation_plan(["selected_crop"])["invalidated_stages"] == [
        "ocsr",
        "candidate_evidence",
        "evidence_arbitration",
        "structure_resolver",
        "validator",
        "visual_structure_reviewer",
        "structure_identity",
        "stereo_evidence",
        "structure_state_machine",
        "reaction_graph",
        "exporter",
    ]
    assert coordinator.verification_report()["pass"] is True


def test_pipeline_source_change_invalidates_every_stage(tmp_path: Path, default_config) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(b"%PDF-1")
    context = RunContext(
        "global-cache",
        tmp_path / "run",
        default_config,
        source_inputs={"pdf": source},
    )
    pipeline = Pipeline(create_mock_registry())

    first = pipeline.run(context, force=True)
    second = pipeline.run(context)
    assert not any(item.checkpoint_hit for item in first.results.values())
    assert all(item.checkpoint_hit for item in second.results.values())

    source.write_bytes(b"%PDF-2")
    third = pipeline.run(context)
    assert not any(item.checkpoint_hit for item in third.results.values())


def test_csv_configuration_change_reexecutes_only_exporter(tmp_path: Path, default_config) -> None:
    source = tmp_path / "paper.pdf"
    source.write_bytes(b"%PDF-same")
    pipeline = Pipeline(create_mock_registry())
    original = RunContext("csv-cache", tmp_path / "run", default_config, source_inputs={"pdf": source})
    pipeline.run(original, force=True)

    changed_config = deepcopy(default_config)
    changed_config["aho_export"]["csv_line_ending"] = "LF"
    changed = RunContext("csv-cache", tmp_path / "run", changed_config, source_inputs={"pdf": source})
    rerun = pipeline.run(changed)

    assert all(rerun.results[stage].checkpoint_hit for stage in STAGE_ORDER if stage != "exporter")
    assert rerun.results["exporter"].checkpoint_hit is False


def test_legacy_checkpoint_cannot_be_replayed(tmp_path: Path, default_config) -> None:
    context = RunContext("legacy-cache", tmp_path / "run", default_config)
    pipeline = Pipeline(create_mock_registry())
    pipeline.run(context, force=True)
    checkpoint = context.checkpoint_dir / "document_parser.json"
    value = json.loads(checkpoint.read_text(encoding="utf-8"))
    value["artifact"].pop("producer_module")
    checkpoint.write_text(json.dumps(value), encoding="utf-8")

    rerun = pipeline.run(context)
    assert rerun.results["document_parser"].checkpoint_hit is False


def test_external_stage_uses_same_source_fingerprint_contract(tmp_path: Path, default_config) -> None:
    source = tmp_path / "source.pdf"
    source.write_bytes(b"source-a")
    context = RunContext("external-cache", tmp_path / "run", default_config)

    first = run_external_stage(
        context=context,
        module=MockDocumentParser(),
        explicit_inputs={"pdf": source},
    )
    second = run_external_stage(
        context=context,
        module=MockDocumentParser(),
        explicit_inputs={"pdf": source},
    )
    assert first.checkpoint_hit is False
    assert second.checkpoint_hit is True

    source.write_bytes(b"source-b")
    third = run_external_stage(
        context=context,
        module=MockDocumentParser(),
        explicit_inputs={"pdf": source},
    )
    assert third.checkpoint_hit is False
    assert (context.artifact_dir / "cache" / "document_parser.json").is_file()
