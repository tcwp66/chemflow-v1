"""Evidence-bound OCSR input policy, assessment, and adaptive PDF re-rendering.

The OCSR models never receive an arbitrary enlarged PNG.  When a crop needs
more pixels, this module plans a bounded, local render from the declared
original PDF using the segment's recorded Figure-to-page transform and mask.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from pathlib import Path
from typing import Any, Mapping

import numpy as np
from PIL import Image, ImageFilter

from chem_workflow.io import sha256_file, sha256_value


@dataclass(frozen=True)
class OcsrInputPolicy:
    """One frozen policy shared by crop QC and the OCSR input planner."""

    min_long_edge_px: int = 1200
    target_long_edge_px: int = 1400
    min_short_edge_px: int = 400
    min_margin_px: int = 90
    min_bond_length_px: int = 18
    min_stroke_width_px: float = 1.2
    min_render_dpi: int = 600
    max_render_dpi: int = 1800
    dpi_step: int = 50
    max_total_pixels: int = 12_000_000
    max_attempts: int = 4
    # This tolerance is expressed in the source Figure coordinate system, not
    # in a rendered PNG's pixels.  It is scaled deterministically when a PDF
    # clip is rendered, so it covers Figure-to-PDF registration rounding
    # without becoming a hidden fixed-resolution crop rule.
    mask_dilation_px: int = 1

    def __post_init__(self) -> None:
        if self.min_long_edge_px < 2 or self.target_long_edge_px < self.min_long_edge_px:
            raise ValueError("OCSR target_long_edge_px must be at least min_long_edge_px.")
        if self.min_short_edge_px < 2 or self.min_margin_px < 0:
            raise ValueError("OCSR image dimensions and margin must be non-negative usable values.")
        if self.min_render_dpi < 1 or self.max_render_dpi < self.min_render_dpi or self.dpi_step < 1:
            raise ValueError("OCSR render DPI bounds are invalid.")
        if self.max_total_pixels < 1 or self.max_attempts < 1:
            raise ValueError("OCSR planner resource limits must be positive.")
        if self.min_bond_length_px < 1 or self.min_stroke_width_px <= 0:
            raise ValueError("OCSR detail thresholds must be positive.")
        if self.mask_dilation_px < 1 or self.mask_dilation_px % 2 == 0:
            raise ValueError("mask_dilation_px must be a positive odd Figure-pixel integer.")

    @classmethod
    def from_config(cls, config: Mapping[str, Any] | None) -> "OcsrInputPolicy":
        root = config.get("ocsr") if isinstance(config, Mapping) else None
        if not isinstance(root, Mapping) and isinstance(config, Mapping):
            release_gate = config.get("release_gate")
            root = release_gate.get("ocsr") if isinstance(release_gate, Mapping) else None
        raw = root.get("input_policy") if isinstance(root, Mapping) else None
        if raw is None:
            return cls()
        if not isinstance(raw, Mapping):
            raise ValueError("ocsr.input_policy must be a mapping.")
        allowed = set(cls.__dataclass_fields__)
        unknown = sorted(set(raw) - allowed)
        if unknown:
            raise ValueError(f"Unknown ocsr.input_policy field(s): {', '.join(unknown)}")
        return cls(**{key: raw[key] for key in allowed if key in raw})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def fingerprint(self) -> str:
        return sha256_value(self.to_dict())


def assess_ocsr_image(
    path: Path,
    *,
    policy: OcsrInputPolicy | None = None,
    min_long_edge_px: int | None = None,
    effective_render_dpi: int | None = None,
    source_type: str | None = None,
    was_resized: bool = False,
) -> dict[str, Any]:
    """Assess one native OCSR image without changing a single pixel.

    ``min_long_edge_px`` remains a compatibility override for diagnostic
    callers.  Production callers pass the single :class:`OcsrInputPolicy`.
    """

    active = policy or OcsrInputPolicy()
    if min_long_edge_px is not None:
        active = OcsrInputPolicy(**{**active.to_dict(), "min_long_edge_px": min_long_edge_px, "target_long_edge_px": max(active.target_long_edge_px, min_long_edge_px)})
    with Image.open(path) as image:
        rgb = np.asarray(image.convert("RGB"))
    height, width = rgb.shape[:2]
    gray = rgb.mean(axis=2)
    ink = gray < 220
    longest, shortest = max(width, height), min(width, height)
    flags: list[str] = []
    native_resolution_status = "PASS"
    if longest < active.min_long_edge_px:
        native_resolution_status = "LOW_RESOLUTION"
        flags.append("LOW_RESOLUTION")
    elif shortest < active.min_short_edge_px:
        native_resolution_status = "SHORT_EDGE_TOO_SMALL"
        flags.append("SHORT_EDGE_TOO_SMALL")
    if ink.any():
        ys, xs = np.where(ink)
        margin = min(int(xs.min()), int(ys.min()), width - 1 - int(xs.max()), height - 1 - int(ys.max()))
        margin_status = "PASS" if margin >= active.min_margin_px else "INSUFFICIENT_MARGIN"
        if margin_status != "PASS":
            flags.append(margin_status)
        ink_ratio = float(ink.mean())
        detail = _detail_metrics(ink)
        detail_resolution_status = _detail_status(detail, active)
        if detail_resolution_status != "PASS":
            flags.append(detail_resolution_status)
        saturation = rgb.max(axis=2).astype(int) - rgb.min(axis=2).astype(int)
        if float((saturation > 70).mean()) > 0.05:
            flags.append("COLOR_ANNOTATION_PRESENT")
    else:
        margin = 0
        ink_ratio = 0.0
        margin_status = "INSUFFICIENT_MARGIN"
        detail = {"status": "DETAIL_METRICS_UNAVAILABLE", "median_stroke_width_px": None, "bond_like_line_length_px": None}
        detail_resolution_status = "DETAIL_METRICS_UNAVAILABLE"
        flags.extend([margin_status, detail_resolution_status])
    blocking = {
        "LOW_RESOLUTION",
        "SHORT_EDGE_TOO_SMALL",
        "INSUFFICIENT_MARGIN",
        "LOW_BOND_RESOLUTION",
        "LOW_STROKE_RESOLUTION",
        "DETAIL_METRICS_UNAVAILABLE",
        "THIN_STROKE",
    }
    return {
        "input_path": str(path.resolve()),
        "native_crop_size_px": [width, height],
        "model_input_size_px": [width, height],
        "effective_render_dpi": effective_render_dpi,
        "was_resized": was_resized,
        "source_type": source_type,
        "width": width,
        "height": height,
        "longest_edge_px": longest,
        "shortest_edge_px": shortest,
        "ink_ratio": round(ink_ratio, 8),
        "observed_padding_px": margin,
        "required_padding_px": active.min_margin_px,
        "native_resolution_status": native_resolution_status,
        "detail_resolution_status": detail_resolution_status,
        "margin_status": margin_status,
        "detail_metrics": detail,
        "flags": sorted(set(flags)),
        "status": "SUITABLE" if not set(flags).intersection(blocking) else "RECROP_REQUIRED",
    }


def plan_and_render_adaptive_pdf_crop(
    *,
    source_pdf: Path,
    segment: Mapping[str, Any],
    figure: Mapping[str, Any] | None,
    selected_crop_kind: str | None,
    output_dir: Path,
    policy: OcsrInputPolicy,
) -> tuple[Path | None, dict[str, Any]]:
    """Plan, render, validate, and archive a bounded OCSR input crop.

    The planner accepts only declared segment geometry.  It never locates a
    crop by image template matching and never copies or enlarges the prior
    raster crop.  A rendered image is accepted only after the same policy
    used for planning validates its native pixels.
    """

    source_pdf = source_pdf.resolve()
    segment_id = str(segment.get("segment_id") or "unknown")
    base: dict[str, Any] = {
        "planner_version": "adaptive-pdf-ocsr-input-1.1.0",
        "policy": policy.to_dict(),
        "policy_sha256": policy.fingerprint,
        "segment_id": segment_id,
        "status": "OCSR_INPUT_BLOCKED",
        "source_pdf_path": str(source_pdf),
        "source_pdf_sha256": sha256_file(source_pdf) if source_pdf.is_file() else None,
        "selected_crop_kind": selected_crop_kind,
        "attempts": [],
        "selected_crop_path": None,
        "selected_crop_sha256": None,
    }
    if not source_pdf.is_file():
        return None, {**base, "reason": "HIGH_RES_SOURCE_PDF_MISSING"}
    if figure is None:
        return None, {**base, "reason": "PDF_COORDINATES_UNAVAILABLE"}
    page_number = segment.get("page_number")
    if not isinstance(page_number, int) or page_number < 1:
        return None, {**base, "reason": "PDF_PAGE_NUMBER_INVALID"}
    mask_path = _selected_mask_path(segment, selected_crop_kind)
    if mask_path is None:
        return None, {**base, "reason": "SELECTED_SEGMENT_MASK_UNAVAILABLE"}
    figure_size = _figure_size(figure)
    page_bbox = _box(figure.get("page_bbox"))
    if figure_size is None or page_bbox is None:
        return None, {**base, "reason": "FIGURE_TO_PDF_TRANSFORM_UNAVAILABLE"}
    try:
        with Image.open(mask_path) as image:
            mask = np.asarray(image.convert("L")) > 0
    except (OSError, ValueError):
        return None, {**base, "reason": "SELECTED_SEGMENT_MASK_UNREADABLE"}
    if mask.shape != (figure_size[1], figure_size[0]):
        return None, {**base, "reason": "SELECTED_SEGMENT_MASK_DIMENSION_MISMATCH"}
    bbox_figure = _mask_bbox(mask)
    if bbox_figure is None:
        return None, {**base, "reason": "SELECTED_SEGMENT_MASK_EMPTY"}
    content_bbox = _figure_box_to_page(bbox_figure, page_bbox, figure_size)
    base.update(
        {
            "page_number": page_number,
            "content_bbox_figure": list(bbox_figure),
            "content_bbox_pdf": list(content_bbox),
            "figure_page_bbox": list(page_bbox),
            "figure_size_px": list(figure_size),
            "mask_path": str(mask_path),
            "mask_sha256": sha256_file(mask_path),
            "coordinate_transform": _coordinate_transform(page_bbox, figure_size),
        }
    )
    source_descriptor = _pdf_source_descriptor(source_pdf, page_number, content_bbox)
    base["source_descriptor"] = source_descriptor
    requested_dpi: int | None = None
    extra_margin_px = 0
    for attempt_index in range(1, policy.max_attempts + 1):
        plan = _plan_pdf_clip(content_bbox, source_pdf, page_number, policy, requested_dpi, extra_margin_px)
        attempt: dict[str, Any] = {"attempt": attempt_index, **plan}
        if plan["status"] != "PLANNED":
            base["attempts"].append(attempt)
            return None, {**base, "reason": str(plan["reason"]), "final_quality": None}
        output_path = output_dir / f"attempt-{attempt_index:02d}.png"
        rendered, render = _render_masked_pdf_clip(
            source_pdf=source_pdf,
            page_number=page_number,
            clip_bbox=tuple(plan["clip_bbox_pdf"]),
            content_bbox=content_bbox,
            mask=mask,
            mask_bbox_figure=bbox_figure,
            figure_size=figure_size,
            dpi=int(plan["render_dpi"]),
            mask_dilation_px=policy.mask_dilation_px,
            output_path=output_path,
        )
        attempt["render"] = render
        if rendered is None:
            base["attempts"].append(attempt)
            return None, {**base, "reason": str(render.get("reason") or "HIGH_RES_PDF_RENDER_FAILED"), "final_quality": None}
        quality = assess_ocsr_image(rendered, policy=policy, effective_render_dpi=int(plan["render_dpi"]), source_type=str(source_descriptor["source_type"]), was_resized=False)
        attempt["quality"] = quality
        base["attempts"].append(attempt)
        if quality["status"] == "SUITABLE" and plan.get("reason") is None:
            return rendered, {
                **base,
                "status": "OCSR_INPUT_READY",
                "reason": None,
                "selected_crop_path": str(rendered),
                "selected_crop_sha256": sha256_file(rendered),
                "final_quality": quality,
                "render_dpi": int(plan["render_dpi"]),
                "clip_bbox_pdf": list(plan["clip_bbox_pdf"]),
            }
        if quality["status"] == "SUITABLE" and plan.get("reason") == "MAX_DPI_EXCEEDED":
            return rendered, {
                **base,
                "status": "OCSR_INPUT_REVIEW_REQUIRED",
                "reason": "MAX_DPI_EXCEEDED",
                "selected_crop_path": str(rendered),
                "selected_crop_sha256": sha256_file(rendered),
                "final_quality": quality,
                "render_dpi": int(plan["render_dpi"]),
                "clip_bbox_pdf": list(plan["clip_bbox_pdf"]),
            }
        flags = set(quality["flags"])
        if flags.intersection({"LOW_RESOLUTION", "SHORT_EDGE_TOO_SMALL", "LOW_BOND_RESOLUTION", "LOW_STROKE_RESOLUTION"}):
            next_dpi = int(plan["render_dpi"]) + policy.dpi_step
            if next_dpi > policy.max_render_dpi:
                reason = "SOURCE_RESOLUTION_INSUFFICIENT" if source_descriptor["source_type"] == "EMBEDDED_RASTER" else "MAX_DPI_EXCEEDED"
                # A vector/text PDF can still yield a readable, but below-policy,
                # crop at the declared maximum DPI.  Preserve that exact image as
                # a review-only OCSR input instead of silently losing the target.
                # The caller propagates the status to every candidate so visual
                # review remains mandatory; this branch never relaxes release.
                if source_descriptor["source_type"] != "EMBEDDED_RASTER":
                    return rendered, {
                        **base,
                        "status": "OCSR_INPUT_REVIEW_REQUIRED",
                        "reason": reason,
                        "selected_crop_path": str(rendered),
                        "selected_crop_sha256": sha256_file(rendered),
                        "final_quality": quality,
                        "render_dpi": int(plan["render_dpi"]),
                        "clip_bbox_pdf": list(plan["clip_bbox_pdf"]),
                    }
                return None, {**base, "reason": reason, "final_quality": quality}
            requested_dpi = next_dpi
            continue
        if "INSUFFICIENT_MARGIN" in flags:
            extra_margin_px += policy.dpi_step
            continue
        return None, {**base, "reason": "OCSR_INPUT_QUALITY_UNRESOLVED", "final_quality": quality}
    return None, {**base, "reason": "ADAPTIVE_RENDER_ATTEMPTS_EXHAUSTED", "final_quality": base["attempts"][-1].get("quality") if base["attempts"] else None}


def denoise_topology_check(source_path: Path, denoised_path: Path) -> dict[str, Any]:
    """Detect image-topology changes caused by denoising, never repair them."""
    source = _topology_signature(source_path)
    denoised = _topology_signature(denoised_path)
    comparable = all(source[key] is not None and denoised[key] is not None for key in ("component_count", "hole_count", "endpoint_count"))
    damaged = comparable and any(source[key] != denoised[key] for key in ("component_count", "hole_count", "endpoint_count"))
    return {"source": source, "denoised": denoised, "comparable": comparable, "status": "DENOISE_TOPOLOGY_DAMAGE" if damaged else ("DENOISE_TOPOLOGY_CHECK_UNAVAILABLE" if not comparable else "DENOISE_TOPOLOGY_PRESERVED")}


def _detail_metrics(ink: np.ndarray) -> dict[str, Any]:
    try:
        import cv2

        binary = (ink.astype(np.uint8) * 255)
        distance = cv2.distanceTransform(binary, cv2.DIST_L2, 3)
        cores = distance[distance >= 0.95]
        stroke = round(float(2.0 * np.median(cores)), 3) if cores.size else None
        lines = cv2.HoughLinesP(binary, 1, np.pi / 180.0, threshold=8, minLineLength=4, maxLineGap=3)
        lengths: list[float] = []
        if lines is not None:
            for line in lines:
                coordinates = np.asarray(line).reshape(-1)
                if coordinates.size != 4:
                    continue
                lengths.append(math.hypot(int(coordinates[2]) - int(coordinates[0]), int(coordinates[3]) - int(coordinates[1])))
        # Hough also observes atom glyph strokes.  A lower quantile therefore
        # is not a bond-length estimator and would reject a clear structure
        # merely because it contains ``Br`` or ``OH``.  The upper quartile is
        # a deterministic *bond-like line scale*; chemistry is still checked
        # only after candidate generation by RDKit and visual review.
        bond_like = round(float(np.percentile(lengths, 75)), 3) if lengths else None
        return {"status": "MEASURED", "median_stroke_width_px": stroke, "bond_like_line_length_px": bond_like}
    except Exception:
        return {"status": "DETAIL_METRICS_UNAVAILABLE", "median_stroke_width_px": None, "bond_like_line_length_px": None}


def _detail_status(detail: Mapping[str, Any], policy: OcsrInputPolicy) -> str:
    if detail.get("status") != "MEASURED":
        return "DETAIL_METRICS_UNAVAILABLE"
    stroke = detail.get("median_stroke_width_px")
    length = detail.get("bond_like_line_length_px")
    if not isinstance(stroke, (int, float)) or stroke < policy.min_stroke_width_px:
        return "LOW_STROKE_RESOLUTION"
    if not isinstance(length, (int, float)) or length < policy.min_bond_length_px:
        return "LOW_BOND_RESOLUTION"
    return "PASS"


def _selected_mask_path(segment: Mapping[str, Any], selected_crop_kind: str | None) -> Path | None:
    key = {"raw_masked": "raw_mask_path", "expanded_masked": "expanded_mask_path"}.get(selected_crop_kind or "")
    value = segment.get(key) if key else None
    path = Path(value).resolve() if isinstance(value, str) and value else None
    return path if path is not None and path.is_file() else None


def _figure_size(figure: Mapping[str, Any]) -> tuple[int, int] | None:
    width, height = figure.get("image_width"), figure.get("image_height")
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        return width, height
    return None


def _box(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _mask_bbox(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    ys, xs = np.where(mask)
    if not len(xs):
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _figure_box_to_page(box: tuple[int, int, int, int], page_box: tuple[float, float, float, float], figure_size: tuple[int, int]) -> tuple[float, float, float, float]:
    sx = (page_box[2] - page_box[0]) / figure_size[0]
    sy = (page_box[3] - page_box[1]) / figure_size[1]
    return tuple(round(value, 6) for value in (page_box[0] + box[0] * sx, page_box[1] + box[1] * sy, page_box[0] + box[2] * sx, page_box[1] + box[3] * sy))  # type: ignore[return-value]


def _coordinate_transform(page_box: tuple[float, float, float, float], figure_size: tuple[int, int]) -> dict[str, Any]:
    return {
        "from": "FIGURE_IMAGE_PX_TOP_LEFT",
        "to": "PDF_POINTS_TOP_LEFT",
        "scale_x_pt_per_px": round((page_box[2] - page_box[0]) / figure_size[0], 9),
        "scale_y_pt_per_px": round((page_box[3] - page_box[1]) / figure_size[1], 9),
        "translate_x_pt": page_box[0],
        "translate_y_pt": page_box[1],
    }


def _plan_pdf_clip(
    content_bbox: tuple[float, float, float, float],
    source_pdf: Path,
    page_number: int,
    policy: OcsrInputPolicy,
    requested_dpi: int | None,
    extra_margin_px: int,
) -> dict[str, Any]:
    try:
        import fitz

        document = fitz.open(source_pdf)
        page = document.load_page(page_number - 1)
        page_rect = (float(page.rect.x0), float(page.rect.y0), float(page.rect.x1), float(page.rect.y1))
        document.close()
    except Exception as exc:
        return {"status": "BLOCKED", "reason": "HIGH_RES_PDF_RENDER_FAILED", "error": f"{type(exc).__name__}: {exc}"[:300]}
    content_width = content_bbox[2] - content_bbox[0]
    content_height = content_bbox[3] - content_bbox[1]
    if content_width <= 0 or content_height <= 0:
        return {"status": "BLOCKED", "reason": "PDF_CONTENT_BBOX_INVALID"}
    dpi = requested_dpi or policy.min_render_dpi
    for _ in range(4):
        margin_px = policy.min_margin_px + extra_margin_px
        margin_pt = 72.0 * margin_px / dpi
        clip = (content_bbox[0] - margin_pt, content_bbox[1] - margin_pt, content_bbox[2] + margin_pt, content_bbox[3] + margin_pt)
        if clip[0] < page_rect[0] or clip[1] < page_rect[1] or clip[2] > page_rect[2] or clip[3] > page_rect[3]:
            return {"status": "BLOCKED", "reason": "PDF_CROP_MARGIN_UNAVAILABLE", "requested_margin_px": margin_px, "page_bbox_pdf": list(page_rect)}
        dpi_for_long = 72.0 * policy.target_long_edge_px / max(clip[2] - clip[0], clip[3] - clip[1])
        dpi_for_short = 72.0 * policy.min_short_edge_px / min(clip[2] - clip[0], clip[3] - clip[1])
        next_dpi = max(dpi, policy.min_render_dpi, int(math.ceil(max(dpi_for_long, dpi_for_short) / policy.dpi_step) * policy.dpi_step))
        if next_dpi == dpi:
            break
        dpi = next_dpi
    review_only_reason: str | None = None
    if dpi > policy.max_render_dpi:
        # Render at the declared ceiling so the model can produce a
        # review-only candidate.  The caller records this fact and prevents
        # programmatic release; it is not an implicit policy relaxation.
        review_only_reason = "MAX_DPI_EXCEEDED"
        dpi = policy.max_render_dpi
    margin_px = policy.min_margin_px + extra_margin_px
    margin_pt = 72.0 * margin_px / dpi
    clip = (content_bbox[0] - margin_pt, content_bbox[1] - margin_pt, content_bbox[2] + margin_pt, content_bbox[3] + margin_pt)
    width_px = math.ceil((clip[2] - clip[0]) * dpi / 72.0)
    height_px = math.ceil((clip[3] - clip[1]) * dpi / 72.0)
    if width_px * height_px > policy.max_total_pixels:
        return {"status": "BLOCKED", "reason": "MAX_RENDER_PIXELS_EXCEEDED", "estimated_size_px": [width_px, height_px], "max_total_pixels": policy.max_total_pixels}
    return {"status": "PLANNED", "reason": review_only_reason, "render_dpi": dpi, "requested_margin_px": margin_px, "clip_bbox_pdf": [round(value, 6) for value in clip], "estimated_size_px": [width_px, height_px]}


def _render_masked_pdf_clip(
    *,
    source_pdf: Path,
    page_number: int,
    clip_bbox: tuple[float, float, float, float],
    content_bbox: tuple[float, float, float, float],
    mask: np.ndarray,
    mask_bbox_figure: tuple[int, int, int, int],
    figure_size: tuple[int, int],
    dpi: int,
    mask_dilation_px: int,
    output_path: Path,
) -> tuple[Path | None, dict[str, Any]]:
    try:
        import fitz

        document = fitz.open(source_pdf)
        page = document.load_page(page_number - 1)
        pixmap = page.get_pixmap(matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0), clip=fitz.Rect(*clip_bbox), alpha=False)
        rotation = page.rotation
        document.close()
        source = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    except Exception as exc:
        return None, {"status": "RENDER_FAILED", "reason": "HIGH_RES_PDF_RENDER_FAILED", "error": f"{type(exc).__name__}: {exc}"[:300]}
    x0, y0, x1, y1 = mask_bbox_figure
    selected = Image.fromarray((mask[y0:y1, x0:x1].astype(np.uint8) * 255), mode="L")
    content_width_px = max(1, round((content_bbox[2] - content_bbox[0]) * dpi / 72.0))
    content_height_px = max(1, round((content_bbox[3] - content_bbox[1]) * dpi / 72.0))
    selected = selected.resize((content_width_px, content_height_px), Image.Resampling.NEAREST)
    # A binary Figure mask and an original PDF page have independent raster
    # grids.  Apply the declared Figure-pixel tolerance *after* scaling it to
    # the local PDF render; a literal 1--3 output-pixel dilation leaves seams
    # at high DPI and can erase true bond pixels.  This does not discover new
    # content: it only expands the selected segment boundary by the recorded,
    # policy-controlled registration tolerance.
    figure_mask_width = max(1, x1 - x0)
    figure_mask_height = max(1, y1 - y0)
    figure_to_render_scale = max(
        content_width_px / figure_mask_width,
        content_height_px / figure_mask_height,
    )
    mask_dilation_output_px = _odd_kernel_size(
        max(1, int(math.ceil(mask_dilation_px * figure_to_render_scale)))
    )
    if mask_dilation_output_px > 1:
        selected = selected.filter(ImageFilter.MaxFilter(size=mask_dilation_output_px))
    mask_canvas = Image.new("L", source.size, 0)
    offset = (round((content_bbox[0] - clip_bbox[0]) * dpi / 72.0), round((content_bbox[1] - clip_bbox[1]) * dpi / 72.0))
    mask_canvas.paste(selected, offset)
    result = Image.new("RGB", source.size, "white")
    result.paste(source, mask=mask_canvas)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    result.save(output_path, format="PNG", optimize=False)
    return output_path.resolve(), {
        "status": "RENDERED",
        "source_type": "ORIGINAL_PDF_LOCAL_CLIP",
        "render_dpi": dpi,
        "page_rotation": rotation,
        "clip_bbox_pdf": [round(value, 6) for value in clip_bbox],
        "mask_operation": "SEGMENT_MASK_MAPPED_TO_PDF_CLIP",
        "mask_bbox_figure": list(mask_bbox_figure),
        "figure_size_px": list(figure_size),
        "mask_dilation_source_figure_px": mask_dilation_px,
        "mask_dilation_output_px": mask_dilation_output_px,
        "figure_to_render_scale": round(figure_to_render_scale, 6),
        "native_crop_size_px": list(result.size),
        "crop_path": str(output_path.resolve()),
        "crop_sha256": sha256_file(output_path),
    }


def _odd_kernel_size(value: int) -> int:
    """Return the smallest positive odd morphology kernel at least ``value``."""
    return value if value % 2 else value + 1


def _pdf_source_descriptor(source_pdf: Path, page_number: int, content_bbox: tuple[float, float, float, float]) -> dict[str, Any]:
    try:
        import fitz

        document = fitz.open(source_pdf)
        page = document.load_page(page_number - 1)
        clip = fitz.Rect(*content_bbox)
        raster_rows: list[dict[str, Any]] = []
        for image in page.get_images(full=True):
            xref = int(image[0])
            rectangles = page.get_image_rects(xref)
            if not any(rect.intersects(clip) for rect in rectangles):
                continue
            metadata = document.extract_image(xref)
            raster_rows.append({"xref": xref, "width_px": metadata.get("width"), "height_px": metadata.get("height"), "display_rects_pdf": [[round(rect.x0, 6), round(rect.y0, 6), round(rect.x1, 6), round(rect.y1, 6)] for rect in rectangles if rect.intersects(clip)]})
        drawings = page.get_drawings()
        document.close()
        if raster_rows and not drawings:
            source_type = "EMBEDDED_RASTER"
        elif raster_rows:
            source_type = "MIXED_VECTOR_AND_RASTER"
        else:
            source_type = "VECTOR_OR_TEXT"
        return {"source_type": source_type, "embedded_rasters": raster_rows, "vector_drawing_count": len(drawings)}
    except Exception as exc:
        return {"source_type": "SOURCE_TYPE_UNAVAILABLE", "embedded_rasters": [], "error": f"{type(exc).__name__}: {exc}"[:300]}


def _topology_signature(path: Path) -> dict[str, int | None]:
    try:
        import cv2

        with Image.open(path) as image:
            gray = np.asarray(image.convert("L"))
        ink = (gray < 220).astype(np.uint8) * 255
        component_count = max(0, int(cv2.connectedComponents(ink, connectivity=8)[0]) - 1)
        inverse = cv2.bitwise_not(ink)
        count, labels = cv2.connectedComponents(inverse, connectivity=8)
        border = set(np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1]))))
        hole_count = sum(label not in border for label in range(1, count))
        skeleton = np.zeros(ink.shape, np.uint8)
        work = ink.copy()
        element = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
        while cv2.countNonZero(work):
            eroded = cv2.erode(work, element)
            skeleton = cv2.bitwise_or(skeleton, cv2.subtract(work, cv2.dilate(eroded, element)))
            work = eroded
        neighbours = cv2.filter2D((skeleton > 0).astype(np.uint8), -1, np.ones((3, 3), np.uint8))
        endpoint_count = int(np.logical_and(skeleton > 0, neighbours == 2).sum())
        return {"component_count": component_count, "hole_count": int(hole_count), "endpoint_count": endpoint_count}
    except Exception:
        return {"component_count": None, "hole_count": None, "endpoint_count": None}
