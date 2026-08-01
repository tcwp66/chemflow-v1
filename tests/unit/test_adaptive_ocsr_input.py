from __future__ import annotations

import json
from pathlib import Path

import fitz
from PIL import Image, ImageDraw
import pytest

from chem_workflow.modules.ocsr.adapters import OcsrModelResult
from chem_workflow.modules.ocsr.candidate_generator import DualOcsrCandidateGenerator, OcsrSettings
from chem_workflow.modules.ocsr.input_quality import OcsrInputPolicy, plan_and_render_adaptive_pdf_crop
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class PersistentControlledAdapter:
    model_name = "MolScribe"

    def __init__(self) -> None:
        self.calls: list[Path] = []

    def provenance_config(self) -> dict[str, object]:
        return {
            "model_name": self.model_name,
            "model_version": "controlled-persistent-1",
            "checkpoint_path": None,
            "checkpoint_hash": None,
            "worker_mode": "JSONL_PERSISTENT",
        }

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult:
        del preprocess_variant, context
        self.calls.append(image_path)
        return OcsrModelResult("SUCCESS", "CCO", 0.91, 0.001, None, None, "controlled-persistent-1")


class DisabledSecondary:
    model_name = "DECIMER_IMAGE_TRANSFORMER"

    def provenance_config(self) -> dict[str, object]:
        return {"model_name": self.model_name, "model_version": None, "checkpoint_path": None, "checkpoint_hash": None}

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult:
        del image_path, preprocess_variant, context
        return OcsrModelResult("FAILED", None, None, 0.001, "NOT_REQUESTED", "secondary is not requested", None)


def _vector_pdf_and_segment(tmp_path: Path) -> tuple[Path, dict[str, object], dict[str, object], Path]:
    pdf_path = tmp_path / "source.pdf"
    document = fitz.open()
    page = document.new_page(width=300, height=400)
    # A simple benzene-like vector depiction placed at the same coordinates as
    # the declared segmentation mask.  It is deliberately not an image asset.
    points = [(110, 125), (145, 105), (185, 125), (185, 165), (145, 185), (110, 165)]
    for start, end in zip(points, points[1:] + points[:1]):
        page.draw_line(start, end, color=(0, 0, 0), width=1.4)
    page.draw_line((121, 126), (145, 114), color=(0, 0, 0), width=1.2)
    page.draw_line((174, 128), (174, 158), color=(0, 0, 0), width=1.2)
    page.draw_line((143, 175), (119, 162), color=(0, 0, 0), width=1.2)
    document.save(pdf_path)
    document.close()

    mask_path = tmp_path / "expanded_mask.png"
    mask = Image.new("L", (300, 400), 0)
    draw = ImageDraw.Draw(mask)
    for start, end in zip(points, points[1:] + points[:1]):
        draw.line((start, end), fill=255, width=4)
    draw.line((121, 126, 145, 114), fill=255, width=3)
    draw.line((174, 128, 174, 158), fill=255, width=3)
    draw.line((143, 175, 119, 162), fill=255, width=3)
    mask.save(mask_path)
    low_crop = tmp_path / "legacy_low_crop.png"
    legacy = Image.new("RGB", (80, 60), "white")
    ImageDraw.Draw(legacy).line((10, 30, 70, 30), fill="black", width=2)
    legacy.save(low_crop)

    figure = {
        "figure_id": "figure-1",
        "page_number": 1,
        "image_width": 300,
        "image_height": 400,
        "page_bbox": [0.0, 0.0, 300.0, 400.0],
    }
    segment = {
        "segment_id": "figure-1:segment:001",
        "figure_id": "figure-1",
        "page_number": 1,
        "figure_object_id": "structure-1",
        "reaction_id": None,
        "reaction_role": "unknown",
        "compound_label": None,
        "raw_mask_path": str(mask_path),
        "expanded_mask_path": str(mask_path),
        "structure_crop_path": str(low_crop),
        "candidate_crop_paths": {"raw_masked": str(low_crop), "expanded_masked": str(low_crop), "bbox": str(low_crop)},
        "bbox_page": [110.0, 105.0, 185.0, 185.0],
    }
    return pdf_path, figure, segment, low_crop


def _policy() -> OcsrInputPolicy:
    return OcsrInputPolicy(target_long_edge_px=1600, max_total_pixels=12_000_000)


def test_policy_is_read_identically_from_default_and_release_gate_config_shapes() -> None:
    values = {"target_long_edge_px": 1550, "max_total_pixels": 9_000_000}
    assert OcsrInputPolicy.from_config({"ocsr": {"input_policy": values}}).target_long_edge_px == 1550
    assert OcsrInputPolicy.from_config({"release_gate": {"ocsr": {"input_policy": values}}}).max_total_pixels == 9_000_000
    with pytest.raises(ValueError, match="Unknown ocsr.input_policy"):
        OcsrInputPolicy.from_config({"ocsr": {"input_policy": {"unfrozen": 1}}})


def test_adaptive_pdf_planner_uses_vector_pdf_coordinates_and_shared_policy(tmp_path: Path) -> None:
    pdf_path, figure, segment, _ = _vector_pdf_and_segment(tmp_path)
    policy = _policy()

    crop, plan = plan_and_render_adaptive_pdf_crop(
        source_pdf=pdf_path,
        segment=segment,
        figure=figure,
        selected_crop_kind="expanded_masked",
        output_dir=tmp_path / "adaptive-one",
        policy=policy,
    )

    assert crop is not None
    assert plan["status"] == "OCSR_INPUT_READY"
    assert plan["policy_sha256"] == policy.fingerprint
    assert plan["source_descriptor"]["source_type"] == "VECTOR_OR_TEXT"
    assert plan["render_dpi"] >= 1000
    assert plan["final_quality"]["status"] == "SUITABLE"
    assert plan["attempts"][0]["render"]["mask_operation"] == "SEGMENT_MASK_MAPPED_TO_PDF_CLIP"
    assert plan["attempts"][0]["render"]["mask_dilation_source_figure_px"] == policy.mask_dilation_px
    assert plan["attempts"][0]["render"]["mask_dilation_output_px"] >= policy.mask_dilation_px
    assert plan["final_quality"]["native_crop_size_px"][0] >= policy.min_long_edge_px
    assert plan["final_quality"]["was_resized"] is False

    replay, replay_plan = plan_and_render_adaptive_pdf_crop(
        source_pdf=pdf_path,
        segment=segment,
        figure=figure,
        selected_crop_kind="expanded_masked",
        output_dir=tmp_path / "adaptive-two",
        policy=policy,
    )
    assert replay is not None
    assert replay_plan["render_dpi"] == plan["render_dpi"]
    assert replay.read_bytes() == crop.read_bytes()


def test_planner_blocks_resource_overrun_without_downscaling_or_release(tmp_path: Path) -> None:
    pdf_path, figure, segment, _ = _vector_pdf_and_segment(tmp_path)
    policy = OcsrInputPolicy(target_long_edge_px=1600, max_total_pixels=100)

    crop, plan = plan_and_render_adaptive_pdf_crop(
        source_pdf=pdf_path,
        segment=segment,
        figure=figure,
        selected_crop_kind="expanded_masked",
        output_dir=tmp_path / "resource-block",
        policy=policy,
    )

    assert crop is None
    assert plan["status"] == "OCSR_INPUT_BLOCKED"
    assert plan["reason"] == "MAX_RENDER_PIXELS_EXCEEDED"


def test_persistent_ocsr_consumes_only_adaptive_policy_compliant_crop(tmp_path: Path, default_config) -> None:
    pdf_path, figure, segment, low_crop = _vector_pdf_and_segment(tmp_path)
    segments_path = tmp_path / "structure_segments.json"
    crop_qc_path = tmp_path / "crop_qc.json"
    segments_path.write_text(json.dumps({"document_id": "paper", "figures": [figure], "segments": [segment]}), encoding="utf-8")
    crop_qc_path.write_text(json.dumps({"document_id": "paper", "crops": [{"segment_id": segment["segment_id"], "selected_crop_path": str(low_crop), "selected_crop_kind": "expanded_masked", "release_to_ocsr": True, "status": "CROP_PASS", "special_type": None, "provenance_ids": ["crop-qc-1"]}]}), encoding="utf-8")
    primary = PersistentControlledAdapter()
    policy = _policy()

    result = DualOcsrCandidateGenerator(
        OcsrSettings(
            structure_segments_path=segments_path,
            crop_qc_path=crop_qc_path,
            molscribe_variants=("RGB",),
            decimer_variants=("RGB",),
            retry_count=0,
            mode="single_primary",
            high_res_source_pdf=pdf_path,
            input_policy=policy,
        ),
        molscribe_adapter=primary,
        decimer_adapter=DisabledSecondary(),
    ).run(context=RunContext("adaptive-ocsr", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")

    assert result.status is ModuleStatus.SUCCESS
    target = result.artifact["data"]["targets"][0]
    assert target["input_status"] == "OCSR_INPUT_ACCEPTED"
    assert target["input_plan"]["status"] == "OCSR_INPUT_READY"
    assert target["input_quality"]["final"]["status"] == "SUITABLE"
    assert target["selected_crop_path"] != str(low_crop)
    assert len(primary.calls) == 1
    assert target["candidates"][0]["input_image_path"] == str(primary.calls[0])
    assert Path(target["selected_crop_path"]).is_file()
