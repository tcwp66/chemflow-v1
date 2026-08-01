from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from chem_workflow.io import sha256_file
from chem_workflow.orchestration import instance_structure_smoke as smoke


def _crop(path: Path, colour: str) -> tuple[str, str]:
    Image.new("RGB", (48, 36), colour).save(path)
    return str(path.resolve()), sha256_file(path)


def test_instance_smoke_uses_only_selected_crops_and_one_worker(tmp_path: Path, monkeypatch) -> None:
    records = []
    for index in range(4):
        selected, selected_sha = _crop(tmp_path / f"selected-{index}.png", "white")
        tight, tight_sha = _crop(tmp_path / f"tight-{index}.png", "white")
        context, context_sha = _crop(tmp_path / f"context-{index}.png", "white")
        records.append({
            "task_id": f"task-{index}", "scope_card_id": f"card-{index}", "crop_status": "CROP_QC_PASS",
            "ready_for_structure_extraction": True, "selected_crop_path": selected, "selected_crop_sha256": selected_sha,
            "selected_crop_for_ocsr": True, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False,
            "structure_crop": {"path": selected, "sha256": selected_sha, "purpose": "RAW_RECTANGULAR_OCSR_INPUT", "eligible_for_ocsr": True},
            "tight_crop": {"path": tight, "sha256": tight_sha}, "context_crop": {"path": context, "sha256": context_sha},
        })
    selected_artifact = tmp_path / "selected_structure_crops.json"
    selected_artifact.write_text(json.dumps({"selected_crops": records}), encoding="utf-8")
    config = tmp_path / "config.yaml"; config.write_text("ocsr: {}\n", encoding="utf-8")
    checkpoint = tmp_path / "model.bin"; checkpoint.write_bytes(b"immutable-model")

    class FakeWorker:
        calls: list[Path] = []
        def __init__(self, **_: object) -> None: self.requests = 0
        def start(self) -> None: pass
        def close(self) -> None: pass
        def provenance_config(self) -> dict[str, object]:
            return {"worker_request_count": self.requests, "worker_restart_count": 0, "runtime": {"model_load_seconds": 0.1, "warmup_seconds": 0.01}}
        def run(self, path: Path, _variant: str, _context: dict[str, object]) -> SimpleNamespace:
            self.requests += 1; self.calls.append(path)
            return SimpleNamespace(status="SUCCESS", raw_smiles="c1ccccc1", confidence=0.9, runtime_seconds=0.01, runtime_metadata={"inference_seconds": 0.01}, error_code=None, error_message=None, model_version="test-real-worker")
    class FakeValidator:
        def __init__(self, *_: object, **__: object) -> None: pass
        def validate_structure(self, _: dict[str, object]) -> SimpleNamespace:
            return SimpleNamespace(status="SUCCESS", payload={"parse_pass": True, "canonical_smiles_isomeric": "c1ccccc1", "molecular_formula": "C6H6", "formal_charge": 0, "element_counts": {"C": 6}}, rdkit_version="test", error_code=None, error_message=None)
    class FakeRenderer:
        def __init__(self, *_: object, **__: object) -> None: pass
        def render(self, _: str) -> SimpleNamespace:
            return SimpleNamespace(status="SUCCESS", png_bytes=b"png", audit_summary={}, error_code=None, error_message=None)
    class FakeStereo:
        def __init__(self, *_: object, **__: object) -> None: pass
        def audit(self, _: str) -> dict[str, object]: return {"status": "SUCCESS", "stereo_type": "NONE"}

    monkeypatch.setattr(smoke, "PersistentMolScribeWorkerAdapter", FakeWorker)
    monkeypatch.setattr(smoke, "JsonCommandRdkitValidationProvider", FakeValidator)
    monkeypatch.setattr(smoke, "JsonCommandRdkitStructureRenderer", FakeRenderer)
    monkeypatch.setattr(smoke, "JsonCommandStereoAuditor", FakeStereo)
    report = smoke.run_instance_structure_real_smoke(
        selected_crops_path=selected_artifact, config_path=config, output_dir=tmp_path / "out",
        molscribe_command=("real-worker",), molscribe_checkpoint=checkpoint,
        rdkit_command=("rdkit",), rdkit_render_command=("render",), stereo_audit_command=("stereo",),
    )
    candidates = json.loads((tmp_path / "out" / "instance_ocsr_candidates.json").read_text(encoding="utf-8"))
    rows = [candidate for instance in candidates["instances"] for candidate in instance["candidates"]]
    assert len(FakeWorker.calls) == 12
    assert all(row["source_crop_role"] == "SELECTED_STRUCTURE_CROP" for row in rows)
    assert all(row["model_input_role"] == "DERIVED_PREPROCESS_VARIANT_OF_SELECTED_STRUCTURE_CROP" for row in rows)
    assert report["production_input_contract"]["status"] == "PASS"
    assert all(item["seed_bbox_used"] is False for item in report["production_input_contract"]["instances"])
    assert report["release_to_graph"] is False and report["release_to_csv"] is False
    assert report["molscribe_invocation_count"] == 12


def test_instance_smoke_rejects_selected_crop_that_is_not_structure_crop(tmp_path: Path) -> None:
    selected, selected_sha = _crop(tmp_path / "selected.png", "white")
    structure, structure_sha = _crop(tmp_path / "structure.png", "white")
    tight, tight_sha = _crop(tmp_path / "tight.png", "white")
    context, context_sha = _crop(tmp_path / "context.png", "white")
    record = {"task_id": "only", "crop_status": "CROP_QC_PASS", "ready_for_structure_extraction": True, "selected_crop_path": selected, "selected_crop_sha256": selected_sha, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False, "structure_crop": {"path": structure, "sha256": structure_sha, "purpose": "RAW_RECTANGULAR_OCSR_INPUT", "eligible_for_ocsr": True}, "tight_crop": {"path": tight, "sha256": tight_sha}, "context_crop": {"path": context, "sha256": context_sha}}
    records = [{**record, "task_id": f"task-{index}"} for index in range(4)]
    artifact = tmp_path / "selected.json"; artifact.write_text(json.dumps({"selected_crops": records}), encoding="utf-8")
    try:
        smoke._selected_instances(artifact)
    except ValueError as exc:
        assert "selected_crop_path" in str(exc)
    else:  # pragma: no cover - defensive assertion for the contract
        raise AssertionError("a non-structure selected crop must be rejected")
