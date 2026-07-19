"""Contracts for bounded real-detector Scope re-detection components."""

from __future__ import annotations

import sys
from pathlib import Path

from chem_workflow.modules.figure_label_resolver.scope_redetection_runner import (
    _candidate_qc,
    _geometry_reference,
    _geometry_preflight,
    _rebuild_card_region,
    _robust_stats,
    _validate_local_detection,
)
from chem_workflow.modules.figure_label_resolver.structure_detector_adapter import JsonlPersistentLocalStructureDetector


def test_persistent_structure_detector_reuses_one_utf8_worker() -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "persistent_structure_detector_fixture.py"
    detector = JsonlPersistentLocalStructureDetector((sys.executable, "-X", "utf8", str(fixture)), timeout_seconds=10)
    try:
        first = detector.detect({"request_id": "request-α", "image_path": "input-a.png", "image_sha256": "a" * 64})
        second = detector.detect({"request_id": "request-β", "image_path": "input-b.png", "image_sha256": "b" * 64})
        assert first.status == second.status == "CANDIDATES_AVAILABLE"
        assert first.structure_regions[0]["bbox"] == [2, 3, 17, 19]
        assert second.inference_seconds == 0.01
        assert detector.preflight() == {
            "selected_backend": "persistent_local_worker", "endpoint_status": "NOT_APPLICABLE",
            "command": [sys.executable, "-X", "utf8", str(fixture)], "detector_version": "fixture-real-protocol-v1",
            "model_load_seconds": 0.25, "worker_start_count": 1, "worker_reuse_count": 1,
            "worker_restart_count": 0, "mock_invocation_count": 0,
        }
    finally:
        detector.close()


def test_component_crop_qc_rejects_edge_text_and_multiple_candidates() -> None:
    accepted = _candidate_qc(
        figure_bbox=(20, 20, 70, 70), card_region=(0, 0, 100, 100), task_regions=[(20, 20, 70, 70)],
        result_line=None, context_regions=[],
    )
    assert accepted["component_crop_qc_pass"] is True
    rejected = _candidate_qc(
        figure_bbox=(0, 20, 70, 70), card_region=(0, 0, 100, 100), task_regions=[(0, 20, 70, 70), (75, 20, 95, 70)],
        result_line=(0, 20, 8, 30), context_regions=[],
    )
    assert rejected["component_crop_qc_pass"] is False
    assert {"BORDER_TOUCH_LEFT", "TRUNCATION_RISK", "RESULT_LINE_CONTAMINATION", "MULTIPLE_STRUCTURE_OBJECTS"} <= set(rejected["reasons"])


def _reference() -> dict[str, object]:
    return {
        "card_width": _robust_stats([380.0, 400.0, 420.0]),
        "card_height": _robust_stats([350.0, 375.0, 400.0]),
        "structure_width": _robust_stats([200.0, 220.0, 240.0]),
        "structure_height": _robust_stats([180.0, 200.0, 220.0]),
        "card_aspect_ratio": _robust_stats([1.0, 1.0667, 1.1429]),
        "result_offset_x": 0.0,
        "result_offset_y": 160.0,
    }


def test_geometry_reference_ignores_degenerate_card_regions() -> None:
    """Malformed historical card cells must not calibrate rebuild dimensions.

    Census output may contain positive-area slivers (for example a one-pixel
    width caused by intersecting baselines).  Independent INSTANCE structure
    boxes are the only usable calibration evidence in that case.  This keeps a
    stale region artifact from making every rebuild appear too narrow.
    """

    layout = {
        "objects": [
            {"structure_object_id": "s1", "bbox": [10, 10, 210, 210], "row_id": "r1", "region_role": "INSTANCE"},
            {"structure_object_id": "s2", "bbox": [230, 10, 430, 210], "row_id": "r1", "region_role": "INSTANCE"},
            {"structure_object_id": "s3", "bbox": [10, 240, 210, 440], "row_id": "r2", "region_role": "INSTANCE"},
        ]
    }
    degenerate = [
        {"card_region": [100, 100, 101, 300], "mapping_status": "INSTANCE_CONFIRMED"},
        {"card_region": [200, 200, 260, 201], "mapping_status": "INSTANCE_CONFIRMED"},
    ]
    regions = [
        {"bbox": [100, 100, 101, 300]},
        {"bbox": [200, 200, 260, 201]},
    ]
    reference = _geometry_reference(layout=layout, source_cards=degenerate, regions=regions)
    assert reference["card_width"]["median"] == reference["structure_width"]["median"] == 200.0
    assert reference["card_height"]["median"] == reference["structure_height"]["median"] == 200.0


def test_card_region_geometry_preflight_detects_collapsed_dimensions() -> None:
    reference = _reference()
    normal, _ = _geometry_preflight(
        region=(0.0, 0.0, 400.0, 380.0), result_line=(50.0, 320.0, 350.0, 350.0),
        structure_search_band=(0.0, 20.0, 400.0, 320.0), reference=reference, neighbour_regions=[],
    )
    narrow_vertical, _ = _geometry_preflight(
        region=(0.0, 0.0, 27.0, 380.0), result_line=(0.0, 320.0, 27.0, 350.0),
        structure_search_band=(0.0, 20.0, 27.0, 320.0), reference=reference, neighbour_regions=[],
    )
    narrow_horizontal, _ = _geometry_preflight(
        region=(0.0, 0.0, 400.0, 47.0), result_line=(50.0, 20.0, 350.0, 45.0),
        structure_search_band=(0.0, 0.0, 400.0, 20.0), reference=reference, neighbour_regions=[],
    )
    assert normal == "CARD_REGION_GEOMETRY_VALID"
    assert narrow_vertical == "CARD_REGION_WIDTH_COLLAPSE"
    assert narrow_horizontal == "CARD_REGION_HEIGHT_COLLAPSE"


def test_rebuild_restores_layout_cell_not_result_line_strip() -> None:
    layout = {
        "objects": [
            {"structure_object_id": "a", "bbox": [20, 100, 220, 300], "row_id": "r1", "column_id": "c1", "region_role": "INSTANCE"},
            {"structure_object_id": "b", "bbox": [400, 100, 600, 300], "row_id": "r1", "column_id": "c2", "region_role": "INSTANCE"},
            {"structure_object_id": "c", "bbox": [20, 500, 220, 700], "row_id": "r2", "column_id": "c1", "region_role": "INSTANCE"},
            {"structure_object_id": "d", "bbox": [400, 500, 600, 700], "row_id": "r2", "column_id": "c2", "region_role": "INSTANCE"},
        ],
    }
    region, band, strategy, attempts = _rebuild_card_region(
        original=(200.0, 300.0, 227.0, 767.0),
        source_card={"result_line_region": [30.0, 740.0, 210.0, 770.0], "row_id": None, "column_id": None, "result_line_id": "line"},
        source_line=None, layout=layout, figure_size=(640, 800), reference=_reference(), exclusion_regions=[],
    )
    assert strategy == "LAYOUT_CELL_REBUILD"
    assert region is not None and band is not None
    assert region[2] - region[0] > 200.0
    assert band[3] <= 740.0
    assert attempts[0]["geometry_status"] == "CARD_REGION_GEOMETRY_VALID"


def test_detector_box_validation_keeps_invalid_geometry_out_of_formal_candidates() -> None:
    out_of_bounds, raw_box, clipped = _validate_local_detection([-2, 1, 40, 20], input_width=32, input_height=24)
    invalid, _, _ = _validate_local_detection([4, 8, 2, 10], input_width=32, input_height=24)
    valid, accepted, _ = _validate_local_detection([0, 1, 31, 23], input_width=32, input_height=24)
    assert out_of_bounds == "DETECTION_BBOX_OUT_OF_BOUNDS"
    assert raw_box == (-2.0, 1.0, 40.0, 20.0)
    assert clipped == [0.0, 1.0, 32.0, 20.0]
    assert invalid == "DETECTION_BBOX_GEOMETRY_INVALID"
    assert valid is None and accepted == (0.0, 1.0, 31.0, 23.0)


def test_component_crop_qc_reports_each_border() -> None:
    rejected = _candidate_qc(
        figure_bbox=(0, 0, 100, 100), card_region=(0, 0, 100, 100), task_regions=[(0, 0, 100, 100)],
        result_line=None, context_regions=[],
    )
    assert {"BORDER_TOUCH_TOP", "BORDER_TOUCH_BOTTOM", "BORDER_TOUCH_LEFT", "BORDER_TOUCH_RIGHT", "TRUNCATION_RISK"} <= set(rejected["reasons"])
