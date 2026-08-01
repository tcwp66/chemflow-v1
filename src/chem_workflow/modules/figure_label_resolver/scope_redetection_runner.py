"""Bounded re-execution of existing Scope-card structure-redetection tasks.

This is deliberately an external, non-production-pipeline component.  It reads
already-issued ``structure_redetection_tasks`` and may invoke a real detector
only inside each recorded card region.  It does not re-run OCR/Census, create a
production segment, or set any Scope/Graph/CSV release bit.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math
from pathlib import Path
import statistics
from typing import Any

from PIL import Image

from chem_workflow import __version__ as CHEM_WORKFLOW_VERSION
from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.figure_label_resolver.general import bbox, intersects, iou
from chem_workflow.modules.figure_label_resolver.scope_record_assembler import ScopeRecordAssembler
from chem_workflow.modules.figure_label_resolver.structure_detector_adapter import StructureDetectorAdapter
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.figure_labels import (
    LABEL_REVIEW_QUEUE_SCHEMA,
    SCOPE_CARDS_SCHEMA,
    CARD_REGION_GEOMETRY_REPORT_SCHEMA,
    CARD_REGION_REBUILDS_SCHEMA,
    SCOPE_RESOLUTION_REPORT_SCHEMA,
    STRUCTURE_REDETECTION_CROP_QC_SCHEMA,
    STRUCTURE_LABEL_MAPPING_SCHEMA,
    STRUCTURE_REDETECTION_RESULTS_SCHEMA,
    STRUCTURE_REDETECTION_TASKS_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus


RUNNER_VERSION = "scope-redetection-runner-1.1.0"


@dataclass(frozen=True)
class ScopeRedetectionSettings:
    figure_labels_path: Path
    tasks_path: Path
    scope_cards_path: Path
    card_regions_path: Path
    detector_timeout_seconds: int = 180
    binding_min_score: float = 0.42
    binding_min_margin: float = 0.10


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    data = value.get("data", value) if isinstance(value, dict) else None
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not contain an artifact data object.")
    return data


def _box(value: object) -> tuple[float, float, float, float] | None:
    return bbox(value)


def _crop(image: Image.Image, raw_box: tuple[float, float, float, float], target: Path) -> tuple[tuple[int, int, int, int], str]:
    x0, y0 = max(0, int(raw_box[0])), max(0, int(raw_box[1]))
    x1, y1 = min(image.width, int(raw_box[2] + 0.999)), min(image.height, int(raw_box[3] + 0.999))
    if x1 <= x0 or y1 <= y0:
        raise ValueError("EMPTY_CARD_REGION")
    target.parent.mkdir(parents=True, exist_ok=True)
    image.crop((x0, y0, x1, y1)).save(target, format="PNG", optimize=False)
    return (x0, y0, x1, y1), sha256_file(target)


def _dimensions(value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    width, height = value[2] - value[0], value[3] - value[1]
    return width, height, width * height, width / height if height > 0 else math.inf


def _quantile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower, upper = int(math.floor(position)), int(math.ceil(position))
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _robust_stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"median": None, "q10": None, "q25": None, "q75": None, "q90": None, "mad": None}
    median = float(statistics.median(values))
    return {
        "median": median, "q10": _quantile(values, 0.10), "q25": _quantile(values, 0.25),
        "q75": _quantile(values, 0.75), "q90": _quantile(values, 0.90),
        "mad": float(statistics.median([abs(value - median) for value in values])),
    }


def _layout_instance_objects(layout: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        dict(item) for item in layout.get("objects", [])
        if isinstance(item, dict) and item.get("region_role") == "INSTANCE" and _box(item.get("bbox")) is not None
    ]


def _geometry_reference(*, layout: dict[str, Any], source_cards: list[dict[str, Any]], regions: list[dict[str, Any]]) -> dict[str, Any]:
    """Derive Figure-specific card and structure size distributions.

    No image-size constants are used.  The reference is deliberately based on
    independently detected structures and confirmed card cells rather than
    the potentially malformed regions being repaired.
    """

    structures = _layout_instance_objects(layout)
    structure_boxes = [box for item in structures if (box := _box(item.get("bbox"))) is not None]
    confirmed_boxes = [
        box for card in source_cards if card.get("mapping_status") == "INSTANCE_CONFIRMED"
        if (box := _box(card.get("card_region"))) is not None
    ]
    region_boxes = [box for item in regions if (box := _box(item.get("bbox"))) is not None]
    structure_widths = [_dimensions(box)[0] for box in structure_boxes]
    structure_heights = [_dimensions(box)[1] for box in structure_boxes]
    structure_width_stats, structure_height_stats = _robust_stats(structure_widths), _robust_stats(structure_heights)
    # Legacy regions can themselves be the defect under investigation.  A
    # region smaller than a lower-quartile independently detected structure
    # cannot calibrate a complete-card size distribution.
    valid_card_boxes = [
        box for box in confirmed_boxes
        if (structure_width_stats.get("q25") is None or _dimensions(box)[0] >= structure_width_stats["q25"])
        and (structure_height_stats.get("q25") is None or _dimensions(box)[1] >= structure_height_stats["q25"])
    ]
    if not valid_card_boxes:
        valid_card_boxes = [
            box for box in region_boxes
            if (structure_width_stats.get("q25") is None or _dimensions(box)[0] >= structure_width_stats["q25"])
            and (structure_height_stats.get("q25") is None or _dimensions(box)[1] >= structure_height_stats["q25"])
        ]
    if not valid_card_boxes:
        # Structure boxes remain independent geometry evidence and are safer
        # than a known-degenerate historical card region.
        valid_card_boxes = list(structure_boxes)
    card_widths = [_dimensions(box)[0] for box in valid_card_boxes]
    card_heights = [_dimensions(box)[1] for box in valid_card_boxes]
    row_widths: dict[str, list[float]] = defaultdict(list)
    row_heights: dict[str, list[float]] = defaultdict(list)
    for item in structures:
        item_box = _box(item.get("bbox"))
        if item_box is not None and item.get("row_id") is not None:
            row_widths[str(item["row_id"])].append(_dimensions(item_box)[0])
            row_heights[str(item["row_id"])].append(_dimensions(item_box)[1])
    return {
        "structure_width": structure_width_stats, "structure_height": structure_height_stats,
        "card_width": _robust_stats(card_widths), "card_height": _robust_stats(card_heights),
        "card_aspect_ratio": _robust_stats([_dimensions(box)[3] for box in valid_card_boxes if _dimensions(box)[1] > 0]),
        "row_structure_width": {key: _robust_stats(values) for key, values in row_widths.items()},
        "row_structure_height": {key: _robust_stats(values) for key, values in row_heights.items()},
    }


def _geometry_preflight(
    *,
    region: tuple[float, float, float, float],
    result_line: tuple[float, float, float, float] | None,
    structure_search_band: tuple[float, float, float, float] | None,
    reference: dict[str, Any],
    neighbour_regions: list[tuple[float, float, float, float]],
    row_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Classify whether a card can possibly contain a whole structure.

    The robust bounds use only current-Figure medians, quantiles and MAD.  A
    detector is intentionally never called for an invalid cell.
    """

    width, height, area, aspect = _dimensions(region)
    card_width = reference["card_width"]
    card_height = reference["card_height"]
    structure_width = reference["structure_width"]
    structure_height = reference["structure_height"]
    row_width_stats = reference.get("row_structure_width", {}).get(row_id, {}) if row_id is not None else {}
    row_height_stats = reference.get("row_structure_height", {}).get(row_id, {}) if row_id is not None else {}
    # A cell need not have exactly the median card size, but it must be large
    # enough to physically contain an independently observed structure.  Card
    # dimensions remain audit metrics and robust-outlier inputs, not a fixed
    # crop-size policy.
    min_width = structure_width.get("q25")
    min_height = structure_height.get("q25")
    overlap_boxes = [box for box in neighbour_regions if box != region and iou(region, box) > 0.0]
    band_inside = structure_search_band is not None and region[0] <= structure_search_band[0] <= structure_search_band[2] <= region[2] and region[1] <= structure_search_band[1] <= structure_search_band[3] <= region[3]
    line_relative_position = None
    if result_line is not None and width > 0 and height > 0:
        lx, ly = ((result_line[0] + result_line[2]) / 2.0, (result_line[1] + result_line[3]) / 2.0)
        line_relative_position = {"x": (lx - region[0]) / width, "y": (ly - region[1]) / height}
    aspect_mad = reference["card_aspect_ratio"].get("mad")
    aspect_reference = reference["card_aspect_ratio"].get("median")
    aspect_outlier = False
    if aspect_reference is not None and aspect_mad is not None and aspect_mad > 0:
        aspect_outlier = abs(aspect - aspect_reference) > 3.5 * aspect_mad
    elif aspect_reference is not None and aspect_reference > 0:
        # A ratio of zero/infinity is a geometric invalidity even when every
        # current reference cell happens to have identical aspect.
        aspect_outlier = not math.isfinite(aspect) or aspect <= 0
    status = "CARD_REGION_GEOMETRY_VALID"
    if width <= 0 or height <= 0 or area <= 0:
        status = "CARD_REGION_GEOMETRY_INVALID"
    elif min_width is not None and width < min_width:
        status = "CARD_REGION_WIDTH_COLLAPSE"
    elif min_height is not None and height < min_height:
        status = "CARD_REGION_HEIGHT_COLLAPSE"
    elif aspect_outlier:
        status = "CARD_REGION_ASPECT_RATIO_INVALID"
    elif not band_inside:
        status = "CARD_REGION_TOO_TIGHT"
    elif overlap_boxes:
        status = "CARD_REGION_OVERLAP_CONFLICT"
    metrics = {
        "width": width, "height": height, "area": area, "aspect_ratio": aspect,
        "median_card_width": card_width.get("median"), "median_card_height": card_height.get("median"),
        "median_structure_width": structure_width.get("median"), "median_structure_height": structure_height.get("median"),
        "card_width_stats": card_width, "card_height_stats": card_height,
        "structure_width_stats": structure_width, "structure_height_stats": structure_height,
        "row_id": row_id, "row_structure_width_stats": row_width_stats, "row_structure_height_stats": row_height_stats,
        "width_vs_figure_median_card": width / card_width["median"] if card_width.get("median") else None,
        "height_vs_figure_median_card": height / card_height["median"] if card_height.get("median") else None,
        "width_vs_row_median_structure": width / row_width_stats["median"] if row_width_stats.get("median") else None,
        "height_vs_row_median_structure": height / row_height_stats["median"] if row_height_stats.get("median") else None,
        "minimum_expected_width": min_width, "minimum_expected_height": min_height,
        "structure_search_band": list(structure_search_band) if structure_search_band is not None else None,
        "structure_search_band_contained": band_inside,
        "result_line_relative_position": line_relative_position,
        "overlap_region_count": len(overlap_boxes), "overlap_regions": [list(box) for box in overlap_boxes],
    }
    return status, metrics


def _row_column_centres(layout: dict[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
    structures = _layout_instance_objects(layout)
    rows: dict[str, list[float]] = defaultdict(list)
    columns: dict[str, list[float]] = defaultdict(list)
    for item in structures:
        box = _box(item.get("bbox"))
        if box is None:
            continue
        if item.get("row_id") is not None:
            rows[str(item["row_id"])].append((box[1] + box[3]) / 2.0)
        if item.get("column_id") is not None:
            columns[str(item["column_id"])].append((box[0] + box[2]) / 2.0)
    return ({key: float(statistics.median(values)) for key, values in rows.items()}, {key: float(statistics.median(values)) for key, values in columns.items()})


def _infer_layout_cell(*, source_card: dict[str, Any], line_box: tuple[float, float, float, float], layout: dict[str, Any], reference: dict[str, Any]) -> tuple[str | None, str | None]:
    """Infer a layout cell from Figure geometry, never from an identifier."""

    row_centres, column_centres = _row_column_centres(layout)
    lx, ly = (line_box[0] + line_box[2]) / 2.0, (line_box[1] + line_box[3]) / 2.0
    expected_x = lx - float(reference.get("result_offset_x") or 0.0)
    expected_y = ly - float(reference.get("result_offset_y") or 0.0)
    row_id = str(source_card["row_id"]) if source_card.get("row_id") is not None else min(row_centres, key=lambda key: abs(row_centres[key] - expected_y), default=None)
    column_id = str(source_card["column_id"]) if source_card.get("column_id") is not None else min(column_centres, key=lambda key: abs(column_centres[key] - expected_x), default=None)
    return row_id, column_id


def _rebuild_card_region(
    *,
    original: tuple[float, float, float, float],
    source_card: dict[str, Any],
    source_line: dict[str, Any] | None,
    layout: dict[str, Any],
    figure_size: tuple[int, int],
    reference: dict[str, Any],
    exclusion_regions: list[tuple[float, float, float, float]],
) -> tuple[tuple[float, float, float, float] | None, tuple[float, float, float, float] | None, str, list[dict[str, Any]]]:
    """Rebuild a missing-card layout cell from current Figure geometry.

    The strategies are ordered from the most local layout evidence to the
    Figure-bounded fallback.  Every attempt is retained for audit; no text
    label is ever converted into a fabricated molecular bbox.
    """

    line_box = _box(source_card.get("result_line_region")) or (_box(source_line.get("bbox")) if source_line else None)
    if line_box is None:
        return None, None, "CARD_REGION_REBUILD_FAILED", []
    structures = _layout_instance_objects(layout)
    if not structures:
        return None, None, "CARD_REGION_REBUILD_FAILED", []
    figure_width, figure_height = float(figure_size[0]), float(figure_size[1])
    row_centres, column_centres = _row_column_centres(layout)
    median_width = reference["structure_width"].get("median") or max(1.0, line_box[2] - line_box[0])
    median_height = reference["structure_height"].get("median") or max(1.0, line_box[3] - line_box[1])
    # Learn the result-line offset from independently bound cards.  If none
    # exist, use the local Figure scale represented by existing structures.
    # Bound cards retain structure and line evidence; filtering is local to
    # this figure, therefore not a paper-specific layout assumption.
    # (source_card alone cannot provide the population, so the caller injects
    # a precomputed median in the reference if it has one.)
    offset_y = reference.get("result_offset_y") or median_height / 2.0
    offset_x = reference.get("result_offset_x") or 0.0
    lx, ly = (line_box[0] + line_box[2]) / 2.0, (line_box[1] + line_box[3]) / 2.0
    expected_centre = (lx - offset_x, ly - offset_y)
    row_id, column_id = _infer_layout_cell(source_card=source_card, line_box=line_box, layout=layout, reference=reference)
    row_centre = row_centres.get(row_id, expected_centre[1])
    column_centre = column_centres.get(column_id, expected_centre[0])
    sorted_columns = sorted(column_centres.values())
    sorted_rows = sorted(row_centres.values())

    def mid_bounds(values: list[float], value: float, lower: float, upper: float) -> tuple[float, float]:
        left = [item for item in values if item < value]
        right = [item for item in values if item > value]
        return (lower if not left else (max(left) + value) / 2.0, upper if not right else (min(right) + value) / 2.0)

    left, right = mid_bounds(sorted_columns, column_centre, 0.0, figure_width)
    top_cell, bottom_cell = mid_bounds(sorted_rows, row_centre, 0.0, figure_height)
    # Preserve the complete band above/below the observed result line, chosen
    # from the dynamically learned dominant direction of the current card.
    direction = "BELOW" if offset_y >= 0 else "ABOVE"
    if direction == "BELOW":
        search_bottom = min(figure_height, line_box[1])
        search_top = max(top_cell, min(row_centre - median_height / 2.0, search_bottom - median_height))
        candidate = (left, search_top, right, max(search_bottom, line_box[3]))
        band = (left, search_top, right, search_bottom)
    else:
        search_top = max(0.0, line_box[3])
        search_bottom = min(bottom_cell, max(row_centre + median_height / 2.0, search_top + median_height))
        candidate = (left, min(line_box[1], search_top), right, search_bottom)
        band = (left, search_top, right, search_bottom)
    attempts: list[dict[str, Any]] = []
    strategies = ["LAYOUT_CELL_REBUILD", "STRUCTURE_SIZE_CALIBRATED_REBUILD", "ROW_BOUNDED_REBUILD", "FIGURE_BOUNDED_REBUILD"]
    candidates = [
        (candidate, band),
        ((max(0.0, column_centre - median_width / 2.0), max(0.0, line_box[1] - median_height), min(figure_width, column_centre + median_width / 2.0), max(line_box[3], line_box[1])), (max(0.0, column_centre - median_width / 2.0), max(0.0, line_box[1] - median_height), min(figure_width, column_centre + median_width / 2.0), line_box[1])),
        ((left, top_cell, right, max(line_box[3], line_box[1])), (left, top_cell, right, line_box[1])),
        ((max(0.0, left), max(0.0, line_box[1] - median_height), min(figure_width, right), min(figure_height, max(line_box[3], line_box[1]))), (max(0.0, left), max(0.0, line_box[1] - median_height), min(figure_width, right), line_box[1])),
    ]
    for strategy, (candidate_box, candidate_band) in zip(strategies, candidates, strict=True):
        candidate_box = (max(0.0, candidate_box[0]), max(0.0, candidate_box[1]), min(figure_width, candidate_box[2]), min(figure_height, candidate_box[3]))
        candidate_band = (max(0.0, candidate_band[0]), max(0.0, candidate_band[1]), min(figure_width, candidate_band[2]), min(figure_height, candidate_band[3]))
        geometry_status, metrics = _geometry_preflight(region=candidate_box, result_line=line_box, structure_search_band=candidate_band, reference=reference, neighbour_regions=exclusion_regions, row_id=row_id)
        attempts.append({"rebuild_strategy": strategy, "rebuilt_bbox": list(candidate_box), "structure_search_band": list(candidate_band), "geometry_status": geometry_status, "geometry_metrics": metrics})
        if geometry_status == "CARD_REGION_GEOMETRY_VALID":
            return candidate_box, candidate_band, strategy, attempts
    return None, None, "CARD_REGION_REBUILD_FAILED", attempts


def _validate_local_detection(
    raw_bbox: object,
    *,
    input_width: int,
    input_height: int,
) -> tuple[str | None, tuple[float, float, float, float] | None, list[float] | None]:
    """Validate detector geometry without silently clipping a formal box."""

    local = _box(raw_bbox)
    if local is None:
        return "DETECTION_BBOX_GEOMETRY_INVALID", None, None
    clipped = [
        max(0.0, min(float(input_width), local[0])), max(0.0, min(float(input_height), local[1])),
        max(0.0, min(float(input_width), local[2])), max(0.0, min(float(input_height), local[3])),
    ]
    if local[0] < 0 or local[1] < 0 or local[2] > input_width or local[3] > input_height:
        return "DETECTION_BBOX_OUT_OF_BOUNDS", local, clipped
    return None, local, clipped


def _candidate_qc(
    *,
    figure_bbox: tuple[float, float, float, float],
    card_region: tuple[float, float, float, float],
    task_regions: list[tuple[float, float, float, float]],
    result_line: tuple[float, float, float, float] | None,
    context_regions: list[tuple[float, float, float, float]],
) -> dict[str, Any]:
    """Apply the existing crop-QC safety dimensions to detector geometry.

    This is a component-level pre-QC because a redetection has no production
    segmentation masks yet.  It never substitutes for the production
    ``CropQualityGate`` and therefore cannot release the candidate to OCSR.
    """

    edge_reasons = []
    if figure_bbox[1] <= card_region[1]:
        edge_reasons.append("BORDER_TOUCH_TOP")
    if figure_bbox[3] >= card_region[3]:
        edge_reasons.append("BORDER_TOUCH_BOTTOM")
    if figure_bbox[0] <= card_region[0]:
        edge_reasons.append("BORDER_TOUCH_LEFT")
    if figure_bbox[2] >= card_region[2]:
        edge_reasons.append("BORDER_TOUCH_RIGHT")
    edge_touch = bool(edge_reasons)
    result_contamination = result_line is not None and intersects(figure_bbox, result_line)
    context_contamination = [list(item) for item in context_regions if intersects(figure_bbox, item)]
    multiple = len(task_regions) > 1
    reasons: list[str] = []
    if edge_touch:
        reasons.extend([*edge_reasons, "TRUNCATION_RISK"])
    if result_contamination:
        reasons.append("RESULT_LINE_CONTAMINATION")
    if context_contamination:
        reasons.append("ARROW_OR_CONDITION_OR_CAPTION_CONTAMINATION")
    if multiple:
        reasons.append("MULTIPLE_STRUCTURE_OBJECTS")
    return {
        "structure_complete": not edge_touch,
        "border_touch": edge_touch,
        "neighbor_contamination": multiple,
        "result_line_contamination": result_contamination,
        "context_contamination_bboxes": context_contamination,
        "multiple_structure_objects": multiple,
        "reasons": reasons,
        "production_crop_qc_status": "PENDING_FORMAL_PIPELINE",
        "component_crop_qc_pass": not reasons,
    }


class ScopeRedetectionRunner(BaseModule):
    """Execute existing bounded detector tasks and recompute non-releasing cards."""

    stage_id = "scope_structure_redetection"
    schema_name = "chem_workflow.scope_resolution_report"
    output_schema = SCOPE_RESOLUTION_REPORT_SCHEMA
    public_artifact_filename = "scope_redetection_run.json"
    producer_version = RUNNER_VERSION

    def __init__(self, settings: ScopeRedetectionSettings, detector: StructureDetectorAdapter) -> None:
        self.settings = settings
        self.detector = detector
        self.assembler = ScopeRecordAssembler()

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "resolver_version": RUNNER_VERSION,
            "detected_text_line_count": 0, "valid_instance_line_count": 0,
            "duplicate_line_count": 0, "rejected_non_instance_count": 0,
            "confirmed_card_count": 0, "structure_missing_count": 0,
            "unresolved_result_line_count": 0, "conflict_count": 0,
            "detector_backend": self.detector.preflight(), "false_release_count": 0,
        }

    @staticmethod
    def _write(*, path: Path, schema_name: str, schema: dict[str, Any], run_id: str, status: ModuleStatus, data: dict[str, Any], input_fingerprints: dict[str, str], model_weight_sha256: dict[str, str | None], provenance: list[dict[str, Any]], issues: list[dict[str, Any]], metrics: dict[str, Any]) -> None:
        artifact = make_artifact(
            schema_name=schema_name, run_id=run_id, stage_id="scope_structure_redetection", status=status,
            data=data, producer_module="scope_structure_redetection", producer_version=RUNNER_VERSION,
            input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256,
            provenance=provenance, issues=issues, metrics=metrics,
        )
        validate_artifact(artifact, schema)
        atomic_write_json(path, artifact)

    def execute(self, context, inputs) -> ModuleExecution:
        del inputs
        settings = self.settings
        figures_data = _data(settings.figure_labels_path)
        tasks_data, source_cards_data, card_regions_data = _data(settings.tasks_path), _data(settings.scope_cards_path), _data(settings.card_regions_path)
        layout_data = _data(Path(str(figures_data["figure_layout_path"])))
        lines_data = _data(Path(str(figures_data["figure_text_lines_path"])))
        tokens_data = _data(Path(str(figures_data["result_line_tokens_path"])))
        document_id = str(figures_data["document_id"])
        if any(str(item.get("document_id")) != document_id for item in (tasks_data, source_cards_data, card_regions_data)):
            raise ValueError("Redetection task, card, region and FigureLabel artifacts must share document_id.")
        source_cards = [dict(item) for item in source_cards_data.get("cards", []) if isinstance(item, dict)]
        cards_by_line = {str(card["result_line_id"]): card for card in source_cards}
        regions_by_id = {str(item["card_region_id"]): dict(item) for item in card_regions_data.get("regions", []) if isinstance(item, dict) and isinstance(item.get("card_region_id"), str)}
        tasks = [dict(item) for item in tasks_data.get("tasks", []) if isinstance(item, dict)]
        layouts = {str(item["figure_id"]): dict(item) for item in layout_data.get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)}
        lines_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        lines_by_id: dict[str, dict[str, Any]] = {}
        for item in lines_data.get("lines", []):
            if isinstance(item, dict):
                row = dict(item)
                lines_by_figure[str(row.get("figure_id"))].append(row)
                lines_by_id[str(row.get("line_id"))] = row
        tokens_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in tokens_data.get("tokens", []):
            if isinstance(item, dict):
                tokens_by_figure[str(item.get("figure_id"))].append(dict(item))

        stage_dir = context.artifact_dir / self.stage_id
        preflight_before = self.detector.preflight()
        task_results: list[dict[str, Any]] = []
        accepted_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        qc_by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        geometry_reports: list[dict[str, Any]] = []
        rebuild_records: list[dict[str, Any]] = []
        crop_qc_records: list[dict[str, Any]] = []
        final_regions_by_line: dict[str, dict[str, Any]] = {}
        geometry_reference_by_figure: dict[str, dict[str, Any]] = {}
        for figure_id, figure_layout in layouts.items():
            figure_cards = [item for item in source_cards if str(item.get("figure_id")) == figure_id]
            figure_regions = [item for item in regions_by_id.values() if str(item.get("figure_id")) == figure_id]
            reference = _geometry_reference(layout=figure_layout, source_cards=figure_cards, regions=figure_regions)
            offsets_x: list[float] = []
            offsets_y: list[float] = []
            for card in figure_cards:
                structure_box, line_box = _box(card.get("structure_region")), _box(card.get("result_line_region"))
                if structure_box is not None and line_box is not None:
                    offsets_x.append((line_box[0] + line_box[2] - structure_box[0] - structure_box[2]) / 2.0)
                    offsets_y.append((line_box[1] + line_box[3] - structure_box[1] - structure_box[3]) / 2.0)
            reference["result_offset_x"] = float(statistics.median(offsets_x)) if offsets_x else 0.0
            reference["result_offset_y"] = float(statistics.median(offsets_y)) if offsets_y else (reference["structure_height"].get("median") or 0.0) / 2.0
            geometry_reference_by_figure[figure_id] = reference

        for task in tasks:
            task_id, figure_id = str(task.get("task_id") or ""), str(task.get("figure_id") or "")
            source_card = cards_by_line.get(str(task.get("result_line_id") or ""))
            source_line = lines_by_id.get(str(task.get("result_line_id") or ""))
            region = regions_by_id.get(str(task.get("card_region_id") or ""))
            if source_card is not None:
                task["scope_card_id"] = source_card["scope_card_id"]
            base = {
                **task, "scope_card_id": source_card.get("scope_card_id") if source_card is not None else None,
                "page_id": source_line.get("page_number") if source_line is not None else None,
                "original_card_region": list(region.get("bbox")) if region is not None and _box(region.get("bbox")) is not None else None,
                "final_card_region": None, "geometry_status": "CARD_REGION_GEOMETRY_INVALID", "geometry_metrics": {},
                "rebuild_strategy": None, "detector_invoked": False, "raw_detection_count": 0, "raw_detections": [],
                "detection_status": None, "crop_qc_status": None, "crop_qc_reasons": [],
                "candidate_results": [], "release_to_scope": False, "release_to_graph": False, "release_to_csv": False,
            }
            if not task_id or source_card is None or region is None:
                task_results.append({**base, "status": "CARD_REGION_REBUILD_FAILED", "detection_status": "TASK_PROVENANCE_MISSING", "reason": "TASK_CARD_OR_REGION_PROVENANCE_MISSING"})
                continue
            original_card_region = _box(region.get("bbox"))
            source_path = Path(str(task.get("source_figure_path") or ""))
            if original_card_region is None or not source_path.is_file():
                task_results.append({**base, "status": "CARD_REGION_REBUILD_FAILED", "detection_status": "CARD_REGION_OR_SOURCE_IMAGE_MISSING", "reason": "CARD_REGION_OR_SOURCE_IMAGE_MISSING"})
                continue
            with Image.open(source_path) as source:
                figure_image = source.convert("RGB")
            reference = geometry_reference_by_figure.get(figure_id, _geometry_reference(layout=layouts.get(figure_id, {}), source_cards=[], regions=[]))
            line_box = _box(source_card.get("result_line_region")) or (_box(source_line.get("bbox")) if source_line else None)
            original_band = _box(region.get("structure_search_band")) or _box(source_card.get("structure_search_band"))
            inferred_row_id, _ = _infer_layout_cell(source_card=source_card, line_box=line_box, layout=layouts.get(figure_id, {}), reference=reference) if line_box is not None else (None, None)
            neighbouring_regions = [
                box for item in regions_by_id.values() if str(item.get("figure_id")) == figure_id
                if (box := _box(item.get("bbox"))) is not None
            ]
            geometry_status, geometry_metrics = _geometry_preflight(
                region=original_card_region, result_line=line_box, structure_search_band=original_band,
                reference=reference, neighbour_regions=neighbouring_regions, row_id=inferred_row_id,
            )
            final_card_region, final_band, rebuild_strategy = original_card_region, original_band, "ORIGINAL_LAYOUT_REGION"
            attempts: list[dict[str, Any]] = []
            if geometry_status != "CARD_REGION_GEOMETRY_VALID":
                exclusion_regions = [
                    item_box for name in ("template_region", "condition_region", "caption_region", "table_region")
                    for item in ((layouts.get(figure_id, {}).get("regions", {}) or {}).get(name, []))
                    if (item_box := _box(item)) is not None
                ]
                final_card_region, final_band, rebuild_strategy, attempts = _rebuild_card_region(
                    original=original_card_region, source_card=source_card, source_line=source_line,
                    layout=layouts.get(figure_id, {}), figure_size=figure_image.size,
                    reference=reference, exclusion_regions=exclusion_regions,
                )
                rebuild_records.append({
                    "task_id": task_id, "scope_card_id": source_card["scope_card_id"], "previous_bbox": list(original_card_region),
                    "rebuilt_bbox": list(final_card_region) if final_card_region is not None else None,
                    "rebuild_strategy": rebuild_strategy, "generation_evidence": {"row_column_layout": True, "structure_size_calibration": reference, "result_line_id": source_card["result_line_id"]},
                    "geometry_metrics": attempts[-1]["geometry_metrics"] if attempts else geometry_metrics,
                    "attempts": attempts,
                })
            if final_card_region is None or final_band is None:
                base.update({"geometry_status": "CARD_REGION_REBUILD_FAILED", "geometry_metrics": geometry_metrics, "rebuild_strategy": rebuild_strategy, "status": "CARD_REGION_REBUILD_FAILED", "detection_status": "NOT_INVOKED_INVALID_CARD_REGION", "reason": geometry_status})
                geometry_reports.append({"task_id": task_id, "scope_card_id": source_card["scope_card_id"], "original_card_region": list(original_card_region), "final_card_region": None, "geometry_status": "CARD_REGION_REBUILD_FAILED", "geometry_metrics": geometry_metrics, "rebuild_strategy": rebuild_strategy, "detector_invoked": False})
                task_results.append(base)
                continue
            final_geometry_status, final_geometry_metrics = _geometry_preflight(
                region=final_card_region, result_line=line_box, structure_search_band=final_band,
                reference=reference, neighbour_regions=[], row_id=inferred_row_id,
            )
            geometry_report = {"task_id": task_id, "scope_card_id": source_card["scope_card_id"], "original_card_region": list(original_card_region), "final_card_region": list(final_card_region), "geometry_status": final_geometry_status, "geometry_metrics": final_geometry_metrics, "rebuild_strategy": rebuild_strategy, "detector_invoked": False}
            geometry_reports.append(geometry_report)
            if final_geometry_status != "CARD_REGION_GEOMETRY_VALID":
                base.update({"final_card_region": list(final_card_region), "structure_search_band": list(final_band), "geometry_status": final_geometry_status, "geometry_metrics": final_geometry_metrics, "rebuild_strategy": rebuild_strategy, "status": "CARD_REGION_REBUILD_FAILED", "detection_status": "NOT_INVOKED_INVALID_CARD_REGION", "reason": final_geometry_status})
                task_results.append(base)
                continue
            card_crop_path = stage_dir / "card_region_inputs" / figure_id / task_id / "card_region.png"
            try:
                crop_origin, input_sha = _crop(figure_image, final_card_region, card_crop_path)
            except ValueError as exc:
                task_results.append({**base, "final_card_region": list(final_card_region), "structure_search_band": list(final_band), "geometry_status": final_geometry_status, "geometry_metrics": final_geometry_metrics, "rebuild_strategy": rebuild_strategy, "status": "CARD_REGION_REBUILD_FAILED", "detection_status": "EMPTY_CARD_REGION", "reason": str(exc)})
                continue
            detector_request = {
                "request_id": task_id, "image_path": str(card_crop_path.resolve()), "image_sha256": input_sha,
                "page_id": source_line.get("page_number") if source_line is not None else None, "figure_id": figure_id,
                "card_region_bbox": list(final_card_region), "purpose": "EXISTING_SCOPE_STRUCTURE_REDETECTION_TASK",
            }
            response = self.detector.detect(detector_request)
            result = {
                **base, "card_region": list(final_card_region), "card_region_path": str(card_crop_path.resolve()),
                "final_card_region": list(final_card_region), "structure_search_band": list(final_band), "geometry_status": final_geometry_status, "geometry_metrics": final_geometry_metrics, "rebuild_strategy": rebuild_strategy,
                "image_sha256": input_sha, "detector_backend": response.backend, "detector_invoked": response.status not in {"STRUCTURE_DETECTOR_UNAVAILABLE"},
                "inference_seconds": response.inference_seconds, "raw_response": response.raw_response,
                "detector_issues": response.issues, "raw_detection_count": len(response.structure_regions), "raw_detections": [dict(row) for row in response.structure_regions if isinstance(row, dict)],
                "raw_detection_diagnostics": [],
            }
            geometry_report["detector_invoked"] = bool(result["detector_invoked"])
            final_regions_by_line[str(source_card["result_line_id"])] = {"bbox": list(final_card_region), "structure_search_band": list(final_band), "region_sha256": input_sha, "card_region_id": region["card_region_id"]}
            if response.status == "STRUCTURE_DETECTOR_TIMEOUT":
                result.update({"status": "STRUCTURE_DETECTOR_TIMEOUT", "detection_status": "STRUCTURE_DETECTOR_TIMEOUT", "reason": "BOUNDED_DETECTOR_REQUEST_TIMEOUT"})
            elif response.status == "STRUCTURE_DETECTOR_UNAVAILABLE":
                result.update({"status": "STRUCTURE_DETECTOR_UNAVAILABLE", "detection_status": "STRUCTURE_DETECTOR_UNAVAILABLE", "reason": "REAL_DETECTOR_UNAVAILABLE"})
            elif response.status not in {"CANDIDATES_AVAILABLE", "CANDIDATES_PARTIAL"}:
                result.update({"status": "STRUCTURE_NOT_FOUND", "detection_status": f"DETECTOR_{response.status}", "reason": f"DETECTOR_{response.status}"})
            else:
                regions: list[tuple[float, float, float, float]] = []
                raw_rows: list[dict[str, Any]] = []
                invalid_statuses: list[str] = []
                degenerate = False
                for row in response.structure_regions:
                    validation_status, local, debug_clipped = _validate_local_detection(
                        row.get("bbox") if isinstance(row, dict) else None,
                        input_width=crop_origin[2] - crop_origin[0], input_height=crop_origin[3] - crop_origin[1],
                    )
                    if validation_status is not None or local is None:
                        invalid_statuses.append(validation_status or "DETECTION_BBOX_GEOMETRY_INVALID")
                        result["raw_detection_diagnostics"].append({"raw_bbox": row.get("bbox") if isinstance(row, dict) else None, "status": validation_status or "DETECTION_BBOX_GEOMETRY_INVALID", "debug_clipped_bbox": debug_clipped})
                        continue
                    local_area = (local[2] - local[0]) * (local[3] - local[1])
                    input_area = max(1.0, (crop_origin[2] - crop_origin[0]) * (crop_origin[3] - crop_origin[1]))
                    if local_area / input_area >= 0.85:
                        degenerate = True
                        continue
                    figure_box = (local[0] + crop_origin[0], local[1] + crop_origin[1], local[2] + crop_origin[0], local[3] + crop_origin[1])
                    regions.append(figure_box)
                    raw_rows.append(dict(row))
                if not regions:
                    detection_status = invalid_statuses[0] if invalid_statuses else "DETECTION_REGION_DEGENERATE" if degenerate else "STRUCTURE_NOT_FOUND"
                    result.update({"status": detection_status, "detection_status": detection_status, "reason": "REAL_DETECTOR_RETURNED_NO_VALID_CARD_REGION_STRUCTURE" if detection_status == "STRUCTURE_NOT_FOUND" else detection_status})
                else:
                    figure_layout = layouts.get(figure_id, {})
                    layout_regions = figure_layout.get("regions", {}) if isinstance(figure_layout, dict) else {}
                    context_regions = [
                        item_box for name in ("arrow_region", "condition_region", "caption_region", "table_region")
                        for item in (layout_regions.get(name, []) if isinstance(layout_regions, dict) else [])
                        if (item_box := _box(item)) is not None
                    ]
                    candidate_rows: list[dict[str, Any]] = []
                    for index, (figure_box, raw_row) in enumerate(zip(regions, raw_rows), 1):
                        crop_path = stage_dir / "candidate_crops" / figure_id / task_id / f"candidate-{index:02d}.png"
                        _, crop_sha = _crop(figure_image, figure_box, crop_path)
                        qc = _candidate_qc(figure_bbox=figure_box, card_region=tuple(float(value) for value in crop_origin), task_regions=regions, result_line=line_box, context_regions=context_regions)
                        candidate_id = f"redetected-{sha256_value({'task': task_id, 'bbox': figure_box, 'input': input_sha})[:16]}"
                        candidate = {
                            "structure_id": candidate_id, "redetection_task_id": task_id, "bbox": figure_box,
                            "detection_bbox": list(figure_box), "confidence": float(raw_row.get("confidence", raw_row.get("raw_score", 0.0)) or 0.0),
                            "detector_class": str(raw_row.get("detector_class") or "MOLECULAR_REGION"), "input_sha256": input_sha,
                            "detector_version": response.backend.get("detector_version"), "raw_response": raw_row,
                            "candidate_crop_path": str(crop_path.resolve()), "candidate_crop_sha256": crop_sha,
                            "crop_qc": qc, "redetected_pending_qc": True, "crop_qc_status": qc["production_crop_qc_status"],
                        }
                        candidate_rows.append(candidate)
                        qc_by_task[task_id].append(candidate)
                        crop_qc_records.append({"task_id": task_id, "scope_card_id": source_card["scope_card_id"], "candidate_id": candidate_id, "detection_bbox": list(figure_box), "crop_qc_status": "CROP_QC_FAILED" if qc["reasons"] else "COMPONENT_CROP_QC_PASS", "crop_qc_reasons": list(qc["reasons"]), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False})
                        if qc["component_crop_qc_pass"] and len(regions) == 1:
                            accepted_by_figure[figure_id].append(candidate)
                    result["candidate_results"] = candidate_rows
                    if len(regions) > 1:
                        result.update({"status": "MULTIPLE_STRUCTURE_CANDIDATES", "detection_status": "MULTIPLE_STRUCTURE_CANDIDATES", "reason": "REAL_DETECTOR_RETURNED_MULTIPLE_CARD_REGION_OBJECTS"})
                    elif candidate_rows[0]["crop_qc"]["component_crop_qc_pass"]:
                        result.update({"status": "STRUCTURE_REDETECTED", "detection_status": "STRUCTURE_REDETECTED", "crop_qc_status": "COMPONENT_CROP_QC_PASS", "reason": "ONE_REAL_DETECTOR_CANDIDATE_COMPONENT_QC_PASS"})
                    else:
                        result.update({"status": "CROP_QC_FAILED", "detection_status": "CROP_QC_FAILED", "crop_qc_status": "CROP_QC_FAILED", "crop_qc_reasons": list(candidate_rows[0]["crop_qc"]["reasons"]), "reason": "COMPONENT_CROP_QC_REJECTED_DETECTOR_CANDIDATE"})
            task_results.append(result)
            provenance.append({"evidence_id": f"scope-redetection-{task_id}", "producer": self.stage_id, "source_type": "REAL_STRUCTURE_DETECTOR_CARD_REGION", "source_ref": str(card_crop_path.resolve()), "source_hash": input_sha, "page": source_line.get("page_number") if source_line is not None else None, "bbox": list(final_card_region), "field_paths": ["data.results"], "notes": "Existing task executed only within a geometry-validated/rebuilt card region; candidate remains pending formal production crop QC."})

        recomputed_cards: list[dict[str, Any]] = []
        recomputed_mappings: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        all_review_cards: list[dict[str, Any]] = []
        for figure_id, figure_layout in layouts.items():
            relevant_lines = lines_by_figure.get(figure_id, [])
            if not relevant_lines:
                continue
            originals = [
                {"structure_id": str(item["structure_object_id"]), "segment_id": None, "figure_object_id": str(item["structure_object_id"]), "bbox": tuple(item["bbox"])}
                for item in figure_layout.get("objects", []) if isinstance(item, dict) and isinstance(item.get("structure_object_id"), str) and _box(item.get("bbox")) is not None
            ]
            updated_layout = {**figure_layout, "objects": [dict(item) for item in figure_layout.get("objects", []) if isinstance(item, dict)]}
            for candidate in accepted_by_figure.get(figure_id, []):
                task = next((item for item in task_results if item.get("task_id") == candidate["redetection_task_id"]), None)
                source_card = cards_by_line.get(str(task.get("result_line_id") if isinstance(task, dict) else ""))
                if source_card is None:
                    continue
                originals.append({"structure_id": candidate["structure_id"], "segment_id": None, "figure_object_id": None, "bbox": tuple(candidate["bbox"]), "redetected_pending_qc": True, "redetection_task_id": candidate["redetection_task_id"]})
                updated_layout["objects"].append({"structure_object_id": candidate["structure_id"], "bbox": list(candidate["bbox"]), "row_id": source_card.get("row_id"), "column_id": source_card.get("column_id"), "reading_order": 10_000 + len(updated_layout["objects"]), "local_group_id": source_card.get("local_group_id"), "label_baseline": None, "region_role": "INSTANCE"})
            figure_image_path = next((str(item.get("source_figure_path")) for item in tasks if item.get("figure_id") == figure_id and isinstance(item.get("source_figure_path"), str)), None)
            if figure_image_path is None:
                continue
            size = None
            try:
                with Image.open(figure_image_path) as image:
                    size = image.size
            except OSError:
                pass
            assembly = self.assembler.assemble(
                figure_id=figure_id, figure_image_path=figure_image_path, figure_image_sha256=sha256_file(Path(figure_image_path)),
                lines=[dict(item) for item in relevant_lines], tokens=[dict(item) for item in tokens_by_figure.get(figure_id, [])],
                structures=originals, layout=updated_layout, min_score=settings.binding_min_score, min_margin=settings.binding_min_margin,
                figure_size=size,
            )
            for card in assembly.cards:
                final_region = final_regions_by_line.get(str(card["result_line_id"]))
                if final_region is not None:
                    card["card_region_id"] = final_region["card_region_id"]
                    card["card_region"] = list(final_region["bbox"])
                    card["structure_search_band"] = list(final_region["structure_search_band"])
                    card["card_region_sha256"] = final_region["region_sha256"]
            recomputed_cards.extend(assembly.cards)
            recomputed_mappings.extend(assembly.mappings)
            unresolved.extend(assembly.unresolved)
            all_review_cards.extend([card for card in assembly.cards if card.get("mapping_status") in {"INSTANCE_REVIEW_REQUIRED", "RESULT_LINE_UNRESOLVED", "LABEL_CONFLICT", "STRUCTURE_MISSING"}])

        tasks_by_card = {str(item.get("scope_card_id")): item for item in task_results if isinstance(item.get("scope_card_id"), str)}
        review_items: list[dict[str, Any]] = []
        for card in all_review_cards:
            task_result = tasks_by_card.get(str(card["scope_card_id"]))
            if task_result is not None and task_result.get("status") not in {"MULTIPLE_STRUCTURE_CANDIDATES", "CROP_QC_FAILED"} and card.get("mapping_status") not in {"INSTANCE_REVIEW_REQUIRED", "RESULT_LINE_UNRESOLVED", "LABEL_CONFLICT"}:
                continue
            neighbors = [other["scope_card_id"] for other in recomputed_cards if other["scope_card_id"] != card["scope_card_id"] and other.get("row_id") == card.get("row_id")]
            review_items.append({
                "review_id": f"scope-redetection-review-{sha256_value({'card': card['scope_card_id'], 'task': task_result.get('task_id') if task_result else None})[:16]}",
                "figure_id": card["figure_id"], "status": "LABEL_REVIEW_REQUIRED", "reason": task_result.get("status") if task_result else card["mapping_status"],
                "card_region": card.get("card_region"), "scope_card": card,
                "result_line": {"result_line_id": card["result_line_id"], "bbox": card["result_line_region"]},
                "token_bboxes": [item for item in tokens_by_figure.get(str(card["figure_id"]), []) if item.get("parent_line_id") == card["result_line_id"]],
                "neighboring_scope_card_ids": neighbors,
                "current_matching_candidates": card["candidate_structure_ids"],
                "detector_evidence": task_result,
                "layout": layouts.get(str(card["figure_id"]), {}),
                "allowed_actions": ["SELECT_EXISTING_CANDIDATE", "JUDGE_RESULT_LINE_OWNERSHIP", "JUDGE_COMPLETE_MOLECULE", "JUDGE_MULTIPLE_STRUCTURES", "EVIDENCE_INSUFFICIENT"],
                "prohibited_actions": ["CREATE_BBOX", "INVENT_LABEL", "GENERATE_SMILES", "SEQUENCE_COMPLETION", "CHANGE_MAPPING", "CHANGE_RELEASE_GATE"],
            })

        all_confirmed = bool(recomputed_cards) and all(card.get("mapping_status") == "INSTANCE_CONFIRMED" for card in recomputed_cards) and not unresolved
        scope_release = bool(all_confirmed)
        for card in recomputed_cards:
            card["release_to_scope"] = False
            card["release_to_graph"] = False
            card["release_to_csv"] = False
        final_preflight = self.detector.preflight()
        report = {
            "document_id": document_id, "resolver_version": RUNNER_VERSION,
            "detected_text_line_count": len(lines_data.get("lines", [])),
            "valid_instance_line_count": sum(item.get("line_type") == "INSTANCE_RESULT_LINE" for item in lines_data.get("lines", []) if isinstance(item, dict)),
            "duplicate_line_count": 0, "rejected_non_instance_count": 0,
            "confirmed_card_count": sum(card.get("mapping_status") == "INSTANCE_CONFIRMED" for card in recomputed_cards),
            "structure_missing_count": sum(card.get("mapping_status") == "STRUCTURE_MISSING" for card in recomputed_cards),
            "unresolved_result_line_count": sum(card.get("mapping_status") == "RESULT_LINE_UNRESOLVED" for card in recomputed_cards),
            "conflict_count": sum(card.get("mapping_status") in {"INSTANCE_REVIEW_REQUIRED", "LABEL_CONFLICT"} for card in recomputed_cards),
            "geometry_invalid_count": sum(item.get("geometry_status") != "CARD_REGION_GEOMETRY_VALID" for item in geometry_reports),
            "card_region_rebuild_count": len(rebuild_records),
            "crop_qc_failed_count": sum(item.get("crop_qc_status") == "CROP_QC_FAILED" for item in crop_qc_records),
            "structure_detector_invoked_count": sum(bool(item.get("detector_invoked")) for item in task_results),
            "detector_backend": final_preflight,
            "false_release_count": sum(bool(card.get("release_to_scope")) or bool(card.get("release_to_graph")) or bool(card.get("release_to_csv")) for card in recomputed_cards),
        }
        status = ModuleStatus.SUCCESS if scope_release else ModuleStatus.REVIEW_REQUIRED
        input_fingerprints = {"figure_labels": sha256_file(settings.figure_labels_path), "tasks": sha256_file(settings.tasks_path), "scope_cards": sha256_file(settings.scope_cards_path), "card_regions": sha256_file(settings.card_regions_path)}
        model_hash = final_preflight.get("detector_version") if isinstance(final_preflight.get("detector_version"), str) else None
        model_weight_sha256 = {"structure_detector": model_hash.rsplit(":", 1)[-1] if model_hash and len(model_hash.rsplit(":", 1)[-1]) >= 32 else None}
        metrics = {"task_count": len(tasks), "real_detector_invocation_count": sum(bool(item.get("detector_invoked")) for item in task_results), "mock_invocation_count": int(final_preflight.get("mock_invocation_count", 0) or 0), "component_crop_qc_pass_count": sum(item.get("status") == "STRUCTURE_REDETECTED" for item in task_results)}
        self._write(path=stage_dir / "structure_redetection_tasks.json", schema_name="chem_workflow.structure_redetection_tasks", schema=STRUCTURE_REDETECTION_TASKS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "tasks": task_results, "detector_preflight": final_preflight}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "structure_redetection_results.json", schema_name="chem_workflow.structure_redetection_results", schema=STRUCTURE_REDETECTION_RESULTS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "results": task_results, "detector_preflight": final_preflight}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "card_region_geometry_report.json", schema_name="chem_workflow.card_region_geometry_report", schema=CARD_REGION_GEOMETRY_REPORT_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "regions": geometry_reports}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "card_region_rebuilds.json", schema_name="chem_workflow.card_region_rebuilds", schema=CARD_REGION_REBUILDS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "rebuilds": rebuild_records}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "crop_qc.json", schema_name="chem_workflow.structure_redetection_crop_qc", schema=STRUCTURE_REDETECTION_CROP_QC_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "crops": crop_qc_records}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "scope_cards.json", schema_name="chem_workflow.scope_cards", schema=SCOPE_CARDS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "cards": recomputed_cards, "redetection_tasks": task_results, "release_to_scope": scope_release}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "structure_label_mapping.json", schema_name="chem_workflow.structure_label_mapping", schema=STRUCTURE_LABEL_MAPPING_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "mappings": recomputed_mappings, "unresolved_objects": unresolved, "release_to_scope": scope_release}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "label_review_queue.json", schema_name="chem_workflow.label_review_queue", schema=LABEL_REVIEW_QUEUE_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "resolver_version": RUNNER_VERSION, "review_items": review_items, "test_only": False}, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        self._write(path=stage_dir / "scope_resolution_report.json", schema_name="chem_workflow.scope_resolution_report", schema=SCOPE_RESOLUTION_REPORT_SCHEMA, run_id=context.run_id, status=status, data=report, input_fingerprints=input_fingerprints, model_weight_sha256=model_weight_sha256, provenance=provenance, issues=issues, metrics=metrics)
        return ModuleExecution(status=status, data=report, provenance=provenance, issues=issues, metrics=metrics)
