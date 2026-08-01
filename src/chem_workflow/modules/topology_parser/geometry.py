"""Deterministic geometry rules for visual reaction-topology candidates."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

from chem_workflow.io import sha256_value
from chem_workflow.modules.topology_parser.figure_input import SourceFigure

_LABEL_RE = re.compile(r"(?<![A-Za-z0-9])(?P<label>L\*|L\d{1,3}|\d{1,3}[A-Za-z]{1,3})(?![A-Za-z0-9])")


def valid_bbox(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def normalize_bbox(value: object, coordinate_system: object, figure: SourceFigure) -> tuple[float, float, float, float] | None:
    bbox = valid_bbox(value)
    if bbox is None:
        return None
    coordinate = str(coordinate_system or "NORMALIZED_TOP_LEFT").upper()
    if coordinate in {"NORMALIZED_TOP_LEFT", "NORMALIZED_0_1"}:
        x0, y0, x1, y1 = bbox
        if min(bbox) < 0 or x1 > 1 or y1 > 1:
            return None
        return x0 * figure.image_width, y0 * figure.image_height, x1 * figure.image_width, y1 * figure.image_height
    if coordinate in {"FIGURE_IMAGE_PX_TOP_LEFT", "FIGURE_IMAGE_PX", "PIXEL_TOP_LEFT", "PX"}:
        x0, y0, x1, y1 = bbox
        if x0 < 0 or y0 < 0 or x1 > figure.image_width or y1 > figure.image_height:
            return None
        return bbox
    return None


def page_bbox(figure: SourceFigure, bbox: tuple[float, float, float, float]) -> list[float]:
    x0, y0, x1, y1 = bbox
    page_x0, page_y0, page_x1, page_y1 = figure.page_bbox
    scale_x = (page_x1 - page_x0) / figure.image_width
    scale_y = (page_y1 - page_y0) / figure.image_height
    return [
        round(page_x0 + x0 * scale_x, 4),
        round(page_y0 + y0 * scale_y, 4),
        round(page_x0 + x1 * scale_x, 4),
        round(page_y0 + y1 * scale_y, 4),
    ]


def center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2)


def _label_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    match = _LABEL_RE.search(value)
    return match.group("label") if match else None


def bind_label_observations(
    *,
    structure_objects: list[dict[str, object]],
    observations: Iterable[dict[str, object]],
    figure: SourceFigure,
    evidence_for: callable,
) -> None:
    """Attach local label candidates using bounded, ambiguity-aware geometry.

    A nearby number is optional metadata, never object identity.  We bind an
    observation only when one structure is distinctly nearest in the local
    below/adjacent neighborhood; a tie remains unresolved rather than guessed.
    """

    normalised: list[tuple[str, tuple[float, float, float, float], dict[str, object]]] = []
    for index, observation in enumerate(observations, 1):
        label = _label_text(observation.get("label") or observation.get("text"))
        bbox = normalize_bbox(observation.get("bbox"), observation.get("coordinate_system"), figure)
        if label is None or bbox is None:
            continue
        normalised.append((label, bbox, observation))

    assigned: dict[str, list[dict[str, object]]] = {str(row["structure_object_id"]): [] for row in structure_objects}
    for label, label_bbox, observation in normalised:
        lx, ly = center(label_bbox)
        ranks: list[tuple[float, str]] = []
        for item in structure_objects:
            object_id = str(item["structure_object_id"])
            bbox = tuple(float(value) for value in item["bbox"])
            sx, sy = center(bbox)  # type: ignore[arg-type]
            width, height = max(1.0, bbox[2] - bbox[0]), max(1.0, bbox[3] - bbox[1])
            # A label is allowed directly below an object, or at its immediate
            # right/left.  Labels floating above an arrow or far into a
            # neighboring column are excluded.
            vertical_gap = max(0.0, label_bbox[1] - bbox[3])
            adjacent_vertical = abs(ly - sy) <= height * 0.45
            horizontal_distance = abs(lx - sx)
            horizontal_overlap = min(label_bbox[2], bbox[2]) > max(label_bbox[0], bbox[0])
            if vertical_gap <= max(12.0, height * 0.50) and (horizontal_overlap or horizontal_distance <= max(18.0, width * 0.55)):
                rank = (vertical_gap / height) + (horizontal_distance / width)
            elif adjacent_vertical and horizontal_distance <= max(18.0, width * 0.75):
                rank = 1.5 + horizontal_distance / width
            else:
                continue
            ranks.append((rank, object_id))
        ranks.sort()
        if not ranks or (len(ranks) > 1 and ranks[1][0] - ranks[0][0] < 0.25):
            continue
        object_id = ranks[0][1]
        source = str(observation.get("source") or "RUNNER_CANDIDATE").upper()
        if source not in {"MOLCOREF", "LOCAL_OCR", "RUNNER_CANDIDATE"}:
            source = "RUNNER_CANDIDATE"
        confidence = observation.get("confidence")
        valid_confidence = float(confidence) if isinstance(confidence, (int, float)) and 0 <= confidence <= 1 else None
        assigned[object_id].append(
            {
                "label": label,
                "bbox": [round(value, 4) for value in label_bbox],
                "source": source,
                "evidence_refs": [evidence_for("label", observation)],
                "confidence": valid_confidence,
            }
        )
    for item in structure_objects:
        object_id = str(item["structure_object_id"])
        candidates = assigned[object_id]
        labels = {str(candidate["label"]) for candidate in candidates}
        item["label_candidates"] = candidates
        item["label_status"] = "LABEL_UNRESOLVED" if not candidates else ("LABEL_RESOLVED" if len(labels) == 1 else "LABEL_MAPPING_CONFLICT")


def direction_from_candidate(candidate: dict[str, object]) -> str:
    direction = str(candidate.get("direction") or "").upper().replace("-", "_")
    aliases = {
        "LTR": "LEFT_TO_RIGHT",
        "RTL": "RIGHT_TO_LEFT",
        "TTB": "TOP_TO_BOTTOM",
        "BTT": "BOTTOM_TO_TOP",
        "LEFT_TO_RIGHT": "LEFT_TO_RIGHT",
        "RIGHT_TO_LEFT": "RIGHT_TO_LEFT",
        "TOP_TO_BOTTOM": "TOP_TO_BOTTOM",
        "BOTTOM_TO_TOP": "BOTTOM_TO_TOP",
    }
    if direction in aliases:
        return aliases[direction]
    tail, head = candidate.get("tail"), candidate.get("head")
    if isinstance(tail, (list, tuple)) and isinstance(head, (list, tuple)) and len(tail) == len(head) == 2:
        try:
            tx, ty, hx, hy = float(tail[0]), float(tail[1]), float(head[0]), float(head[1])
        except (TypeError, ValueError):
            return "UNKNOWN"
        if abs(hx - tx) >= abs(hy - ty):
            return "LEFT_TO_RIGHT" if hx > tx else "RIGHT_TO_LEFT"
        return "TOP_TO_BOTTOM" if hy > ty else "BOTTOM_TO_TOP"
    return "UNKNOWN"


def _role_rank(direction: str, arrow: tuple[float, float, float, float], object_bbox: tuple[float, float, float, float], role: str, figure: SourceFigure) -> float | None:
    ax, ay = center(arrow)
    ox, oy = center(object_bbox)
    if direction == "LEFT_TO_RIGHT":
        gap = arrow[0] - object_bbox[2] if role == "REACTANT" else object_bbox[0] - arrow[2]
        transverse = abs(oy - ay)
        scale_axis, scale_cross = figure.image_width, figure.image_height
    elif direction == "RIGHT_TO_LEFT":
        gap = object_bbox[0] - arrow[2] if role == "REACTANT" else arrow[0] - object_bbox[2]
        transverse = abs(oy - ay)
        scale_axis, scale_cross = figure.image_width, figure.image_height
    elif direction == "TOP_TO_BOTTOM":
        gap = arrow[1] - object_bbox[3] if role == "REACTANT" else object_bbox[1] - arrow[3]
        transverse = abs(ox - ax)
        scale_axis, scale_cross = figure.image_height, figure.image_width
    elif direction == "BOTTOM_TO_TOP":
        gap = object_bbox[1] - arrow[3] if role == "REACTANT" else arrow[1] - object_bbox[3]
        transverse = abs(ox - ax)
        scale_axis, scale_cross = figure.image_height, figure.image_width
    else:
        return None
    # Never cross the arrow into the opposite role.  A small overlap margin
    # covers arrowheads touching a structure bbox but is not a free pass.
    if gap < -max(4.0, scale_axis * 0.015) or gap > scale_axis * 0.48 or transverse > scale_cross * 0.30:
        return None
    return max(0.0, gap) / max(1.0, scale_axis) + transverse / max(1.0, scale_cross)


def role_objects_for_arrow(
    *,
    structures: list[dict[str, object]],
    arrow_bbox: tuple[float, float, float, float],
    direction: str,
    role: str,
    figure: SourceFigure,
) -> list[str]:
    ranked: list[tuple[float, str]] = []
    for structure in structures:
        bbox = tuple(float(value) for value in structure["bbox"])
        rank = _role_rank(direction, arrow_bbox, bbox, role, figure)  # type: ignore[arg-type]
        if rank is not None:
            ranked.append((rank, str(structure["structure_object_id"])))
    if not ranked:
        return []
    ranked.sort()
    best = ranked[0][0]
    # Retain co-reactants/co-products in the same local assembly but never an
    # entire scope row.  The relative margin is deterministic and audited.
    return [object_id for rank, object_id in ranked if rank <= best + 0.22]


def arrow_lane_reactants_for_arrow(
    *,
    structures: list[dict[str, object]],
    arrow_bbox: tuple[float, float, float, float],
    direction: str,
    figure: SourceFigure,
    excluded_object_ids: set[str] | None = None,
) -> list[str]:
    """Return uniquely arrow-associated co-reactant structures.

    A reagent structure may be printed above or below an arrow rather than on
    its tail side. It remains a reactant only when its bbox projects into the
    physical arrow lane and is uniquely local to that arrow. A structure on a
    product/reactant side, or an object merely near the Figure row, never
    qualifies through this path.
    """

    excluded = excluded_object_ids or set()
    horizontal = direction in {"LEFT_TO_RIGHT", "RIGHT_TO_LEFT"}
    if not horizontal and direction not in {"TOP_TO_BOTTOM", "BOTTOM_TO_TOP"}:
        return []
    axis0, axis1 = (arrow_bbox[0], arrow_bbox[2]) if horizontal else (arrow_bbox[1], arrow_bbox[3])
    cross0, cross1 = (arrow_bbox[1], arrow_bbox[3]) if horizontal else (arrow_bbox[0], arrow_bbox[2])
    axis_length = max(1.0, axis1 - axis0)
    figure_cross = float(figure.image_height if horizontal else figure.image_width)
    ranks: list[tuple[float, str]] = []
    for structure in structures:
        object_id = str(structure["structure_object_id"])
        if object_id in excluded:
            continue
        box = tuple(float(value) for value in structure["bbox"])
        object_axis0, object_axis1 = (box[0], box[2]) if horizontal else (box[1], box[3])
        object_cross0, object_cross1 = (box[1], box[3]) if horizontal else (box[0], box[2])
        object_axis_length = max(1.0, object_axis1 - object_axis0)
        projection = max(0.0, min(axis1, object_axis1) - max(axis0, object_axis0))
        if projection < min(object_axis_length * 0.35, axis_length * 0.10):
            continue
        if not (object_cross1 <= cross0 or object_cross0 >= cross1):
            continue
        cross_gap = max(cross0 - object_cross1, object_cross0 - cross1, 0.0)
        if cross_gap > min(figure_cross * 0.30, max(axis_length * 0.50, object_axis_length * 0.75)):
            continue
        axis_offset = abs((object_axis0 + object_axis1 - axis0 - axis1) / 2.0)
        ranks.append((cross_gap / axis_length + axis_offset / axis_length, object_id))
    if not ranks:
        return []
    ranks.sort()
    best = ranks[0][0]
    return [object_id for rank, object_id in ranks if rank <= best + 0.12]


def nearest_condition_ids(
    *,
    condition_regions: list[dict[str, object]],
    arrow_id: str,
    arrow_bbox: tuple[float, float, float, float],
    figure: SourceFigure,
) -> list[str]:
    ax, ay = center(arrow_bbox)
    result: list[str] = []
    for region in condition_regions:
        bbox = tuple(float(value) for value in region["bbox"])
        rx, ry = center(bbox)  # type: ignore[arg-type]
        if abs(rx - ax) <= figure.image_width * 0.22 and abs(ry - ay) <= figure.image_height * 0.35:
            result.append(str(region["condition_region_id"]))
    return sorted(set(result))


def evidence_id(kind: str, figure: SourceFigure, value: dict[str, object]) -> str:
    return f"topology-{kind}-{sha256_value({'figure': figure.figure_id, 'kind': kind, 'value': value})[:16]}"
