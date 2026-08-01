from __future__ import annotations

from chem_workflow.orchestration.smoke_harness import build_smoke_matrix, production_structure_dependency_conflict, rebuild_fixture_manifest
from chem_workflow.orchestration.structure_crop_smoke import build_test_structure_input
from chem_workflow.orchestration.structure_crop_smoke import _read_review
import json
import pytest
from pathlib import Path
from types import SimpleNamespace
from PIL import Image


def test_smoke_harness_reports_interface_mismatch_not_model_failure(tmp_path) -> None:
    package = tmp_path / "package"
    (package / "config").mkdir(parents=True)
    (package / "input").mkdir()
    (package / "input" / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    (package / "config" / "smoke_test.yaml").write_text("input:\n  main_pdf: input/paper.pdf\n", encoding="utf-8")
    report = build_smoke_matrix(package, report_path=tmp_path / "smoke_test_matrix_report.json")
    assert report["matrix"][0]["status"] == "FIXTURE_MANIFEST_STALE"
    assert all(row["formal_smiles_written"] is False for row in report["matrix"])
    assert (tmp_path / "smoke_test_matrix_report.json").is_file()


def test_smoke_harness_blocks_single_reaction_after_nonpassing_dependencies(tmp_path) -> None:
    package = tmp_path / "package"
    (package / "config").mkdir(parents=True)
    (package / "input").mkdir()
    (package / "input" / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    (package / "config" / "smoke_test.yaml").write_text("release_gate: {}\ninput:\n  main_pdf: input/paper.pdf\n", encoding="utf-8")
    (package / "manifest.json").write_text('{"files": []}', encoding="utf-8")
    rebuild_fixture_manifest(package)
    report = build_smoke_matrix(package, report_path=tmp_path / "report.json", observed={"semantic-real-smoke": "PASS", "scope-topology-real-smoke": "PASS", "production-structure-real-smoke": "REVIEW_REQUIRED", "single-reaction-real-smoke": "PASS"})
    single = next(row for row in report["matrix"] if row["smoke"] == "single-reaction-real-smoke")
    assert single["status"] == "BLOCKED_DEPENDENCY"
    assert single["csv_rows_written"] == 0


def test_fixture_manifest_rebuild_hashes_canonical_actual_config_and_detects_staleness(tmp_path) -> None:
    package = tmp_path / "package"
    (package / "config").mkdir(parents=True)
    (package / "input").mkdir()
    (package / "input" / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    config = package / "config" / "smoke_test.yaml"
    config.write_text("input:\n  main_pdf: input/paper.pdf\nrelease_gate: {}\n", encoding="utf-8")
    (package / "manifest.json").write_text('{"files": []}', encoding="utf-8")
    validation = rebuild_fixture_manifest(package)
    assert validation["validation_status"] == "PASS"
    assert validation["canonical_config_sha256"] == validation["manifest_config_sha256"]
    config.write_text("release_gate: {}\ninput:\n  main_pdf: input/paper.pdf\nrun_mode: real\n", encoding="utf-8")
    report = build_smoke_matrix(package, report_path=tmp_path / "report.json")
    assert report["fixture_manifest_validation"]["validation_status"] == "FIXTURE_MANIFEST_STALE"
    assert report["matrix"][0]["status"] == "FIXTURE_MANIFEST_STALE"


def test_production_structure_smoke_preflights_dependencies_without_changing_graph() -> None:
    conflict = production_structure_dependency_conflict({"crop_qc"})
    assert conflict is not None
    assert conflict["code"] == "HARNESS_DEPENDENCY_CONFLICT"
    assert "structure_segments" in conflict["missing_upstream_stages"]
    assert conflict["available_component_smoke"] == "structure-crop-real-smoke"
    assert production_structure_dependency_conflict({"structure_segments", "crop_qc"}) is None


def test_component_fixture_input_is_hash_bound_and_nonreleasing(tmp_path) -> None:
    crop = tmp_path / "crop.png"; context = tmp_path / "context.png"; figure = tmp_path / "figure.png"; manifest = tmp_path / "manifest.json"
    crop.write_bytes(b"crop-v1"); context.write_bytes(b"context-v1"); figure.write_bytes(b"figure-v1"); manifest.write_text('{"package":"fixture"}', encoding="utf-8")
    value = build_test_structure_input(crop=crop, context_crop=context, figure_image=figure, compound_label="1a", reaction_role="reactant", fixture_manifest=manifest)
    assert value["test_only"] is True
    assert value["source_type"] == "GOLDEN_FIXTURE_EVIDENCE"
    assert value["crop_sha256"]
    assert value["fixture_manifest_sha256"]
    assert value["created_by"] == "smoke_harness"


def test_changed_crop_invalidates_old_component_visual_review(tmp_path) -> None:
    review = tmp_path / "review.json"
    review.write_text(json.dumps({"review": {"source_crop_sha256": "old", "reviewer_model": "reviewer"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="current crop SHA-256"):
        _read_review(review, renderer_summary={}, crop_sha256="new")


def test_component_smoke_runs_all_variants_recrops_and_escalates_without_release(tmp_path, monkeypatch) -> None:
    """The test-only harness must exercise the real-path decision sequence."""
    from chem_workflow.orchestration import structure_crop_smoke as smoke

    crop = tmp_path / "crop.png"; context = tmp_path / "context.png"; figure = tmp_path / "page.png"
    for path, size in ((crop, (30, 20)), (context, (40, 30)), (figure, (100, 100))):
        Image.new("RGB", size, "white").save(path)
    manifest = tmp_path / "manifest.json"; manifest.write_text("{}", encoding="utf-8")
    golden = tmp_path / "golden" / "json"; golden.mkdir(parents=True)
    (golden / "case.json").write_text(json.dumps({"source": {"reference_bbox_px": [20, 20, 70, 60]}, "target": {"compound_label": "1a"}}), encoding="utf-8")
    config = tmp_path / "config.yaml"; config.write_text("release_gate: {}\n", encoding="utf-8")
    checkpoint = tmp_path / "model.bin"; checkpoint.write_bytes(b"model")
    decimer_checkpoint = tmp_path / "decimer.bin"; decimer_checkpoint.write_bytes(b"model")

    class FakeModel:
        def __init__(self, **_: object) -> None: pass
        def start(self) -> None: pass
        def close(self) -> None: pass
        def provenance_config(self) -> dict[str, object]: return {"worker_restart_count": 0, "runtime": {"model_load_seconds": 0.01, "warmup_seconds": 0.0}}
        def run(self, *_: object) -> SimpleNamespace:
            return SimpleNamespace(status="SUCCESS", raw_smiles="c1ccccc1", confidence=0.9, runtime_seconds=0.01, error_code=None, error_message=None, model_version="real-test-adapter")
    class FakeValidator:
        def __init__(self, *_: object, **__: object) -> None: pass
        def validate_structure(self, _: object) -> SimpleNamespace:
            return SimpleNamespace(status="SUCCESS", payload={"parse_pass": True, "canonical_smiles_isomeric": "c1ccccc1"}, rdkit_version="test", error_code=None, error_message=None)
    class FakeRenderer:
        def __init__(self, *_: object, **__: object) -> None: pass
        def render(self, _: object) -> SimpleNamespace:
            return SimpleNamespace(status="SUCCESS", png_bytes=b"render", audit_summary={})
    class FakeStereo:
        def __init__(self, *_: object, **__: object) -> None: pass
        def audit(self, _: object) -> dict[str, str]: return {"status": "SUCCESS", "stereo_type": "NONE"}
    monkeypatch.setattr(smoke, "PersistentMolScribeWorkerAdapter", FakeModel)
    monkeypatch.setattr(smoke, "DecimerImageTransformerAdapter", FakeModel)
    monkeypatch.setattr(smoke, "JsonCommandRdkitValidationProvider", FakeValidator)
    monkeypatch.setattr(smoke, "JsonCommandRdkitStructureRenderer", FakeRenderer)
    monkeypatch.setattr(smoke, "JsonCommandStereoAuditor", FakeStereo)
    monkeypatch.setattr(smoke, "assess_ocsr_image", lambda _: {"status": "SUITABLE", "flags": []})
    monkeypatch.setattr(smoke, "_wide_recrop", lambda **_: (crop, {"status": "RECROP_GENERATED", "crop_path": str(crop)}))
    report = smoke.run_structure_crop_real_smoke(crop=crop, context_crop=context, figure_image=figure, compound_label="1a", reaction_role="reactant", config_path=config, output_dir=tmp_path / "out", fixture_manifest=manifest, molscribe_command=("real",), molscribe_checkpoint=checkpoint, rdkit_command=("rdkit",), rdkit_render_command=("render",), stereo_audit_command=("stereo",), decimer_command=("decimer",), decimer_checkpoint=decimer_checkpoint)
    candidates = json.loads((tmp_path / "out" / "test_ocsr_candidates.json").read_text(encoding="utf-8"))["candidates"]
    assert {item["candidate_key"] for item in candidates if item["model_name"] == "MolScribe"} == {"initial:RGB", "initial:GRAY", "initial:DENOISE", "recrop:RGB", "recrop:GRAY", "recrop:DENOISE"}
    assert report["molscribe_invocation_count"] == 6
    assert report["decimer_invocation_count"] == 1
    assert report["status"] == "COMPONENT_STRUCTURE_SMOKE_REVIEW_REQUIRED"
    assert report["release_to_graph"] is False and report["release_to_csv"] is False
