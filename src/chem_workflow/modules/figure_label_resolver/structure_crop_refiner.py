"""Evidence-bounded refinement of real Scope-card detector crops.

This test-only component begins with a real StructureDetector bounding box and
always re-crops the original Figure.  It never pads or upscales an old crop,
never changes the detector, and never creates a production segment or release.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from hashlib import sha256
from math import ceil, sqrt
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.figure_label_resolver.general import bbox, center, intersects, iou
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.figure_labels import (
    SELECTED_STRUCTURE_CROPS_SCHEMA,
    CROP_MASK_PROJECTIONS_SCHEMA,
    MASK_AWARE_CROP_QC_SCHEMA,
    SAFE_EXPANSION_PLANS_SCHEMA,
    STRUCTURE_ROI_MASKS_SCHEMA,
    STRUCTURE_CROP_CANDIDATES_SCHEMA,
    STRUCTURE_CROP_QC_SCHEMA,
    STRUCTURE_CROP_REFINEMENT_REPORT_SCHEMA,
    STRUCTURE_CROP_REVIEW_QUEUE_SCHEMA,
    TARGET_SHAPE_EXTRACTION_SCHEMA,
    ADAPTIVE_CROP_ITERATIONS_SCHEMA,
    PIXELWISE_MASK_METRICS_SCHEMA,
    ADAPTIVE_CROP_ACTIONS_SCHEMA,
    FINAL_SAFE_CROP_SCHEMA,
    SOURCE_EXTENT_RESOLUTION_SCHEMA,
    PARENT_SOURCE_RECROPS_SCHEMA,
    SOURCE_COORDINATE_TRANSFORMS_SCHEMA,
    TARGET_MASK_RECOVERY_SCHEMA,
    BOUNDARY_DIAGNOSTICS_SCHEMA,
    DIAGNOSTIC_OCSR_RESULTS_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus


REFINER_VERSION = "structure-crop-refiner-4.1.0"
_PADDING_CANDIDATES: tuple[tuple[str, float], ...] = (
    ("CROP_BASE", 0.0), ("CROP_PAD_10", 0.10), ("CROP_PAD_20", 0.20), ("CROP_PAD_35", 0.35),
)
_DIAGNOSTIC_VISUAL_FIELDS = (
    "ring_system_match", "aromaticity_match", "atom_elements_match", "substituent_identity_match",
    "substituent_position_match", "bond_order_match", "charge_match", "component_count_match",
    "abbreviation_match", "stereo_match",
)


@dataclass(frozen=True)
class StructureCropRefinerSettings:
    redetection_results_path: Path
    figure_labels_path: Path
    scope_cards_path: Path
    model_input_mode: str = "RAW_RECTANGULAR_CROP"
    masked_input_enabled: bool = False
    adaptive_max_iterations: int = 6
    parent_page_raster: Path | None = None
    high_resolution_pdf: Path | None = None
    pdf_page_number: int | None = None
    high_resolution_render_dpi: int = 600
    diagnostic_ocsr_enabled: bool = False
    diagnostic_molscribe_command: tuple[str, ...] = ()
    diagnostic_molscribe_checkpoint: Path | None = None
    diagnostic_rdkit_command: tuple[str, ...] = ()
    diagnostic_rdkit_render_command: tuple[str, ...] = ()
    diagnostic_stereo_audit_command: tuple[str, ...] = ()
    diagnostic_visual_review_response: Path | None = None


_SOURCE_LEVELS = (
    "CURRENT_FIGURE_IMAGE",
    "PARENT_PAGE_RASTER",
    "HIGH_RESOLUTION_PDF_PAGE",
    "PDF_PAGE_NATIVE_COORDINATES",
)


@dataclass(frozen=True)
class SourceExtent:
    """One verifiable raster extent in which Figure coordinates can be read.

    ``figure_bbox_in_source`` maps the whole current Figure image into the
    source raster.  It is deliberately explicit: a page image is useful only
    when this transform is evidenced, never inferred from a similarly sized
    image or a filename.
    """

    level: str
    source_path: Path
    source_sha256: str
    image: Image.Image
    figure_bbox_in_source: tuple[float, float, float, float]
    rendering_scale: tuple[float, float]
    translation: tuple[float, float]
    parent_source_path: Path | None = None

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (0.0, 0.0, float(self.image.width), float(self.image.height))

    @property
    def inverse_scale(self) -> tuple[float, float]:
        return (1.0 / self.rendering_scale[0], 1.0 / self.rendering_scale[1])

    def figure_to_source_box(self, value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        sx, sy = self.rendering_scale
        tx, ty = self.translation
        return (tx + value[0] * sx, ty + value[1] * sy, tx + value[2] * sx, ty + value[3] * sy)

    def source_to_figure_box(self, value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
        sx, sy = self.rendering_scale
        tx, ty = self.translation
        return ((value[0] - tx) / sx, (value[1] - ty) / sy, (value[2] - tx) / sx, (value[3] - ty) / sy)

    def transform_record(self, *, task_id: str, figure_id: str) -> dict[str, Any]:
        return {
            "task_id": task_id,
            "figure_id": figure_id,
            "current_source_level": self.level,
            "source_path": str(self.source_path.resolve()),
            "source_sha256": self.source_sha256,
            "figure_bbox_in_parent": list(self.figure_bbox_in_source),
            "figure_to_page_translation": list(self.translation),
            "rendering_scale": list(self.rendering_scale),
            "inverse_rendering_scale": list(self.inverse_scale),
            "coordinate_transform_reversible": True,
        }


def _float_pair(value: object) -> tuple[float, float] | None:
    if isinstance(value, (int, float)) and float(value) > 0:
        return float(value), float(value)
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(isinstance(item, (int, float)) and float(item) > 0 for item in value):
        return float(value[0]), float(value[1])
    return None


def _translation_pair(value: object) -> tuple[float, float] | None:
    if isinstance(value, (list, tuple)) and len(value) == 2 and all(isinstance(item, (int, float)) for item in value):
        return float(value[0]), float(value[1])
    return None


class SourceExtentResolver:
    """Resolve only declared Figure-to-parent evidence sources.

    A Figure crop is often a legitimate local raster but not its own evidence
    boundary.  This resolver exposes parent rasters/PDF pages only if the
    caller supplies a reversible Figure-to-parent transform.  It never guesses
    page placement and never manufactures white pixels beyond any source.
    """

    def __init__(
        self,
        *,
        current_figure_path: Path,
        current_figure_image: Image.Image,
        task: dict[str, Any],
        parent_page_raster: Path | None = None,
        high_resolution_pdf: Path | None = None,
        pdf_page_number: int | None = None,
        high_resolution_render_dpi: int = 600,
        output_dir: Path | None = None,
    ) -> None:
        self.current_figure_path = current_figure_path
        self.current_figure_image = current_figure_image.copy()
        self.task = task
        self.parent_page_raster = parent_page_raster
        self.high_resolution_pdf = high_resolution_pdf or _path_value(task, "high_resolution_pdf_path", "source_pdf_path", "parent_pdf_path")
        declared_page = task.get("pdf_page_number") or task.get("source_page_number")
        self.pdf_page_number = pdf_page_number if pdf_page_number is not None else (int(declared_page) if isinstance(declared_page, int) else None)
        self.high_resolution_render_dpi = high_resolution_render_dpi
        self.output_dir = output_dir
        self.records: list[dict[str, Any]] = []

    def _declared_descriptors(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        raw_entries = self.task.get("source_extents")
        if isinstance(raw_entries, list):
            entries.extend(dict(item) for item in raw_entries if isinstance(item, dict))
        provenance = self.task.get("source_provenance")
        if isinstance(provenance, dict):
            raw = provenance.get("source_extents")
            if isinstance(raw, list):
                entries.extend(dict(item) for item in raw if isinstance(item, dict))
        parent_path = self.parent_page_raster or _path_value(self.task, "parent_page_raster_path", "parent_source_path", "parent_page_path")
        if parent_path is not None:
            entries.append({"source_level": "PARENT_PAGE_RASTER", "source_path": str(parent_path)})
        high_res_path = _path_value(self.task, "high_resolution_page_path", "high_resolution_pdf_page_path", "pdf_page_raster_path")
        if high_res_path is not None:
            entries.append({"source_level": "HIGH_RESOLUTION_PDF_PAGE", "source_path": str(high_res_path)})
        return entries

    def _transform_for(self, descriptor: dict[str, Any], image: Image.Image) -> tuple[tuple[float, float, float, float] | None, tuple[float, float] | None, tuple[float, float] | None, str | None]:
        figure_size = self.current_figure_image.size
        source_box = (
            _box(descriptor.get("figure_bbox_in_source"))
            or _box(descriptor.get("figure_bbox_in_parent"))
            or _box(descriptor.get("source_bbox_in_parent"))
            or _box(self.task.get("figure_bbox_in_parent"))
            or _box(self.task.get("source_bbox_in_parent"))
        )
        transform = descriptor.get("coordinate_transform") if isinstance(descriptor.get("coordinate_transform"), dict) else {}
        scale = _float_pair(descriptor.get("rendering_scale")) or _float_pair(transform.get("scale")) or _float_pair(self.task.get("rendering_scale"))
        translation = _translation_pair(descriptor.get("figure_to_page_translation")) or _translation_pair(transform.get("translation")) or _translation_pair(self.task.get("figure_to_page_translation"))
        if source_box is None and scale is not None and translation is not None:
            source_box = (translation[0], translation[1], translation[0] + figure_size[0] * scale[0], translation[1] + figure_size[1] * scale[1])
        if source_box is None:
            return None, None, None, "SOURCE_COORDINATE_TRANSFORM_INVALID"
        derived_scale = ((source_box[2] - source_box[0]) / max(1.0, float(figure_size[0])), (source_box[3] - source_box[1]) / max(1.0, float(figure_size[1])))
        if derived_scale[0] <= 0 or derived_scale[1] <= 0:
            return None, None, None, "SOURCE_COORDINATE_TRANSFORM_INVALID"
        if scale is not None and (abs(scale[0] - derived_scale[0]) > 1e-6 or abs(scale[1] - derived_scale[1]) > 1e-6):
            return None, None, None, "SOURCE_COORDINATE_TRANSFORM_INVALID"
        if translation is not None and (abs(translation[0] - source_box[0]) > 1e-6 or abs(translation[1] - source_box[1]) > 1e-6):
            return None, None, None, "SOURCE_COORDINATE_TRANSFORM_INVALID"
        if not _contained(source_box, (0.0, 0.0, float(image.width), float(image.height))):
            return None, None, None, "SOURCE_COORDINATE_TRANSFORM_INVALID"
        return source_box, derived_scale, (source_box[0], source_box[1]), None

    def _render_pdf_source(self) -> tuple[Path | None, dict[str, Any]]:
        if self.high_resolution_pdf is None or not self.high_resolution_pdf.is_file():
            return None, {"status": "SOURCE_PIXEL_UNAVAILABLE", "reason": "HIGH_RESOLUTION_PDF_NOT_DECLARED"}
        if self.pdf_page_number is None or self.pdf_page_number < 1 or self.high_resolution_render_dpi < 72:
            return None, {"status": "SOURCE_COORDINATE_TRANSFORM_INVALID", "reason": "PDF_PAGE_NUMBER_OR_DPI_INVALID"}
        try:
            import fitz
            document = fitz.open(self.high_resolution_pdf)
            page = document.load_page(self.pdf_page_number - 1)
            pixmap = page.get_pixmap(matrix=fitz.Matrix(self.high_resolution_render_dpi / 72.0, self.high_resolution_render_dpi / 72.0), alpha=False)
            image = Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)
            document.close()
        except Exception as exc:
            return None, {"status": "SOURCE_PIXEL_UNAVAILABLE", "reason": "HIGH_RESOLUTION_PDF_RENDER_FAILED", "error": f"{type(exc).__name__}: {exc}"[:300]}
        if self.output_dir is None:
            return None, {"status": "SOURCE_PIXEL_UNAVAILABLE", "reason": "PDF_RENDER_OUTPUT_UNAVAILABLE"}
        self.output_dir.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / f"pdf-page-{sha256_value({'pdf': sha256_file(self.high_resolution_pdf), 'page': self.pdf_page_number, 'dpi': self.high_resolution_render_dpi})[:20]}.png"
        image.save(target, format="PNG", optimize=False)
        return target, {"status": "HIGH_RESOLUTION_PAGE_RECROP", "render_dpi": self.high_resolution_render_dpi, "pdf_page_number": self.pdf_page_number, "source_pdf_sha256": sha256_file(self.high_resolution_pdf)}

    def resolve(self, *, task_id: str, figure_id: str) -> tuple[list[SourceExtent], list[dict[str, Any]]]:
        current = SourceExtent(
            level="CURRENT_FIGURE_IMAGE", source_path=self.current_figure_path, source_sha256=sha256_file(self.current_figure_path), image=self.current_figure_image,
            figure_bbox_in_source=(0.0, 0.0, float(self.current_figure_image.width), float(self.current_figure_image.height)), rendering_scale=(1.0, 1.0), translation=(0.0, 0.0),
        )
        extents = [current]
        self.records.append({**current.transform_record(task_id=task_id, figure_id=figure_id), "status": "CURRENT_FIGURE_AVAILABLE", "available_extent_by_side": {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}, "blocking_boundary_type": None})
        seen: set[tuple[str, str]] = {(current.level, str(current.source_path.resolve()))}
        descriptors = self._declared_descriptors()
        if self.high_resolution_pdf is not None and not any(str(item.get("source_level")) == "HIGH_RESOLUTION_PDF_PAGE" for item in descriptors):
            rendered_path, rendered = self._render_pdf_source()
            if rendered_path is not None:
                descriptors.append({"source_level": "HIGH_RESOLUTION_PDF_PAGE", "source_path": str(rendered_path), "rendering_scale": self.task.get("rendering_scale"), "figure_bbox_in_source": self.task.get("figure_bbox_in_parent") or self.task.get("source_bbox_in_parent"), "render_record": rendered})
            else:
                self.records.append({"task_id": task_id, "figure_id": figure_id, "current_source_level": "PDF_PAGE_NATIVE_COORDINATES", "status": rendered["status"], "reason": rendered["reason"], "source_recovery_attempted": True})
        for descriptor in descriptors:
            level = str(descriptor.get("source_level") or "PARENT_PAGE_RASTER")
            if level not in _SOURCE_LEVELS:
                self.records.append({"task_id": task_id, "figure_id": figure_id, "current_source_level": level, "status": "SOURCE_COORDINATE_TRANSFORM_INVALID", "reason": "UNSUPPORTED_SOURCE_LEVEL", "source_recovery_attempted": True})
                continue
            path = _path_value(descriptor, "source_path", "path", "parent_source_path", "parent_page_raster_path")
            if path is None or not path.is_file():
                self.records.append({"task_id": task_id, "figure_id": figure_id, "current_source_level": level, "status": "SOURCE_PIXEL_UNAVAILABLE", "reason": "DECLARED_PARENT_SOURCE_UNAVAILABLE", "source_recovery_attempted": True, "parent_source_path": str(path) if path else None})
                continue
            identity = (level, str(path.resolve()))
            if identity in seen:
                continue
            seen.add(identity)
            with Image.open(path) as handle:
                image = handle.copy()
            source_box, scale, translation, error = self._transform_for(descriptor, image)
            if error is not None or source_box is None or scale is None or translation is None:
                self.records.append({"task_id": task_id, "figure_id": figure_id, "current_source_level": level, "status": "SOURCE_COORDINATE_TRANSFORM_INVALID", "reason": error or "SOURCE_COORDINATE_TRANSFORM_INVALID", "source_recovery_attempted": True, "parent_source_path": str(path.resolve()), "source_sha256": sha256_file(path)})
                continue
            extent = SourceExtent(level=level, source_path=path, source_sha256=sha256_file(path), image=image, figure_bbox_in_source=source_box, rendering_scale=scale, translation=translation, parent_source_path=self.current_figure_path)
            extents.append(extent)
            self.records.append({**extent.transform_record(task_id=task_id, figure_id=figure_id), "status": "PARENT_PAGE_SOURCE_RECOVERED" if level == "PARENT_PAGE_RASTER" else "HIGH_RESOLUTION_PAGE_RECROP", "source_recovery_attempted": True, "available_extent_by_side": {"left": source_box[0], "right": float(image.width) - source_box[2], "top": source_box[1], "bottom": float(image.height) - source_box[3]}, "blocking_boundary_type": None, "render_record": descriptor.get("render_record")})
        return extents, self.records


def _path_value(source: dict[str, Any], *keys: str) -> Path | None:
    for key in keys:
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return Path(value)
    return None


def _reproject_figure_mask_to_source(mask: Image.Image, extent: SourceExtent) -> Image.Image:
    """Nearest-neighbour project an evidenced Figure mask into a source raster."""

    canvas = Image.new("1", extent.image.size, 0)
    x0, y0, x1, y1 = extent.figure_bbox_in_source
    raster_box = (round(x0), round(y0), round(x1), round(y1))
    if raster_box[2] <= raster_box[0] or raster_box[3] <= raster_box[1]:
        raise ValueError("SOURCE_COORDINATE_TRANSFORM_INVALID")
    projected = mask.convert("1").resize((raster_box[2] - raster_box[0], raster_box[3] - raster_box[1]), Image.Resampling.NEAREST)
    canvas.paste(projected, (raster_box[0], raster_box[1]))
    return canvas


def _source_mask_pair(
    *,
    record: dict[str, Any],
    figure_mask: Image.Image,
    extent: SourceExtent,
    output_dir: Path,
) -> tuple[dict[str, Any], Image.Image]:
    """Create an auditable source-coordinate copy of a Figure evidence mask."""

    source_mask = _reproject_figure_mask_to_source(figure_mask, extent)
    observed = source_mask.convert("L").getbbox()
    if observed is None:
        raise ValueError("SOURCE_COORDINATE_TRANSFORM_INVALID")
    identity = sha256(source_mask.tobytes()).hexdigest()
    mask_id = f"{record['mask_id']}-source-{sha256_value({'level': extent.level, 'sha': identity})[:12]}"
    path = output_dir / extent.level.lower() / f"{mask_id}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    source_mask.save(path, format="PNG", optimize=False)
    source_record = {
        **record,
        "mask_id": mask_id,
        "source_mask_id": record["mask_id"],
        "mask_path": str(path.resolve()),
        "mask_sha256": sha256_file(path),
        "bbox_figure": [float(value) for value in observed],
        "source_coordinate_system": extent.level,
        "source_transform": extent.transform_record(task_id="source-mask", figure_id=str(record.get("figure_id") or "")),
    }
    return source_record, source_mask


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    data = value.get("data", value) if isinstance(value, dict) else None
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not contain an artifact data object.")
    return data


def _box(value: object) -> tuple[float, float, float, float] | None:
    return bbox(value)


def _area(value: tuple[float, float, float, float]) -> float:
    return max(0.0, value[2] - value[0]) * max(0.0, value[3] - value[1])


def _crop_original(image: Image.Image, raw_box: tuple[float, float, float, float], target: Path) -> tuple[list[int], str]:
    """Persist a crop directly from the current original Figure pixels."""

    x0, y0 = max(0, int(raw_box[0])), max(0, int(raw_box[1]))
    x1, y1 = min(image.width, int(raw_box[2] + 0.999)), min(image.height, int(raw_box[3] + 0.999))
    if x1 <= x0 or y1 <= y0:
        raise ValueError("EMPTY_REFINED_CROP")
    target.parent.mkdir(parents=True, exist_ok=True)
    image.crop((x0, y0, x1, y1)).save(target, format="PNG", optimize=False)
    return [x0, y0, x1, y1], sha256_file(target)


def _expand(box: tuple[float, float, float, float], ratio: float) -> tuple[float, float, float, float]:
    width, height = box[2] - box[0], box[3] - box[1]
    return (box[0] - width * ratio, box[1] - height * ratio, box[2] + width * ratio, box[3] + height * ratio)


def _clip(box: tuple[float, float, float, float], bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    return (max(box[0], bounds[0]), max(box[1], bounds[1]), min(box[2], bounds[2]), min(box[3], bounds[3]))


def _contained(inner: tuple[float, float, float, float], outer: tuple[float, float, float, float]) -> bool:
    return outer[0] <= inner[0] <= inner[2] <= outer[2] and outer[1] <= inner[1] <= inner[3] <= outer[3]


def _figure_exclusions(layout: dict[str, Any]) -> list[tuple[str, tuple[float, float, float, float]]]:
    regions = layout.get("regions", {}) if isinstance(layout, dict) else {}
    values: list[tuple[str, tuple[float, float, float, float]]] = []
    for name in ("arrow_region", "condition_region", "caption_region", "table_region", "template_region"):
        for raw in regions.get(name, []) if isinstance(regions, dict) else []:
            if (item := _box(raw)) is not None:
                values.append((name.upper(), item))
    return values


def _card_constraints(
    *,
    detector_box: tuple[float, float, float, float],
    card: dict[str, Any] | None,
    task: dict[str, Any],
    cards: list[dict[str, Any]],
    figure_size: tuple[int, int],
) -> tuple[tuple[float, float, float, float], list[str], list[str], list[tuple[float, float, float, float]]]:
    """Return a layout-aware permitted crop cell without moving a molecule."""

    figure_bounds = (0.0, 0.0, float(figure_size[0]), float(figure_size[1]))
    card_box = _box(card.get("card_region")) if card is not None else None
    allowed = _box(task.get("final_card_region")) or _box(task.get("card_region")) or card_box
    allowed = allowed or figure_bounds
    allowed = _clip(allowed, figure_bounds)
    edges = ["FIGURE_BOUNDARY", "CARD_REGION"]
    neighbour_ids: list[str] = []
    cx, cy = center(detector_box)
    current_row = card.get("row_id") if card else None
    for other in cards:
        if other.get("scope_card_id") == task.get("scope_card_id"):
            continue
        other_box = _box(other.get("card_region"))
        if other_box is None:
            continue
        ox, oy = center(other_box)
        if current_row is not None and other.get("row_id") == current_row:
            neighbour_ids.append(str(other.get("scope_card_id")))
            if ox < cx:
                allowed = (max(allowed[0], (ox + cx) / 2.0), allowed[1], allowed[2], allowed[3]); edges.append("NEIGHBOR_CARD_X_MIDLINE")
            elif ox > cx:
                allowed = (allowed[0], allowed[1], min(allowed[2], (ox + cx) / 2.0), allowed[3]); edges.append("NEIGHBOR_CARD_X_MIDLINE")
        elif card is not None and current_row is not None and other.get("column_id") == card.get("column_id"):
            neighbour_ids.append(str(other.get("scope_card_id")))
            if oy < cy:
                allowed = (allowed[0], max(allowed[1], (oy + cy) / 2.0), allowed[2], allowed[3]); edges.append("NEIGHBOR_CARD_Y_MIDLINE")
            elif oy > cy:
                allowed = (allowed[0], allowed[1], allowed[2], min(allowed[3], (oy + cy) / 2.0)); edges.append("NEIGHBOR_CARD_Y_MIDLINE")
    result_regions: list[tuple[float, float, float, float]] = []
    if card is not None and (result_box := _box(card.get("result_line_region"))) is not None:
        result_regions.append(result_box)
        _, result_cy = center(result_box)
        if cy <= result_cy:
            allowed = (allowed[0], allowed[1], allowed[2], min(allowed[3], result_box[1])); edges.append("RESULT_LINE_BOUNDARY")
        else:
            allowed = (allowed[0], max(allowed[1], result_box[3]), allowed[2], allowed[3]); edges.append("RESULT_LINE_BOUNDARY")
    return allowed, sorted(set(edges)), sorted(set(neighbour_ids)), result_regions


@dataclass(frozen=True)
class SourceAwareBoxRefiner:
    """Turn a real detector box into source-bounded rectangular crop plans.

    MolDetect geometry is deliberately treated as a *seed*.  This object does
    not edit pixels and does not assert molecular identity; it only computes
    the safe Figure-coordinate extent in which an original-image recrop may be
    attempted.  Neighbour detector boxes contribute centre-line boundaries so
    an expansion cannot silently cross into another detected structure.
    """

    seed_bbox: tuple[float, float, float, float]
    source_bounds: tuple[float, float, float, float]
    panel_bounds: tuple[float, float, float, float] | None
    neighbour_bboxes: tuple[tuple[float, float, float, float], ...] = ()

    def allowed_bounds(self) -> tuple[tuple[float, float, float, float], list[str]]:
        bounds = _clip(self.panel_bounds or self.source_bounds, self.source_bounds)
        cx, cy = center(self.seed_bbox)
        constraints = ["SOURCE_FIGURE_OR_PANEL_BOUNDARY"]
        for neighbour in self.neighbour_bboxes:
            ox, oy = center(neighbour)
            # A neighbour in the same visual band limits horizontal expansion;
            # one above/below limits vertical expansion.  The decision is made
            # from current geometry, never from label text or expected counts.
            vertical_overlap = min(self.seed_bbox[3], neighbour[3]) - max(self.seed_bbox[1], neighbour[1])
            horizontal_overlap = min(self.seed_bbox[2], neighbour[2]) - max(self.seed_bbox[0], neighbour[0])
            if vertical_overlap > 0 and abs(ox - cx) >= abs(oy - cy):
                if ox < cx:
                    bounds = (max(bounds[0], (ox + cx) / 2.0), bounds[1], bounds[2], bounds[3])
                else:
                    bounds = (bounds[0], bounds[1], min(bounds[2], (ox + cx) / 2.0), bounds[3])
                constraints.append("NEIGHBOR_MOLDETECT_X_MIDLINE")
            elif horizontal_overlap > 0:
                if oy < cy:
                    bounds = (bounds[0], max(bounds[1], (oy + cy) / 2.0), bounds[2], bounds[3])
                else:
                    bounds = (bounds[0], bounds[1], bounds[2], min(bounds[3], (oy + cy) / 2.0))
                constraints.append("NEIGHBOR_MOLDETECT_Y_MIDLINE")
        return _clip(bounds, self.source_bounds), sorted(set(constraints))

    def candidate_boxes(
        self,
        *,
        target_bbox: tuple[float, float, float, float],
        shape_metrics: dict[str, Any] | None,
    ) -> list[tuple[str, float | None, tuple[float, float, float, float]]]:
        """Create multi-margin seeds using actual target dimensions.

        The historical 0/10/20/35 percent entries remain *initialisation*
        candidates.  They are not a final-choice policy: the adaptive loop
        receives the best available seed below.
        """

        allowed, _ = self.allowed_bounds()
        dynamic = _dynamic_padding_box(target_bbox, shape_metrics)
        rows: list[tuple[str, float | None, tuple[float, float, float, float]]] = []
        for name, ratio in _PADDING_CANDIDATES:
            expanded = _expand(target_bbox, ratio)
            rows.append((name, ratio, _clip(expanded, allowed)))
        asymmetric = (
            target_bbox[0] - dynamic["left"], target_bbox[1] - dynamic["top"],
            target_bbox[2] + dynamic["right"], target_bbox[3] + dynamic["bottom"],
        )
        rows.append(("CROP_SOURCE_AWARE_DYNAMIC", None, _clip(asymmetric, allowed)))
        return rows

    def context_box(
        self,
        *,
        card_region: tuple[float, float, float, float] | None,
        result_regions: list[tuple[float, float, float, float]],
        target_bbox: tuple[float, float, float, float],
    ) -> tuple[float, float, float, float]:
        """Return a source-backed context crop; text is intentional here."""

        allowed, _ = self.allowed_bounds()
        parts = [target_bbox, *(result_regions or []), *([card_region] if card_region is not None else [])]
        x0 = min(item[0] for item in parts)
        y0 = min(item[1] for item in parts)
        x1 = max(item[2] for item in parts)
        y1 = max(item[3] for item in parts)
        # Context may include its card result line, but it still respects the
        # Figure/panel and neighbouring MolDetect midlines.
        return _clip((x0, y0, x1, y1), allowed)


def _dynamic_padding_box(
    target_box: tuple[float, float, float, float], shape_metrics: dict[str, Any] | None) -> dict[str, float]:
    """Estimate per-side padding without paper-specific pixel constants."""

    width, height = max(1.0, target_box[2] - target_box[0]), max(1.0, target_box[3] - target_box[1])
    metadata = shape_metrics or {}
    stroke = float(metadata.get("estimated_stroke_width") or max(1.0, sqrt(width * height) * 0.02))
    characters = float(metadata.get("estimated_atom_character_height") or min(width, height) * 0.10)
    bond = float(metadata.get("estimated_typical_bond_length") or sqrt(width * height) * 0.18)
    value = max(1.0, stroke * 2.0, characters * 0.25, bond * 0.15)
    return {side: value for side in ("left", "right", "top", "bottom")}


def _mask_touches_seed(mask: Image.Image, seed_bbox: tuple[float, float, float, float]) -> bool:
    """Detect when a derived shape is itself clipped by the detector seed."""

    observed = mask.convert("L").getbbox()
    if observed is None:
        return False
    # One source pixel permits anti-aliased raster rounding while still
    # detecting the important condition: the target reaches the seed edge.
    return (
        observed[0] <= seed_bbox[0] + 1.0 or observed[1] <= seed_bbox[1] + 1.0
        or observed[2] >= seed_bbox[2] - 1.0 or observed[3] >= seed_bbox[3] - 1.0
    )


def _target_layout_structure(detector_box: tuple[float, float, float, float], layout: dict[str, Any]) -> tuple[str | None, list[tuple[str, tuple[float, float, float, float]]]]:
    structures = [
        (str(item.get("structure_object_id")), item_box)
        for item in layout.get("objects", []) if isinstance(item, dict)
        if item.get("region_role") == "INSTANCE" and (item_box := _box(item.get("bbox"))) is not None
    ]
    target = max(structures, key=lambda item: (iou(detector_box, item[1]), -_area(item[1]), item[0]), default=None)
    return (target[0] if target is not None and iou(detector_box, target[1]) > 0 else None), structures


def _rectangle_polygon(value: tuple[float, float, float, float]) -> list[list[float]]:
    return [[value[0], value[1]], [value[2], value[1]], [value[2], value[3]], [value[0], value[3]]]


def _polygon_bbox(points: list[list[float]]) -> tuple[float, float, float, float]:
    if len(points) < 3:
        raise ValueError("ROI polygon requires at least three points.")
    xs, ys = [point[0] for point in points], [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def _intersection_area(left: tuple[float, float, float, float], right: tuple[float, float, float, float]) -> float:
    return max(0.0, min(left[2], right[2]) - max(left[0], right[0])) * max(0.0, min(left[3], right[3]) - max(left[1], right[1]))


def _make_mask_record(
    *,
    figure_id: str,
    figure_size: tuple[int, int],
    object_type: str,
    source_object_id: str,
    figure_box: tuple[float, float, float, float],
    output_dir: Path,
    generation_method: str,
    confidence: float,
    review_status: str,
    polygon_coordinates: list[list[float]] | None = None,
    multi_polygon_coordinates: list[list[list[float]]] | None = None,
    polygon_holes: list[list[list[float]]] | None = None,
    source_binary_mask: Image.Image | None = None,
) -> tuple[dict[str, Any], Image.Image]:
    """Create an auditable binary Figure-coordinate mask from real geometry.

    A detector bbox becomes a rectangle *approximation*, never an assertion
    that all pixels inside are part of the molecular drawing.
    """

    if source_binary_mask is not None and (polygon_coordinates is not None or multi_polygon_coordinates is not None or polygon_holes is not None):
        raise ValueError("A source binary mask cannot be combined with polygon geometry.")
    if polygon_coordinates is not None and multi_polygon_coordinates is not None:
        raise ValueError("Provide either one polygon or multiple polygons, not both.")
    if source_binary_mask is not None:
        if source_binary_mask.size != figure_size:
            raise ValueError("Source binary ROI mask dimensions must equal the source Figure dimensions.")
        canvas = source_binary_mask.convert("1").copy()
        observed = canvas.convert("L").getbbox()
        if observed is None:
            raise ValueError("Source binary ROI mask must contain at least one target pixel.")
        polygons: list[list[list[float]]] = []
        geometry_bbox = tuple(float(value) for value in observed)
        representation = "binary_mask_from_source"
    else:
        polygons = multi_polygon_coordinates or [polygon_coordinates or _rectangle_polygon(figure_box)]
        geometry_bbox = (
            min(_polygon_bbox(points)[0] for points in polygons), min(_polygon_bbox(points)[1] for points in polygons),
            max(_polygon_bbox(points)[2] for points in polygons), max(_polygon_bbox(points)[3] for points in polygons),
        )
        canvas = Image.new("1", figure_size, 0)
        draw = ImageDraw.Draw(canvas)
        for points in polygons:
            draw.polygon([tuple(point) for point in points], fill=1)
        for hole in polygon_holes or []:
            draw.polygon([tuple(point) for point in hole], fill=0)
        representation = "binary_mask_from_multi_polygon" if multi_polygon_coordinates is not None else ("binary_mask_from_polygon" if polygon_coordinates is not None else "binary_mask_from_rectangle_approximation")
    geometry_fingerprint = sha256(canvas.tobytes()).hexdigest()
    mask_id = f"roi-mask-{sha256_value({'figure': figure_id, 'type': object_type, 'source': source_object_id, 'geometry': geometry_fingerprint, 'representation': representation})[:16]}"
    path = output_dir / figure_id / f"{mask_id}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, format="PNG", optimize=False)
    record = {
        "mask_id": mask_id, "figure_id": figure_id, "object_type": object_type, "source_object_id": source_object_id,
        "figure_coordinates": "FIGURE_IMAGE_PX_TOP_LEFT", "polygon_coordinates": polygon_coordinates,
        "multi_polygon_coordinates": multi_polygon_coordinates, "polygon_holes": polygon_holes or [],
        "bbox_figure": list(geometry_bbox), "mask_path": str(path.resolve()), "mask_sha256": sha256_file(path),
        "generation_method": generation_method, "confidence": confidence, "provenance": [f"{mask_id}:geometry"],
        "review_status": review_status,
        "representation": representation,
    }
    return record, canvas


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    midpoint = len(ordered) // 2
    return (ordered[midpoint] + ordered[~midpoint]) / 2.0


def _components_from_binary(bits: bytearray, width: int, height: int) -> list[dict[str, Any]]:
    """Return every ink component; deliberately never choose only the largest."""

    visited = bytearray(len(bits))
    components: list[dict[str, Any]] = []
    for start, present in enumerate(bits):
        if not present or visited[start]:
            continue
        queue: deque[int] = deque([start])
        visited[start] = 1
        count = 0
        min_x = max_x = start % width
        min_y = max_y = start // width
        while queue:
            index = queue.popleft()
            x, y = index % width, index // width
            count += 1
            min_x, max_x = min(min_x, x), max(max_x, x)
            min_y, max_y = min(min_y, y), max(max_y, y)
            for neighbour_y in range(max(0, y - 1), min(height, y + 2)):
                for neighbour_x in range(max(0, x - 1), min(width, x + 2)):
                    neighbour = neighbour_y * width + neighbour_x
                    if bits[neighbour] and not visited[neighbour]:
                        visited[neighbour] = 1
                        queue.append(neighbour)
        components.append({"bbox": (min_x, min_y, max_x + 1, max_y + 1), "pixel_count": count})
    return components


def _component_adjacency(components: list[dict[str, Any]]) -> tuple[float, int]:
    """Estimate local drawing scale and report proximity links among all components."""

    if not components:
        return 1.0, 0
    heights = [max(1, item["bbox"][3] - item["bbox"][1]) for item in components]
    widths = [max(1, item["bbox"][2] - item["bbox"][0]) for item in components]
    character_height = _median([float(value) for value in heights])
    stroke_width = max(1.0, sqrt(sum(item["pixel_count"] for item in components) / max(1.0, sum(2 * (width + height) for width, height in zip(widths, heights)))))
    adjacency_gap = max(1.0, min(character_height * 0.35, max(widths + heights) * 0.20))
    edge_count = 0
    for left_index, left in enumerate(components):
        lx0, ly0, lx1, ly1 = left["bbox"]
        for right in components[left_index + 1:]:
            rx0, ry0, rx1, ry1 = right["bbox"]
            dx = max(lx0 - rx1, rx0 - lx1, 0)
            dy = max(ly0 - ry1, ry0 - ly1, 0)
            if max(dx, dy) <= adjacency_gap:
                edge_count += 1
    return max(stroke_width, character_height * 0.08), edge_count


def _component_gap(left: tuple[int, int, int, int], right: tuple[int, int, int, int]) -> float:
    return float(max(left[0] - right[2], right[0] - left[2], 0, left[1] - right[3], right[1] - left[3], 0))


def _seed_connected_components(
    components: list[dict[str, Any]],
    *,
    anchor_bbox_local: tuple[float, float, float, float],
) -> list[dict[str, Any]]:
    """Keep the component graph evidenced by the detector's original seed.

    The analysis window may be larger than the seed to recover a clipped atom
    label or bond.  It must not therefore absorb an unrelated result line or
    a neighbouring molecule merely because they are also ink on the page.
    This is graph selection from existing pixels, not a largest-component
    shortcut and not a hand-completed molecular mask.
    """

    if not components:
        return []
    anchors = [
        index for index, item in enumerate(components)
        if _intersection_area(tuple(float(value) for value in item["bbox"]), anchor_bbox_local) > 0
    ]
    if not anchors:
        ax, ay = center(anchor_bbox_local)
        anchors = [min(range(len(components)), key=lambda index: (center(components[index]["bbox"])[0] - ax) ** 2 + (center(components[index]["bbox"])[1] - ay) ** 2)]
    heights = [max(1, item["bbox"][3] - item["bbox"][1]) for item in components]
    widths = [max(1, item["bbox"][2] - item["bbox"][0]) for item in components]
    # Current Figure character/bond scale, not a page-specific pixel gap.
    adjacency_gap = max(1.0, _median([float(value) for value in heights]) * 0.75, _median([float(value) for value in widths]) * 0.35)
    selected = set(anchors)
    queue: deque[int] = deque(anchors)
    while queue:
        index = queue.popleft()
        for candidate, item in enumerate(components):
            if candidate in selected:
                continue
            if _component_gap(components[index]["bbox"], item["bbox"]) <= adjacency_gap:
                selected.add(candidate)
                queue.append(candidate)
    return [item for index, item in enumerate(components) if index in selected]


def _derive_ink_target_mask(
    *,
    figure_image: Image.Image,
    detector_box: tuple[float, float, float, float],
    exclusion_masks: list[Image.Image],
    anchor_bbox: tuple[float, float, float, float] | None = None,
) -> tuple[Image.Image | None, dict[str, Any]]:
    """Derive a conservative target shape from original Figure pixels.

    The detector geometry bounds the search, but every retained target pixel
    comes from the original Figure after known non-target masks are removed.
    Components are retained as a graph rather than selecting a largest blob,
    which preserves disconnected atom-character and bond-line evidence.
    """

    x0, y0 = max(0, int(detector_box[0])), max(0, int(detector_box[1]))
    x1, y1 = min(figure_image.width, int(detector_box[2] + 0.999)), min(figure_image.height, int(detector_box[3] + 0.999))
    if x1 <= x0 or y1 <= y0:
        return None, {"shape_status": "ROI_MASK_UNRESOLVED", "reason": "DETECTOR_BBOX_EMPTY"}
    region = figure_image.crop((x0, y0, x1, y1)).convert("RGB")
    width, height = region.size
    pixels = list(region.get_flattened_data())
    stride = max(1, len(pixels) // 4096)
    sample = pixels[::stride]
    background = tuple(_median([float(pixel[channel]) for pixel in sample]) for channel in range(3))
    deviations = [max(abs(pixel[channel] - background[channel]) for channel in range(3)) for pixel in sample]
    # Both thresholds derive from the current Figure's sampled background;
    # they are not page-specific fixed intensity cut-offs.
    deviation_median = _median(deviations)
    deviation_mad = _median([abs(value - deviation_median) for value in deviations])
    threshold = max(1.0, deviation_median + 3.0 * deviation_mad)
    bits = bytearray(width * height)
    for index, pixel in enumerate(pixels):
        absolute_x, absolute_y = x0 + (index % width), y0 + (index // width)
        if any(mask.getpixel((absolute_x, absolute_y)) for mask in exclusion_masks):
            continue
        if max(abs(pixel[channel] - background[channel]) for channel in range(3)) >= threshold:
            bits[index] = 1
    components = _components_from_binary(bits, width, height)
    if anchor_bbox is not None:
        local_anchor = (
            max(0.0, anchor_bbox[0] - x0), max(0.0, anchor_bbox[1] - y0),
            min(float(width), anchor_bbox[2] - x0), min(float(height), anchor_bbox[3] - y0),
        )
        components = _seed_connected_components(components, anchor_bbox_local=local_anchor)
        retained = bytearray(width * height)
        for item in components:
            bx0, by0, bx1, by1 = item["bbox"]
            for local_y in range(by0, by1):
                offset = local_y * width
                for local_x in range(bx0, bx1):
                    index = offset + local_x
                    if bits[index]:
                        retained[index] = 1
        bits = retained
    ink_pixels = sum(item["pixel_count"] for item in components)
    minimum_ink = max(1, int(sqrt(max(1, width * height)) * 0.15))
    if ink_pixels < minimum_ink:
        return None, {"shape_status": "ROI_MASK_UNRESOLVED", "reason": "INSUFFICIENT_PIXEL_DERIVED_INK", "ink_pixel_count": ink_pixels, "minimum_ink_pixel_count": minimum_ink, "background_rgb": list(background), "ink_threshold": threshold}
    local = Image.new("L", (width, height), 0)
    local.putdata([255 if value else 0 for value in bits])
    local_mask = local.convert("1")
    canvas = Image.new("1", figure_image.size, 0)
    canvas.paste(local_mask, (x0, y0))
    stroke_width, adjacency_edges = _component_adjacency(components)
    component_heights = [max(1, item["bbox"][3] - item["bbox"][1]) for item in components]
    component_widths = [max(1, item["bbox"][2] - item["bbox"][0]) for item in components]
    return canvas, {
        "shape_status": "ROI_MASK_PIXEL_DERIVED", "generation_method": "ORIGINAL_FIGURE_INK_MINUS_EXCLUSION_MASKS_COMPONENT_ADJACENCY",
        "ink_pixel_count": ink_pixels, "component_count": len(components), "component_adjacency_edge_count": adjacency_edges,
        "estimated_stroke_width": stroke_width, "estimated_atom_character_height": _median([float(value) for value in component_heights]),
        "estimated_typical_bond_length": _median([sqrt(float(width * height)) for width, height in zip(component_widths, component_heights)]),
        "background_rgb": list(background), "ink_threshold": threshold,
    }


def _recover_target_mask(
    *,
    figure_image: Image.Image,
    detector_box: tuple[float, float, float, float],
    exclusion_masks: list[Image.Image],
    analysis_bounds: tuple[float, float, float, float] | None = None,
) -> tuple[Image.Image | None, dict[str, Any]]:
    """Retry target-shape extraction in an evidence-bounded larger window.

    The recovery window is derived from this target's detector extent and is
    clipped to the actual source image.  It supplies more *observed* source
    pixels to the pixel-mask extractor; it never draws or completes a bond.
    """

    figure_bounds = (0.0, 0.0, float(figure_image.width), float(figure_image.height))
    evidence_bounds = _clip(analysis_bounds, figure_bounds) if analysis_bounds is not None else figure_bounds
    expanded = _clip(_expand(detector_box, 0.25), evidence_bounds)
    if expanded[2] <= expanded[0] or expanded[3] <= expanded[1]:
        return None, {
            "shape_status": "TARGET_MASK_UNRESOLVED",
            "recovery_status": "TARGET_MASK_UNRESOLVED",
            "reason": "RECOVERY_ANALYSIS_REGION_EMPTY",
            "attempts": [{"source": "EXPANDED_ORIGINAL_FIGURE_ANALYSIS_REGION", "status": "EMPTY", "bbox": list(expanded)}],
        }
    mask, detail = _derive_ink_target_mask(
        figure_image=figure_image, detector_box=expanded, exclusion_masks=exclusion_masks, anchor_bbox=detector_box,
    )
    attempt = {"source": "EXPANDED_ORIGINAL_FIGURE_ANALYSIS_REGION", "status": "RECOVERED" if mask is not None else "FAILED", "bbox": list(expanded), "detail": detail}
    if mask is None:
        return None, {
            "shape_status": "TARGET_MASK_UNRESOLVED",
            "recovery_status": "TARGET_MASK_UNRESOLVED",
            "reason": str(detail.get("reason") or "PIXEL_DERIVED_MASK_UNAVAILABLE"),
            "attempts": [attempt],
        }
    return mask, {
        **detail,
        "shape_status": "ROI_MASK_PIXEL_DERIVED",
        "recovery_status": "TARGET_MASK_RECOVERED",
        "source_priority": "EXPANDED_ORIGINAL_FIGURE_PIXEL_DERIVED_COMPONENT_ADJACENCY",
        "attempts": [attempt],
    }


def _detector_declared_shape(detection: dict[str, Any], figure_size: tuple[int, int]) -> dict[str, Any] | None:
    """Read only explicit Figure-coordinate segmentation/polygon evidence."""

    sources = [detection, detection.get("raw_response") if isinstance(detection.get("raw_response"), dict) else {}]
    for source in sources:
        coordinate_system = str(source.get("coordinate_system") or "")
        mask_path = source.get("segmentation_mask_path") or source.get("mask_path")
        if isinstance(mask_path, str) and "FIGURE" in coordinate_system.upper() and Path(mask_path).is_file():
            with Image.open(mask_path) as mask:
                if mask.size == figure_size:
                    return {"source_binary_mask": mask.convert("1").copy(), "generation_method": "STRUCTURE_DETECTOR_SEGMENTATION_MASK", "review_status": "ROI_MASK_SEGMENTATION_CONFIRMED"}
        polygons = source.get("multi_polygon_coordinates") or source.get("polygons")
        polygon = source.get("polygon_coordinates") or source.get("polygon")
        if "FIGURE" not in coordinate_system.upper():
            continue
        if isinstance(polygons, list) and polygons and all(isinstance(item, list) for item in polygons):
            return {"multi_polygon_coordinates": polygons, "generation_method": "STRUCTURE_DETECTOR_MULTI_POLYGON", "review_status": "ROI_MASK_SEGMENTATION_CONFIRMED"}
        if isinstance(polygon, list) and polygon and all(isinstance(item, list) and len(item) == 2 for item in polygon):
            return {"polygon_coordinates": polygon, "generation_method": "STRUCTURE_DETECTOR_POLYGON", "review_status": "ROI_MASK_SEGMENTATION_CONFIRMED"}
    return None


def _project_mask(
    *,
    mask_record: dict[str, Any],
    source_mask: Image.Image,
    crop_raster_bbox: list[int] | None,
    crop_path: Path | None,
    output_dir: Path,
    target_mask_id: str,
) -> dict[str, Any]:
    """Project a Figure mask into raw-crop coordinates using translation only."""

    if crop_raster_bbox is None or crop_path is None:
        return {"mask_id": mask_record["mask_id"], "projection_status": "COORDINATE_TRANSFORM_INVALID", "reason": "RAW_RECTANGULAR_CROP_UNAVAILABLE"}
    x0, y0, x1, y1 = crop_raster_bbox
    expected_size = (x1 - x0, y1 - y0)
    if not crop_path.is_file():
        return {"mask_id": mask_record["mask_id"], "projection_status": "COORDINATE_TRANSFORM_INVALID", "reason": "RAW_RECTANGULAR_CROP_UNAVAILABLE"}
    with Image.open(crop_path) as raw_crop:
        if raw_crop.size != expected_size:
            return {"mask_id": mask_record["mask_id"], "projection_status": "MASK_DIMENSION_MISMATCH", "reason": "RAW_CROP_DIMENSION_MISMATCH"}
    if source_mask.size[0] < x1 or source_mask.size[1] < y1:
        return {"mask_id": mask_record["mask_id"], "projection_status": "MASK_PROJECTION_OUT_OF_BOUNDS", "reason": "FIGURE_MASK_DOES_NOT_COVER_CROP"}
    projected = source_mask.crop((x0, y0, x1, y1))
    if projected.size != expected_size:
        return {"mask_id": mask_record["mask_id"], "projection_status": "MASK_DIMENSION_MISMATCH", "reason": "CROP_MASK_DIMENSION_MISMATCH"}
    mask_box = _box(mask_record.get("bbox_figure"))
    target_outside = mask_record["mask_id"] == target_mask_id and (mask_box is None or not _contained(mask_box, (float(x0), float(y0), float(x1), float(y1))))
    projection_path = output_dir / f"{mask_record['mask_id']}.png"
    projection_path.parent.mkdir(parents=True, exist_ok=True)
    projected.save(projection_path, format="PNG", optimize=False)
    return {
        "mask_id": mask_record["mask_id"], "object_type": mask_record["object_type"], "source_mask_sha256": mask_record["mask_sha256"],
        "projection_path": str(projection_path.resolve()), "projection_sha256": sha256_file(projection_path),
        "projection_status": "MASK_PROJECTION_OUT_OF_BOUNDS" if target_outside else "MASK_PROJECTION_PASS",
        "crop_coordinate_transform": {"translation": [-x0, -y0], "scale": [1.0, 1.0], "inverse_translation": [x0, y0], "crop_raster_bbox_figure": crop_raster_bbox},
        "mask_size": list(projected.size), "crop_size": list(expected_size), "reversible": True,
    }


def _make_review_overlay(*, raw_crop_path: Path | None, projection_rows: list[dict[str, Any]], output_path: Path) -> str | None:
    """Create a review-only overlay; it is never a model input artifact."""

    if raw_crop_path is None or not raw_crop_path.is_file():
        return None
    with Image.open(raw_crop_path) as raw:
        image = raw.convert("RGBA")
    colors = {
        "TARGET_STRUCTURE_MASK": (0, 180, 0, 80), "NEIGHBOR_STRUCTURE_MASK": (220, 0, 0, 88),
        "RESULT_TEXT_MASK": (255, 160, 0, 88), "CONDITION_TEXT_MASK": (180, 0, 200, 88),
        "ARROW_MASK": (0, 100, 255, 88), "CAPTION_MASK": (120, 120, 120, 88), "TABLE_LINE_MASK": (100, 100, 100, 88),
        "UNKNOWN_OBJECT_MASK": (255, 255, 0, 88),
    }
    for row in projection_rows:
        path = Path(str(row.get("projection_path") or ""))
        if row.get("projection_status") != "MASK_PROJECTION_PASS" or not path.is_file():
            continue
        with Image.open(path) as mask:
            color = Image.new("RGBA", image.size, colors.get(str(row.get("object_type")), colors["UNKNOWN_OBJECT_MASK"]))
            image.alpha_composite(Image.composite(color, Image.new("RGBA", image.size, (0, 0, 0, 0)), mask.convert("L")))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path, format="PNG", optimize=False)
    return str(output_path.resolve())


def _projected_mask_bounds(row: dict[str, Any]) -> tuple[int, int, int, int] | None:
    """Return observed non-zero mask bounds in raw-crop pixels, if available."""

    if row.get("projection_status") != "MASK_PROJECTION_PASS":
        return None
    path = Path(str(row.get("projection_path") or ""))
    if not path.is_file():
        return None
    with Image.open(path) as image:
        observed = image.convert("L").getbbox()
    return tuple(int(value) for value in observed) if observed is not None else None


def _projected_mask_pixels(row: dict[str, Any]) -> tuple[Image.Image, int] | None:
    if row.get("projection_status") != "MASK_PROJECTION_PASS":
        return None
    path = Path(str(row.get("projection_path") or ""))
    if not path.is_file():
        return None
    with Image.open(path) as image:
        mask = image.convert("1").copy()
    return mask, sum(1 for value in mask.get_flattened_data() if value)


def _manhattan_mask_distance(target: Image.Image, other: Image.Image) -> int | None:
    """Exact pixel-grid distance without treating bounding boxes as evidence."""

    if target.size != other.size:
        return None
    width, height = target.size
    target_values = [1 if value else 0 for value in target.get_flattened_data()]
    other_values = [1 if value else 0 for value in other.get_flattened_data()]
    if not any(target_values) or not any(other_values):
        return None
    infinity = width + height + 1
    distances = [0 if value else infinity for value in other_values]
    for y in range(height):
        row = y * width
        for x in range(width):
            index = row + x
            if distances[index] == 0:
                continue
            best = distances[index]
            if x:
                best = min(best, distances[index - 1] + 1)
            if y:
                best = min(best, distances[index - width] + 1)
            distances[index] = best
    for y in range(height - 1, -1, -1):
        row = y * width
        for x in range(width - 1, -1, -1):
            index = row + x
            if distances[index] == 0:
                continue
            best = distances[index]
            if x + 1 < width:
                best = min(best, distances[index + 1] + 1)
            if y + 1 < height:
                best = min(best, distances[index + width] + 1)
            distances[index] = best
    return min(distance for distance, present in zip(distances, target_values) if present)


def _dynamic_padding(target_mask: Image.Image, shape_metrics: dict[str, Any] | None) -> dict[str, float]:
    bounds = target_mask.convert("L").getbbox()
    if bounds is None:
        return {side: 0.0 for side in ("left", "right", "top", "bottom")}
    width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    metadata = shape_metrics or {}
    stroke = float(metadata.get("estimated_stroke_width") or max(1.0, sqrt(max(1.0, width * height)) * 0.02))
    character_height = float(metadata.get("estimated_atom_character_height") or max(1.0, min(width, height) * 0.12))
    bond_length = float(metadata.get("estimated_typical_bond_length") or sqrt(max(1.0, width * height)) * 0.20)
    required = max(1.0, stroke * 2.0, character_height * 0.25, bond_length * 0.15)
    return {side: required for side in ("left", "right", "top", "bottom")}


class CropQualityGate:
    """Pixel-aware delivery QC for unmodified rectangular source crops.

    The gate intentionally does not identify or alter a molecule.  It checks
    whether original-image ink reaches a crop edge (a necessary warning for a
    bond endpoint, atom label such as Br/Cl/OH/OMe/Me/Ph/CF3, or a stereo
    marker) and records why a crop is not safe to hand to OCSR.  OCR tokens,
    when a caller has them, can strengthen this evidence; missing OCR never
    causes a fictitious label identity to be reported.
    """

    @staticmethod
    def inspect(*, raw_crop_path: Path | None, required_padding: dict[str, float]) -> dict[str, Any]:
        if raw_crop_path is None or not raw_crop_path.is_file():
            return {"status": "CROP_REVIEW_REQUIRED", "reasons": ["SOURCE_IMAGE_UNAVAILABLE"], "metrics": {"image_edge_check": "UNAVAILABLE"}}
        with Image.open(raw_crop_path) as source:
            image = source.convert("RGB")
        width, height = image.size
        if width < 2 or height < 2:
            return {"status": "CROP_REVIEW_REQUIRED", "reasons": ["CROP_GEOMETRY_INVALID"], "metrics": {"image_size": [width, height]}}
        pixels = list(image.get_flattened_data())
        corners = [pixels[0], pixels[width - 1], pixels[(height - 1) * width], pixels[-1]]
        background = tuple(_median([float(item[channel]) for item in corners]) for channel in range(3))
        all_deviation = [max(abs(pixel[channel] - background[channel]) for channel in range(3)) for pixel in pixels[::max(1, len(pixels) // 4096)]]
        median_deviation = _median(all_deviation)
        mad = _median([abs(value - median_deviation) for value in all_deviation])
        threshold = max(1.0, median_deviation + 3.0 * mad)
        edge_band = max(1, int(ceil(max(required_padding.values(), default=1.0) * 0.25)))
        sides = {
            "left": [(x, y) for x in range(edge_band) for y in range(height)],
            "right": [(x, y) for x in range(max(0, width - edge_band), width) for y in range(height)],
            "top": [(x, y) for y in range(edge_band) for x in range(width)],
            "bottom": [(x, y) for y in range(max(0, height - edge_band), height) for x in range(width)],
        }
        edge_ink: dict[str, int] = {}
        chromatic_edge_ink: dict[str, int] = {}
        for side, points in sides.items():
            ink = 0
            chromatic = 0
            for x, y in points:
                red, green, blue = pixels[y * width + x]
                if max(abs(red - background[0]), abs(green - background[1]), abs(blue - background[2])) >= threshold:
                    ink += 1
                    if max(red, green, blue) - min(red, green, blue) > threshold:
                        chromatic += 1
            edge_ink[side] = ink
            chromatic_edge_ink[side] = chromatic
        touching = [side for side, count in edge_ink.items() if count]
        reasons: list[str] = []
        for side in touching:
            reasons.extend([
                f"EDGE_STRUCTURE_INK_{side.upper()}",
                f"OUTWARD_BOND_OR_LABEL_ENDPOINT_{side.upper()}",
                f"CHEMICAL_LABEL_TRUNCATION_RISK_{side.upper()}",
            ])
            if chromatic_edge_ink[side]:
                reasons.append(f"STEREO_OR_COLORED_ANNOTATION_EDGE_RISK_{side.upper()}")
        return {
            "status": "CROP_QC_PASS" if not reasons else "CROP_REVIEW_REQUIRED",
            "reasons": reasons,
            "metrics": {
                "image_edge_check": "PIXEL_DERIVED_ORIGINAL_CROP",
                "image_size": [width, height],
                "estimated_background_rgb": list(background),
                "ink_threshold": threshold,
                "edge_band_pixels": edge_band,
                "edge_ink_pixels_by_side": edge_ink,
                "chromatic_edge_ink_pixels_by_side": chromatic_edge_ink,
                "chemical_label_check": "EDGE_INK_PROXY_FOR_BR_CL_OH_OME_ME_PH_CF3_AND_OTHER_ATOM_TEXT",
                "chemical_label_ocr_tokens_available": False,
            },
        }


def _mask_side(target_bounds: tuple[int, int, int, int], other_bounds: tuple[int, int, int, int]) -> str:
    target_x, target_y = (target_bounds[0] + target_bounds[2]) / 2.0, (target_bounds[1] + target_bounds[3]) / 2.0
    other_x, other_y = (other_bounds[0] + other_bounds[2]) / 2.0, (other_bounds[1] + other_bounds[3]) / 2.0
    if abs(other_x - target_x) >= abs(other_y - target_y):
        return "left" if other_x < target_x else "right"
    return "top" if other_y < target_y else "bottom"


def _pixelwise_mask_qc(
    *,
    crop_box: tuple[float, float, float, float] | None,
    allowed: tuple[float, float, float, float],
    target_mask: dict[str, Any],
    projection_rows: list[dict[str, Any]],
    shape_metrics: dict[str, Any] | None,
    source_target_bounds: tuple[int, int, int, int] | None = None,
    source_bounds: tuple[float, float, float, float] | None = None,
    source_level: str = "CURRENT_FIGURE_IMAGE",
    raw_crop_path: Path | None = None,
) -> dict[str, Any]:
    """Use actual mask pixels—not bbox intersections—for final crop QC."""

    if crop_box is None:
        return {"crop_status": "CROP_REVIEW_REQUIRED", "reasons": ["SAFE_RECTANGLE_NOT_FOUND"], "metrics": {}, "target_mask_status": "ROI_MASK_UNRESOLVED", "ready_for_structure_extraction": False}
    target_extends_beyond_crop = source_target_bounds is not None and not _contained(
        (float(source_target_bounds[0]), float(source_target_bounds[1]), float(source_target_bounds[2]), float(source_target_bounds[3])), crop_box
    )
    target_row = next((row for row in projection_rows if row.get("mask_id") == target_mask.get("mask_id")), None)
    target_loaded = _projected_mask_pixels(target_row) if target_row is not None else None
    if target_loaded is None:
        reasons = ["MASK_EVIDENCE_INSUFFICIENT"]
        if target_extends_beyond_crop:
            reasons.append("TARGET_STRUCTURE_TRUNCATED")
        return {"crop_status": "CROP_REVIEW_REQUIRED", "reasons": reasons, "metrics": {"structure_completeness_status": "TARGET_STRUCTURE_TRUNCATED" if target_extends_beyond_crop else "TARGET_MASK_UNRESOLVED", "current_source_level": source_level}, "target_mask_status": str(target_mask.get("review_status") or "ROI_MASK_UNRESOLVED"), "ready_for_structure_extraction": False}
    target_image, target_pixels = target_loaded
    target_bounds = target_image.convert("L").getbbox()
    if target_bounds is None or target_pixels == 0:
        return {"crop_status": "CROP_REVIEW_REQUIRED", "reasons": ["ROI_MASK_UNRESOLVED"], "metrics": {}, "target_mask_status": "ROI_MASK_UNRESOLVED", "ready_for_structure_extraction": False}
    width, height = target_image.size
    target_bounds = tuple(int(value) for value in target_bounds)
    margins = {"left": float(target_bounds[0]), "right": float(width - target_bounds[2]), "top": float(target_bounds[1]), "bottom": float(height - target_bounds[3])}
    required_padding = _dynamic_padding(target_image, shape_metrics)
    reasons: list[str] = []
    declared_mask_status = str(target_mask.get("review_status") or "ROI_MASK_UNRESOLVED")
    if declared_mask_status == "ROI_MASK_APPROXIMATE":
        reasons.append("TARGET_MASK_APPROXIMATE_REVIEW_REQUIRED")
    elif declared_mask_status == "TARGET_MASK_UNRESOLVED":
        reasons.append("TARGET_MASK_UNRESOLVED")
    if target_extends_beyond_crop:
        reasons.append("TARGET_STRUCTURE_TRUNCATED")
    ink_touch_sides: list[str] = []
    padding_shortfall_sides: list[str] = []
    for side, margin in margins.items():
        if margin <= 0:
            ink_touch_sides.append(side)
            reasons.extend(["TARGET_INK_BORDER_TOUCH", f"TARGET_INK_BORDER_TOUCH_{side.upper()}"])
        elif margin < required_padding[side]:
            padding_shortfall_sides.append(side)
            reasons.extend(["TARGET_SAFE_MARGIN_SHORTFALL", f"TARGET_SAFE_MARGIN_SHORTFALL_{side.upper()}"])
    contamination_pixels: dict[str, int] = defaultdict(int)
    contamination_distances: dict[str, int | None] = {}
    nearest_blocker: dict[str, dict[str, Any]] = {}
    projection_failures = [row for row in projection_rows if row.get("projection_status") != "MASK_PROJECTION_PASS"]
    for row in projection_rows:
        if row.get("mask_id") == target_mask.get("mask_id"):
            continue
        loaded = _projected_mask_pixels(row)
        if loaded is None:
            continue
        mask_image, pixel_count = loaded
        if not pixel_count:
            continue
        object_type = str(row.get("object_type") or "UNKNOWN_OBJECT_MASK")
        contamination_pixels[object_type] += pixel_count
        other_bounds = mask_image.convert("L").getbbox()
        distance = _manhattan_mask_distance(target_image, mask_image)
        contamination_distances[str(row.get("mask_id"))] = distance
        if other_bounds is not None:
            side = _mask_side(target_bounds, tuple(int(value) for value in other_bounds))
            previous = nearest_blocker.get(side)
            if previous is None or (distance is not None and distance < previous["pixel_distance"]):
                nearest_blocker[side] = {"mask_id": row.get("mask_id"), "object_type": object_type, "pixel_distance": distance, "mask_bbox_crop": list(other_bounds)}
    if contamination_pixels.get("NEIGHBOR_STRUCTURE_MASK", 0):
        reasons.append("NEIGHBOR_STRUCTURE_CONTAMINATION")
    if contamination_pixels.get("RESULT_TEXT_MASK", 0):
        reasons.append("RESULT_TEXT_CONTAMINATION")
    if any(contamination_pixels.get(kind, 0) for kind in ("CONDITION_TEXT_MASK", "ARROW_MASK", "CAPTION_MASK", "TABLE_LINE_MASK", "UNKNOWN_OBJECT_MASK")):
        reasons.append("CONDITION_TEXT_CONTAMINATION")
    if projection_failures:
        reasons.append("MASK_EVIDENCE_INSUFFICIENT")
    target_bbox_figure = [crop_box[0] + target_bounds[0], crop_box[1] + target_bounds[1], crop_box[0] + target_bounds[2], crop_box[1] + target_bounds[3]]
    available_padding = {"left": crop_box[0] - allowed[0], "right": allowed[2] - crop_box[2], "top": crop_box[1] - allowed[1], "bottom": allowed[3] - crop_box[3]}
    source_boundary_sides: list[str] = []
    if source_target_bounds is not None and source_bounds is not None:
        sx0, sy0, sx1, sy1 = source_target_bounds
        bx0, by0, bx1, by1 = source_bounds
        if sx0 <= bx0:
            source_boundary_sides.append("left")
        if sx1 >= bx1:
            source_boundary_sides.append("right")
        if sy0 <= by0:
            source_boundary_sides.append("top")
        if sy1 >= by1:
            source_boundary_sides.append("bottom")
    if source_boundary_sides:
        reasons.append("SOURCE_BOUNDARY_LIMITED")
        if source_level == "CURRENT_FIGURE_IMAGE":
            reasons.append("FIGURE_IMAGE_BOUNDARY_LIMITED")
        elif source_level in {"PARENT_PAGE_RASTER", "HIGH_RESOLUTION_PDF_PAGE"}:
            reasons.append("PAGE_IMAGE_BOUNDARY_LIMITED")
    completeness_status = "TARGET_STRUCTURE_TRUNCATED" if target_extends_beyond_crop else ("TARGET_INK_BORDER_TOUCH" if ink_touch_sides else "TARGET_INK_COMPLETE_WITHIN_CROP")
    padding_status = "TARGET_SAFE_MARGIN_SHORTFALL" if padding_shortfall_sides else "TARGET_SAFE_MARGIN_SUFFICIENT"
    metrics = {
        "target_mask_pixels": target_pixels, "target_mask_bounds_crop": list(target_bounds), "target_mask_bbox_figure": target_bbox_figure,
        "target_margins": margins, "required_padding_by_side": required_padding, "available_padding_by_side": available_padding,
        "allowed_layout_boundary_by_side": {"left": allowed[0], "right": allowed[2], "top": allowed[1], "bottom": allowed[3]},
        "contamination_pixels_by_type": dict(contamination_pixels), "target_to_contamination_pixel_distance": contamination_distances,
        "nearest_blocker_by_side": nearest_blocker, "mask_used_for_model_input": False,
        "structure_completeness_status": completeness_status,
        "padding_status": padding_status,
        "target_ink_border_touch_sides": ink_touch_sides,
        "target_safe_margin_shortfall_sides": padding_shortfall_sides,
        "source_boundary_sides": source_boundary_sides,
        "current_source_level": source_level,
    }
    edge_gate = CropQualityGate.inspect(raw_crop_path=raw_crop_path, required_padding=required_padding)
    reasons.extend(edge_gate["reasons"])
    metrics["source_crop_edge_quality"] = edge_gate["metrics"]
    status = "CROP_QC_PASS" if not reasons and edge_gate["status"] == "CROP_QC_PASS" else "CROP_REVIEW_REQUIRED"
    return {"crop_status": status, "reasons": sorted(set(reasons)), "metrics": metrics, "target_mask_status": declared_mask_status, "ready_for_structure_extraction": status == "CROP_QC_PASS"}


def _boundary_diagnostic(
    *,
    task_id: str,
    figure_id: str,
    qc: dict[str, Any] | None,
    source_extent: SourceExtent | None,
    strict_allowed: tuple[float, float, float, float] | None,
    final_crop_box: tuple[float, float, float, float] | None,
    target_mask_status: str,
) -> dict[str, Any]:
    """Describe why a crop stopped without equating short margins to clipping."""

    metrics = qc.get("metrics", {}) if isinstance(qc, dict) and isinstance(qc.get("metrics"), dict) else {}
    reasons = set(qc.get("reasons", []) if isinstance(qc, dict) else [])
    structure_status = str(metrics.get("structure_completeness_status") or ("TARGET_MASK_UNRESOLVED" if target_mask_status == "TARGET_MASK_UNRESOLVED" else "TARGET_INK_COMPLETE_WITHIN_CROP"))
    padding_status = str(metrics.get("padding_status") or ("TARGET_SAFE_MARGIN_SHORTFALL" if "TARGET_SAFE_MARGIN_SHORTFALL" in reasons else "TARGET_SAFE_MARGIN_SUFFICIENT"))
    boundary_status: list[str] = []
    if "TARGET_INK_BORDER_TOUCH" in reasons:
        boundary_status.append("TARGET_INK_BORDER_TOUCH")
    if "TARGET_SAFE_MARGIN_SHORTFALL" in reasons:
        boundary_status.append("TARGET_SAFE_MARGIN_SHORTFALL")
    if source_extent is not None and final_crop_box is not None and ({"TARGET_SAFE_MARGIN_SHORTFALL", "TARGET_INK_BORDER_TOUCH"} & reasons):
        bounds = source_extent.bounds
        if any(abs(final_crop_box[index] - bounds[index]) < 1e-6 for index in range(4)):
            boundary_status.append("SOURCE_BOUNDARY_LIMITED")
            boundary_status.append("FIGURE_IMAGE_BOUNDARY_LIMITED" if source_extent.level == "CURRENT_FIGURE_IMAGE" else "PAGE_IMAGE_BOUNDARY_LIMITED")
        if strict_allowed is not None and not _contained(final_crop_box, strict_allowed):
            boundary_status.append("LAYOUT_BOUNDARY_RELAXED_RECROP")
    if "TARGET_STRUCTURE_TRUNCATED" in reasons:
        structure_status = "TARGET_STRUCTURE_TRUNCATED"
    if not boundary_status:
        boundary_status.append("NO_BOUNDARY_LIMIT")
    return {
        "task_id": task_id,
        "figure_id": figure_id,
        "structure_completeness_status": structure_status,
        "padding_status": padding_status,
        "boundary_status": sorted(set(boundary_status)),
        "current_source_level": source_extent.level if source_extent else "CURRENT_FIGURE_IMAGE",
        "target_mask_status": target_mask_status,
        "crop_status": qc.get("crop_status") if isinstance(qc, dict) else "CROP_REVIEW_REQUIRED",
        "crop_qc_reasons": sorted(reasons),
        "diagnostic_ocsr_only": False,
        "release_to_scope": False,
        "release_to_graph": False,
        "release_to_csv": False,
    }


def _diagnostic_eligible(qc: dict[str, Any] | None) -> bool:
    """A failed hard gate may be inspected, never repaired by diagnostics."""

    if not isinstance(qc, dict):
        return False
    reasons = set(qc.get("reasons", []))
    disallowed = {
        "TARGET_INK_BORDER_TOUCH", "TARGET_MASK_UNRESOLVED", "TARGET_MASK_APPROXIMATE_REVIEW_REQUIRED",
        "NEIGHBOR_STRUCTURE_CONTAMINATION", "RESULT_TEXT_CONTAMINATION", "CONDITION_TEXT_CONTAMINATION",
        "MASK_EVIDENCE_INSUFFICIENT",
    }
    return "TARGET_SAFE_MARGIN_SHORTFALL" in reasons and not bool(reasons & disallowed)


def _diagnostic_blind_review(*, response_path: Path | None, task_id: str, variant: str, source_crop_sha256: str) -> dict[str, Any]:
    """Accept a bounded visual observation without allowing model/release edits."""

    if response_path is None or not response_path.is_file():
        return {"visual_review_status": "VISUAL_REVIEW_REQUIRED", "reason": "BLIND_VISUAL_REVIEW_RESPONSE_UNAVAILABLE"}
    value = load_json(response_path)
    reviews = value.get("reviews") if isinstance(value, dict) else None
    key = f"{task_id}:{variant}"
    review = reviews.get(key) if isinstance(reviews, dict) else None
    if not isinstance(review, dict):
        return {"visual_review_status": "VISUAL_REVIEW_REQUIRED", "reason": f"BLIND_VISUAL_REVIEW_MISSING:{key}"}
    if review.get("source_crop_sha256") != source_crop_sha256:
        return {"visual_review_status": "VISUAL_REVIEW_REQUIRED", "reason": "BLIND_VISUAL_REVIEW_SOURCE_HASH_MISMATCH"}
    forbidden = [name for name in review if any(token in name.casefold() for token in ("smiles", "candidate", "release", "arbitration", "bbox"))]
    if forbidden:
        return {"visual_review_status": "VISUAL_REVIEW_REQUIRED", "reason": "BLIND_VISUAL_REVIEW_SCOPE_VIOLATION", "forbidden_fields": sorted(forbidden)}
    fields = {name: review.get(name) for name in _DIAGNOSTIC_VISUAL_FIELDS}
    if any(value is not True and not (name == "stereo_match" and value is None) for name, value in fields.items()):
        return {"visual_review_status": "VISUAL_REVIEW_REQUIRED", "reason": "BLIND_VISUAL_REVIEW_MISMATCH", "fields": fields}
    for key_name in ("missing_in_render", "extra_in_render", "unexplained_difference"):
        value = review.get(key_name, [])
        if not isinstance(value, list) or value:
            return {"visual_review_status": "VISUAL_REVIEW_REQUIRED", "reason": f"BLIND_VISUAL_REVIEW_{key_name.upper()}", "fields": fields}
    return {"visual_review_status": "VISUAL_REVIEW_PASS", "reviewer_model": str(review.get("reviewer_model") or "external-blind-reviewer"), "fields": fields}


class DiagnosticOcsrExecutor:
    """Run existing OCSR/RDKit components as a strictly non-releasing probe."""

    def __init__(self, settings: StructureCropRefinerSettings, output_dir: Path) -> None:
        self.settings = settings
        self.output_dir = output_dir
        self.adapter: Any | None = None
        self.validator: Any | None = None
        self.renderer: Any | None = None
        self.auditor: Any | None = None

    @property
    def configured(self) -> bool:
        return bool(
            self.settings.diagnostic_ocsr_enabled
            and self.settings.diagnostic_molscribe_command
            and self.settings.diagnostic_molscribe_checkpoint is not None
            and self.settings.diagnostic_molscribe_checkpoint.is_file()
            and self.settings.diagnostic_rdkit_command
            and self.settings.diagnostic_rdkit_render_command
            and self.settings.diagnostic_stereo_audit_command
        )

    def start(self) -> None:
        if not self.configured:
            return
        if self.adapter is not None:
            return
        from chem_workflow.modules.ocsr import PersistentMolScribeWorkerAdapter
        from chem_workflow.modules.stereo_evidence import JsonCommandStereoAuditor
        from chem_workflow.modules.validator import JsonCommandRdkitValidationProvider
        from chem_workflow.modules.visual_reviewer import JsonCommandRdkitStructureRenderer

        self.adapter = PersistentMolScribeWorkerAdapter(
            command=self.settings.diagnostic_molscribe_command,
            checkpoint_path=self.settings.diagnostic_molscribe_checkpoint.resolve(),
            inference_timeout_seconds=180,
            startup_timeout_seconds=180,
            model_version="configured-diagnostic",
        )
        self.adapter.start()
        self.validator = JsonCommandRdkitValidationProvider(self.settings.diagnostic_rdkit_command, timeout_seconds=60)
        self.renderer = JsonCommandRdkitStructureRenderer(self.settings.diagnostic_rdkit_render_command, timeout_seconds=60)
        self.auditor = JsonCommandStereoAuditor(self.settings.diagnostic_stereo_audit_command, timeout_seconds=60)

    def close(self) -> None:
        if self.adapter is not None:
            self.adapter.close()
            self.adapter = None

    def run(self, *, task_id: str, crop_path: Path, source_crop_sha256: str) -> dict[str, Any]:
        if self.configured and self.adapter is None:
            self.start()
        if not self.configured or self.adapter is None or self.validator is None or self.renderer is None or self.auditor is None:
            return {"task_id": task_id, "diagnostic_ocsr_only": False, "status": "DIAGNOSTIC_OCSR_NOT_CONFIGURED", "reason": "REAL_MOLSCRIBE_RDKIT_RENDER_STEREO_CONFIGURATION_REQUIRED", "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}
        from chem_workflow.modules.ocsr.candidate_generator import _prepare_variants
        from chem_workflow.modules.ocsr.input_quality import denoise_topology_check

        variants = _prepare_variants(crop_path, self.output_dir / sha256_value({"task": task_id, "crop": source_crop_sha256})[:16], {"RGB", "GRAY", "DENOISE"})
        rows: list[dict[str, Any]] = []
        for variant in ("RGB", "GRAY", "DENOISE"):
            topology = denoise_topology_check(variants["RGB"], variants[variant]) if variant == "DENOISE" else None
            if topology and topology.get("status") == "DENOISE_TOPOLOGY_DAMAGE":
                rows.append({"preprocess_variant": variant, "input_path": str(variants[variant]), "input_sha256": sha256_file(variants[variant]), "status": "SKIPPED", "error_code": "DENOISE_TOPOLOGY_DAMAGE", "denoise_topology_check": topology})
                continue
            model = self.adapter.run(variants[variant], variant, {"request_id": f"diagnostic:{task_id}:{variant}"})
            row: dict[str, Any] = {"preprocess_variant": variant, "input_path": str(variants[variant]), "input_sha256": sha256_file(variants[variant]), "model_name": "MolScribe", "model_status": model.status, "raw_smiles": model.raw_smiles, "confidence": model.confidence, "inference_seconds": model.runtime_seconds, "worker_runtime": getattr(model, "runtime_metadata", None), "error_code": model.error_code, "error_message": model.error_message, "denoise_topology_check": topology}
            canonical: str | None = None
            if model.raw_smiles:
                validation = self.validator.validate_structure({"original_smiles": model.raw_smiles, "emit_inchi": True})
                validation_data = validation.payload if validation.status == "SUCCESS" else {}
                canonical_value = validation_data.get("canonical_smiles_isomeric") if isinstance(validation_data, dict) else None
                canonical = canonical_value if isinstance(canonical_value, str) else None
                row["rdkit_status"] = validation.status
                row["rdkit_error_code"] = validation.error_code
                row["canonical_smiles_isomeric"] = canonical
                if canonical:
                    rendered = self.renderer.render(canonical)
                    if rendered.status == "SUCCESS" and rendered.png_bytes:
                        render_path = self.output_dir / "renders" / f"{sha256_value({'task': task_id, 'variant': variant, 'smiles': canonical})[:20]}.png"
                        render_path.parent.mkdir(parents=True, exist_ok=True)
                        render_path.write_bytes(rendered.png_bytes)
                        row["rdkit_render_path"] = str(render_path.resolve())
                        row["rdkit_render_sha256"] = sha256_file(render_path)
                    stereo = self.auditor.audit(canonical)
                    row["stereo_evidence"] = stereo
            review = _diagnostic_blind_review(response_path=self.settings.diagnostic_visual_review_response, task_id=task_id, variant=variant, source_crop_sha256=source_crop_sha256)
            row["blind_visual_review"] = review
            row["visual_review_status"] = review["visual_review_status"]
            rows.append(row)
        return {"task_id": task_id, "diagnostic_ocsr_only": True, "status": "DIAGNOSTIC_OCSR_REVIEW_REQUIRED", "source_crop_path": str(crop_path.resolve()), "source_crop_sha256": source_crop_sha256, "variants": rows, "visual_review_status": "VISUAL_REVIEW_REQUIRED", "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}


def _expansion_plans(
    *,
    candidate_id: str,
    target_box: tuple[float, float, float, float],
    crop_box: tuple[float, float, float, float] | None,
    allowed: tuple[float, float, float, float],
    contamination_masks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if crop_box is None:
        return [{"crop_candidate_id": candidate_id, "expansion_direction": "UNKNOWN", "requested_padding": None, "allowed_padding": 0.0, "blocking_mask_ids": [], "previous_crop_bbox": None, "new_crop_bbox": None, "expansion_status": "SAFE_EXPANSION_FAILED"}]
    width, height = target_box[2] - target_box[0], target_box[3] - target_box[1]
    directions = {
        "LEFT": (max(width * 0.10, 0.0), max(0.0, crop_box[0] - allowed[0])),
        "RIGHT": (max(width * 0.10, 0.0), max(0.0, allowed[2] - crop_box[2])),
        "TOP": (max(height * 0.10, 0.0), max(0.0, crop_box[1] - allowed[1])),
        "BOTTOM": (max(height * 0.10, 0.0), max(0.0, allowed[3] - crop_box[3])),
    }
    rows: list[dict[str, Any]] = []
    for direction, (requested, allowed_padding) in directions.items():
        blockers: list[str] = []
        blocker_padding = allowed_padding
        for item in contamination_masks:
            box = _box(item.get("bbox_figure"))
            if box is None:
                continue
            # Only a mask in the direction of expansion that overlaps the
            # target's perpendicular span can block that directional plan.
            if direction in {"LEFT", "RIGHT"}:
                perpendicular_overlap = min(box[3], target_box[3]) - max(box[1], target_box[1])
                distance = crop_box[0] - box[2] if direction == "LEFT" else box[0] - crop_box[2]
            else:
                perpendicular_overlap = min(box[2], target_box[2]) - max(box[0], target_box[0])
                distance = crop_box[1] - box[3] if direction == "TOP" else box[1] - crop_box[3]
            if perpendicular_overlap > 0 and distance < blocker_padding:
                blockers.append(str(item["mask_id"]))
                blocker_padding = max(0.0, distance)
        applied = min(requested, allowed_padding, blocker_padding)
        if blockers and applied <= 0:
            status = "COMPLETENESS_CONTAMINATION_CONFLICT"
        elif blockers and applied < requested:
            status = "EXPANSION_LIMITED_BY_NEIGHBOR" if any("NEIGHBOR" in str(item.get("object_type")) for item in contamination_masks if item.get("mask_id") in blockers) else "EXPANSION_LIMITED_BY_TEXT"
        elif allowed_padding <= 0:
            status = "EXPANSION_LIMITED_BY_FIGURE" if crop_box == allowed else "SAFE_EXPANSION_FAILED"
        elif applied < requested:
            status = "EXPANSION_LIMITED_BY_FIGURE"
        else:
            status = "EXPANSION_APPLIED"
        x0, y0, x1, y1 = crop_box
        if direction == "LEFT": x0 -= applied
        elif direction == "RIGHT": x1 += applied
        elif direction == "TOP": y0 -= applied
        else: y1 += applied
        rows.append({"crop_candidate_id": candidate_id, "expansion_direction": direction, "requested_padding": requested, "allowed_padding": min(allowed_padding, blocker_padding), "layout_allowed_padding": allowed_padding, "blocking_mask_ids": blockers, "previous_crop_bbox": list(crop_box), "new_crop_bbox": [x0, y0, x1, y1], "expansion_status": status})
    return rows


def _apply_adaptive_actions(
    crop_box: tuple[float, float, float, float], actions: list[dict[str, Any]], allowed: tuple[float, float, float, float]
) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = crop_box
    for item in actions:
        delta = float(item.get("applied_delta") or 0.0)
        action = str(item.get("action") or "")
        if action == "EXPAND_LEFT": x0 -= delta
        elif action == "EXPAND_RIGHT": x1 += delta
        elif action == "EXPAND_TOP": y0 -= delta
        elif action == "EXPAND_BOTTOM": y1 += delta
        elif action == "SHRINK_LEFT": x0 += delta
        elif action == "SHRINK_RIGHT": x1 -= delta
        elif action == "SHRINK_TOP": y0 += delta
        elif action == "SHRINK_BOTTOM": y1 -= delta
        elif action == "SHIFT_LEFT": x0 -= delta; x1 -= delta
        elif action == "SHIFT_RIGHT": x0 += delta; x1 += delta
        elif action == "SHIFT_UP": y0 -= delta; y1 -= delta
        elif action == "SHIFT_DOWN": y0 += delta; y1 += delta
    return _clip((x0, y0, x1, y1), allowed)


def _plan_adaptive_actions(
    *,
    crop_box: tuple[float, float, float, float],
    allowed: tuple[float, float, float, float],
    qc: dict[str, Any],
) -> tuple[list[dict[str, Any]], str | None]:
    """Choose deterministic side-specific actions from pixel QC evidence."""

    metrics = qc.get("metrics", {}) if isinstance(qc.get("metrics"), dict) else {}
    target_box = _box(metrics.get("target_mask_bbox_figure"))
    margins = metrics.get("target_margins", {}) if isinstance(metrics.get("target_margins"), dict) else {}
    required = metrics.get("required_padding_by_side", {}) if isinstance(metrics.get("required_padding_by_side"), dict) else {}
    blockers = metrics.get("nearest_blocker_by_side", {}) if isinstance(metrics.get("nearest_blocker_by_side"), dict) else {}
    if target_box is None:
        return [], "SAFE_RECTANGLE_NOT_FOUND"
    actions: list[dict[str, Any]] = []
    side_specs = {
        "left": ("EXPAND_LEFT", "SHRINK_LEFT", 0, allowed[0], target_box[0]),
        "right": ("EXPAND_RIGHT", "SHRINK_RIGHT", 2, allowed[2], target_box[2]),
        "top": ("EXPAND_TOP", "SHRINK_TOP", 1, allowed[1], target_box[1]),
        "bottom": ("EXPAND_BOTTOM", "SHRINK_BOTTOM", 3, allowed[3], target_box[3]),
    }
    for side, (expand_action, _shrink_action, index, boundary, target_edge) in side_specs.items():
        deficit = max(0.0, float(required.get(side, 0.0)) - float(margins.get(side, 0.0)))
        if deficit <= 0:
            continue
        blocker = blockers.get(side)
        if blocker is not None:
            return [], "COMPLETENESS_CONTAMINATION_CONFLICT"
        desired = target_edge - float(required.get(side, 0.0)) if side in {"left", "top"} else target_edge + float(required.get(side, 0.0))
        available = (crop_box[index] - boundary) if side in {"left", "top"} else (boundary - crop_box[index])
        if available <= 0 or (side in {"left", "top"} and desired < boundary) or (side in {"right", "bottom"} and desired > boundary):
            return [], "SAFE_RECTANGLE_NOT_FOUND"
        actions.append({"action": expand_action, "side": side, "requested_delta": deficit, "applied_delta": min(deficit, available), "reason": f"TARGET_SAFE_MARGIN_SHORTFALL_{side.upper()}"})
    for side, blocker in blockers.items():
        if side not in side_specs:
            continue
        _expand_action, shrink_action, index, _boundary, target_edge = side_specs[side]
        blocker_bounds = _box(blocker.get("mask_bbox_crop"))
        if blocker_bounds is None:
            continue
        blocker_edge = crop_box[0] + blocker_bounds[2] if side == "left" else crop_box[0] + blocker_bounds[0] if side == "right" else crop_box[1] + blocker_bounds[3] if side == "top" else crop_box[1] + blocker_bounds[1]
        new_boundary = blocker_edge
        future_margin = (target_edge - new_boundary) if side in {"left", "top"} else (new_boundary - target_edge)
        if future_margin < float(required.get(side, 0.0)):
            return [], "COMPLETENESS_CONTAMINATION_CONFLICT"
        current_boundary = crop_box[index]
        delta = abs(new_boundary - current_boundary)
        if delta > 0:
            actions.append({"action": shrink_action, "side": side, "requested_delta": delta, "applied_delta": delta, "reason": f"{blocker.get('object_type', 'UNKNOWN_OBJECT_MASK')}_CONTAMINATION"})
    return actions, None


def refine_crop_until_stable(
    *,
    source_image: Image.Image,
    source_sha256: str,
    figure_id: str,
    task_id: str,
    initial_bbox: tuple[float, float, float, float] | None,
    allowed: tuple[float, float, float, float],
    target_mask: tuple[dict[str, Any], Image.Image],
    contamination_masks: list[tuple[dict[str, Any], Image.Image]],
    shape_metrics: dict[str, Any] | None,
    output_dir: Path,
    max_iterations: int,
    source_level: str = "CURRENT_FIGURE_IMAGE",
) -> dict[str, Any]:
    """Re-crop original pixels, project masks, QC and act until stable.

    No image is edited during this loop.  Every iteration is a fresh
    rectangular crop from ``source_image``; masks are audit/QC evidence only.
    """

    if initial_bbox is None:
        return {"status": "SAFE_RECTANGLE_NOT_FOUND", "iterations": [], "actions": [], "pixel_metrics": [], "final": None, "projections": []}
    target_record, target_image = target_mask
    source_target_bounds = target_image.convert("L").getbbox()
    source_target_bounds = tuple(int(value) for value in source_target_bounds) if source_target_bounds is not None else None
    source_bounds = (0.0, 0.0, float(source_image.width), float(source_image.height))
    current = _clip(initial_bbox, allowed)
    seen: set[tuple[float, float, float, float]] = set()
    iterations: list[dict[str, Any]] = []
    actions_log: list[dict[str, Any]] = []
    pixel_metrics: list[dict[str, Any]] = []
    all_projections: list[dict[str, Any]] = []
    final: dict[str, Any] | None = None
    for iteration in range(max(1, max_iterations)):
        key = tuple(round(value, 3) for value in current)
        if key in seen:
            return {"status": "ADAPTIVE_CROP_CYCLE_DETECTED", "iterations": iterations, "actions": actions_log, "pixel_metrics": pixel_metrics, "final": final, "projections": all_projections}
        seen.add(key)
        candidate_key = sha256_value({"figure": figure_id, "task": task_id, "iteration": iteration, "bbox": current})[:20]
        raw_crop_path = output_dir / "a" / f"{candidate_key}.png"
        raster_bbox, raw_crop_sha256 = _crop_original(source_image, current, raw_crop_path)
        projection_rows: list[dict[str, Any]] = []
        for record, image in [(target_record, target_image), *contamination_masks]:
            mask_box = _box(record.get("bbox_figure"))
            if record["mask_id"] != target_record["mask_id"] and (mask_box is None or not intersects(current, mask_box)):
                continue
            projection = _project_mask(mask_record=record, source_mask=image, crop_raster_bbox=raster_bbox, crop_path=raw_crop_path, output_dir=output_dir / "ap" / candidate_key, target_mask_id=target_record["mask_id"])
            projection.update({"task_id": task_id, "figure_id": figure_id, "adaptive_iteration": iteration, "crop_candidate_id": f"adaptive-{candidate_key}"})
            projection_rows.append(projection)
            all_projections.append(projection)
        qc = _pixelwise_mask_qc(
            crop_box=current, allowed=allowed, target_mask=target_record, projection_rows=projection_rows, shape_metrics=shape_metrics,
            source_target_bounds=source_target_bounds, source_bounds=source_bounds, source_level=source_level, raw_crop_path=raw_crop_path,
        )
        metric_record = {"task_id": task_id, "figure_id": figure_id, "iteration": iteration, "crop_bbox": list(current), "crop_candidate_id": f"adaptive-{candidate_key}", "target_mask_sha256": target_record["mask_sha256"], "raw_crop_sha256": raw_crop_sha256, "qc_status": qc["crop_status"], "qc_reasons": qc["reasons"], **qc.get("metrics", {})}
        pixel_metrics.append(metric_record)
        iteration_record = {"task_id": task_id, "figure_id": figure_id, "iteration": iteration, "previous_bbox": list(current), "qc_status": qc["crop_status"], "qc_reasons": qc["reasons"], "target_margins": qc.get("metrics", {}).get("target_margins", {}), "contamination_pixels_by_type": qc.get("metrics", {}).get("contamination_pixels_by_type", {}), "nearest_blocker_by_side": qc.get("metrics", {}).get("nearest_blocker_by_side", {}), "raw_crop_path": str(raw_crop_path.resolve()), "raw_crop_sha256": raw_crop_sha256, "target_mask_sha256": target_record["mask_sha256"], "current_source_level": source_level, "structure_completeness_status": qc.get("metrics", {}).get("structure_completeness_status"), "padding_status": qc.get("metrics", {}).get("padding_status")}
        final = {"crop_candidate_id": f"adaptive-{candidate_key}", "crop_bbox": list(current), "raw_crop_path": str(raw_crop_path.resolve()), "raw_crop_sha256": raw_crop_sha256, "projection_rows": projection_rows, "qc": qc, "iteration": iteration}
        if qc["crop_status"] == "CROP_QC_PASS":
            iteration_record.update({"selected_action": "NONE", "requested_delta": 0.0, "applied_delta": 0.0, "new_bbox": list(current), "adaptive_status": "ADAPTIVE_CROP_PASS"})
            iterations.append(iteration_record)
            return {"status": "ADAPTIVE_CROP_PASS", "iterations": iterations, "actions": actions_log, "pixel_metrics": pixel_metrics, "final": final, "projections": all_projections}
        actions, terminal = _plan_adaptive_actions(crop_box=current, allowed=allowed, qc=qc)
        if terminal is not None:
            iteration_record.update({"selected_action": terminal, "requested_delta": 0.0, "applied_delta": 0.0, "new_bbox": list(current), "adaptive_status": terminal})
            iterations.append(iteration_record)
            return {"status": terminal, "iterations": iterations, "actions": actions_log, "pixel_metrics": pixel_metrics, "final": final, "projections": all_projections}
        next_bbox = _apply_adaptive_actions(current, actions, allowed)
        if tuple(round(value, 3) for value in next_bbox) == key or next_bbox[2] <= next_bbox[0] or next_bbox[3] <= next_bbox[1]:
            iteration_record.update({"selected_action": "NONE", "requested_delta": 0.0, "applied_delta": 0.0, "new_bbox": list(next_bbox), "adaptive_status": "ADAPTIVE_CROP_NO_PROGRESS"})
            iterations.append(iteration_record)
            return {"status": "ADAPTIVE_CROP_NO_PROGRESS", "iterations": iterations, "actions": actions_log, "pixel_metrics": pixel_metrics, "final": final, "projections": all_projections}
        action_names = [str(item["action"]) for item in actions]
        iteration_record.update({"selected_action": "+".join(action_names), "requested_delta": sum(float(item["requested_delta"]) for item in actions), "applied_delta": sum(float(item["applied_delta"]) for item in actions), "new_bbox": list(next_bbox), "adaptive_status": "ADAPTIVE_CROP_CONTINUE"})
        iterations.append(iteration_record)
        for action in actions:
            actions_log.append({"task_id": task_id, "figure_id": figure_id, "iteration": iteration, "previous_bbox": list(current), "new_bbox": list(next_bbox), **action})
        current = next_bbox
    return {"status": "ADAPTIVE_CROP_MAX_ITERATIONS", "iterations": iterations, "actions": actions_log, "pixel_metrics": pixel_metrics, "final": final, "projections": all_projections}


def _crop_qc(
    *,
    crop_box: tuple[float, float, float, float] | None,
    detector_box: tuple[float, float, float, float],
    allowed: tuple[float, float, float, float],
    boundary_conflict: bool,
    result_regions: list[tuple[float, float, float, float]],
    exclusions: list[tuple[str, tuple[float, float, float, float]]],
    layout_structures: list[tuple[str, tuple[float, float, float, float]]],
    target_structure_id: str | None,
    neighbouring_card_ids: list[str],
) -> dict[str, Any]:
    if crop_box is None:
        return {"crop_status": "CROP_REVIEW_REQUIRED", "reasons": ["CROP_BOUNDARY_CONFLICT_REVIEW_REQUIRED"], "metrics": {}, "ready_for_structure_extraction": False}
    width, height = crop_box[2] - crop_box[0], crop_box[3] - crop_box[1]
    detector_width, detector_height = detector_box[2] - detector_box[0], detector_box[3] - detector_box[1]
    margins = {
        "left": detector_box[0] - crop_box[0], "top": detector_box[1] - crop_box[1],
        "right": crop_box[2] - detector_box[2], "bottom": crop_box[3] - detector_box[3],
    }
    reasons: list[str] = []
    edge_reasons = []
    for edge, value in margins.items():
        if value <= 0:
            edge_reasons.append(f"CROP_BORDER_TOUCH_{edge.upper()}")
    if edge_reasons:
        reasons.extend(["CROP_BORDER_TOUCH", "DETECTOR_BBOX_BORDER_TOUCH", *edge_reasons])
    if boundary_conflict:
        reasons.append("CROP_BOUNDARY_CONFLICT_REVIEW_REQUIRED")
    result_hits = [list(item) for item in result_regions if intersects(crop_box, item)]
    if result_hits:
        reasons.append("CROP_RESULT_TEXT_CONTAMINATION")
    condition_hits = [name for name, item in exclusions if intersects(crop_box, item)]
    if condition_hits:
        reasons.append("CROP_CONDITION_TEXT_CONTAMINATION")
    other_structures = [identifier for identifier, item in layout_structures if identifier != target_structure_id and intersects(crop_box, item)]
    if other_structures:
        reasons.append("CROP_NEIGHBOR_STRUCTURE_CONTAMINATION")
    if len(other_structures) > 1:
        reasons.append("CROP_MULTIPLE_STRUCTURES")
    min_padding_ratio = min(
        margins["left"] / max(detector_width, 1.0), margins["right"] / max(detector_width, 1.0),
        margins["top"] / max(detector_height, 1.0), margins["bottom"] / max(detector_height, 1.0),
    )
    # Require at least one source-image pixel of observed margin.  Expressing
    # it as a ratio makes the check resolution-aware rather than a paper- or
    # Figure-specific crop constant; larger tested pad candidates remain a
    # deterministic preference, not a gate that can force truncation.
    minimum_tested_padding = 1.0 / max(min(detector_width, detector_height), 1.0)
    if not edge_reasons and min_padding_ratio < minimum_tested_padding:
        reasons.append("CROP_INSUFFICIENT_PADDING")
    occupancy = _area(detector_box) / max(_area(crop_box), 1.0)
    metrics = {
        "width": width, "height": height, "area": _area(crop_box), "aspect_ratio": width / height if height > 0 else None,
        "white_margins": margins, "minimum_padding_ratio": min_padding_ratio, "minimum_tested_padding_ratio": minimum_tested_padding,
        "structure_occupancy_ratio": occupancy, "detector_bbox_within_crop": _contained(detector_box, crop_box),
        "detector_bbox_within_allowed_bounds": _contained(detector_box, allowed), "result_text_hits": result_hits,
        "condition_or_template_hits": condition_hits, "neighbor_structure_ids": other_structures,
        "neighboring_card_ids": neighbouring_card_ids,
    }
    if not reasons:
        status = "CROP_QC_PASS"
    elif "CROP_BOUNDARY_CONFLICT_REVIEW_REQUIRED" in reasons:
        status = "CROP_REVIEW_REQUIRED"
    elif edge_reasons:
        status = "CROP_BORDER_TOUCH"
    elif "CROP_NEIGHBOR_STRUCTURE_CONTAMINATION" in reasons:
        status = "CROP_NEIGHBOR_STRUCTURE_CONTAMINATION"
    elif "CROP_RESULT_TEXT_CONTAMINATION" in reasons:
        status = "CROP_RESULT_TEXT_CONTAMINATION"
    elif "CROP_CONDITION_TEXT_CONTAMINATION" in reasons:
        status = "CROP_CONDITION_TEXT_CONTAMINATION"
    elif "CROP_MULTIPLE_STRUCTURES" in reasons:
        status = "CROP_MULTIPLE_STRUCTURES"
    elif "CROP_INSUFFICIENT_PADDING" in reasons:
        status = "CROP_INSUFFICIENT_PADDING"
    else:
        status = "CROP_REFINEMENT_FAILED"
    return {"crop_status": status, "reasons": reasons, "metrics": metrics, "ready_for_structure_extraction": status == "CROP_QC_PASS"}


def _mask_aware_crop_qc(
    *,
    legacy_qc: dict[str, Any],
    crop_box: tuple[float, float, float, float] | None,
    target_mask: dict[str, Any],
    contamination_masks: list[dict[str, Any]],
    allowed: tuple[float, float, float, float],
    projection_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate target completeness and contamination as separate masks.

    The mask geometry never alters ``raw_rectangular_crop``.  It only makes
    the existing rectangle QC explainable and conservative.
    """

    target_box = _box(target_mask.get("bbox_figure"))
    reasons = list(legacy_qc.get("reasons", []))
    metrics = dict(legacy_qc.get("metrics", {}))
    if crop_box is None or target_box is None:
        return {"crop_status": "CROP_REVIEW_REQUIRED", "reasons": sorted(set([*reasons, "MASK_EVIDENCE_INSUFFICIENT"])), "metrics": metrics, "target_mask_status": "MASK_EVIDENCE_INSUFFICIENT", "ready_for_structure_extraction": False}
    target_status = str(target_mask.get("review_status") or "ROI_MASK_APPROXIMATE")
    target_projection = next((item for item in projection_rows if item.get("mask_id") == target_mask.get("mask_id")), None)
    projected_target_bounds = _projected_mask_bounds(target_projection) if target_projection is not None else None
    crop_size = target_projection.get("crop_size") if isinstance(target_projection, dict) else None
    if projected_target_bounds is not None and isinstance(crop_size, list) and len(crop_size) == 2:
        # These margins are observed from the actual binary mask projection,
        # not inferred from its Figure bbox.  This matters for a future
        # polygon/segmentation ROI whose bounding rectangle can touch an edge
        # while the molecular ink does not.
        margins = {
            "left": float(projected_target_bounds[0]), "top": float(projected_target_bounds[1]),
            "right": float(int(crop_size[0]) - projected_target_bounds[2]), "bottom": float(int(crop_size[1]) - projected_target_bounds[3]),
        }
    else:
        margins = {
            "left": target_box[0] - crop_box[0], "top": target_box[1] - crop_box[1],
            "right": crop_box[2] - target_box[2], "bottom": crop_box[3] - target_box[3],
        }
    target_edge_reasons = [f"TARGET_INK_BORDER_TOUCH_{edge.upper()}" for edge, value in margins.items() if value <= 0]
    if target_edge_reasons:
        reasons.extend(["TARGET_INK_BORDER_TOUCH", *target_edge_reasons])
    if not _contained(target_box, allowed):
        reasons.append("LAYOUT_BOUNDARY_LIMITED")
    projection_failures = [item for item in projection_rows if item.get("projection_status") != "MASK_PROJECTION_PASS"]
    if projection_failures or projected_target_bounds is None:
        reasons.append("MASK_EVIDENCE_INSUFFICIENT")
    contamination_by_type: dict[str, list[str]] = defaultdict(list)
    contamination_area: dict[str, float] = defaultdict(float)
    for item in contamination_masks:
        item_box = _box(item.get("bbox_figure"))
        if item_box is None or not intersects(crop_box, item_box):
            continue
        object_type = str(item.get("object_type") or "UNKNOWN_OBJECT_MASK")
        contamination_by_type[object_type].append(str(item["mask_id"]))
        contamination_area[object_type] += _intersection_area(crop_box, item_box)
    if contamination_by_type.get("NEIGHBOR_STRUCTURE_MASK"):
        reasons.append("NEIGHBOR_STRUCTURE_CONTAMINATION")
    if contamination_by_type.get("RESULT_TEXT_MASK"):
        reasons.append("RESULT_TEXT_CONTAMINATION")
    if any(key in contamination_by_type for key in ("CONDITION_TEXT_MASK", "ARROW_MASK", "CAPTION_MASK", "TABLE_LINE_MASK")):
        reasons.append("CONDITION_TEXT_CONTAMINATION")
    if len(contamination_by_type.get("NEIGHBOR_STRUCTURE_MASK", [])) > 1:
        reasons.append("MULTIPLE_STRUCTURE_ROIS")
    metrics.update({
        "target_mask_id": target_mask["mask_id"], "target_mask_status": target_status, "target_mask_margins": margins,
        "target_mask_projected_bounds": list(projected_target_bounds) if projected_target_bounds is not None else None,
        "target_mask_area": _area(target_box), "target_mask_crop_occupancy": _area(target_box) / max(_area(crop_box), 1.0),
        "contamination_mask_ids_by_type": dict(contamination_by_type), "contamination_overlap_area_by_type": dict(contamination_area),
        "projection_failure_count": len(projection_failures), "mask_used_for_model_input": False,
    })
    fatal = {"TARGET_INK_BORDER_TOUCH", "LAYOUT_BOUNDARY_LIMITED", "NEIGHBOR_STRUCTURE_CONTAMINATION", "RESULT_TEXT_CONTAMINATION", "CONDITION_TEXT_CONTAMINATION", "MULTIPLE_STRUCTURE_ROIS", "MASK_EVIDENCE_INSUFFICIENT"}
    status = "CROP_QC_PASS" if legacy_qc.get("crop_status") == "CROP_QC_PASS" and not any(item in fatal for item in reasons) else "CROP_REVIEW_REQUIRED"
    return {"crop_status": status, "reasons": sorted(set(reasons)), "metrics": metrics, "target_mask_status": target_status, "ready_for_structure_extraction": status == "CROP_QC_PASS"}


class StructureCropRefiner(BaseModule):
    """Generate safe original-Figure crop candidates from real detector boxes."""

    stage_id = "scope_structure_crop_refinement"
    schema_name = "chem_workflow.structure_crop_refinement_report"
    output_schema = STRUCTURE_CROP_REFINEMENT_REPORT_SCHEMA
    public_artifact_filename = "structure_crop_refinement_run.json"
    producer_version = REFINER_VERSION

    def __init__(self, settings: StructureCropRefinerSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {"document_id": "unavailable", "refiner_version": REFINER_VERSION, "task_count": 0, "candidate_count": 0, "crop_qc_pass_count": 0, "review_required_count": 0, "false_release_count": 0}

    @staticmethod
    def _write(*, path: Path, schema_name: str, schema: dict[str, Any], run_id: str, status: ModuleStatus, data: dict[str, Any], input_fingerprints: dict[str, str], provenance: list[dict[str, Any]], metrics: dict[str, Any]) -> None:
        artifact = make_artifact(schema_name=schema_name, run_id=run_id, stage_id="scope_structure_crop_refinement", status=status, data=data, producer_module="scope_structure_crop_refinement", producer_version=REFINER_VERSION, input_fingerprints=input_fingerprints, model_weight_sha256={"structure_detector": None}, provenance=provenance, issues=[], metrics=metrics)
        validate_artifact(artifact, schema)
        atomic_write_json(path, artifact)

    def execute(self, context, inputs) -> ModuleExecution:
        del inputs
        if self.settings.model_input_mode != "RAW_RECTANGULAR_CROP" or self.settings.masked_input_enabled:
            raise ValueError("MASKED_EXPERIMENTAL is disabled for StructureCropRefiner; only RAW_RECTANGULAR_CROP is permitted in this component.")
        results_data = _data(self.settings.redetection_results_path)
        figure_labels = _data(self.settings.figure_labels_path)
        cards_data = _data(self.settings.scope_cards_path)
        document_id = str(results_data.get("document_id") or "")
        if not document_id or str(figure_labels.get("document_id")) != document_id or str(cards_data.get("document_id")) != document_id:
            raise ValueError("Crop refinement requires matching public document IDs.")
        layout_data = _data(Path(str(figure_labels["figure_layout_path"])))
        cards = [dict(item) for item in cards_data.get("cards", []) if isinstance(item, dict)]
        cards_by_id = {str(item["scope_card_id"]): item for item in cards if isinstance(item.get("scope_card_id"), str)}
        cards_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in cards:
            cards_by_figure[str(item.get("figure_id"))].append(item)
        layouts = {str(item["figure_id"]): dict(item) for item in layout_data.get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)}
        stage_dir = context.artifact_dir / self.stage_id
        candidates: list[dict[str, Any]] = []
        qc_records: list[dict[str, Any]] = []
        roi_masks: list[dict[str, Any]] = []
        mask_projections: list[dict[str, Any]] = []
        mask_qc_records: list[dict[str, Any]] = []
        expansion_plans: list[dict[str, Any]] = []
        target_shape_records: list[dict[str, Any]] = []
        adaptive_iterations: list[dict[str, Any]] = []
        pixelwise_metrics: list[dict[str, Any]] = []
        adaptive_actions: list[dict[str, Any]] = []
        final_safe_crops: list[dict[str, Any]] = []
        selected: list[dict[str, Any]] = []
        review_items: list[dict[str, Any]] = []
        source_extent_records: list[dict[str, Any]] = []
        parent_source_recrops: list[dict[str, Any]] = []
        source_coordinate_transforms: list[dict[str, Any]] = []
        target_mask_recovery_records: list[dict[str, Any]] = []
        boundary_diagnostics: list[dict[str, Any]] = []
        diagnostic_ocsr_results: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        mask_cache: dict[str, tuple[dict[str, Any], Image.Image]] = {}
        text_ink_cache: dict[str, tuple[Image.Image | None, dict[str, Any]]] = {}
        candidate_context: dict[str, dict[str, Any]] = {}
        diagnostic_executor = DiagnosticOcsrExecutor(self.settings, stage_dir / "diagnostic_ocsr")

        def mask_for(*, figure_id: str, figure_size: tuple[int, int], object_type: str, source_object_id: str, figure_box: tuple[float, float, float, float], generation_method: str, confidence: float, review_status: str, polygon_coordinates: list[list[float]] | None = None, multi_polygon_coordinates: list[list[list[float]]] | None = None, polygon_holes: list[list[list[float]]] | None = None, source_binary_mask: Image.Image | None = None) -> tuple[dict[str, Any], Image.Image]:
            source_mask_sha = sha256(source_binary_mask.convert("1").tobytes()).hexdigest() if source_binary_mask is not None else None
            cache_key = sha256_value({"figure": figure_id, "type": object_type, "source": source_object_id, "bbox": figure_box, "polygon": polygon_coordinates, "multi_polygon": multi_polygon_coordinates, "holes": polygon_holes, "source_mask_sha256": source_mask_sha})
            if cache_key not in mask_cache:
                # Keep binary assets under a short, content-addressed path.
                # Windows still has deployments limited to MAX_PATH, while the
                # full Figure/card identifiers remain in the artifact record.
                record, image = _make_mask_record(figure_id=figure_id, figure_size=figure_size, object_type=object_type, source_object_id=source_object_id, figure_box=figure_box, output_dir=stage_dir / "m", generation_method=generation_method, confidence=confidence, review_status=review_status, polygon_coordinates=polygon_coordinates, multi_polygon_coordinates=multi_polygon_coordinates, polygon_holes=polygon_holes, source_binary_mask=source_binary_mask)
                mask_cache[cache_key] = (record, image); roi_masks.append(record)
                provenance.append({
                    "evidence_id": record["mask_id"], "producer": self.stage_id,
                    "source_type": "GEOMETRY_DERIVED_BINARY_MASK", "source_ref": record["mask_path"],
                    "source_hash": record["mask_sha256"], "page": None,
                    "bbox": record["bbox_figure"], "field_paths": ["data.masks"],
                    "notes": f"{record['generation_method']}; {record['review_status']}; mask is never a model input.",
                })
            return mask_cache[cache_key]
        results = [dict(item) for item in results_data.get("results", []) if isinstance(item, dict)]
        detector_boxes_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for task in results:
            task_id = str(task.get("task_id") or "")
            for detection in task.get("candidate_results", []):
                if isinstance(detection, dict) and task_id:
                    grouped[task_id].append({"task": task, "detection": dict(detection)})
                    if (detected_box := _box(detection.get("detection_bbox"))) is not None:
                        detector_boxes_by_figure[str(task.get("figure_id") or "")].append({
                            "task_id": task_id,
                            "structure_id": str(detection.get("structure_id") or ""),
                            "bbox": detected_box,
                        })
            if task_id and task_id not in grouped:
                grouped[task_id] = []
        for task_id, rows in grouped.items():
            task = rows[0]["task"] if rows else next(item for item in results if str(item.get("task_id")) == task_id)
            figure_id, scope_card_id = str(task.get("figure_id") or ""), str(task.get("scope_card_id") or "")
            card = cards_by_id.get(scope_card_id)
            source_path = Path(str(task.get("source_figure_path") or ""))
            task_candidate_ids: list[str] = []
            if not source_path.is_file():
                selected.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "source_figure_sha256": None, "detector_bbox_figure": None, "crop_candidates": [], "selected_crop_id": None, "crop_status": "CROP_REVIEW_REQUIRED", "crop_qc_reasons": ["SOURCE_IMAGE_UNAVAILABLE"], "ready_for_structure_extraction": False, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False})
                continue
            source_sha = sha256_file(source_path)
            with Image.open(source_path) as source:
                # Preserve the original Figure pixels/mode for the raw model
                # crop.  RGB/GRAY/DENOISE are explicit downstream variants;
                # this component never normalizes, erases, or composites the
                # evidence image before writing ``raw_crop_path``.
                figure_image = source.copy()
            # A missing layout weakens contamination evidence but is not a
            # reason to discard a real detector crop.  The resulting crop is
            # review-only until normal layout/mask evidence is available.
            layout = layouts.get(figure_id, {"figure_id": figure_id, "objects": [], "regions": {}})
            source_resolver = SourceExtentResolver(
                current_figure_path=source_path, current_figure_image=figure_image, task=task,
                parent_page_raster=self.settings.parent_page_raster, high_resolution_pdf=self.settings.high_resolution_pdf,
                pdf_page_number=self.settings.pdf_page_number, high_resolution_render_dpi=self.settings.high_resolution_render_dpi,
                output_dir=stage_dir / "parent_sources" / sha256_value({"task": task_id})[:12],
            )
            source_extents, extent_records = source_resolver.resolve(task_id=task_id, figure_id=figure_id)
            source_extent_records.extend(extent_records)
            source_coordinate_transforms.extend([record for record in extent_records if record.get("coordinate_transform_reversible") is True])
            exclusions = _figure_exclusions(layout)
            for row_index, row in enumerate(rows, 1):
                detection = row["detection"]
                detector_box = _box(detection.get("detection_bbox"))
                if detector_box is None:
                    continue
                local_box = _box(detection.get("raw_response", {}).get("bbox")) if isinstance(detection.get("raw_response"), dict) else None
                strict_allowed, constrained_edges, neighbouring_ids, result_regions = _card_constraints(detector_box=detector_box, card=card, task=task, cards=cards_by_figure.get(figure_id, []), figure_size=figure_image.size)
                source_neighbours = tuple(
                    item["bbox"] for item in detector_boxes_by_figure.get(figure_id, [])
                    if item["task_id"] != task_id or item["bbox"] != detector_box
                )
                panel_bounds = _box(task.get("figure_panel_bbox")) or _box(task.get("panel_bbox")) or _box(layout.get("panel_bbox"))
                source_refiner = SourceAwareBoxRefiner(
                    seed_bbox=detector_box,
                    source_bounds=(0.0, 0.0, float(figure_image.width), float(figure_image.height)),
                    panel_bounds=panel_bounds,
                    neighbour_bboxes=source_neighbours,
                )
                allowed, source_aware_constraints = source_refiner.allowed_bounds()
                constrained_edges = sorted(set([*constrained_edges, *source_aware_constraints]))
                source_provenance = task.get("source_provenance") if isinstance(task.get("source_provenance"), dict) else {}
                source_registration = source_provenance.get("source_extent_registration") if isinstance(source_provenance.get("source_extent_registration"), dict) else {}
                source_render_dpi = task.get("render_dpi") or task.get("source_render_dpi") or source_registration.get("render_dpi")
                tight_crop_path = stage_dir / "delivery" / "tight" / f"{sha256_value({'task': task_id, 'seed': detector_box})[:20]}.png"
                tight_raster_bbox, tight_crop_sha = _crop_original(figure_image, detector_box, tight_crop_path)
                target_structure_id, layout_structures = _target_layout_structure(detector_box, layout)
                contamination_mask_pairs: list[tuple[dict[str, Any], Image.Image]] = []
                for identifier, item_box in layout_structures:
                    if identifier == target_structure_id:
                        continue
                    contamination_mask_pairs.append(mask_for(figure_id=figure_id, figure_size=figure_image.size, object_type="NEIGHBOR_STRUCTURE_MASK", source_object_id=identifier, figure_box=item_box, generation_method="FIGURE_LAYOUT_STRUCTURE_BBOX_APPROXIMATION", confidence=1.0, review_status="ROI_MASK_APPROXIMATE"))
                # The real detector can see a neighbour that an upstream
                # layout pass missed.  Its bbox remains approximate evidence,
                # but it is enough to prevent a source-mask recovery from
                # absorbing that separate detector target.
                for index, neighbour_box in enumerate(source_neighbours, 1):
                    contamination_mask_pairs.append(mask_for(figure_id=figure_id, figure_size=figure_image.size, object_type="NEIGHBOR_STRUCTURE_MASK", source_object_id=f"{task_id}:moldetect-neighbor-{index}", figure_box=neighbour_box, generation_method="REAL_MOLDETECT_NEIGHBOR_BBOX_APPROXIMATION", confidence=1.0, review_status="ROI_MASK_APPROXIMATE"))

                def result_text_mask_pair(*, source_object_id: str, item_box: tuple[float, float, float, float], method: str) -> tuple[dict[str, Any], Image.Image]:
                    # A result-line bbox only localises text.  Pixelwise QC
                    # must use observed text ink, otherwise a whitespace tail
                    # of a wide OCR/text box can falsely contaminate a clean
                    # structure crop.
                    text_key = sha256_value({"figure": figure_id, "figure_sha256": source_sha, "result_line_bbox": item_box})
                    if text_key not in text_ink_cache:
                        text_ink_cache[text_key] = _derive_ink_target_mask(
                            figure_image=figure_image, detector_box=item_box, exclusion_masks=[],
                        )
                    text_mask, text_detail = text_ink_cache[text_key]
                    if text_mask is not None:
                        return mask_for(
                            figure_id=figure_id, figure_size=figure_image.size, object_type="RESULT_TEXT_MASK", source_object_id=source_object_id,
                            figure_box=item_box, generation_method=f"{method}_PIXEL_INK", confidence=1.0,
                            review_status="ROI_MASK_PIXEL_DERIVED", source_binary_mask=text_mask,
                        )
                    return mask_for(
                        figure_id=figure_id, figure_size=figure_image.size, object_type="RESULT_TEXT_MASK", source_object_id=source_object_id,
                        figure_box=item_box, generation_method=f"{method}_BBOX_APPROXIMATION_AFTER_PIXEL_FAILURE", confidence=1.0,
                        review_status="ROI_MASK_APPROXIMATE",
                    )
                for index, item_box in enumerate(result_regions, 1):
                    contamination_mask_pairs.append(result_text_mask_pair(source_object_id=f"{task_id}:result-line-{index}", item_box=item_box, method="SCOPE_CARD_RESULT_LINE"))
                known_result_boxes = {tuple(item) for item in result_regions}
                for other_card in cards_by_figure.get(figure_id, []):
                    other_result = _box(other_card.get("result_line_region"))
                    if other_result is None or tuple(other_result) in known_result_boxes:
                        continue
                    known_result_boxes.add(tuple(other_result))
                    contamination_mask_pairs.append(result_text_mask_pair(source_object_id=f"{other_card.get('scope_card_id')}:result-line", item_box=other_result, method="SCOPE_CARD_GLOBAL_RESULT_LINE"))
                exclusion_type = {"CONDITION_REGION": "CONDITION_TEXT_MASK", "ARROW_REGION": "ARROW_MASK", "CAPTION_REGION": "CAPTION_MASK", "TABLE_REGION": "TABLE_LINE_MASK", "TEMPLATE_REGION": "UNKNOWN_OBJECT_MASK"}
                for index, (name, item_box) in enumerate(exclusions, 1):
                    contamination_mask_pairs.append(mask_for(figure_id=figure_id, figure_size=figure_image.size, object_type=exclusion_type.get(name, "UNKNOWN_OBJECT_MASK"), source_object_id=f"{figure_id}:{name}:{index}", figure_box=item_box, generation_method="FIGURE_LAYOUT_EXCLUSION_REGION", confidence=1.0, review_status="GEOMETRY_CONFIRMED"))
                contamination_masks = [item for item, _ in contamination_mask_pairs]
                target_source_id = str(detection.get("structure_id") or f"{task_id}:detector-{row_index}")
                declared_shape = _detector_declared_shape(detection, figure_image.size)
                shape_detail: dict[str, Any]
                if declared_shape is not None:
                    target_mask, target_mask_image = mask_for(
                        figure_id=figure_id, figure_size=figure_image.size, object_type="TARGET_STRUCTURE_MASK", source_object_id=target_source_id,
                        figure_box=detector_box, generation_method=str(declared_shape["generation_method"]), confidence=float(detection.get("confidence", 0.0) or 0.0), review_status=str(declared_shape["review_status"]),
                        polygon_coordinates=declared_shape.get("polygon_coordinates"), multi_polygon_coordinates=declared_shape.get("multi_polygon_coordinates"), source_binary_mask=declared_shape.get("source_binary_mask"),
                    )
                    shape_detail = {"shape_status": "ROI_MASK_SEGMENTATION_CONFIRMED", "recovery_status": "NOT_NEEDED", "source_priority": "STRUCTURE_DETECTOR_SEGMENTATION_OR_POLYGON", "attempts": [{"source": "STRUCTURE_DETECTOR_SEGMENTATION_OR_POLYGON", "status": "AVAILABLE"}]}
                else:
                    pixel_mask, shape_detail = _derive_ink_target_mask(figure_image=figure_image, detector_box=detector_box, exclusion_masks=[image for _, image in contamination_mask_pairs])
                    # A pixel mask that reaches the seed edge is not evidence
                    # that the molecule ends there.  Re-analyse observed source
                    # pixels in the source-aware neighbourhood before treating
                    # it as a complete target ROI.
                    if pixel_mask is not None and _mask_touches_seed(pixel_mask, detector_box):
                        recovered_mask, recovery_detail = _recover_target_mask(
                            figure_image=figure_image, detector_box=detector_box,
                            exclusion_masks=[image for _, image in contamination_mask_pairs], analysis_bounds=allowed,
                        )
                        if recovered_mask is not None:
                            pixel_mask, shape_detail = recovered_mask, recovery_detail
                    if pixel_mask is not None:
                        target_mask, target_mask_image = mask_for(
                            figure_id=figure_id, figure_size=figure_image.size, object_type="TARGET_STRUCTURE_MASK", source_object_id=target_source_id,
                            figure_box=detector_box, generation_method=str(shape_detail.get("generation_method") or "ORIGINAL_FIGURE_INK_MASK"), confidence=float(detection.get("confidence", 0.0) or 0.0), review_status="ROI_MASK_PIXEL_DERIVED", source_binary_mask=pixel_mask,
                        )
                        shape_detail = {**shape_detail, "recovery_status": "NOT_NEEDED", "source_priority": "CURRENT_FIGURE_PIXEL_DERIVED"}
                    else:
                        recovered_mask, recovery_detail = _recover_target_mask(
                            figure_image=figure_image, detector_box=detector_box,
                            exclusion_masks=[image for _, image in contamination_mask_pairs], analysis_bounds=allowed,
                        )
                        if recovered_mask is not None:
                            target_mask, target_mask_image = mask_for(
                                figure_id=figure_id, figure_size=figure_image.size, object_type="TARGET_STRUCTURE_MASK", source_object_id=target_source_id,
                                figure_box=detector_box, generation_method=str(recovery_detail.get("generation_method") or "ORIGINAL_FIGURE_RECOVERY_INK_MASK"), confidence=float(detection.get("confidence", 0.0) or 0.0), review_status="ROI_MASK_PIXEL_DERIVED", source_binary_mask=recovered_mask,
                            )
                            shape_detail = recovery_detail
                        else:
                            # A detector rectangle remains inspectable geometry, but
                            # not a credible target-shape confirmation.  Pixel QC
                            # keeps this branch review-only below.
                            target_mask, target_mask_image = mask_for(
                                figure_id=figure_id, figure_size=figure_image.size, object_type="TARGET_STRUCTURE_MASK", source_object_id=target_source_id,
                                figure_box=detector_box, generation_method="REAL_STRUCTURE_DETECTOR_BBOX_RECTANGLE_APPROXIMATION", confidence=float(detection.get("confidence", 0.0) or 0.0), review_status="ROI_MASK_APPROXIMATE",
                            )
                            shape_detail = {**shape_detail, **recovery_detail, "shape_status": "ROI_MASK_APPROXIMATE", "source_priority": "DETECTOR_BBOX_FALLBACK_AFTER_MASK_RECOVERY"}
                target_mask_recovery_records.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "figure_id": figure_id, "detector_bbox_figure": list(detector_box), "target_mask_id": target_mask["mask_id"], "target_mask_sha256": target_mask["mask_sha256"], "target_mask_status": target_mask["review_status"], "recovery_status": shape_detail.get("recovery_status", "NOT_NEEDED"), "source_priority": shape_detail.get("source_priority"), "attempts": shape_detail.get("attempts", []), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False})
                target_shape_records.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "figure_id": figure_id, "source_figure_sha256": source_sha, "target_mask_id": target_mask["mask_id"], "target_mask_sha256": target_mask["mask_sha256"], "target_mask_status": target_mask["review_status"], "target_mask_representation": target_mask["representation"], "detector_bbox_figure": list(detector_box), **shape_detail})
                target_shape_box = _box(target_mask.get("bbox_figure")) or detector_box
                context_box = source_refiner.context_box(
                    card_region=_box(task.get("final_card_region")) or _box(task.get("card_region")) or (_box(card.get("card_region")) if card is not None else None),
                    result_regions=result_regions,
                    target_bbox=target_shape_box,
                )
                if context_box[2] <= context_box[0] or context_box[3] <= context_box[1]:
                    context_box = detector_box
                context_crop_path = stage_dir / "delivery" / "context" / f"{sha256_value({'task': task_id, 'seed': detector_box, 'context': context_box})[:20]}.png"
                context_raster_bbox, context_crop_sha = _crop_original(figure_image, context_box, context_crop_path)
                # Fixed candidates only seed the controller.  Their geometry
                # starts from actual target-mask ink bounds rather than the
                # detector's enclosing rectangle.
                variants: list[tuple[str, float | None, tuple[float, float, float, float]]] = source_refiner.candidate_boxes(target_bbox=target_shape_box, shape_metrics=shape_detail)
                search_band = _box(task.get("structure_search_band")) or (_box(card.get("structure_search_band")) if card is not None else None)
                # The source-aware bound permits directional recovery beyond a
                # bad card edge.  It is not itself a candidate rectangle: a
                # full Figure crop would be neither the smallest clean crop
                # nor a useful OCSR candidate.  Keep row/layout seeds local.
                row_bound = _clip(search_band, strict_allowed) if search_band is not None else strict_allowed
                row_bound = _clip(row_bound, allowed)
                layout_seed = _clip(strict_allowed, allowed)
                variants.extend([("CROP_ROW_BOUNDED", None, _clip(_expand(target_shape_box, max(value for _, value in _PADDING_CANDIDATES)), row_bound)), ("CROP_LAYOUT_CELL_BOUNDED", None, layout_seed)])
                for strategy, padding_ratio, proposed in variants:
                    crop_box = _clip(proposed, allowed)
                    boundary_conflict = not _contained(target_shape_box, crop_box) or not _contained(target_shape_box, allowed)
                    if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
                        crop_box_value: tuple[float, float, float, float] | None = None
                    else:
                        crop_box_value = crop_box
                    candidate_id = f"structure-crop-{sha256_value({'task': task_id, 'detector': detector_box, 'strategy': strategy, 'proposal': proposed})[:16]}"
                    crop_path: Path | None = None
                    crop_sha: str | None = None
                    raster_box: list[int] | None = None
                    # Audit and review delivery are still useful when the
                    # target mask is approximate or a safety gate fails.  The
                    # crop remains raw source pixels and *cannot* become an
                    # OCSR input unless later QC passes.
                    if crop_box_value is not None:
                        crop_path = stage_dir / "c" / f"{candidate_id}.png"
                        raster_box, crop_sha = _crop_original(figure_image, crop_box_value, crop_path)
                    projection_rows: list[dict[str, Any]] = []
                    projected_pairs = [(target_mask, target_mask_image), *contamination_mask_pairs]
                    for mask_record, mask_image in projected_pairs:
                        mask_box = _box(mask_record.get("bbox_figure"))
                        if mask_record["mask_id"] != target_mask["mask_id"] and (crop_box_value is None or mask_box is None or not intersects(crop_box_value, mask_box)):
                            continue
                        projection = _project_mask(mask_record=mask_record, source_mask=mask_image, crop_raster_bbox=raster_box, crop_path=crop_path, output_dir=stage_dir / "mp" / sha256_value({"candidate": candidate_id})[:16], target_mask_id=target_mask["mask_id"])
                        projection.update({"task_id": task_id, "scope_card_id": scope_card_id or None, "crop_candidate_id": candidate_id, "figure_id": figure_id})
                        projection_rows.append(projection); mask_projections.append(projection)
                    legacy_qc = _crop_qc(crop_box=crop_box_value, detector_box=detector_box, allowed=allowed, boundary_conflict=boundary_conflict, result_regions=result_regions, exclusions=exclusions, layout_structures=layout_structures, target_structure_id=target_structure_id, neighbouring_card_ids=neighbouring_ids)
                    # The detector-bbox QC remains a diagnostic only.  Final
                    # seed eligibility is determined by actual projected mask
                    # pixels, so bbox overlap cannot falsely become a release
                    # or a rejection decision.
                    qc = _pixelwise_mask_qc(crop_box=crop_box_value, allowed=allowed, target_mask=target_mask, projection_rows=projection_rows, shape_metrics=shape_detail, raw_crop_path=crop_path)
                    qc["metrics"].update({"area": _area(crop_box_value) if crop_box_value is not None else 0.0, "legacy_bbox_qc": legacy_qc})
                    pixelwise_metrics.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "figure_id": figure_id, "phase": "FIXED_SEED", "crop_candidate_id": candidate_id, "target_mask_sha256": target_mask["mask_sha256"], "raw_crop_sha256": crop_sha, "qc_status": qc["crop_status"], "qc_reasons": qc["reasons"], **qc["metrics"]})
                    overlay_path = _make_review_overlay(raw_crop_path=crop_path, projection_rows=projection_rows, output_path=stage_dir / "ov" / f"{candidate_id}.png")
                    plans = _expansion_plans(candidate_id=candidate_id, target_box=target_shape_box, crop_box=crop_box_value, allowed=allowed, contamination_masks=contamination_masks)
                    expansion_plans.extend([{"task_id": task_id, "scope_card_id": scope_card_id or None, **item} for item in plans])
                    candidate = {
                        "crop_candidate_id": candidate_id, "task_id": task_id, "scope_card_id": scope_card_id or None, "figure_id": figure_id,
                        "source_figure_path": str(source_path.resolve()), "source_figure_sha256": source_sha,
                        "source_image_path": str(source_path.resolve()), "page_index": task.get("page_id"), "render_dpi": source_render_dpi,
                        "coordinate_space": "FIGURE_IMAGE_PX_TOP_LEFT", "seed_bbox": list(detector_box), "selected_bbox": list(crop_box_value) if crop_box_value is not None else None,
                        "neighbor_bboxes": [list(item) for item in source_neighbours],
                        "detector_input_bbox": list(_box(task.get("card_region")) or _box(task.get("final_card_region")) or detector_box),
                        "detector_bbox_local": list(local_box) if local_box is not None else None, "detector_bbox_figure": list(detector_box),
                        "coordinate_transform": {"type": "LOCAL_PLUS_DETECTOR_INPUT_ORIGIN", "detector_bbox_source": "REAL_STRUCTURE_DETECTOR"},
                        "expansion_strategy": strategy, "padding_ratio": padding_ratio, "proposed_crop_bbox": list(proposed), "crop_bbox": list(crop_box_value) if crop_box_value is not None else None,
                        "crop_path": str(crop_path.resolve()) if crop_path is not None else None, "image_sha256": crop_sha, "raster_crop_bbox": raster_box,
                        "raw_crop_path": str(crop_path.resolve()) if crop_path is not None else None, "raw_crop_sha256": crop_sha, "model_input_mode": "RAW_RECTANGULAR_CROP", "mask_used_for_model_input": False,
                        "tight_crop": {"path": str(tight_crop_path.resolve()), "sha256": tight_crop_sha, "bbox": list(detector_box), "raster_bbox": tight_raster_bbox, "purpose": "MOLDETECT_SEED_AUDIT_ONLY"},
                        "structure_crop": {"path": str(crop_path.resolve()) if crop_path is not None else None, "sha256": crop_sha, "bbox": list(crop_box_value) if crop_box_value is not None else None, "purpose": "RAW_RECTANGULAR_OCSR_CANDIDATE", "eligible_for_ocsr": qc["crop_status"] == "CROP_QC_PASS"},
                        "context_crop": {"path": str(context_crop_path.resolve()), "sha256": context_crop_sha, "bbox": list(context_box), "raster_bbox": context_raster_bbox, "purpose": "LABEL_BINDING_AND_VISUAL_ARBITRATION"},
                        "target_roi": {"representation": target_mask["representation"], "mask_id": target_mask["mask_id"], "mask_path": target_mask["mask_path"], "mask_sha256": target_mask["mask_sha256"], "mask_status": target_mask["review_status"], "roi_bbox_figure": target_mask["bbox_figure"], "polygon_coordinates": target_mask["polygon_coordinates"]},
                        "contamination_masks": [{"mask_id": item["mask_id"], "object_type": item["object_type"], "mask_path": item["mask_path"], "mask_sha256": item["mask_sha256"]} for item in contamination_masks],
                        "mask_projection_status": "MASK_PROJECTION_PASS" if projection_rows and all(item.get("projection_status") == "MASK_PROJECTION_PASS" for item in projection_rows) else "MASK_EVIDENCE_INSUFFICIENT", "mask_projections": projection_rows, "review_overlay_path": overlay_path,
                        "neighboring_card_ids": neighbouring_ids, "constrained_edges": constrained_edges, "safe_crop_bbox_figure": list(crop_box_value) if crop_box_value is not None else None,
                        "padding_by_side": ({"left": target_shape_box[0] - crop_box_value[0], "top": target_shape_box[1] - crop_box_value[1], "right": crop_box_value[2] - target_shape_box[2], "bottom": crop_box_value[3] - target_shape_box[3]} if crop_box_value is not None else None),
                        "expansion_by_side": ({"left": detector_box[0] - crop_box_value[0], "top": detector_box[1] - crop_box_value[1], "right": crop_box_value[2] - detector_box[2], "bottom": crop_box_value[3] - detector_box[3]} if crop_box_value is not None else None),
                        "generation_evidence": {"allowed_crop_bounds": list(allowed), "strict_card_bounds": list(strict_allowed), "row_bounded_crop_bounds": list(row_bound), "layout_cell_bounds": list(strict_allowed), "target_layout_structure_id": target_structure_id, "result_line_regions": [list(item) for item in result_regions], "exclusion_regions": [{"type": name, "bbox": list(item)} for name, item in exclusions], "detector_is_real": True, "mask_used_for_model_input": False, "source_aware_constraints": source_aware_constraints},
                        **qc, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False,
                    }
                    candidates.append(candidate); candidate_context[candidate_id] = {"source_image": figure_image, "source_sha": source_sha, "figure_id": figure_id, "target_mask": (target_mask, target_mask_image), "contamination_masks": contamination_mask_pairs, "shape_metrics": shape_detail, "allowed": allowed, "strict_allowed": strict_allowed, "source_path": source_path, "source_extent": source_extents[0], "source_extents": source_extents, "scope_card_id": scope_card_id, "task": task, "exclusions": exclusions, "neighboring_ids": neighbouring_ids, "tight_crop": candidate["tight_crop"], "context_crop": candidate["context_crop"], "source_render_dpi": source_render_dpi, "source_neighbours": source_neighbours}
                    qc_records.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "crop_candidate_id": candidate_id, "crop_status": qc["crop_status"], "crop_qc_reasons": qc["reasons"], "metrics": qc["metrics"], "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}); mask_qc_records.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "crop_candidate_id": candidate_id, "target_mask_id": target_mask["mask_id"], "target_mask_status": qc["target_mask_status"], "mask_projection_status": candidate["mask_projection_status"], "crop_qc_status": qc["crop_status"], "crop_qc_reasons": qc["reasons"], "metrics": qc["metrics"], "model_input_mode": "RAW_RECTANGULAR_CROP", "mask_used_for_model_input": False, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False})
                    task_candidate_ids.append(candidate_id)
                    if crop_path is not None:
                        provenance.append({"evidence_id": candidate_id, "producer": self.stage_id, "source_type": "ORIGINAL_HIGH_RESOLUTION_FIGURE_CROP", "source_ref": str(source_path.resolve()), "source_hash": source_sha, "page": task.get("page_id"), "bbox": list(crop_box_value), "field_paths": ["data.candidates"], "notes": "Crop was generated from the original Figure; no historical crop was padded or upscaled."})
            if not rows:
                target_mask_recovery_records.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "figure_id": figure_id, "detector_bbox_figure": None, "target_mask_id": None, "target_mask_sha256": None, "target_mask_status": "TARGET_MASK_UNRESOLVED", "recovery_status": "TARGET_MASK_UNRESOLVED", "source_priority": None, "attempts": [{"source": "STRUCTURE_DETECTOR", "status": "UNAVAILABLE_FOR_TASK"}], "release_to_scope": False, "release_to_graph": False, "release_to_csv": False})
            task_candidates = [item for item in candidates if item["task_id"] == task_id]
            def seed_score(item: dict[str, Any]) -> tuple[float, ...]:
                metrics = item.get("metrics", {}) if isinstance(item.get("metrics"), dict) else {}
                contamination = sum(float(value) for value in (metrics.get("contamination_pixels_by_type") or {}).values())
                deficits = sum(max(0.0, float((metrics.get("required_padding_by_side") or {}).get(side, 0.0)) - float((metrics.get("target_margins") or {}).get(side, 0.0))) for side in ("left", "right", "top", "bottom"))
                return (0.0 if item.get("crop_bbox") is not None and item.get("raw_crop_path") else 1.0, 0.0 if item.get("crop_status") == "CROP_QC_PASS" else 1.0, contamination, deficits, float(metrics.get("area") or float("inf")), float(len(item.get("reasons", []))))

            usable_seeds = [item for item in task_candidates if item.get("crop_candidate_id") in candidate_context and item.get("crop_bbox") is not None and item.get("raw_crop_path")]
            seed = min(usable_seeds, key=seed_score) if usable_seeds else None
            adaptive: dict[str, Any] | None = None
            adaptive_source_extent: SourceExtent | None = None
            adaptive_target_record: dict[str, Any] | None = None
            adaptive_contamination_records: list[tuple[dict[str, Any], Image.Image]] = []
            source_recovery_attempts: list[dict[str, Any]] = []
            if seed is not None:
                controller = candidate_context[seed["crop_candidate_id"]]
                adaptive = refine_crop_until_stable(
                    source_image=controller["source_image"], source_sha256=controller["source_sha"], figure_id=controller["figure_id"], task_id=task_id,
                    initial_bbox=_box(seed["crop_bbox"]), allowed=controller["allowed"], target_mask=controller["target_mask"], contamination_masks=controller["contamination_masks"],
                    shape_metrics=controller["shape_metrics"], output_dir=stage_dir, max_iterations=self.settings.adaptive_max_iterations, source_level=controller["source_extent"].level,
                )
                adaptive_source_extent = controller["source_extent"]
                adaptive_target_record = controller["target_mask"][0]
                adaptive_contamination_records = controller["contamination_masks"]
                source_recovery_attempts.append({"source_level": adaptive_source_extent.level, "status": adaptive["status"], "strategy": "CURRENT_FIGURE_STRICT_LAYOUT", "crop_bbox": adaptive.get("final", {}).get("crop_bbox") if isinstance(adaptive.get("final"), dict) else None})
                final_qc_for_recovery = adaptive.get("final", {}).get("qc") if isinstance(adaptive.get("final"), dict) else None
                recovery_reasons = set(final_qc_for_recovery.get("reasons", []) if isinstance(final_qc_for_recovery, dict) else [])
                margin_only = bool(recovery_reasons & {"TARGET_SAFE_MARGIN_SHORTFALL", "TARGET_SAFE_MARGIN_SHORTFALL_LEFT", "TARGET_SAFE_MARGIN_SHORTFALL_RIGHT", "TARGET_SAFE_MARGIN_SHORTFALL_TOP", "TARGET_SAFE_MARGIN_SHORTFALL_BOTTOM"}) and not bool(recovery_reasons & {"TARGET_INK_BORDER_TOUCH", "NEIGHBOR_STRUCTURE_CONTAMINATION", "RESULT_TEXT_CONTAMINATION", "CONDITION_TEXT_CONTAMINATION", "TARGET_MASK_APPROXIMATE_REVIEW_REQUIRED", "TARGET_MASK_UNRESOLVED"})
                # A card/layout cell is a first constraint, not evidence that
                # upstream Figure pixels do not exist.  Relax only to the
                # actual Figure extent; contamination masks still veto QC.
                if margin_only and adaptive["status"] != "ADAPTIVE_CROP_PASS" and controller["strict_allowed"] != adaptive_source_extent.bounds:
                    relaxed = refine_crop_until_stable(
                        source_image=controller["source_image"], source_sha256=controller["source_sha"], figure_id=controller["figure_id"], task_id=task_id,
                        initial_bbox=_box(seed["crop_bbox"]), allowed=adaptive_source_extent.bounds, target_mask=controller["target_mask"], contamination_masks=controller["contamination_masks"],
                        shape_metrics=controller["shape_metrics"], output_dir=stage_dir / "layout_relaxed", max_iterations=self.settings.adaptive_max_iterations, source_level=adaptive_source_extent.level,
                    )
                    source_recovery_attempts.append({"source_level": adaptive_source_extent.level, "status": relaxed["status"], "strategy": "LAYOUT_BOUNDARY_RELAXED_RECROP", "crop_bbox": relaxed.get("final", {}).get("crop_bbox") if isinstance(relaxed.get("final"), dict) else None})
                    if relaxed["status"] == "ADAPTIVE_CROP_PASS":
                        adaptive = relaxed
                # Only a declared, reversible parent source may supply new
                # pixels.  Figure-relative masks are reprojected before every
                # parent-level QC; no old crop or old QC is reused.
                needs_parent = adaptive["status"] != "ADAPTIVE_CROP_PASS" and margin_only
                if needs_parent:
                    for parent_extent in controller["source_extents"][1:]:
                        try:
                            parent_target = _source_mask_pair(record=controller["target_mask"][0], figure_mask=controller["target_mask"][1], extent=parent_extent, output_dir=stage_dir / "source_masks")
                            parent_contaminations = [_source_mask_pair(record=record, figure_mask=image, extent=parent_extent, output_dir=stage_dir / "source_masks") for record, image in controller["contamination_masks"]]
                        except ValueError:
                            source_recovery_attempts.append({"source_level": parent_extent.level, "status": "SOURCE_COORDINATE_TRANSFORM_INVALID", "strategy": "PARENT_SOURCE_RECROP"})
                            continue
                        parent_initial = parent_extent.figure_to_source_box(_box(seed["crop_bbox"]))
                        parent_adaptive = refine_crop_until_stable(
                            source_image=parent_extent.image, source_sha256=parent_extent.source_sha256, figure_id=controller["figure_id"], task_id=task_id,
                            initial_bbox=parent_initial, allowed=parent_extent.bounds, target_mask=parent_target, contamination_masks=parent_contaminations,
                            shape_metrics=controller["shape_metrics"], output_dir=stage_dir / "parent_recrops" / sha256_value({"task": task_id, "level": parent_extent.level})[:12], max_iterations=self.settings.adaptive_max_iterations, source_level=parent_extent.level,
                        )
                        source_recovery_attempts.append({"source_level": parent_extent.level, "status": parent_adaptive["status"], "strategy": "PARENT_PAGE_SOURCE_RECOVERED" if parent_extent.level == "PARENT_PAGE_RASTER" else "HIGH_RESOLUTION_PAGE_RECROP", "crop_bbox": parent_adaptive.get("final", {}).get("crop_bbox") if isinstance(parent_adaptive.get("final"), dict) else None, "source_path": str(parent_extent.source_path.resolve()), "source_sha256": parent_extent.source_sha256})
                        source_coordinate_transforms.append({**parent_extent.transform_record(task_id=task_id, figure_id=figure_id), "target_mask_page_coordinates": list(parent_extent.figure_to_source_box(_box(controller["target_mask"][0]["bbox_figure"]))), "contamination_mask_page_coordinates": [{"mask_id": record["mask_id"], "bbox": list(parent_extent.figure_to_source_box(_box(record["bbox_figure"]))) } for record, _ in controller["contamination_masks"]], "crop_bbox_page": parent_adaptive.get("final", {}).get("crop_bbox") if isinstance(parent_adaptive.get("final"), dict) else None, "crop_bbox_figure_equivalent": list(parent_extent.source_to_figure_box(_box(parent_adaptive["final"]["crop_bbox"]))) if isinstance(parent_adaptive.get("final"), dict) else None})
                        if parent_adaptive["status"] == "ADAPTIVE_CROP_PASS":
                            adaptive = parent_adaptive
                            adaptive_source_extent = parent_extent
                            adaptive_target_record = parent_target[0]
                            adaptive_contamination_records = parent_contaminations
                            break
                if needs_parent and len(controller["source_extents"]) == 1:
                    source_recovery_attempts.append({"source_level": "PDF_PAGE_NATIVE_COORDINATES", "status": "SOURCE_PIXEL_UNAVAILABLE", "strategy": "PARENT_SOURCE_RECOVERY", "reason": "NO_DECLARED_REVERSIBLE_PARENT_SOURCE"})
                adaptive_iterations.extend([{**item, "scope_card_id": scope_card_id or None} for item in adaptive["iterations"]])
                pixelwise_metrics.extend([{**item, "scope_card_id": scope_card_id or None, "phase": "ADAPTIVE"} for item in adaptive["pixel_metrics"]])
                adaptive_actions.extend([{**item, "scope_card_id": scope_card_id or None} for item in adaptive["actions"]])
                mask_projections.extend(adaptive["projections"])
            final = adaptive.get("final") if adaptive is not None else None
            adaptive_status = str(adaptive.get("status")) if adaptive is not None else "SAFE_RECTANGLE_NOT_FOUND"
            final_qc = final.get("qc") if isinstance(final, dict) and isinstance(final.get("qc"), dict) else None
            is_pass = adaptive_status == "ADAPTIVE_CROP_PASS" and final_qc is not None and final_qc.get("crop_status") == "CROP_QC_PASS"
            controller = candidate_context.get(seed["crop_candidate_id"]) if seed is not None else None
            # Delivery has a distinct boundary from formal OCSR eligibility.
            # An original-source structure crop is retained for inspection even
            # when TARGET_MASK_UNRESOLVED or QC requires review; that path is
            # explicitly flagged as non-OCSR and all releases remain false.
            delivery_final = final if isinstance(final, dict) and final.get("raw_crop_path") else seed
            delivery_qc = final_qc if final_qc is not None else (delivery_final.get("qc") if isinstance(delivery_final, dict) else None)
            target_record = adaptive_target_record or (controller["target_mask"][0] if controller is not None else None)
            contamination_records = adaptive_contamination_records or (controller["contamination_masks"] if controller is not None else [])
            final_source_extent = adaptive_source_extent or (controller["source_extent"] if controller is not None else None)
            final_crop_source_box = _box(delivery_final.get("crop_bbox")) if isinstance(delivery_final, dict) else None
            final_crop_figure_box = final_source_extent.source_to_figure_box(final_crop_source_box) if final_source_extent is not None and final_crop_source_box is not None else None
            boundary = _boundary_diagnostic(task_id=task_id, figure_id=figure_id, qc=final_qc, source_extent=final_source_extent, strict_allowed=(controller["strict_allowed"] if controller is not None else None), final_crop_box=final_crop_source_box, target_mask_status=str(target_record.get("review_status") if target_record else "TARGET_MASK_UNRESOLVED"))
            boundary["source_recovery_attempts"] = source_recovery_attempts
            boundary["final_source_level"] = final_source_extent.level if final_source_extent else "CURRENT_FIGURE_IMAGE"
            boundary_diagnostics.append(boundary)
            for attempt in source_recovery_attempts:
                if attempt.get("strategy") in {"PARENT_PAGE_SOURCE_RECOVERED", "HIGH_RESOLUTION_PAGE_RECROP"}:
                    parent_source_recrops.append({"task_id": task_id, "scope_card_id": scope_card_id or None, "figure_id": figure_id, "previous_bbox": list(_box(seed["crop_bbox"])) if seed is not None and _box(seed["crop_bbox"]) is not None else None, "rebuilt_bbox": attempt.get("crop_bbox"), "rebuild_strategy": attempt.get("strategy"), "source_level": attempt.get("source_level"), "source_path": attempt.get("source_path"), "source_sha256": attempt.get("source_sha256"), "status": attempt.get("status"), "release_to_scope": False, "release_to_graph": False, "release_to_csv": False})
            crop_status = "CROP_QC_PASS" if is_pass else "CROP_REVIEW_REQUIRED"
            reasons = [] if is_pass else (list(delivery_qc.get("reasons", [])) if isinstance(delivery_qc, dict) else sorted({reason for item in task_candidates for reason in item.get("reasons", [])}) or [adaptive_status])
            final_row = {"task_id": task_id, "scope_card_id": scope_card_id or None, "figure_id": figure_id, "adaptive_status": adaptive_status, "seed_crop_candidate_id": seed["crop_candidate_id"] if seed is not None else None, "selected_crop_id": delivery_final.get("crop_candidate_id") if isinstance(delivery_final, dict) else None, "selected_crop_path": delivery_final.get("raw_crop_path") if isinstance(delivery_final, dict) else None, "selected_crop_sha256": delivery_final.get("raw_crop_sha256") if isinstance(delivery_final, dict) else None, "selected_crop_for_ocsr": is_pass, "crop_bbox_figure": list(final_crop_figure_box) if final_crop_figure_box is not None else None, "crop_bbox_source": list(final_crop_source_box) if final_crop_source_box is not None else None, "raw_crop_path": delivery_final.get("raw_crop_path") if isinstance(delivery_final, dict) else None, "raw_crop_sha256": delivery_final.get("raw_crop_sha256") if isinstance(delivery_final, dict) else None, "structure_crop": {"path": delivery_final.get("raw_crop_path") if isinstance(delivery_final, dict) else None, "sha256": delivery_final.get("raw_crop_sha256") if isinstance(delivery_final, dict) else None, "bbox_figure": list(final_crop_figure_box) if final_crop_figure_box is not None else None, "bbox_source": list(final_crop_source_box) if final_crop_source_box is not None else None, "purpose": "RAW_RECTANGULAR_OCSR_INPUT", "eligible_for_ocsr": is_pass}, "tight_crop": controller.get("tight_crop") if controller is not None else None, "context_crop": controller.get("context_crop") if controller is not None else None, "current_source_level": final_source_extent.level if final_source_extent else "CURRENT_FIGURE_IMAGE", "source_path": str(final_source_extent.source_path.resolve()) if final_source_extent else None, "source_sha256": final_source_extent.source_sha256 if final_source_extent else None, "target_mask_id": target_record["mask_id"] if target_record else None, "target_mask_sha256": target_record["mask_sha256"] if target_record else None, "target_mask_status": target_record.get("review_status") if target_record else "TARGET_MASK_UNRESOLVED", "structure_completeness_status": boundary["structure_completeness_status"], "padding_status": boundary["padding_status"], "boundary_status": boundary["boundary_status"], "source_recovery_attempts": source_recovery_attempts, "crop_qc_status": crop_status, "crop_qc_reasons": reasons, "ready_for_structure_extraction": is_pass, "model_input_mode": "RAW_RECTANGULAR_CROP", "mask_used_for_model_input": False, "diagnostic_ocsr_only": False, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}
            if not is_pass and isinstance(delivery_final, dict) and delivery_final.get("raw_crop_path") and _diagnostic_eligible(delivery_qc):
                diagnostic = diagnostic_executor.run(task_id=task_id, crop_path=Path(str(delivery_final["raw_crop_path"])), source_crop_sha256=str(delivery_final.get("raw_crop_sha256") or ""))
                diagnostic_ocsr_results.append(diagnostic)
                final_row["diagnostic_ocsr_only"] = bool(diagnostic.get("diagnostic_ocsr_only"))
                boundary["diagnostic_ocsr_only"] = bool(diagnostic.get("diagnostic_ocsr_only"))
            elif not is_pass and _diagnostic_eligible(delivery_qc):
                diagnostic_ocsr_results.append({"task_id": task_id, "diagnostic_ocsr_only": False, "status": "DIAGNOSTIC_OCSR_NOT_RUN", "reason": "RAW_CROP_UNAVAILABLE", "release_to_scope": False, "release_to_graph": False, "release_to_csv": False})
            final_safe_crops.append(final_row)
            if isinstance(delivery_final, dict):
                provenance.append({"evidence_id": str(delivery_final["crop_candidate_id"]), "producer": self.stage_id, "source_type": "ORIGINAL_HIGH_RESOLUTION_FIGURE_ADAPTIVE_CROP" if final_source_extent is None or final_source_extent.level == "CURRENT_FIGURE_IMAGE" else final_source_extent.level, "source_ref": str(final_source_extent.source_path.resolve()) if final_source_extent else str(source_path.resolve()), "source_hash": final_source_extent.source_sha256 if final_source_extent else source_sha, "page": task.get("page_id"), "bbox": list(final_crop_source_box) if final_crop_source_box is not None else None, "field_paths": ["data.final_safe_crops"], "notes": "Crop was re-read from an evidenced original Figure/page source; no mask was applied to model pixels and no canvas was padded."})
            if not is_pass:
                review_items.append({"review_id": f"crop-review-{sha256_value({'task': task_id, 'adaptive_status': adaptive_status})[:16]}", "task_id": task_id, "scope_card_id": scope_card_id or None, "status": crop_status, "reason": sorted(set([*reasons, adaptive_status])), "source_figure_path": str(source_path.resolve()), "card_region": task.get("final_card_region") or task.get("card_region"), "detector_bbox_figure": [item["detector_bbox_figure"] for item in task_candidates], "crop_candidates": task_candidates, "adaptive_iterations": adaptive.get("iterations", []) if adaptive else [], "neighboring_scope_cards": [item.get("scope_card_id") for item in cards_by_figure.get(figure_id, []) if item.get("scope_card_id") != scope_card_id], "excluded_regions": [{"type": name, "bbox": list(item)} for name, item in exclusions], "allowed_actions": ["SELECT_EXISTING_CROP", "JUDGE_STRUCTURE_COMPLETENESS", "JUDGE_TEXT_OR_NEIGHBOR_CONTAMINATION", "EVIDENCE_INSUFFICIENT", "REQUEST_DIRECTIONAL_RECROP"], "prohibited_actions": ["CREATE_BBOX", "CHANGE_STRUCTURE", "GENERATE_SMILES", "CHANGE_RELEASE_GATE"]})
            selected.append({
                "task_id": task_id, "scope_card_id": scope_card_id or None, "source_figure_sha256": source_sha,
                "detector_bbox_figure": task_candidates[0]["detector_bbox_figure"] if task_candidates else None,
                "crop_candidates": task_candidate_ids, "seed_crop_candidate_id": seed["crop_candidate_id"] if seed is not None else None, "adaptive_status": adaptive_status,
                "selected_crop_id": delivery_final.get("crop_candidate_id") if isinstance(delivery_final, dict) else None, "selected_crop_path": delivery_final.get("raw_crop_path") if isinstance(delivery_final, dict) else None, "selected_crop_sha256": delivery_final.get("raw_crop_sha256") if isinstance(delivery_final, dict) else None, "selected_crop_for_ocsr": is_pass,
                "source_image_path": str(final_source_extent.source_path.resolve()) if final_source_extent else str(source_path.resolve()), "page_index": task.get("page_id"), "render_dpi": controller.get("source_render_dpi") if controller is not None else None, "coordinate_space": "FIGURE_IMAGE_PX_TOP_LEFT" if final_source_extent is None or final_source_extent.level == "CURRENT_FIGURE_IMAGE" else final_source_extent.level, "seed_bbox": task_candidates[0]["seed_bbox"] if task_candidates else None, "neighbor_bboxes": [list(item) for item in controller.get("source_neighbours", ())] if controller is not None else [],
                "current_source_level": final_source_extent.level if final_source_extent else "CURRENT_FIGURE_IMAGE", "current_source_path": str(final_source_extent.source_path.resolve()) if final_source_extent else str(source_path.resolve()), "current_source_sha256": final_source_extent.source_sha256 if final_source_extent else source_sha,
                "target_roi": ({"representation": target_record["representation"], "mask_id": target_record["mask_id"], "mask_path": target_record["mask_path"], "mask_sha256": target_record["mask_sha256"], "mask_status": target_record["review_status"], "roi_bbox_figure": target_record["bbox_figure"]} if target_record else None),
                "model_input_crop": {"crop_bbox_figure": list(final_crop_figure_box) if is_pass and final_crop_figure_box is not None else None, "crop_bbox_source": list(final_crop_source_box) if is_pass and final_crop_source_box is not None else None, "raw_crop_path": delivery_final.get("raw_crop_path") if is_pass and isinstance(delivery_final, dict) else None, "raw_crop_sha256": delivery_final.get("raw_crop_sha256") if is_pass and isinstance(delivery_final, dict) else None, "model_input_mode": "RAW_RECTANGULAR_CROP", "mask_used_for_model_input": False},
                "tight_crop": controller.get("tight_crop") if controller is not None else None, "structure_crop": {"path": delivery_final.get("raw_crop_path") if isinstance(delivery_final, dict) else None, "sha256": delivery_final.get("raw_crop_sha256") if isinstance(delivery_final, dict) else None, "bbox_figure": list(final_crop_figure_box) if final_crop_figure_box is not None else None, "bbox_source": list(final_crop_source_box) if final_crop_source_box is not None else None, "purpose": "RAW_RECTANGULAR_OCSR_INPUT", "eligible_for_ocsr": is_pass}, "context_crop": controller.get("context_crop") if controller is not None else None,
                "contamination_masks": [{"mask_id": record["mask_id"], "object_type": record["object_type"], "mask_path": record["mask_path"], "mask_sha256": record["mask_sha256"]} for record, _ in contamination_records],
                "mask_projection_status": "MASK_PROJECTION_PASS" if is_pass else "MASK_EVIDENCE_INSUFFICIENT", "crop_status": crop_status, "crop_qc_reasons": reasons,
                "safe_expansion_directions": sorted({str(item["expansion_direction"]) for item in expansion_plans if item.get("task_id") == task_id and item.get("expansion_status") == "EXPANSION_APPLIED"}),
                "ready_for_structure_extraction": is_pass, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False,
            })
        diagnostic_executor.close()
        report = {"document_id": document_id, "refiner_version": REFINER_VERSION, "task_count": len(grouped), "candidate_count": len(candidates), "crop_qc_pass_count": sum(item.get("ready_for_structure_extraction") is True for item in selected), "review_required_count": len(review_items), "false_release_count": 0}
        status = ModuleStatus.SUCCESS if not review_items else ModuleStatus.REVIEW_REQUIRED
        inputs_fingerprint = {"redetection_results": sha256_file(self.settings.redetection_results_path), "figure_labels": sha256_file(self.settings.figure_labels_path), "scope_cards": sha256_file(self.settings.scope_cards_path), "adaptive_max_iterations": str(self.settings.adaptive_max_iterations), "parent_page_raster": sha256_file(self.settings.parent_page_raster) if self.settings.parent_page_raster and self.settings.parent_page_raster.is_file() else "", "high_resolution_pdf": sha256_file(self.settings.high_resolution_pdf) if self.settings.high_resolution_pdf and self.settings.high_resolution_pdf.is_file() else "", "pdf_page_number": str(self.settings.pdf_page_number or ""), "high_resolution_render_dpi": str(self.settings.high_resolution_render_dpi), "diagnostic_ocsr_enabled": str(self.settings.diagnostic_ocsr_enabled), "refiner_version": REFINER_VERSION}
        metrics = {"real_detector_candidate_count": sum(len(item.get("candidate_results", [])) for item in results), "crop_candidate_count": len(candidates), "mask_count": len(roi_masks), "mask_projection_count": len(mask_projections), "target_shape_count": len(target_shape_records), "target_mask_recovery_count": len(target_mask_recovery_records), "source_extent_record_count": len(source_extent_records), "parent_source_recrop_count": len(parent_source_recrops), "diagnostic_ocsr_count": sum(1 for item in diagnostic_ocsr_results if item.get("diagnostic_ocsr_only") is True), "adaptive_iteration_count": len(adaptive_iterations), "adaptive_action_count": len(adaptive_actions), "crop_qc_pass_count": report["crop_qc_pass_count"], "review_required_count": len(review_items), "false_release_count": 0, "model_input_mode": "RAW_RECTANGULAR_CROP", "masked_input_enabled": False}
        self._write(path=stage_dir / "structure_roi_masks.json", schema_name="chem_workflow.structure_roi_masks", schema=STRUCTURE_ROI_MASKS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "masks": roi_masks}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "target_shape_extraction.json", schema_name="chem_workflow.target_shape_extraction", schema=TARGET_SHAPE_EXTRACTION_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "targets": target_shape_records}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "target_mask_recovery.json", schema_name="chem_workflow.target_mask_recovery", schema=TARGET_MASK_RECOVERY_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "records": target_mask_recovery_records}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "source_extent_resolution.json", schema_name="chem_workflow.source_extent_resolution", schema=SOURCE_EXTENT_RESOLUTION_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "records": source_extent_records}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "parent_source_recrops.json", schema_name="chem_workflow.parent_source_recrops", schema=PARENT_SOURCE_RECROPS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "recrops": parent_source_recrops}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "source_coordinate_transforms.json", schema_name="chem_workflow.source_coordinate_transforms", schema=SOURCE_COORDINATE_TRANSFORMS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "transforms": source_coordinate_transforms}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "boundary_diagnostics.json", schema_name="chem_workflow.boundary_diagnostics", schema=BOUNDARY_DIAGNOSTICS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "records": boundary_diagnostics}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "diagnostic_ocsr_results.json", schema_name="chem_workflow.diagnostic_ocsr_results", schema=DIAGNOSTIC_OCSR_RESULTS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "results": diagnostic_ocsr_results, "test_only": True, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "crop_mask_projections.json", schema_name="chem_workflow.crop_mask_projections", schema=CROP_MASK_PROJECTIONS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "projections": mask_projections}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "mask_aware_crop_qc.json", schema_name="chem_workflow.mask_aware_crop_qc", schema=MASK_AWARE_CROP_QC_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "records": mask_qc_records}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "pixelwise_mask_metrics.json", schema_name="chem_workflow.pixelwise_mask_metrics", schema=PIXELWISE_MASK_METRICS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "records": pixelwise_metrics}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "adaptive_crop_iterations.json", schema_name="chem_workflow.adaptive_crop_iterations", schema=ADAPTIVE_CROP_ITERATIONS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "iterations": adaptive_iterations}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "adaptive_crop_actions.json", schema_name="chem_workflow.adaptive_crop_actions", schema=ADAPTIVE_CROP_ACTIONS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "actions": adaptive_actions}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "final_safe_crop.json", schema_name="chem_workflow.final_safe_crop", schema=FINAL_SAFE_CROP_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "crops": final_safe_crops, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "safe_expansion_plans.json", schema_name="chem_workflow.safe_expansion_plans", schema=SAFE_EXPANSION_PLANS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "plans": expansion_plans}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "structure_crop_candidates.json", schema_name="chem_workflow.structure_crop_candidates", schema=STRUCTURE_CROP_CANDIDATES_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "candidates": candidates}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        # A stable delivery-oriented alias for downstream OCSR, label binding,
        # and visual-review harnesses.  It uses the frozen candidates schema
        # and contains only raw-source crop references; it has no release
        # semantics and cannot substitute for selected production inputs.
        self._write(path=stage_dir / "mol_detect_crop_delivery.json", schema_name="chem_workflow.structure_crop_candidates", schema=STRUCTURE_CROP_CANDIDATES_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "candidates": candidates}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "structure_crop_qc.json", schema_name="chem_workflow.structure_crop_qc", schema=STRUCTURE_CROP_QC_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "records": qc_records}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "structure_crop_review_queue.json", schema_name="chem_workflow.structure_crop_review_queue", schema=STRUCTURE_CROP_REVIEW_QUEUE_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "review_items": review_items, "test_only": True}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "selected_structure_crops.json", schema_name="chem_workflow.selected_structure_crops", schema=SELECTED_STRUCTURE_CROPS_SCHEMA, run_id=context.run_id, status=status, data={"document_id": document_id, "refiner_version": REFINER_VERSION, "selected_crops": selected, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False}, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        self._write(path=stage_dir / "scope_crop_refinement_report.json", schema_name="chem_workflow.structure_crop_refinement_report", schema=STRUCTURE_CROP_REFINEMENT_REPORT_SCHEMA, run_id=context.run_id, status=status, data=report, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        # Keep the Scope-side report filename stable for harness consumers;
        # its schema explicitly identifies this as crop refinement, never a
        # topology or release decision.
        self._write(path=stage_dir / "scope_resolution_report.json", schema_name="chem_workflow.structure_crop_refinement_report", schema=STRUCTURE_CROP_REFINEMENT_REPORT_SCHEMA, run_id=context.run_id, status=status, data=report, input_fingerprints=inputs_fingerprint, provenance=provenance, metrics=metrics)
        return ModuleExecution(status=status, data=report, provenance=provenance, issues=[], metrics=metrics)
