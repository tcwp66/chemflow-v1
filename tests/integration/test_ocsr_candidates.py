from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from chem_workflow.modules.ocsr.adapters import OcsrModelResult
from chem_workflow.modules.ocsr.candidate_generator import DualOcsrCandidateGenerator, OcsrSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class ControlledAdapter:
    def __init__(self, model_name: str, outcomes: dict[str, OcsrModelResult]) -> None:
        self.model_name = model_name
        self.outcomes = outcomes
        self.calls: list[tuple[str, str]] = []

    def provenance_config(self) -> dict[str, object]:
        return {"model_name": self.model_name, "model_version": "controlled-1", "checkpoint_path": None, "checkpoint_hash": None, "endpoint": None, "command": ["controlled"], "timeout_seconds": 1}

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult:
        segment_id = str(context["segment_id"])
        self.calls.append((segment_id, preprocess_variant))
        return self.outcomes.get(segment_id, self.outcomes["default"])


def _success(smiles: str) -> OcsrModelResult:
    return OcsrModelResult("SUCCESS", smiles, 0.8, 0.001, None, None, "controlled-1")


def _failure(code: str = "MODEL_INFERENCE_FAILED") -> OcsrModelResult:
    return OcsrModelResult("FAILED", None, None, 0.001, code, "controlled failure", "controlled-1")


def _timeout() -> OcsrModelResult:
    return OcsrModelResult("TIMEOUT", None, None, 0.001, "OCSR_TIMEOUT", "controlled timeout", "controlled-1")


def _write_inputs(tmp_path: Path, states: tuple[str, ...] = ("pass",)) -> tuple[Path, Path, list[Path]]:
    segments = []
    crops = []
    paths: list[Path] = []
    for index, state in enumerate(states, 1):
        segment_id = f"seg-{index}"
        path = tmp_path / f"{segment_id}.png"
        image = Image.new("RGB", (48, 32), "white")
        if state != "blank":
            ImageDraw.Draw(image).line((5, 16, 42, 16), fill="black", width=2)
        image.save(path)
        if state == "corrupt":
            path.write_bytes(b"not-a-png")
        paths.append(path)
        segments.append(
            {
                "segment_id": segment_id,
                "figure_object_id": f"object-{index}",
                "reaction_id": "r1",
                "reaction_role": "reactant",
                "compound_label": f"{index}a",
                "page_number": 1,
                "bbox_page": [1, 2, 3, 4],
                "structure_crop_path": str(path),
                "candidate_crop_paths": {"raw_masked": str(path), "expanded_masked": str(path), "bbox": str(path)},
            }
        )
        crop = {
            "segment_id": segment_id,
            "selected_crop_path": str(path),
            "release_to_ocsr": state in {"pass", "missing", "invalid", "corrupt", "blank"},
            "status": "CROP_PASS" if state in {"pass", "missing", "invalid", "corrupt", "blank"} else "REVIEW_REQUIRED",
            "special_type": None,
            "provenance_ids": [f"qc-{segment_id}"],
        }
        if state == "missing":
            crop.update({"release_to_ocsr": True, "status": "CROP_PASS", "selected_crop_path": str(tmp_path / "missing.png")})
        if state == "invalid":
            crop.update({"release_to_ocsr": True, "status": "CROP_PASS", "selected_crop_path": str(path) + ".other"})
        crops.append(crop)
    segments_path = tmp_path / "structure_segments.json"
    qc_path = tmp_path / "crop_qc.json"
    segments_path.write_text(json.dumps({"document_id": "paper", "segments": segments}), encoding="utf-8")
    qc_path.write_text(json.dumps({"document_id": "paper", "crops": crops}), encoding="utf-8")
    return segments_path, qc_path, paths


def _run(
    tmp_path: Path,
    default_config,
    segments_path: Path,
    qc_path: Path,
    mol: ControlledAdapter,
    dec: ControlledAdapter,
    *,
    run_id: str = "ocsr",
    mode: str = "strict_dual",
    segment_ids: tuple[str, ...] = (),
    smoke_segment_id: str | None = None,
):
    legacy_dual = mode in {"single_primary_with_escalation", "strict_dual"}
    return DualOcsrCandidateGenerator(
        OcsrSettings(
            structure_segments_path=segments_path,
            crop_qc_path=qc_path,
            segment_ids=segment_ids,
            smoke_segment_id=smoke_segment_id,
            molscribe_variants=("RGB",),
            decimer_variants=("RGB",) if legacy_dual else (),
            retry_count=0,
            mode=mode,
            secondary_model="decimer_transformer" if legacy_dual else "disabled_by_policy",
        ),
        molscribe_adapter=mol,
        decimer_adapter=dec,
    ).run(context=RunContext(run_id, tmp_path / run_id, default_config), dependencies={}, input_fingerprint="fixture")


def test_unified_smoke_segment_runs_first_and_is_not_recomputed(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path, ("pass", "pass", "pass"))
    mol = ControlledAdapter("MolScribe", {"default": _success("CCO")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _success("CCO")})

    result = _run(
        tmp_path,
        default_config,
        segments_path,
        qc_path,
        mol,
        dec,
        mode="molscribe_only_with_human_review",
        smoke_segment_id="seg-2",
    )

    assert result.status is ModuleStatus.SUCCESS
    assert [segment_id for segment_id, _ in mol.calls[:1]] == ["seg-2"]
    assert {target["segment_id"] for target in result.artifact["data"]["targets"]} == {"seg-1", "seg-2", "seg-3"}
    assert len(mol.calls) == 3
    assert result.artifact["metrics"]["smoke_gate_passed"] is True


def test_expanding_scope_reuses_hash_compatible_segment_checkpoints(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path, ("pass", "pass", "pass"))
    mol = ControlledAdapter("MolScribe", {"default": _success("CCO")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _success("CCO")})

    _run(
        tmp_path,
        default_config,
        segments_path,
        qc_path,
        mol,
        dec,
        run_id="resume",
        mode="molscribe_only_with_human_review",
        segment_ids=("seg-1",),
    )
    expanded = _run(
        tmp_path,
        default_config,
        segments_path,
        qc_path,
        mol,
        dec,
        run_id="resume",
        mode="molscribe_only_with_human_review",
    )

    targets = {target["segment_id"]: target for target in expanded.artifact["data"]["targets"]}
    assert targets["seg-1"]["checkpoint_status"] == "HIT"
    assert len(mol.calls) == 3


def test_dual_candidates_raw_match_and_checkpoint_replay(tmp_path, default_config) -> None:
    segments_path, qc_path, image_paths = _write_inputs(tmp_path)
    mol = ControlledAdapter("MolScribe", {"default": _success("CCO")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _success("CCO")})
    first = _run(tmp_path, default_config, segments_path, qc_path, mol, dec)
    assert first.status is ModuleStatus.SUCCESS
    target = first.artifact["data"]["targets"][0]
    assert target["aggregate_status"] == "DUAL_CANDIDATES_AVAILABLE"
    assert target["raw_string_match"] is True
    assert target["output_comparison_status"] == "RAW_OUTPUT_IDENTICAL"
    assert len(mol.calls) == len(dec.calls) == 1

    second = _run(tmp_path, default_config, segments_path, qc_path, mol, dec)
    assert second.artifact["data"]["targets"][0]["checkpoint_status"] == "HIT"
    assert len(mol.calls) == len(dec.calls) == 1

    # The content hash, not only the path, invalidates the segment checkpoint.
    changed = Image.new("RGB", (48, 32), "white")
    ImageDraw.Draw(changed).line((5, 4, 42, 28), fill="black", width=3)
    changed.save(image_paths[0])
    third = _run(tmp_path, default_config, segments_path, qc_path, mol, dec)
    assert third.artifact["data"]["targets"][0]["checkpoint_status"] == "MISS"
    assert len(mol.calls) == len(dec.calls) == 2


def test_difference_single_failure_timeout_and_batch_isolation(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path, ("pass", "pass", "pass", "pass"))
    mol = ControlledAdapter("MolScribe", {"seg-1": _success("CCO"), "seg-2": _success("CCN"), "seg-3": _failure(), "seg-4": _failure(), "default": _failure()})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"seg-1": _success("OCC"), "seg-2": _timeout(), "seg-3": _failure(), "seg-4": _success("CCC"), "default": _failure()})
    result = _run(tmp_path, default_config, segments_path, qc_path, mol, dec)
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    records = {item["segment_id"]: item for item in result.artifact["data"]["targets"]}
    assert records["seg-1"]["aggregate_status"] == "DUAL_CANDIDATES_AVAILABLE"
    assert records["seg-1"]["output_comparison_status"] == "RAW_OUTPUT_DIFFERENT"
    assert records["seg-2"]["aggregate_status"] == "SINGLE_CANDIDATE_AVAILABLE"
    assert "OCSR_TIMEOUT" in records["seg-2"]["model_statuses"]
    assert records["seg-3"]["aggregate_status"] == "OCSR_FAILED"
    assert records["seg-4"]["aggregate_status"] == "SINGLE_CANDIDATE_AVAILABLE"
    assert len(mol.calls) == len(dec.calls) == 4


def test_crop_gate_and_invalid_inputs_never_reach_models(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path, ("pass", "review", "missing", "invalid", "corrupt", "blank"))
    mol = ControlledAdapter("MolScribe", {"default": _success("CCO")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _success("CCO")})
    result = _run(tmp_path, default_config, segments_path, qc_path, mol, dec)
    records = {item["segment_id"]: item for item in result.artifact["data"]["targets"]}
    assert records["seg-2"]["input_status"] == "SKIPPED_CROP_GATE"
    assert records["seg-3"]["aggregate_status"] == "OCSR_INPUT_REJECTED"
    assert records["seg-4"]["aggregate_status"] == "OCSR_INPUT_REJECTED"
    assert records["seg-5"]["input_rejection_reason"] == "IMAGE_DECODE_FAILED"
    assert records["seg-6"]["input_rejection_reason"] == "IMAGE_BLANK"
    assert len(mol.calls) == len(dec.calls) == 1


def test_default_primary_mode_skips_secondary_until_a_deterministic_escalation(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path)
    mol = ControlledAdapter("MolScribe", {"default": _success("CCO")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _success("OCC")})
    result = _run(tmp_path, default_config, segments_path, qc_path, mol, dec, mode="single_primary_with_escalation")
    assert result.status is ModuleStatus.SUCCESS
    target = result.artifact["data"]["targets"][0]
    assert target["aggregate_status"] == "SINGLE_CANDIDATE_AVAILABLE"
    assert target["run_mode"] == "single_primary_with_escalation"
    assert target["secondary_escalation_required"] is False
    assert len(mol.calls) == 1
    assert dec.calls == []
    assert result.artifact["metrics"]["molscribe_invocation_count"] == 1
    assert result.artifact["metrics"]["decimer_invocation_count"] == 0


def test_primary_high_risk_output_escalates_to_decimer_without_marking_dual_pass(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path)
    mol = ControlledAdapter("MolScribe", {"default": _success("[Pb]")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _success("c1ccccc1")})
    result = _run(tmp_path, default_config, segments_path, qc_path, mol, dec, mode="single_primary_with_escalation")
    target = result.artifact["data"]["targets"][0]
    assert target["aggregate_status"] == "DUAL_CANDIDATES_AVAILABLE"
    assert target["secondary_escalation_required"] is True
    assert "PRIMARY_OUTPUT_ABNORMAL_ELEMENT" in target["secondary_escalation_reasons"]
    assert len(mol.calls) == len(dec.calls) == 1
    # Candidate generation only records raw availability.  It never calls a
    # dual structure agreement a pass.
    assert "DUAL_OCSR_PASS" not in target["aggregate_status"]


def test_secondary_unavailable_is_explicit_when_primary_escalation_is_triggered(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path)
    mol = ControlledAdapter("MolScribe", {"default": _success("[Pb]")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _failure("MODEL_EXECUTOR_NOT_CONFIGURED")})
    result = _run(tmp_path, default_config, segments_path, qc_path, mol, dec, mode="single_primary_with_escalation")
    target = result.artifact["data"]["targets"][0]
    assert target["secondary_escalation_required"] is True
    assert target["secondary_model_status"] == "SECONDARY_MODEL_UNAVAILABLE"
    assert target["aggregate_status"] == "SINGLE_CANDIDATE_AVAILABLE"


def test_molscribe_only_risk_requires_downstream_review_without_decimer_invocation(tmp_path, default_config) -> None:
    segments_path, qc_path, _ = _write_inputs(tmp_path)
    mol = ControlledAdapter("MolScribe", {"default": _success("[Pb]")})
    dec = ControlledAdapter("DECIMER_IMAGE_TRANSFORMER", {"default": _success("c1ccccc1")})
    result = _run(tmp_path, default_config, segments_path, qc_path, mol, dec, mode="molscribe_only_with_human_review")
    target = result.artifact["data"]["targets"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert target["aggregate_status"] == "SINGLE_CANDIDATE_AVAILABLE"
    assert target["secondary_escalation_required"] is True
    assert "PRIMARY_OUTPUT_ABNORMAL_ELEMENT" in target["secondary_escalation_reasons"]
    assert target["secondary_model_status"] == "SECONDARY_MODEL_DISABLED_BY_POLICY"
    assert "DECIMER_IMAGE_TRANSFORMER" not in result.artifact["data"]["execution_config"]["adapters"]
    assert len(mol.calls) == 1
    assert dec.calls == []
    assert result.artifact["metrics"]["decimer_invocation_count"] == 0
