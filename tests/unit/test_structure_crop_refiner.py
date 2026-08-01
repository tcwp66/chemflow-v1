"""Generic safety contracts for original-Figure Scope crop refinement."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest
import chem_workflow.modules.figure_label_resolver.structure_crop_refiner as refiner_module
from chem_workflow.io import atomic_write_json

from chem_workflow.modules.figure_label_resolver.structure_crop_refiner import (
    StructureCropRefiner,
    StructureCropRefinerSettings,
    SourceExtentResolver,
    SourceAwareBoxRefiner,
    CropQualityGate,
    DiagnosticOcsrExecutor,
    _card_constraints,
    _crop_original,
    _crop_qc,
    _expansion_plans,
    _derive_ink_target_mask,
    _make_mask_record,
    _mask_aware_crop_qc,
    _project_mask,
    _recover_target_mask,
    _source_mask_pair,
    refine_crop_until_stable,
)


def test_refined_crop_is_written_from_original_figure_pixels(tmp_path: Path) -> None:
    source = Image.new("RGB", (80, 60), "white")
    source.putpixel((20, 20), (255, 0, 0))
    target = tmp_path / "new-crop.png"
    raster_box, image_sha = _crop_original(source, (10.2, 10.2, 30.2, 30.2), target)
    with Image.open(target) as crop:
        assert crop.size == (21, 21)
        assert crop.getpixel((10, 10)) == (255, 0, 0)
    assert raster_box == [10, 10, 31, 31]
    assert len(image_sha) == 64


def test_border_touch_requires_directional_original_figure_expansion() -> None:
    detector = (100.0, 100.0, 200.0, 200.0)
    base = _crop_qc(
        crop_box=detector, detector_box=detector, allowed=(0.0, 0.0, 400.0, 400.0), boundary_conflict=False,
        result_regions=[], exclusions=[], layout_structures=[], target_structure_id=None, neighbouring_card_ids=[],
    )
    expanded = _crop_qc(
        crop_box=(80.0, 70.0, 220.0, 220.0), detector_box=detector, allowed=(0.0, 0.0, 400.0, 400.0), boundary_conflict=False,
        result_regions=[], exclusions=[], layout_structures=[], target_structure_id=None, neighbouring_card_ids=[],
    )
    assert base["crop_status"] == "CROP_BORDER_TOUCH"
    assert "DETECTOR_BBOX_BORDER_TOUCH" in base["reasons"]
    assert "CROP_TRUNCATION_RISK" not in base["reasons"]
    assert expanded["crop_status"] == "CROP_QC_PASS"


def test_card_constraint_stops_crop_before_result_text_line() -> None:
    detector = (100.0, 100.0, 200.0, 190.0)
    card = {"scope_card_id": "current", "row_id": "row", "column_id": "column", "card_region": [0, 0, 320, 300], "result_line_region": [20, 220, 260, 240]}
    allowed, edges, neighbours, result_lines = _card_constraints(
        detector_box=detector, card=card, task={"scope_card_id": "current", "card_region": [0, 0, 320, 300]}, cards=[card], figure_size=(320, 300),
    )
    assert allowed[3] == 220.0
    assert "RESULT_LINE_BOUNDARY" in edges
    assert neighbours == []
    assert result_lines == [(20.0, 220.0, 260.0, 240.0)]


def test_neighbor_and_boundary_conflict_stay_review_required() -> None:
    detector = (100.0, 100.0, 200.0, 200.0)
    neighbour = _crop_qc(
        crop_box=(70.0, 70.0, 280.0, 230.0), detector_box=detector, allowed=(0.0, 0.0, 400.0, 400.0), boundary_conflict=False,
        result_regions=[], exclusions=[], layout_structures=[("target", detector), ("other", (230.0, 100.0, 300.0, 200.0))], target_structure_id="target", neighbouring_card_ids=["other-card"],
    )
    conflict = _crop_qc(
        crop_box=(100.0, 100.0, 220.0, 220.0), detector_box=(95.0, 100.0, 200.0, 200.0), allowed=(100.0, 0.0, 400.0, 400.0), boundary_conflict=True,
        result_regions=[], exclusions=[], layout_structures=[], target_structure_id=None, neighbouring_card_ids=[],
    )
    assert neighbour["crop_status"] == "CROP_NEIGHBOR_STRUCTURE_CONTAMINATION"
    assert conflict["crop_status"] == "CROP_REVIEW_REQUIRED"
    assert "CROP_BOUNDARY_CONFLICT_REVIEW_REQUIRED" in conflict["reasons"]


def test_result_or_condition_text_contamination_is_never_a_passing_crop() -> None:
    qc = _crop_qc(
        crop_box=(70.0, 70.0, 230.0, 230.0), detector_box=(100.0, 100.0, 200.0, 200.0), allowed=(0.0, 0.0, 400.0, 400.0), boundary_conflict=False,
        result_regions=[(210.0, 180.0, 270.0, 210.0)], exclusions=[("CONDITION_REGION", (50.0, 50.0, 90.0, 90.0))], layout_structures=[], target_structure_id=None, neighbouring_card_ids=[],
    )
    assert qc["crop_status"] == "CROP_RESULT_TEXT_CONTAMINATION"
    assert {"CROP_RESULT_TEXT_CONTAMINATION", "CROP_CONDITION_TEXT_CONTAMINATION"} <= set(qc["reasons"])


def test_polygon_roi_is_preserved_as_a_mask_not_relabelled_as_precise_bbox(tmp_path: Path) -> None:
    record, mask = _make_mask_record(
        figure_id="any-figure", figure_size=(100, 80), object_type="TARGET_STRUCTURE_MASK", source_object_id="detected-object",
        figure_box=(10.0, 10.0, 70.0, 60.0), output_dir=tmp_path, generation_method="REAL_SEGMENTATION_POLYGON",
        confidence=0.9, review_status="GEOMETRY_CONFIRMED", polygon_coordinates=[[10.0, 10.0], [70.0, 20.0], [30.0, 60.0]],
    )
    assert record["representation"] == "binary_mask_from_polygon"
    assert record["bbox_figure"] == [10.0, 10.0, 70.0, 60.0]
    assert mask.getpixel((30, 30)) == 1
    assert mask.getpixel((68, 58)) == 0


def test_multi_polygon_roi_with_a_hole_retains_only_observed_target_pixels(tmp_path: Path) -> None:
    record, mask = _make_mask_record(
        figure_id="any-figure", figure_size=(100, 80), object_type="TARGET_STRUCTURE_MASK", source_object_id="segmentation",
        figure_box=(0.0, 0.0, 1.0, 1.0), output_dir=tmp_path, generation_method="REAL_SEGMENTATION_MASK",
        confidence=0.9, review_status="GEOMETRY_CONFIRMED",
        multi_polygon_coordinates=[[[10.0, 10.0], [60.0, 10.0], [60.0, 60.0], [10.0, 60.0]], [[70.0, 20.0], [80.0, 20.0], [80.0, 30.0], [70.0, 30.0]]],
        polygon_holes=[[[25.0, 25.0], [45.0, 25.0], [45.0, 45.0], [25.0, 45.0]]],
    )
    assert record["representation"] == "binary_mask_from_multi_polygon"
    assert mask.getpixel((15, 15)) == 1
    assert mask.getpixel((30, 30)) == 0
    assert mask.getpixel((75, 25)) == 1


def test_source_mask_content_changes_mask_identity_even_when_bbox_is_unchanged(tmp_path: Path) -> None:
    first = Image.new("1", (80, 60), 0)
    second = Image.new("1", (80, 60), 0)
    ImageDraw.Draw(first).rectangle((10, 10, 40, 40), fill=1)
    ImageDraw.Draw(second).rectangle((10, 10, 40, 40), fill=1)
    ImageDraw.Draw(second).rectangle((20, 20, 25, 25), fill=0)
    first_record, _ = _make_mask_record(figure_id="figure", figure_size=(80, 60), object_type="TARGET_STRUCTURE_MASK", source_object_id="same", figure_box=(10.0, 10.0, 41.0, 41.0), output_dir=tmp_path, generation_method="SEGMENTATION", confidence=1.0, review_status="ROI_MASK_SEGMENTATION_CONFIRMED", source_binary_mask=first)
    second_record, _ = _make_mask_record(figure_id="figure", figure_size=(80, 60), object_type="TARGET_STRUCTURE_MASK", source_object_id="same", figure_box=(10.0, 10.0, 41.0, 41.0), output_dir=tmp_path, generation_method="SEGMENTATION", confidence=1.0, review_status="ROI_MASK_SEGMENTATION_CONFIRMED", source_binary_mask=second)
    assert first_record["bbox_figure"] == second_record["bbox_figure"]
    assert first_record["mask_id"] != second_record["mask_id"]


def test_mask_projection_and_mask_aware_qc_block_a_contaminated_raw_rectangle(tmp_path: Path) -> None:
    figure = Image.new("RGB", (120, 100), "white")
    raw_path = tmp_path / "raw.png"
    raster_box, _ = _crop_original(figure, (10.0, 10.0, 90.0, 90.0), raw_path)
    target, target_image = _make_mask_record(
        figure_id="generic", figure_size=figure.size, object_type="TARGET_STRUCTURE_MASK", source_object_id="target",
        figure_box=(30.0, 30.0, 60.0, 60.0), output_dir=tmp_path / "masks", generation_method="REAL_DETECTOR_BBOX", confidence=0.8, review_status="ROI_MASK_APPROXIMATE",
    )
    neighbor, neighbor_image = _make_mask_record(
        figure_id="generic", figure_size=figure.size, object_type="NEIGHBOR_STRUCTURE_MASK", source_object_id="neighbor",
        figure_box=(70.0, 35.0, 85.0, 60.0), output_dir=tmp_path / "masks", generation_method="REAL_LAYOUT_BBOX", confidence=0.8, review_status="ROI_MASK_APPROXIMATE",
    )
    target_projection = _project_mask(mask_record=target, source_mask=target_image, crop_raster_bbox=raster_box, crop_path=raw_path, output_dir=tmp_path / "projected", target_mask_id=target["mask_id"])
    neighbor_projection = _project_mask(mask_record=neighbor, source_mask=neighbor_image, crop_raster_bbox=raster_box, crop_path=raw_path, output_dir=tmp_path / "projected", target_mask_id=target["mask_id"])
    assert target_projection["projection_status"] == "MASK_PROJECTION_PASS"
    assert target_projection["reversible"] is True
    legacy = _crop_qc(
        crop_box=(10.0, 10.0, 90.0, 90.0), detector_box=(30.0, 30.0, 60.0, 60.0), allowed=(0.0, 0.0, 120.0, 100.0), boundary_conflict=False,
        result_regions=[], exclusions=[], layout_structures=[], target_structure_id=None, neighbouring_card_ids=[],
    )
    qc = _mask_aware_crop_qc(legacy_qc=legacy, crop_box=(10.0, 10.0, 90.0, 90.0), target_mask=target, contamination_masks=[neighbor], allowed=(0.0, 0.0, 120.0, 100.0), projection_rows=[target_projection, neighbor_projection])
    assert qc["crop_status"] == "CROP_REVIEW_REQUIRED"
    assert "NEIGHBOR_STRUCTURE_CONTAMINATION" in qc["reasons"]
    assert qc["metrics"]["mask_used_for_model_input"] is False


def test_directional_expansion_is_limited_by_neighbour_mask() -> None:
    plans = _expansion_plans(
        candidate_id="generic", target_box=(50.0, 50.0, 100.0, 100.0), crop_box=(40.0, 40.0, 110.0, 110.0), allowed=(0.0, 0.0, 200.0, 200.0),
        contamination_masks=[{"mask_id": "neighbor", "object_type": "NEIGHBOR_STRUCTURE_MASK", "bbox_figure": [112.0, 55.0, 150.0, 95.0]}],
    )
    right = next(plan for plan in plans if plan["expansion_direction"] == "RIGHT")
    assert right["expansion_status"] == "EXPANSION_LIMITED_BY_NEIGHBOR"
    assert right["allowed_padding"] == 2.0
    assert right["new_crop_bbox"][2] == 112.0


def test_masked_experimental_mode_is_rejected_before_any_artifact_or_model_call(tmp_path: Path) -> None:
    module = StructureCropRefiner(StructureCropRefinerSettings(
        redetection_results_path=tmp_path / "results.json", figure_labels_path=tmp_path / "labels.json", scope_cards_path=tmp_path / "cards.json",
        model_input_mode="MASKED_EXPERIMENTAL", masked_input_enabled=True,
    ))
    with pytest.raises(ValueError, match="MASKED_EXPERIMENTAL is disabled"):
        module.execute(context=None, inputs=None)


def _shape_mask(tmp_path: Path, *, object_type: str, source_id: str, box: tuple[float, float, float, float], figure_size: tuple[int, int] = (120, 100)) -> tuple[dict, Image.Image]:
    return _make_mask_record(
        figure_id="generic", figure_size=figure_size, object_type=object_type, source_object_id=source_id,
        figure_box=box, output_dir=tmp_path / "masks", generation_method="TEST_MASK", confidence=1.0, review_status="GEOMETRY_CONFIRMED",
    )


def test_pixel_derived_shape_retains_multiple_ink_components_without_largest_blob_shortcut() -> None:
    source = Image.new("RGB", (100, 80), "white")
    draw = ImageDraw.Draw(source)
    draw.line((20, 30, 35, 30), fill="black", width=2)
    draw.line((50, 30, 65, 30), fill="black", width=2)
    mask, detail = _derive_ink_target_mask(figure_image=source, detector_box=(10.0, 20.0, 80.0, 45.0), exclusion_masks=[])
    assert mask is not None
    assert detail["shape_status"] == "ROI_MASK_PIXEL_DERIVED"
    assert detail["component_count"] >= 2
    assert mask.getpixel((25, 30)) > 0
    assert mask.getpixel((55, 30)) > 0


def test_source_aware_refiner_uses_moldetect_neighbour_midline_not_a_card_hardcode() -> None:
    refiner = SourceAwareBoxRefiner(
        seed_bbox=(100.0, 100.0, 200.0, 180.0), source_bounds=(0.0, 0.0, 400.0, 300.0), panel_bounds=None,
        neighbour_bboxes=((260.0, 105.0, 340.0, 180.0),),
    )
    allowed, reasons = refiner.allowed_bounds()
    assert allowed[2] == 225.0
    assert "NEIGHBOR_MOLDETECT_X_MIDLINE" in reasons
    candidates = refiner.candidate_boxes(target_bbox=(100.0, 100.0, 200.0, 180.0), shape_metrics=None)
    assert all(candidate[2][2] <= 230.0 for candidate in candidates)


def test_expanded_pixel_mask_stays_connected_to_seed_and_rejects_far_ink() -> None:
    source = Image.new("RGB", (140, 90), "white")
    draw = ImageDraw.Draw(source)
    # Core molecule ink lies inside the original detector seed; a nearby atom
    # label is just outside it.  The far text fragment is not connected.
    draw.rectangle((40, 35, 58, 39), fill="black")
    draw.rectangle((65, 33, 70, 42), fill="black")
    draw.rectangle((110, 15, 128, 24), fill="black")
    mask, detail = _derive_ink_target_mask(
        figure_image=source, detector_box=(20.0, 10.0, 130.0, 70.0), exclusion_masks=[], anchor_bbox=(35.0, 25.0, 60.0, 50.0),
    )
    assert mask is not None
    assert detail["shape_status"] == "ROI_MASK_PIXEL_DERIVED"
    assert mask.getpixel((45, 37)) > 0
    assert mask.getpixel((67, 37)) > 0
    assert mask.getpixel((115, 20)) == 0


def test_crop_quality_gate_marks_source_edge_ink_without_editing_crop(tmp_path: Path) -> None:
    source = Image.new("RGB", (40, 30), "white")
    ImageDraw.Draw(source).line((0, 12, 12, 12), fill="black", width=2)
    path = tmp_path / "raw-source-crop.png"
    source.save(path)
    result = CropQualityGate.inspect(raw_crop_path=path, required_padding={side: 4.0 for side in ("left", "right", "top", "bottom")})
    assert result["status"] == "CROP_REVIEW_REQUIRED"
    assert "EDGE_STRUCTURE_INK_LEFT" in result["reasons"]
    assert result["metrics"]["chemical_label_ocr_tokens_available"] is False


def test_adaptive_controller_expands_only_the_target_touching_left_edge(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="left", initial_bbox=(30.0, 20.0, 70.0, 70.0), allowed=(0.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=4,
    )
    assert result["status"] == "ADAPTIVE_CROP_PASS"
    assert any(item["action"] == "EXPAND_LEFT" for item in result["actions"])
    assert result["final"]["crop_bbox"][0] < 30.0


def test_adaptive_controller_can_expand_left_and_shrink_right_in_one_step(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(40.0, 30.0, 60.0, 50.0))
    result_text = _shape_mask(tmp_path, object_type="RESULT_TEXT_MASK", source_id="result", box=(75.0, 30.0, 84.0, 50.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="both", initial_bbox=(40.0, 20.0, 85.0, 70.0), allowed=(0.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[result_text], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=4,
    )
    assert result["status"] == "ADAPTIVE_CROP_PASS"
    actions = {item["action"] for item in result["actions"]}
    assert {"EXPAND_LEFT", "SHRINK_RIGHT"} <= actions


def test_adaptive_controller_blocks_expansion_when_neighbour_conflicts_with_completeness(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    neighbour = _shape_mask(tmp_path, object_type="NEIGHBOR_STRUCTURE_MASK", source_id="neighbour", box=(30.0, 30.0, 35.0, 50.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="blocked", initial_bbox=(30.0, 20.0, 70.0, 70.0), allowed=(0.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[neighbour], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=4,
    )
    assert result["status"] == "COMPLETENESS_CONTAMINATION_CONFLICT"


def test_adaptive_controller_shrinks_bottom_to_remove_result_text(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    result_text = _shape_mask(tmp_path, object_type="RESULT_TEXT_MASK", source_id="result", box=(30.0, 70.0, 60.0, 78.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="bottom", initial_bbox=(20.0, 20.0, 70.0, 80.0), allowed=(0.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[result_text], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=4,
    )
    assert result["status"] == "ADAPTIVE_CROP_PASS"
    assert any(item["action"] == "SHRINK_BOTTOM" for item in result["actions"])


def test_adaptive_controller_fails_safe_when_layout_boundary_prevents_needed_expansion(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="limit", initial_bbox=(30.0, 20.0, 70.0, 70.0), allowed=(30.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=4,
    )
    assert result["status"] == "SAFE_RECTANGLE_NOT_FOUND"
    assert result["final"]["qc"]["crop_status"] == "CROP_REVIEW_REQUIRED"


def test_adaptive_controller_detects_no_progress_before_any_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    monkeypatch.setattr(refiner_module, "_apply_adaptive_actions", lambda crop_box, actions, allowed: crop_box)
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="no-progress", initial_bbox=(30.0, 20.0, 70.0, 70.0), allowed=(0.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=4,
    )
    assert result["status"] == "ADAPTIVE_CROP_NO_PROGRESS"


def test_adaptive_controller_detects_repeated_bbox_cycle_before_any_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    initial = (30.0, 20.0, 70.0, 70.0)
    alternate = (30.0, 21.0, 70.0, 71.0)

    def alternate_bbox(crop_box: tuple[float, float, float, float], actions: list[dict], allowed: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        del actions, allowed
        return alternate if crop_box == initial else initial

    monkeypatch.setattr(refiner_module, "_apply_adaptive_actions", alternate_bbox)
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="cycle", initial_bbox=initial, allowed=(0.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=4,
    )
    assert result["status"] == "ADAPTIVE_CROP_CYCLE_DETECTED"


def test_target_ink_border_touch_is_not_mislabeled_as_safe_margin_shortfall(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="ink-touch", initial_bbox=(30.0, 20.0, 70.0, 70.0), allowed=(30.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=1,
    )
    reasons = set(result["final"]["qc"]["reasons"])
    assert "TARGET_INK_BORDER_TOUCH" in reasons
    assert "TARGET_SAFE_MARGIN_SHORTFALL" not in reasons


def test_safe_margin_shortfall_is_not_mislabeled_as_structure_truncation(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="shortfall", initial_bbox=(29.0, 29.0, 70.0, 70.0), allowed=(29.0, 29.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=1,
    )
    reasons = set(result["final"]["qc"]["reasons"])
    assert "TARGET_SAFE_MARGIN_SHORTFALL" in reasons
    assert "TARGET_INK_BORDER_TOUCH" not in reasons
    assert "TARGET_STRUCTURE_TRUNCATED" not in reasons


def test_target_structure_truncated_requires_mask_evidence_outside_crop(tmp_path: Path) -> None:
    source = Image.new("RGB", (120, 100), "white")
    target = _shape_mask(tmp_path, object_type="TARGET_STRUCTURE_MASK", source_id="target", box=(30.0, 30.0, 50.0, 50.0))
    result = refine_crop_until_stable(
        source_image=source, source_sha256="source", figure_id="generic", task_id="truncated", initial_bbox=(31.0, 20.0, 70.0, 70.0), allowed=(31.0, 0.0, 120.0, 100.0),
        target_mask=target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "adaptive", max_iterations=1,
    )
    assert "TARGET_STRUCTURE_TRUNCATED" in set(result["final"]["qc"]["reasons"])
    assert result["final"]["qc"]["metrics"]["structure_completeness_status"] == "TARGET_STRUCTURE_TRUNCATED"


def test_source_extent_resolver_uses_only_declared_reversible_parent_transform(tmp_path: Path) -> None:
    figure_path = tmp_path / "figure.png"
    parent_path = tmp_path / "parent.png"
    Image.new("RGB", (40, 30), "white").save(figure_path)
    Image.new("RGB", (120, 90), "white").save(parent_path)
    with Image.open(figure_path) as handle:
        resolver = SourceExtentResolver(
            current_figure_path=figure_path, current_figure_image=handle.copy(),
            task={"source_extents": [{"source_level": "PARENT_PAGE_RASTER", "source_path": str(parent_path), "figure_bbox_in_source": [20, 10, 60, 40]}]},
        )
    extents, records = resolver.resolve(task_id="task", figure_id="figure")
    assert [item.level for item in extents] == ["CURRENT_FIGURE_IMAGE", "PARENT_PAGE_RASTER"]
    parent = extents[1]
    assert parent.figure_to_source_box((0.0, 0.0, 40.0, 30.0)) == (20.0, 10.0, 60.0, 40.0)
    assert parent.source_to_figure_box((20.0, 10.0, 60.0, 40.0)) == (0.0, 0.0, 40.0, 30.0)
    assert any(item.get("status") == "PARENT_PAGE_SOURCE_RECOVERED" for item in records)


def test_source_extent_resolver_rejects_parent_without_coordinate_evidence(tmp_path: Path) -> None:
    figure_path = tmp_path / "figure.png"
    parent_path = tmp_path / "parent.png"
    Image.new("RGB", (40, 30), "white").save(figure_path)
    Image.new("RGB", (120, 90), "white").save(parent_path)
    with Image.open(figure_path) as handle:
        resolver = SourceExtentResolver(
            current_figure_path=figure_path, current_figure_image=handle.copy(),
            task={"source_extents": [{"source_level": "PARENT_PAGE_RASTER", "source_path": str(parent_path)}]},
        )
    extents, records = resolver.resolve(task_id="task", figure_id="figure")
    assert len(extents) == 1
    assert any(item.get("status") == "SOURCE_COORDINATE_TRANSFORM_INVALID" for item in records)


def test_parent_page_real_pixel_recrop_can_restore_margin_without_padding_canvas(tmp_path: Path) -> None:
    figure_path = tmp_path / "figure.png"
    parent_path = tmp_path / "parent.png"
    Image.new("RGB", (40, 30), "white").save(figure_path)
    parent = Image.new("RGB", (120, 90), "white")
    parent.save(parent_path)
    target = _make_mask_record(
        figure_id="figure", figure_size=(40, 30), object_type="TARGET_STRUCTURE_MASK", source_object_id="target",
        figure_box=(3.0, 5.0, 18.0, 20.0), output_dir=tmp_path / "masks", generation_method="TEST", confidence=1.0, review_status="GEOMETRY_CONFIRMED",
    )
    with Image.open(figure_path) as handle:
        resolver = SourceExtentResolver(
            current_figure_path=figure_path, current_figure_image=handle.copy(),
            task={"source_extents": [{"source_level": "PARENT_PAGE_RASTER", "source_path": str(parent_path), "figure_bbox_in_source": [20, 20, 60, 50]}]},
        )
    parent_extent = resolver.resolve(task_id="task", figure_id="figure")[0][1]
    parent_target = _source_mask_pair(record=target[0], figure_mask=target[1], extent=parent_extent, output_dir=tmp_path / "source-masks")
    result = refine_crop_until_stable(
        source_image=parent_extent.image, source_sha256=parent_extent.source_sha256, figure_id="figure", task_id="task",
        initial_bbox=parent_extent.figure_to_source_box((2.0, 4.0, 22.0, 24.0)), allowed=parent_extent.bounds,
        target_mask=parent_target, contamination_masks=[], shape_metrics=None, output_dir=tmp_path / "parent-recrops", max_iterations=3, source_level="PARENT_PAGE_RASTER",
    )
    assert result["status"] == "ADAPTIVE_CROP_PASS"
    assert result["final"]["raw_crop_path"] != str(figure_path)
    assert result["final"]["qc"]["metrics"]["current_source_level"] == "PARENT_PAGE_RASTER"


def test_target_mask_recovery_uses_expanded_real_pixels_and_never_draws_content() -> None:
    source = Image.new("RGB", (120, 100), "white")
    draw = ImageDraw.Draw(source)
    draw.line((31, 40, 38, 40), fill="black", width=2)
    mask, detail = _recover_target_mask(figure_image=source, detector_box=(40.0, 30.0, 80.0, 70.0), exclusion_masks=[])
    assert mask is not None
    assert detail["recovery_status"] == "TARGET_MASK_RECOVERED"
    assert mask.getpixel((34, 40)) > 0


def test_target_mask_recovery_fails_safe_when_no_real_ink_exists() -> None:
    mask, detail = _recover_target_mask(figure_image=Image.new("RGB", (120, 100), "white"), detector_box=(40.0, 30.0, 80.0, 70.0), exclusion_masks=[])
    assert mask is None
    assert detail["shape_status"] == "TARGET_MASK_UNRESOLVED"


def test_unconfigured_diagnostic_ocsr_can_never_release_or_change_crop_status(tmp_path: Path) -> None:
    executor = DiagnosticOcsrExecutor(
        StructureCropRefinerSettings(redetection_results_path=tmp_path / "results.json", figure_labels_path=tmp_path / "labels.json", scope_cards_path=tmp_path / "cards.json", diagnostic_ocsr_enabled=True),
        tmp_path / "diagnostic",
    )
    result = executor.run(task_id="task", crop_path=tmp_path / "missing.png", source_crop_sha256="sha")
    assert result["status"] == "DIAGNOSTIC_OCSR_NOT_CONFIGURED"
    assert result["diagnostic_ocsr_only"] is False
    assert result["release_to_scope"] is result["release_to_graph"] is result["release_to_csv"] is False


def test_controller_recrops_from_declared_parent_page_pixels_before_passing(tmp_path: Path) -> None:
    figure_path = tmp_path / "figure.png"
    parent_path = tmp_path / "parent.png"
    figure = Image.new("RGB", (100, 80), "white")
    draw = ImageDraw.Draw(figure)
    draw.line((2, 25, 25, 25), fill="black", width=3)
    draw.line((25, 25, 30, 20), fill="black", width=3)
    figure.save(figure_path)
    parent = Image.new("RGB", (200, 160), "white")
    parent.paste(figure, (50, 40))
    parent.save(parent_path)
    layout_path = tmp_path / "layout.json"
    labels_path = tmp_path / "labels.json"
    cards_path = tmp_path / "cards.json"
    results_path = tmp_path / "results.json"
    atomic_write_json(layout_path, {"document_id": "doc", "resolver_version": "test", "figures": [{"figure_id": "fig", "layout_type": "SUBSTRATE_SCOPE", "objects": [{"structure_object_id": "object", "bbox": [0.0, 10.0, 35.0, 45.0], "region_role": "INSTANCE", "row_id": "row", "column_id": "column"}], "regions": {}}]})
    atomic_write_json(labels_path, {"document_id": "doc", "figure_layout_path": str(layout_path)})
    atomic_write_json(cards_path, {"document_id": "doc", "cards": [{"scope_card_id": "card", "row_id": "row", "column_id": "column", "card_region": [0.0, 0.0, 100.0, 80.0], "structure_search_band": [0.0, 0.0, 100.0, 60.0]}]})
    atomic_write_json(results_path, {"document_id": "doc", "results": [{"task_id": "task", "scope_card_id": "card", "figure_id": "fig", "source_figure_path": str(figure_path), "source_extents": [{"source_level": "PARENT_PAGE_RASTER", "source_path": str(parent_path), "figure_bbox_in_source": [50.0, 40.0, 150.0, 120.0]}], "candidate_results": [{"detection_bbox": [0.0, 10.0, 35.0, 45.0], "structure_id": "object", "confidence": 0.9}]}]})
    module = StructureCropRefiner(StructureCropRefinerSettings(redetection_results_path=results_path, figure_labels_path=labels_path, scope_cards_path=cards_path, adaptive_max_iterations=4))
    context = SimpleNamespace(run_id="test", artifact_dir=tmp_path / "artifacts")
    result = module.execute(context=context, inputs=None)
    assert result.status.value == "SUCCESS"
    final = refiner_module.load_json(context.artifact_dir / "scope_structure_crop_refinement" / "final_safe_crop.json")["data"]["crops"]
    assert final[0]["current_source_level"] == "PARENT_PAGE_RASTER"
    assert final[0]["crop_qc_status"] == "CROP_QC_PASS"
    assert final[0]["release_to_graph"] is False


def test_mask_evidence_failure_still_delivers_three_raw_source_crops_for_review(tmp_path: Path) -> None:
    """No observed target ink must not suppress auditable screenshot delivery."""

    figure_path = tmp_path / "blank-figure.png"
    Image.new("RGB", (120, 90), "white").save(figure_path)
    layout_path, labels_path = tmp_path / "layout.json", tmp_path / "labels.json"
    cards_path, results_path = tmp_path / "cards.json", tmp_path / "results.json"
    atomic_write_json(layout_path, {"document_id": "doc", "resolver_version": "test", "figures": [{"figure_id": "fig", "layout_type": "SUBSTRATE_SCOPE", "objects": [{"structure_object_id": "object", "bbox": [20.0, 20.0, 70.0, 60.0], "region_role": "INSTANCE", "row_id": "row", "column_id": "column"}], "regions": {}}]})
    atomic_write_json(labels_path, {"document_id": "doc", "figure_layout_path": str(layout_path)})
    atomic_write_json(cards_path, {"document_id": "doc", "cards": [{"scope_card_id": "card", "row_id": "row", "column_id": "column", "card_region": [0.0, 0.0, 120.0, 90.0], "structure_search_band": [0.0, 0.0, 120.0, 70.0]}]})
    atomic_write_json(results_path, {"document_id": "doc", "results": [{"task_id": "task", "scope_card_id": "card", "figure_id": "fig", "page_id": 1, "source_figure_path": str(figure_path), "candidate_results": [{"detection_bbox": [20.0, 20.0, 70.0, 60.0], "structure_id": "object", "confidence": 0.9}]}]})
    context = SimpleNamespace(run_id="test", artifact_dir=tmp_path / "artifacts")
    result = StructureCropRefiner(StructureCropRefinerSettings(redetection_results_path=results_path, figure_labels_path=labels_path, scope_cards_path=cards_path, adaptive_max_iterations=2)).execute(context=context, inputs=None)
    assert result.status.value == "REVIEW_REQUIRED"
    selected = refiner_module.load_json(context.artifact_dir / "scope_structure_crop_refinement" / "selected_structure_crops.json")["data"]["selected_crops"][0]
    assert Path(selected["tight_crop"]["path"]).is_file()
    assert Path(selected["structure_crop"]["path"]).is_file()
    assert Path(selected["context_crop"]["path"]).is_file()
    assert selected["structure_crop"]["eligible_for_ocsr"] is False
    assert selected["ready_for_structure_extraction"] is False
    assert selected["release_to_scope"] is selected["release_to_graph"] is selected["release_to_csv"] is False
