from __future__ import annotations

import sys
from pathlib import Path

import yaml

from chem_workflow.modules.release_gate.preflight import ReleasePreflight
from chem_workflow.modules.release_gate.readiness import CACHE_INVALIDATION_MATRIX, ReleaseReadinessRunner, evaluate_hard_failures


def _config(tmp_path: Path, *, reviewer: bool = True) -> Path:
    model = tmp_path / "model.ckpt"
    model.write_bytes(b"release-gate-model")
    config = {
        "release_gate": {
            "policy_path": "config/release_policy.yaml", "schema_freeze_path": "config/schema_freeze.yaml",
            "minimum_free_disk_gb": 0, "minimum_memory_gb": 0, "require_pdf_input": True, "reject_fixture_input_for_real_test": True,
            "runtimes": [{"id": "local", "python": sys.executable, "packages": ["json"]}],
            "models": [{"id": "test", "name": "test-model", "path": str(model), "required": True}],
            "required_files": ["config/release_policy.yaml"], "reviewer": {"required": True, "configured": reviewer, "kind": "test-reviewer"}, "output_directory": str(tmp_path / "out"),
        }
    }
    path = tmp_path / "release_gate.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def test_preflight_hashes_model_and_passes_only_when_reviewer_is_configured(tmp_path: Path):
    input_path = tmp_path / "paper.pdf"
    input_path.write_bytes(b"%PDF-test")
    report, manifest = ReleasePreflight(_config(tmp_path), input_path, tmp_path / "out").run()
    assert report["preflight_pass"] is True
    assert manifest["checkpoint_sha256"]["test"]
    failed, _ = ReleasePreflight(_config(tmp_path, reviewer=False), input_path, tmp_path / "out").run()
    assert failed["preflight_pass"] is False
    assert "CODEX_MULTIMODAL_REVIEWER_CONFIGURED" in failed["blocking_issues"]


def test_hard_failure_guards_reject_empty_or_mock_pipeline():
    failures = evaluate_hard_failures({"reaction_evidence_expected": True, "visual_review_required": True}, execution_mode="mock")
    assert {"MINERU_PAGE_COUNT_ZERO", "REACTION_CANDIDATES_ZERO", "CSV_HEADER_ONLY", "MOCK_OR_FIXTURE_FALLBACK"} <= set(failures)
    complete = {"mineru_page_count": 1, "reaction_evidence_expected": True, "semantic_candidates": 1, "topology_candidates": 1, "decimer_structure_count": 1, "release_to_ocsr_count": 1, "ocsr_invocation_count": 2, "rdkit_validation_count": 1, "visual_review_required": True, "visual_review_invocation_count": 1, "reaction_graph_count": 1, "ready_for_export_count": 1, "csv_row_count": 1, "stale_checkpoint_reused": False}
    assert evaluate_hard_failures(complete, execution_mode="real") == []


def test_readiness_is_fail_closed_without_full_real_artifact_set(tmp_path: Path):
    input_path = tmp_path / "paper.pdf"
    input_path.write_bytes(b"%PDF-test")
    result = ReleaseReadinessRunner(_config(tmp_path), input_path, tmp_path / "out").write(tmp_path / "result")
    assert result["report"]["ready_for_real_test"] is False
    assert result["report"]["minimum_golden_fixtures_ready"] is True
    assert result["report"]["ready_for_full_paper_test"] is False
    assert "PIPELINE_INCOMPLETE:NO_REAL_ARTIFACT_SET" in result["report"]["blocking_issues"]
    assert result["cache"]["matrix_pass"] is True
    assert result["cache"]["pass"] is True
    assert CACHE_INVALIDATION_MATRIX["csv_format_config"] == ["exporter"]


def test_minimum_synthetic_golden_fixtures_are_evidence_hashed_but_full_suite_remains_blocked(tmp_path: Path):
    input_path = tmp_path / "paper.pdf"
    input_path.write_bytes(b"%PDF-test")
    runner = ReleaseReadinessRunner(_config(tmp_path), input_path, tmp_path / "out")
    fixtures = runner._fixture_report()
    by_name = {row["fixture"]: row for row in fixtures["fixtures"]}
    assert fixtures["minimum_ready"] is True
    assert fixtures["full_ready"] is False
    for name in {"clean_single_reaction", "contaminated_crop", "dual_ocsr_conflict", "tetrahedral_stereo", "generic_r_group"}:
        assert by_name[name]["passed"] is True, by_name[name]["reasons"]
