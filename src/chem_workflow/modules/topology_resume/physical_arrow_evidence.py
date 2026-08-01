"""Bounded recovery of *observed* Figure arrow evidence.

The module is intentionally a consumer of prior artifacts.  It reads the
original PDF page only for vector drawings and the existing Figure image only
inside a pre-existing arrow seed region.  It never draws arrows, infers an
arrow from structure placement, or calls OCR / a learned model.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import acos, atan2, degrees, hypot
from pathlib import Path
from typing import Any

from chem_workflow.io import sha256_value


_EPSILON = 1e-6


def _bbox(value: object) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        left, top, right, bottom = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    return [left, top, right, bottom] if right > left and bottom > top else None


def _union(boxes: list[list[float]]) -> list[float] | None:
    if not boxes:
        return None
    return [min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes)]


def _iou(left: list[float] | None, right: list[float] | None) -> float:
    if left is None or right is None:
        return 0.0
    ix0, iy0 = max(left[0], right[0]), max(left[1], right[1])
    ix1, iy1 = min(left[2], right[2]), min(left[3], right[3])
    intersection = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    union = (left[2] - left[0]) * (left[3] - left[1]) + (right[2] - right[0]) * (right[3] - right[1]) - intersection
    return intersection / union if union > _EPSILON else 0.0


def _intersection_area(left: list[float] | None, right: list[float] | None) -> float:
    if left is None or right is None:
        return 0.0
    return max(0.0, min(left[2], right[2]) - max(left[0], right[0])) * max(0.0, min(left[3], right[3]) - max(left[1], right[1]))


def _box_area(box: list[float] | None) -> float:
    return 0.0 if box is None else max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlap_penalty(box: list[float] | None, blockers: list[list[float]]) -> float:
    """Return the observed fraction of a candidate covered by known blockers."""

    area = _box_area(box)
    if area <= _EPSILON:
        return 0.0
    return min(1.0, sum(_intersection_area(box, blocker) for blocker in blockers) / area)


def _point(value: object) -> tuple[float, float] | None:
    if not isinstance(value, list) or len(value) != 2:
        return None
    try:
        return float(value[0]), float(value[1])
    except (TypeError, ValueError):
        return None


def _box_center(box: list[float]) -> tuple[float, float]:
    return (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0


def _box_contains_point(box: list[float], point: tuple[float, float], tolerance: float = 0.0) -> bool:
    return box[0] - tolerance <= point[0] <= box[2] + tolerance and box[1] - tolerance <= point[1] <= box[3] + tolerance


def _unit_dot(left: tuple[float, float] | None, right: tuple[float, float] | None) -> float | None:
    first, second = _normalized(left) if left is not None else None, _normalized(right) if right is not None else None
    if first is None or second is None:
        return None
    return max(-1.0, min(1.0, first[0] * second[0] + first[1] * second[1]))


def _point_distance(left: tuple[float, float], right: tuple[float, float]) -> float:
    return hypot(left[0] - right[0], left[1] - right[1])


def _segment_box(start: tuple[float, float], end: tuple[float, float]) -> list[float]:
    return [min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0]), max(start[1], end[1])]


def _stroke_box(start: tuple[float, float], end: tuple[float, float], width: float) -> list[float]:
    half = max(width / 2.0, 0.05)
    box = _segment_box(start, end)
    return [box[0] - half, box[1] - half, box[2] + half, box[3] + half]


def _vector(start: tuple[float, float], end: tuple[float, float]) -> tuple[float, float]:
    return end[0] - start[0], end[1] - start[1]


def _length(start: tuple[float, float], end: tuple[float, float]) -> float:
    return hypot(end[0] - start[0], end[1] - start[1])


def _normalized(vector: tuple[float, float]) -> tuple[float, float] | None:
    magnitude = hypot(*vector)
    return None if magnitude <= _EPSILON else (vector[0] / magnitude, vector[1] / magnitude)


def _direction_name(vector: tuple[float, float]) -> str:
    unit = _normalized(vector)
    if unit is None:
        return "UNKNOWN"
    x, y = unit
    if abs(x) >= abs(y):
        return "LEFT_TO_RIGHT" if x > 0 else "RIGHT_TO_LEFT"
    return "TOP_TO_BOTTOM" if y > 0 else "BOTTOM_TO_TOP"


def _point_in_expanded_box(point: tuple[float, float], box: list[float], distance: float) -> bool:
    return box[0] - distance <= point[0] <= box[2] + distance and box[1] - distance <= point[1] <= box[3] + distance


def _as_points(items: object) -> list[tuple[float, float]]:
    points: list[tuple[float, float]] = []
    if not isinstance(items, list):
        return points
    for item in items:
        if not isinstance(item, (list, tuple)) or not item:
            continue
        if item[0] != "l" or len(item) < 3:
            continue
        for point in item[1:3]:
            x, y = getattr(point, "x", None), getattr(point, "y", None)
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                points.append((float(x), float(y)))
    return points


def _unique_points(points: list[tuple[float, float]], tolerance: float) -> list[tuple[float, float]]:
    result: list[tuple[float, float]] = []
    for point in points:
        if not any(_point_distance(point, existing) <= tolerance for existing in result):
            result.append(point)
    return result


def _triangle_tip(points: list[tuple[float, float]]) -> tuple[float, float] | None:
    """Return the sharp vertex of an observed three-vertex closed path."""

    if len(points) != 3:
        return None
    angles: list[tuple[float, tuple[float, float]]] = []
    for index, point in enumerate(points):
        others = [points[item] for item in range(3) if item != index]
        first, second = _normalized(_vector(point, others[0])), _normalized(_vector(point, others[1]))
        if first is None or second is None:
            return None
        dot = max(-1.0, min(1.0, first[0] * second[0] + first[1] * second[1]))
        angles.append((degrees(acos(dot)), point))
    sharp_angle, tip = min(angles, key=lambda item: item[0])
    # Equilateral/rectangular filled glyphs are not arrowheads.
    return tip if sharp_angle < 80.0 else None


def _candidate_length(candidate: dict[str, Any]) -> float:
    start, end = candidate.get("start_point"), candidate.get("end_point")
    if isinstance(start, list) and isinstance(end, list) and len(start) == len(end) == 2:
        try:
            return _length((float(start[0]), float(start[1])), (float(end[0]), float(end[1])))
        except (TypeError, ValueError):
            return 0.0
    box = _bbox(candidate.get("shaft_bbox"))
    return 0.0 if box is None else max(box[2] - box[0], box[3] - box[1])


def _same_image_arrow_geometry(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Whether two image candidates are repeated line fragments, not alternatives."""

    first_start, first_end = left.get("start_point"), left.get("end_point")
    second_start, second_end = right.get("start_point"), right.get("end_point")
    if not all(isinstance(point, list) and len(point) == 2 for point in (first_start, first_end, second_start, second_end)):
        return False
    try:
        first_start_point = (float(first_start[0]), float(first_start[1])); first_end_point = (float(first_end[0]), float(first_end[1]))
        second_start_point = (float(second_start[0]), float(second_start[1])); second_end_point = (float(second_end[0]), float(second_end[1]))
    except (TypeError, ValueError):
        return False
    scale = max(_length(first_start_point, first_end_point), _length(second_start_point, second_end_point), 1.0)
    aligned = (
        _point_distance(first_start_point, second_start_point) <= scale * 0.1
        and _point_distance(first_end_point, second_end_point) <= scale * 0.1
    )
    reversed_line = (
        _point_distance(first_start_point, second_end_point) <= scale * 0.1
        and _point_distance(first_end_point, second_start_point) <= scale * 0.1
    )
    return aligned or reversed_line


@dataclass(frozen=True)
class _FigureCoordinates:
    figure_id: str
    page_number: int
    figure_page_bbox: list[float]
    width: float
    height: float
    image_path: Path | None

    def page_to_figure(self, point: tuple[float, float]) -> tuple[float, float] | None:
        left, top, right, bottom = self.figure_page_bbox
        if right <= left or bottom <= top:
            return None
        return ((point[0] - left) * self.width / (right - left), (point[1] - top) * self.height / (bottom - top))

    def box_page_to_figure(self, box: list[float]) -> list[float] | None:
        first, second = self.page_to_figure((box[0], box[1])), self.page_to_figure((box[2], box[3]))
        return None if first is None or second is None else _bbox([first[0], first[1], second[0], second[1]])


class PhysicalArrowEvidenceBuilder:
    """Generate candidate and final arrow records from immutable image/PDF evidence."""

    def __init__(self, *, topology: dict[str, Any], document_layout: dict[str, Any], template_records: list[dict[str, Any]]) -> None:
        self.topology = topology
        self.document_layout = document_layout
        self.template_records = template_records
        self.figures = {
            str(item.get("figure_id")): item
            for item in topology.get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
        }
        self.reactions = {
            str(item.get("reaction_id")): item
            for item in topology.get("figure_reactions", []) if isinstance(item, dict) and isinstance(item.get("reaction_id"), str)
        }
        self.arrows = {
            str(item.get("arrow_id")): item
            for item in topology.get("arrow_objects", []) if isinstance(item, dict) and isinstance(item.get("arrow_id"), str)
        }
        self.template_ids_by_reaction: dict[str, list[str]] = defaultdict(list)
        for template in template_records:
            reaction_id, template_id = template.get("topology_reaction_id"), template.get("template_id")
            if isinstance(reaction_id, str) and isinstance(template_id, str):
                self.template_ids_by_reaction[reaction_id].append(template_id)
        self.templates_by_id = {
            str(template.get("template_id")): template
            for template in template_records
            if isinstance(template, dict) and isinstance(template.get("template_id"), str)
        }
        self.structure_boxes_by_figure: dict[str, list[list[float]]] = defaultdict(list)
        for structure in topology.get("structure_objects", []):
            if isinstance(structure, dict) and isinstance(structure.get("figure_id"), str):
                if (box := _bbox(structure.get("bbox"))) is not None:
                    self.structure_boxes_by_figure[structure["figure_id"]].append(box)
        self.condition_boxes_by_figure: dict[str, list[list[float]]] = defaultdict(list)
        for condition in topology.get("condition_regions", []):
            if isinstance(condition, dict) and isinstance(condition.get("figure_id"), str):
                if (box := _bbox(condition.get("bbox"))) is not None:
                    self.condition_boxes_by_figure[condition["figure_id"]].append(box)
        self._figures = self._figure_coordinates()

    def _template_extent(self, cluster: dict[str, Any]) -> list[float] | None:
        """Bound recovery to the known reaction-template neighborhood.

        The previous broad RxnScribe shaft is retained as a seed, but a local
        recovery is only attempted when exactly one existing template owns it.
        This prevents a Figure-wide line from being silently repurposed as a
        direction claim for another reaction panel.
        """

        template_ids = cluster.get("candidate_template_ids", [])
        if not isinstance(template_ids, list) or len(template_ids) != 1:
            return None
        template = self.templates_by_id.get(str(template_ids[0]), {})
        boxes: list[list[float]] = []
        for value in template.get("template_region", []) if isinstance(template, dict) else []:
            if (box := _bbox(value)) is not None:
                boxes.append(box)
        for object_id in [
            *(template.get("reactant_side_object_ids", []) if isinstance(template, dict) else []),
            *(template.get("product_side_object_ids", []) if isinstance(template, dict) else []),
        ]:
            if not isinstance(object_id, str):
                continue
            for structure in self.topology.get("structure_objects", []):
                if isinstance(structure, dict) and structure.get("structure_object_id") == object_id:
                    if (box := _bbox(structure.get("bbox"))) is not None:
                        boxes.append(box)
        if (seed := _bbox(cluster.get("seed_bbox"))) is not None:
            boxes.append(seed)
        return _union(boxes)

    def _template_object_boxes(self, cluster: dict[str, Any]) -> list[list[float]]:
        template_ids = cluster.get("candidate_template_ids", [])
        if not isinstance(template_ids, list) or len(template_ids) != 1:
            return []
        template = self.templates_by_id.get(str(template_ids[0]), {})
        object_ids = {
            item for item in [
                *(template.get("reactant_side_object_ids", []) if isinstance(template, dict) else []),
                *(template.get("product_side_object_ids", []) if isinstance(template, dict) else []),
            ] if isinstance(item, str)
        }
        return [
            box for structure in self.topology.get("structure_objects", [])
            if isinstance(structure, dict) and structure.get("structure_object_id") in object_ids
            if (box := _bbox(structure.get("bbox"))) is not None
        ]

    def _figure_coordinates(self) -> dict[str, _FigureCoordinates]:
        output: dict[str, _FigureCoordinates] = {}
        for figure_id, figure in self.figures.items():
            page_box = _bbox(figure.get("page_bbox"))
            try:
                width, height = float(figure.get("image_width")), float(figure.get("image_height"))
            except (TypeError, ValueError):
                continue
            image_path = figure.get("image_path")
            if page_box is None or width <= 0 or height <= 0:
                continue
            output[figure_id] = _FigureCoordinates(
                figure_id=figure_id,
                page_number=int(figure.get("page_number") or 0),
                figure_page_bbox=page_box, width=width, height=height,
                image_path=Path(image_path) if isinstance(image_path, str) and Path(image_path).is_file() else None,
            )
        return output

    def clusters(self) -> list[dict[str, Any]]:
        """Merge only geometry-overlapping raw arrow observations in one Figure."""

        raw = [item for item in self.arrows.values() if str(item.get("status")) in {"ARROW_RELATION_INFERRED", "DIRECTION_UNRESOLVED", "ARROW_DETECTED"}]
        parent = list(range(len(raw)))

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]; index = parent[index]
            return index

        def merge(left: int, right: int) -> None:
            left_root, right_root = find(left), find(right)
            if left_root != right_root:
                parent[right_root] = left_root

        for left in range(len(raw)):
            for right in range(left + 1, len(raw)):
                if raw[left].get("figure_id") != raw[right].get("figure_id"):
                    continue
                first, second = _bbox(raw[left].get("bbox")), _bbox(raw[right].get("bbox"))
                if _iou(first, second) >= 0.8:
                    merge(left, right)
        groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for index, item in enumerate(raw):
            groups[find(index)].append(item)
        output: list[dict[str, Any]] = []
        for members in groups.values():
            member_ids = sorted(str(item["arrow_id"]) for item in members)
            figure_id = str(members[0].get("figure_id") or "")
            bboxes = [box for item in members if (box := _bbox(item.get("bbox"))) is not None]
            reactions = [reaction for item in members for reaction in self._linked_reactions(item)]
            template_ids = sorted({template for reaction in reactions for template in self.template_ids_by_reaction.get(str(reaction.get("reaction_id")), [])})
            overlaps = [_iou(left, right) for index, left in enumerate(bboxes) for right in bboxes[index + 1:]]
            output.append({
                "physical_arrow_cluster_id": f"arrow-cluster-{sha256_value({'figure': figure_id, 'members': member_ids})[:16]}",
                "member_arrow_object_ids": member_ids,
                "figure_id": figure_id,
                "candidate_template_ids": template_ids,
                "seed_bbox": _union(bboxes),
                "geometry_overlap_score": 1.0 if len(bboxes) == 1 else max(overlaps, default=0.0),
                "likely_same_physical_arrow": len(members) == 1 or max(overlaps, default=0.0) >= 0.8,
                "evidence_refs": sorted({ref for item in members for ref in item.get("evidence_refs", []) if isinstance(ref, str)}),
            })
        return sorted(output, key=lambda item: item["physical_arrow_cluster_id"])

    def _linked_reactions(self, arrow: dict[str, Any]) -> list[dict[str, Any]]:
        arrow_id = arrow.get("arrow_id")
        return [reaction for reaction in self.reactions.values() if isinstance(arrow_id, str) and arrow_id in reaction.get("arrow_ids", [])]

    def requirements(self, clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cluster_ids_by_template: dict[str, list[str]] = defaultdict(list)
        for cluster in clusters:
            for template_id in cluster.get("candidate_template_ids", []):
                if isinstance(template_id, str):
                    cluster_ids_by_template[template_id].append(cluster["physical_arrow_cluster_id"])
        records: list[dict[str, Any]] = []
        for template in self.template_records:
            template_id = template.get("template_id")
            if not isinstance(template_id, str):
                continue
            candidates = sorted(cluster_ids_by_template.get(template_id, []))
            records.append({
                "template_id": template_id,
                "figure_id": template.get("figure_id"),
                "topology_reaction_id": template.get("topology_reaction_id"),
                "candidate_cluster_ids": candidates,
                "requirement_status": "ARROW_CLUSTER_UNRESOLVED" if candidates else "NO_PHYSICAL_ARROW_EVIDENCE",
                "evidence_refs": list(template.get("evidence_refs", [])),
            })
        return records

    def candidates(self, clusters: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for cluster in clusters:
            raw_members = [self.arrows[item] for item in cluster["member_arrow_object_ids"] if item in self.arrows]
            for member in raw_members:
                if (seed := _bbox(member.get("bbox"))) is not None:
                    result.append(self._candidate(
                        cluster=cluster, source_type="EXISTING_ARROW_BBOX", candidate_status="ARROW_SHAFT_ONLY",
                        shaft_bbox=seed, arrowhead_bbox=None, vector_path=[], start_point=None, end_point=None,
                        direction_vector=None, evidence_refs=member.get("evidence_refs", []), raw_arrow_id=member["arrow_id"],
                    ))
            # A topology-resume recovery is deliberately scoped to an already
            # identified reaction template.  Unowned connector seeds remain
            # auditable as raw boxes, but do not trigger fresh raster/vector
            # searches elsewhere in a Figure.
            if len(cluster.get("candidate_template_ids", [])) != 1:
                continue
            vector = self._pdf_vector_candidates(cluster)
            result.extend(vector)
            if not any(item["candidate_status"] == "ARROW_DETECTED" and item["source_type"] == "PDF_VECTOR_PATH" for item in vector):
                result.extend(self._image_geometry_candidates(cluster))
        return self._deduplicate_image_candidates(result)

    def refine_shafts(self, clusters: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Refine a seed into one observed shaft per unambiguous template.

        RxnScribe supplies a useful reaction-local *seed*, but its box often
        spans both structures and condition text.  This pass never changes the
        seed or manufactures a path: it only ranks already observed vector or
        raster line segments by their axis, endpoint clearance, and overlap
        with known template blockers.
        """

        candidates_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for candidate in candidates:
            cluster_id = candidate.get("physical_arrow_cluster_id")
            if isinstance(cluster_id, str):
                candidates_by_cluster[cluster_id].append(candidate)
        records: list[dict[str, Any]] = []
        for cluster in clusters:
            cluster_id = str(cluster["physical_arrow_cluster_id"])
            figure_id = str(cluster.get("figure_id") or "")
            template_extent = self._template_extent(cluster)
            template_boxes = self._template_object_boxes(cluster)
            condition_boxes = self.condition_boxes_by_figure.get(figure_id, [])
            seed = _bbox(cluster.get("seed_bbox"))
            ranked: list[dict[str, Any]] = []
            for candidate in candidates_by_cluster.get(cluster_id, []):
                shaft_box = _bbox(candidate.get("shaft_bbox"))
                start, end = _point(candidate.get("start_point")), _point(candidate.get("end_point"))
                if shaft_box is None or start is None or end is None:
                    continue
                length = _length(start, end)
                axis = _normalized(_vector(start, end))
                if axis is None or length <= _EPSILON:
                    continue
                seed_axis = None
                if seed is not None:
                    seed_axis = (1.0, 0.0) if seed[2] - seed[0] >= seed[3] - seed[1] else (0.0, 1.0)
                alignment = abs(_unit_dot(axis, seed_axis) or 0.0)
                endpoint_structure_overlap = sum(
                    int(_box_contains_point(box, start) or _box_contains_point(box, end)) for box in template_boxes
                )
                structure_overlap = _overlap_penalty(shaft_box, template_boxes)
                text_overlap = _overlap_penalty(shaft_box, condition_boxes)
                midpoint = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
                in_template_extent = template_extent is not None and _box_contains_point(template_extent, midpoint)
                source_confidence = float(candidate.get("confidence") or 0.0)
                eligible = (
                    len(cluster.get("candidate_template_ids", [])) == 1
                    and in_template_extent
                    and endpoint_structure_overlap == 0
                    and structure_overlap < 0.04
                    and text_overlap < 0.04
                )
                reasons: list[str] = []
                if len(cluster.get("candidate_template_ids", [])) != 1:
                    reasons.append("TEMPLATE_REGION_UNRESOLVED")
                if not in_template_extent:
                    reasons.append("OUTSIDE_TEMPLATE_REGION")
                if endpoint_structure_overlap:
                    reasons.append("SHAFT_ENDPOINT_INSIDE_STRUCTURE")
                if structure_overlap >= 0.04:
                    reasons.append("STRUCTURE_OVERLAP")
                if text_overlap >= 0.04:
                    reasons.append("CONDITION_TEXT_OVERLAP")
                score = (
                    0.35 * alignment
                    + 0.25 * min(1.0, length / max(1.0, _candidate_length({"shaft_bbox": seed})))
                    + 0.25 * (1.0 - min(1.0, structure_overlap + text_overlap))
                    + 0.15 * min(1.0, max(0.0, source_confidence))
                )
                record = {
                    "refined_shaft_id": f"refined-shaft-{sha256_value({'cluster': cluster_id, 'candidate': candidate.get('candidate_id'), 'start': start, 'end': end})[:16]}",
                    "shaft_candidate_id": candidate.get("candidate_id"),
                    "physical_arrow_cluster_id": cluster_id,
                    "figure_id": figure_id,
                    "seed_bbox": seed,
                    "refined_shaft_bbox": shaft_box,
                    "start_point": [start[0], start[1]],
                    "end_point": [end[0], end[1]],
                    "main_axis": [axis[0], axis[1]],
                    "shaft_length": length,
                    "template_extent": template_extent,
                    "axis_alignment_score": alignment,
                    "text_overlap_penalty": text_overlap,
                    "structure_overlap_penalty": structure_overlap,
                    "endpoint_structure_overlap_count": endpoint_structure_overlap,
                    "refinement_score": score,
                    "refinement_status": "REFINED_SHAFT_ELIGIBLE" if eligible else "REFINED_SHAFT_REJECTED",
                    "rejection_reasons": reasons,
                    "source_type": candidate.get("source_type"),
                    "evidence_refs": list(candidate.get("evidence_refs", [])),
                    "release_to_scope": False,
                    "release_to_graph": False,
                    "release_to_csv": False,
                }
                ranked.append(record)
            eligible = sorted(
                [item for item in ranked if item["refinement_status"] == "REFINED_SHAFT_ELIGIBLE"],
                key=lambda item: (-float(item["refinement_score"]), -float(item["shaft_length"]), str(item["refined_shaft_id"])),
            )
            if eligible:
                eligible[0]["refinement_status"] = "REFINED_SHAFT_SELECTED"
            records.extend(ranked)
        return sorted(records, key=lambda item: str(item["refined_shaft_id"]))

    def _endpoint_arrowhead_observations(self, clusters: list[dict[str, Any]], shafts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Look only beside the two refined shaft endpoints for real head ink.

        Filled arrowheads are commonly one connected component with the shaft,
        so two long Hough arms are not a safe prerequisite.  Known condition
        and structure boxes are masked from this *local* search; the source
        pixels themselves are not edited or reused by another stage.
        """

        try:
            import cv2  # type: ignore[import-not-found]
            import numpy as np  # type: ignore[import-not-found]
        except Exception:
            return []
        cluster_by_id = {str(item["physical_arrow_cluster_id"]): item for item in clusters}
        output: list[dict[str, Any]] = []
        for shaft in shafts:
            if shaft.get("refinement_status") != "REFINED_SHAFT_SELECTED":
                continue
            cluster = cluster_by_id.get(str(shaft.get("physical_arrow_cluster_id")))
            if cluster is None:
                continue
            figure = self._figures.get(str(shaft.get("figure_id")))
            start, end = _point(shaft.get("start_point")), _point(shaft.get("end_point"))
            if figure is None or start is None or end is None:
                continue
            try:
                image, source_ref = self._figure_image_evidence(figure)
            except Exception:
                continue
            if image is None:
                continue
            scale_x, scale_y = image.shape[1] / figure.width, image.shape[0] / figure.height
            image_start = (start[0] * scale_x, start[1] * scale_y)
            image_end = (end[0] * scale_x, end[1] * scale_y)
            image_length = _length(image_start, image_end)
            if image_length <= _EPSILON:
                continue
            shaft_width = max(1.0, min(abs(image_start[0] - image_end[0]), abs(image_start[1] - image_end[1]), 3.0))
            figure_blockers = [
                *self.structure_boxes_by_figure.get(figure.figure_id, []),
                *self.condition_boxes_by_figure.get(figure.figure_id, []),
            ]
            blocker_mask = np.zeros(image.shape[:2], dtype=np.uint8)
            for box in figure_blockers:
                left = max(0, int(box[0] * scale_x)); right = min(image.shape[1], int(np.ceil(box[2] * scale_x)))
                top = max(0, int(box[1] * scale_y)); bottom = min(image.shape[0], int(np.ceil(box[3] * scale_y)))
                if right > left and bottom > top:
                    cv2.rectangle(blocker_mask, (left, top), (right - 1, bottom - 1), 255, thickness=-1)
            radius = max(6.0, min(image_length * 0.1, max(12.0, image_length * 0.16)))
            for endpoint_name, endpoint, opposite in (("START", image_start, image_end), ("END", image_end, image_start)):
                outward = _normalized(_vector(opposite, endpoint))
                if outward is None:
                    continue
                left = max(0, int(endpoint[0] - radius)); right = min(image.shape[1], int(endpoint[0] + radius + 1))
                top = max(0, int(endpoint[1] - radius)); bottom = min(image.shape[0], int(endpoint[1] + radius + 1))
                if right - left < 4 or bottom - top < 4:
                    continue
                region = image[top:bottom, left:right]
                threshold = int(np.clip(np.percentile(region, 35), 20, 220))
                ink = cv2.threshold(region, threshold, 255, cv2.THRESH_BINARY_INV)[1]
                ink[blocker_mask[top:bottom, left:right] > 0] = 0
                y_coords, x_coords = np.nonzero(ink)
                if not len(x_coords):
                    continue
                x_global, y_global = x_coords.astype(float) + left, y_coords.astype(float) + top
                dx, dy = x_global - endpoint[0], y_global - endpoint[1]
                longitudinal = dx * outward[0] + dy * outward[1]
                perpendicular = -dx * outward[1] + dy * outward[0]
                head_window = (
                    (longitudinal >= -radius * 0.48)
                    & (longitudinal <= radius * 0.18)
                    & (np.abs(perpendicular) <= radius * 0.68)
                )
                # A page-derived Scheme raster can preserve a real filled
                # arrowhead at only three to five pixels high.  At that
                # resolution, the lower edge is often one pixel from the
                # shaft, rather than 1.5 px away.  Keep the endpoint search
                # conservative through its bilateral/fan-out tests below,
                # but admit that observed thin edge here.
                non_shaft = head_window & (np.abs(perpendicular) >= max(1.0, shaft_width))
                if int(non_shaft.sum()) < max(5, int(radius * 0.16)):
                    continue
                head_u, head_v = longitudinal[head_window], perpendicular[head_window]
                non_shaft_v = perpendicular[non_shaft]
                if not len(head_u) or not len(non_shaft_v):
                    continue
                perpendicular_span = float(non_shaft_v.max() - non_shaft_v.min())
                # A real wedge/V has ink on both sides of the main shaft.  A
                # single character fragment or a bond end has only one side.
                both_sides = bool((non_shaft_v < -0.75).any() and (non_shaft_v > 0.75).any())
                head_back = non_shaft & (longitudinal <= -radius * 0.10)
                head_near_tip = non_shaft & (longitudinal > -radius * 0.10)
                if not int(head_back.sum()):
                    continue
                back_span = float(perpendicular[head_back].max() - perpendicular[head_back].min())
                near_span = float(perpendicular[head_near_tip].max() - perpendicular[head_near_tip].min()) if int(head_near_tip.sum()) else 0.0
                # The base of a real head fans out *behind* its tip.  A round
                # shaft cap stays approximately constant-width and is not a
                # second arrowhead at the opposite endpoint.
                if (
                    perpendicular_span < max(2.5, shaft_width * 2.0)
                    or not both_sides
                    or back_span < max(3.0, near_span + 1.0)
                ):
                    continue
                selected = head_window & (longitudinal >= -radius * 0.40)
                selected_x, selected_y = x_global[selected], y_global[selected]
                if not len(selected_x):
                    continue
                tip_index = int(np.argmax(longitudinal[selected]))
                tip_image = (float(selected_x[tip_index]), float(selected_y[tip_index]))
                head_box_image = [float(selected_x.min()), float(selected_y.min()), float(selected_x.max() + 1.0), float(selected_y.max() + 1.0)]
                head_box = self._image_box_to_figure(head_box_image, scale_x, scale_y)
                if head_box is None:
                    continue
                tip = (tip_image[0] / scale_x, tip_image[1] / scale_y)
                output.append({
                    "arrowhead_observation_id": f"endpoint-head-{sha256_value({'shaft': shaft['refined_shaft_id'], 'endpoint': endpoint_name, 'tip': tip, 'bbox': head_box})[:16]}",
                    "physical_arrow_cluster_id": shaft["physical_arrow_cluster_id"],
                    "figure_id": shaft["figure_id"],
                    "source_candidate_id": shaft.get("shaft_candidate_id"),
                    "source_type": "IMAGE_ENDPOINT_RASTER",
                    "arrowhead_bbox": head_box,
                    "tip_point": [tip[0], tip[1]],
                    "orientation_vector": [outward[0], outward[1]],
                    "head_shape": "PIXEL_WEDGE_OR_V",
                    "confidence": min(0.9, 0.55 + min(0.25, perpendicular_span / max(radius * 3.0, 1.0)) + min(0.1, int(non_shaft.sum()) / max(radius * 20.0, 1.0))),
                    "evidence_refs": sorted({*shaft.get("evidence_refs", []), source_ref}),
                })
        return output

    def arrowhead_observations(self, clusters: list[dict[str, Any]], candidates: list[dict[str, Any]], shafts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Normalize vector/raster head observations before global clustering."""

        observations: list[dict[str, Any]] = []
        for candidate in candidates:
            box = _bbox(candidate.get("arrowhead_bbox"))
            cluster_id = candidate.get("physical_arrow_cluster_id")
            if box is None or not isinstance(cluster_id, str):
                continue
            tip = _point(candidate.get("end_point")) or _box_center(box)
            direction = _point(candidate.get("direction_vector"))
            observations.append({
                "arrowhead_observation_id": f"candidate-head-{sha256_value({'candidate': candidate.get('candidate_id'), 'bbox': box, 'tip': tip})[:16]}",
                "physical_arrow_cluster_id": cluster_id,
                "figure_id": candidate.get("figure_id"),
                "source_candidate_id": candidate.get("candidate_id"),
                "source_type": candidate.get("source_type"),
                "arrowhead_bbox": box,
                "tip_point": [tip[0], tip[1]],
                "orientation_vector": None if direction is None else [direction[0], direction[1]],
                "head_shape": "VECTOR_OR_HOUGH_CANDIDATE",
                "confidence": candidate.get("confidence"),
                "evidence_refs": list(candidate.get("evidence_refs", [])),
            })
        observations.extend(self._endpoint_arrowhead_observations(clusters, shafts))
        return sorted(observations, key=lambda item: str(item["arrowhead_observation_id"]))

    def cluster_arrowheads(self, observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge repeated vector/raster observations of one physical head."""

        by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for observation in observations:
            if isinstance(observation.get("physical_arrow_cluster_id"), str):
                by_cluster[observation["physical_arrow_cluster_id"]].append(observation)
        output: list[dict[str, Any]] = []
        for physical_cluster_id, members in by_cluster.items():
            parent = list(range(len(members)))

            def find(index: int) -> int:
                while parent[index] != index:
                    parent[index] = parent[parent[index]]
                    index = parent[index]
                return index

            def merge(left: int, right: int) -> None:
                first, second = find(left), find(right)
                if first != second:
                    parent[second] = first

            for left in range(len(members)):
                for right in range(left + 1, len(members)):
                    first, second = members[left], members[right]
                    first_box, second_box = _bbox(first.get("arrowhead_bbox")), _bbox(second.get("arrowhead_bbox"))
                    first_tip, second_tip = _point(first.get("tip_point")), _point(second.get("tip_point"))
                    if first_box is None or second_box is None or first_tip is None or second_tip is None:
                        continue
                    size = max(hypot(first_box[2] - first_box[0], first_box[3] - first_box[1]), hypot(second_box[2] - second_box[0], second_box[3] - second_box[1]), 1.0)
                    orientation = _unit_dot(_point(first.get("orientation_vector")), _point(second.get("orientation_vector")))
                    same_orientation = orientation is None or orientation >= 0.75
                    if same_orientation and (_iou(first_box, second_box) >= 0.35 or _point_distance(first_tip, second_tip) <= size * 0.65):
                        merge(left, right)
            groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for index, observation in enumerate(members):
                groups[find(index)].append(observation)
            for grouped in groups.values():
                boxes = [box for item in grouped if (box := _bbox(item.get("arrowhead_bbox"))) is not None]
                tips = [tip for item in grouped if (tip := _point(item.get("tip_point"))) is not None]
                orientations = [item for observation in grouped if (item := _point(observation.get("orientation_vector"))) is not None]
                orientation = _normalized((sum(item[0] for item in orientations), sum(item[1] for item in orientations))) if orientations else None
                candidate_ids = sorted({str(item.get("source_candidate_id")) for item in grouped if isinstance(item.get("source_candidate_id"), str)})
                cluster_box = _union(boxes)
                if cluster_box is None or not tips:
                    continue
                tip = (sum(item[0] for item in tips) / len(tips), sum(item[1] for item in tips) / len(tips))
                output.append({
                    "arrowhead_cluster_id": f"arrowhead-cluster-{sha256_value({'physical': physical_cluster_id, 'sources': candidate_ids, 'bbox': cluster_box, 'tip': tip})[:16]}",
                    "physical_arrow_cluster_id": physical_cluster_id,
                    "figure_id": grouped[0].get("figure_id"),
                    "arrowhead_bbox": cluster_box,
                    "tip_point": [tip[0], tip[1]],
                    "orientation_vector": None if orientation is None else [orientation[0], orientation[1]],
                    "observation_ids": sorted(str(item["arrowhead_observation_id"]) for item in grouped),
                    "source_candidate_ids": candidate_ids,
                    "source_types": sorted({str(item.get("source_type")) for item in grouped if isinstance(item.get("source_type"), str)}),
                    "confidence": max(float(item.get("confidence") or 0.0) for item in grouped),
                    "evidence_refs": sorted({ref for item in grouped for ref in item.get("evidence_refs", []) if isinstance(ref, str)}),
                    "cluster_status": "ARROWHEAD_CLUSTERED",
                })
        return sorted(output, key=lambda item: str(item["arrowhead_cluster_id"]))

    def associate_shafts_and_heads(
        self,
        clusters: list[dict[str, Any]],
        shafts: list[dict[str, Any]],
        heads: list[dict[str, Any]],
        selected_candidate_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Score local shaft-head combinations using only observed evidence.

        A hash-bound review selection can confirm a narrowly missed score only
        when it identifies this exact template/arrow and the selected pairing
        still has a unique, clean PDF-vector arrowhead and local shaft.  The
        review never creates geometry or bypasses conflict checks.
        """

        cluster_by_id = {str(item["physical_arrow_cluster_id"]): item for item in clusters}
        heads_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
        selected_candidate_ids = selected_candidate_ids or set()
        cluster_by_id = {str(item["physical_arrow_cluster_id"]): item for item in clusters}
        heads_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for head in heads:
            if isinstance(head.get("physical_arrow_cluster_id"), str):
                heads_by_cluster[head["physical_arrow_cluster_id"]].append(head)
        output: list[dict[str, Any]] = []
        for shaft in shafts:
            if shaft.get("refinement_status") != "REFINED_SHAFT_SELECTED":
                continue
            cluster_id = str(shaft["physical_arrow_cluster_id"])
            cluster = cluster_by_id.get(cluster_id)
            if cluster is None:
                continue
            selected_ids_for_cluster = {
                *[str(value) for value in cluster.get("candidate_template_ids", []) if isinstance(value, str)],
                *[str(value) for value in cluster.get("member_arrow_object_ids", []) if isinstance(value, str)],
                *[str(value) for value in [shaft.get("shaft_candidate_id")] if isinstance(value, str)],
            }
            review_selected = bool(selected_candidate_ids & selected_ids_for_cluster)
            figure_id = str(shaft.get("figure_id") or "")
            structure_boxes = self.structure_boxes_by_figure.get(figure_id, [])
            text_boxes = self.condition_boxes_by_figure.get(figure_id, [])
            template_extent = self._template_extent(cluster)
            start, end = _point(shaft.get("start_point")), _point(shaft.get("end_point"))
            length = float(shaft.get("shaft_length") or 0.0)
            if start is None or end is None or length <= _EPSILON:
                continue
            rows: list[dict[str, Any]] = []
            for head in heads_by_cluster.get(cluster_id, []):
                tip = _point(head.get("tip_point"))
                head_box = _bbox(head.get("arrowhead_bbox"))
                if tip is None or head_box is None:
                    continue
                start_distance, end_distance = _point_distance(tip, start), _point_distance(tip, end)
                endpoint_name, endpoint, opposite, endpoint_distance = (
                    ("START", start, end, start_distance) if start_distance <= end_distance else ("END", end, start, end_distance)
                )
                outward = _normalized(_vector(opposite, endpoint))
                observed_orientation = _point(head.get("orientation_vector"))
                orientation_dot = _unit_dot(outward, observed_orientation)
                orientation_score = 0.5 if orientation_dot is None else max(0.0, (orientation_dot + 1.0) / 2.0)
                tip_offset = _vector(endpoint, tip)
                tip_projection = outward[0] * tip_offset[0] + outward[1] * tip_offset[1] if outward is not None else None
                # The observed tip can be a fraction of a stroke inside the
                # Hough endpoint.  Compare that *distance* to a scale-aware
                # tolerance; normalizing first would turn a sub-pixel offset
                # into a misleading opposite direction.
                tip_backs_away = tip_projection is not None and tip_projection >= -max(2.0, length * 0.02)
                distance_score = max(0.0, 1.0 - endpoint_distance / max(length * 0.12, 3.0))
                within_template = template_extent is not None and _box_contains_point(template_extent, _box_center(head_box))
                text_penalty = _overlap_penalty(head_box, text_boxes)
                structure_penalty = _overlap_penalty(head_box, structure_boxes)
                confidence = min(1.0, max(0.0, float(head.get("confidence") or 0.0)))
                final_score = (
                    0.40 * distance_score + 0.25 * orientation_score + 0.15 * float(tip_backs_away)
                    + 0.10 * float(within_template) + 0.10 * confidence - 0.65 * text_penalty - 0.75 * structure_penalty
                )
                rows.append({
                    "association_id": f"shaft-head-{sha256_value({'shaft': shaft['refined_shaft_id'], 'head': head['arrowhead_cluster_id'], 'endpoint': endpoint_name})[:16]}",
                    "physical_arrow_cluster_id": cluster_id,
                    "shaft_candidate_id": shaft.get("shaft_candidate_id"),
                    "refined_shaft_id": shaft["refined_shaft_id"],
                    "arrowhead_cluster_id": head["arrowhead_cluster_id"],
                    "endpoint": endpoint_name,
                    "endpoint_distance": endpoint_distance,
                    "distance_score": distance_score,
                    "orientation_score": orientation_score,
                    "tip_backs_away_from_shaft": tip_backs_away,
                    "same_template_region": within_template,
                    "text_overlap_penalty": text_penalty,
                    "structure_overlap_penalty": structure_penalty,
                    "final_score": final_score,
                    "competing_associations": [],
                    "resolution_status": "SHAFT_HEAD_ASSOCIATION_UNRESOLVED",
                    "evidence_refs": sorted({*shaft.get("evidence_refs", []), *head.get("evidence_refs", [])}),
                    "release_to_scope": False,
                    "release_to_graph": False,
                    "release_to_csv": False,
                })
            rows.sort(key=lambda item: (-float(item["final_score"]), str(item["association_id"])))
            if rows:
                top = rows[0]
                runner_up = rows[1] if len(rows) > 1 else None
                margin = float(top["final_score"]) - (float(runner_up["final_score"]) if runner_up is not None else 0.0)
                automatically_eligible = (
                    top["final_score"] >= 0.75 and margin >= 0.15
                    and top["text_overlap_penalty"] < 0.04 and top["structure_overlap_penalty"] < 0.04
                    and top["same_template_region"] and top["tip_backs_away_from_shaft"]
                )
                top_head = next((head for head in heads_by_cluster.get(cluster_id, []) if head.get("arrowhead_cluster_id") == top["arrowhead_cluster_id"]), {})
                top_head_sources = {str(value) for value in top_head.get("source_types", []) if isinstance(value, str)}
                review_eligible = (
                    review_selected and "PDF_VECTOR_PATH" in top_head_sources
                    and top["final_score"] >= 0.70 and margin >= 0.15
                    and top["text_overlap_penalty"] < 0.04 and top["structure_overlap_penalty"] < 0.04
                    and top["same_template_region"] and top["tip_backs_away_from_shaft"]
                )
                top["resolution_status"] = "SHAFT_HEAD_ASSOCIATION_CONFIRMED" if automatically_eligible or review_eligible else (
                    "MULTIPLE_ARROW_CONFLICT" if runner_up is not None and runner_up["final_score"] >= 0.55 and margin < 0.15
                    else "SHAFT_HEAD_ASSOCIATION_UNRESOLVED"
                )
                for row in rows:
                    row["competing_associations"] = [
                        {"association_id": other["association_id"], "final_score": other["final_score"]}
                        for other in rows if other["association_id"] != row["association_id"]
                    ]
            output.extend(rows)
        return sorted(output, key=lambda item: str(item["association_id"]))

    @staticmethod
    def _deduplicate_image_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Collapse repeated Hough fragments of the same observed image arrow.

        Hough commonly reports several near-identical lines for one thick
        shaft.  They are observations of one candidate, not competing arrows.
        This merge is intentionally limited to same-status image candidates;
        vector and image evidence remain independently auditable.
        """

        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        passthrough: list[dict[str, Any]] = []
        for candidate in candidates:
            if candidate.get("source_type") == "IMAGE_GEOMETRY_CANDIDATE" and isinstance(candidate.get("physical_arrow_cluster_id"), str):
                groups[(candidate["physical_arrow_cluster_id"], str(candidate.get("candidate_status")))].append(candidate)
            else:
                passthrough.append(candidate)
        merged: list[dict[str, Any]] = []
        for _, members in sorted(groups.items()):
            ordered = sorted(
                members,
                key=lambda item: (-float(item.get("confidence") or 0.0), -_candidate_length(item), str(item.get("candidate_id"))),
            )
            representatives: list[dict[str, Any]] = []
            for candidate in ordered:
                equivalent = next((item for item in representatives if _same_image_arrow_geometry(item, candidate)), None)
                if equivalent is None:
                    candidate["merged_candidate_ids"] = [candidate["candidate_id"]]
                    representatives.append(candidate)
                    continue
                equivalent["merged_candidate_ids"] = sorted({
                    *equivalent.get("merged_candidate_ids", [equivalent["candidate_id"]]), candidate["candidate_id"],
                })
                equivalent["evidence_refs"] = sorted({
                    *equivalent.get("evidence_refs", []), *candidate.get("evidence_refs", []),
                })
            merged.extend(representatives)
        return sorted([*passthrough, *merged], key=lambda item: str(item.get("candidate_id")))

    def _candidate(
        self, *, cluster: dict[str, Any], source_type: str, candidate_status: str, shaft_bbox: list[float] | None,
        arrowhead_bbox: list[float] | None, vector_path: list[list[float]], start_point: list[float] | None,
        end_point: list[float] | None, direction_vector: list[float] | None, evidence_refs: object, raw_arrow_id: str | None = None,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        stable = {"cluster": cluster["physical_arrow_cluster_id"], "source": source_type, "shaft": shaft_bbox, "head": arrowhead_bbox, "path": vector_path, "raw": raw_arrow_id}
        return {
            "candidate_id": f"physical-arrow-candidate-{sha256_value(stable)[:16]}",
            "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"],
            "figure_id": cluster["figure_id"],
            "candidate_template_ids": cluster["candidate_template_ids"],
            "source_type": source_type,
            "raw_arrow_object_id": raw_arrow_id,
            "shaft_bbox": shaft_bbox,
            "arrowhead_bbox": arrowhead_bbox,
            "vector_path": vector_path,
            "start_point": start_point,
            "end_point": end_point,
            "direction_vector": direction_vector,
            "candidate_status": candidate_status,
            "confidence": confidence,
            "evidence_refs": sorted({ref for ref in [*cluster.get("evidence_refs", []), *(evidence_refs if isinstance(evidence_refs, list) else [])] if isinstance(ref, str)}),
        }

    def _pdf_vector_candidates(self, cluster: dict[str, Any]) -> list[dict[str, Any]]:
        """Read vector primitives only in the raw candidate's page-coordinate neighborhood."""

        figure = self._figures.get(str(cluster.get("figure_id")))
        seed_figure = _bbox(cluster.get("seed_bbox"))
        if figure is None or seed_figure is None:
            return []
        source_file = self.document_layout.get("source_file")
        if not isinstance(source_file, str) or not Path(source_file).is_file():
            return []
        try:
            import fitz  # type: ignore[import-not-found]
            document = fitz.open(source_file)
            page = document[figure.page_number - 1]
            drawings = page.get_drawings()
        except Exception:
            return []
        seed_page = self._figure_box_to_page(seed_figure, figure)
        if seed_page is None:
            return []
        seed_long = max(seed_page[2] - seed_page[0], seed_page[3] - seed_page[1])
        tolerance = max(1.5, seed_long * 0.03)
        lines: list[tuple[tuple[float, float], tuple[float, float], list[float], list[str]]] = []
        triangles: list[tuple[tuple[float, float], list[float], list[str]]] = []
        # Do not use a drawing's enclosing rectangle as the primary locality
        # test.  A valid horizontal or vertical PDF vector line legitimately
        # has a zero-height or zero-width rectangle.  Its observed endpoints
        # are the authoritative evidence.
        for drawing_index, drawing in enumerate(drawings):
            refs = [f"pdf-vector-page:{figure.page_number}:drawing:{drawing_index}"]
            items = drawing.get("items")
            if not isinstance(items, list):
                continue
            raw_rect = drawing.get("rect")
            rect = (
                [float(raw_rect.x0), float(raw_rect.y0), float(raw_rect.x1), float(raw_rect.y1)]
                if raw_rect is not None and raw_rect.x1 >= raw_rect.x0 and raw_rect.y1 >= raw_rect.y0
                else None
            )
            stroke_width = float(drawing.get("width") or 0.5)
            for item in items:
                if not isinstance(item, tuple) or len(item) < 3 or item[0] != "l":
                    continue
                first, second = item[1], item[2]
                start, end = (float(first.x), float(first.y)), (float(second.x), float(second.y))
                midpoint = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
                if (
                    _length(start, end) >= max(tolerance * 2, seed_long * 0.2)
                    and _point_in_expanded_box(midpoint, seed_page, tolerance)
                ):
                    lines.append((start, end, _stroke_box(start, end, stroke_width), refs))
            vertices = _unique_points(_as_points(items), tolerance / 3)
            if (
                drawing.get("fill") is not None
                and rect is not None
                and _point_in_expanded_box(((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2), seed_page, tolerance)
                and (tip := _triangle_tip(vertices)) is not None
            ):
                triangles.append((tip, rect, refs))
        records: list[dict[str, Any]] = []
        used_heads: set[tuple[float, float]] = set()
        for start, end, shaft_page, refs in lines:
            best: tuple[tuple[float, float], list[float], list[str]] | None = None
            endpoint = end
            for triangle in triangles:
                for candidate_endpoint in (start, end):
                    if _point_distance(candidate_endpoint, triangle[0]) <= max(seed_long * 0.12, tolerance * 3):
                        endpoint, best = candidate_endpoint, triangle; break
                if best is not None:
                    break
            shaft_figure = figure.box_page_to_figure(shaft_page)
            if shaft_figure is None:
                continue
            figure_start, figure_end = figure.page_to_figure(start), figure.page_to_figure(end)
            if figure_start is None or figure_end is None:
                continue
            if best is None:
                records.append(self._candidate(cluster=cluster, source_type="PDF_VECTOR_PATH", candidate_status="ARROW_SHAFT_ONLY", shaft_bbox=shaft_figure, arrowhead_bbox=None, vector_path=[[start[0], start[1], end[0], end[1]]], start_point=list(figure_start), end_point=list(figure_end), direction_vector=None, evidence_refs=refs, confidence=0.4))
                continue
            head_box = figure.box_page_to_figure(best[1])
            head_point = figure.page_to_figure(best[0])
            if head_box is None or head_point is None:
                continue
            used_heads.add(best[0])
            # ``endpoint`` is the observed triangle tip.  The direction starts
            # at the *other* endpoint of the shaft; using the same endpoint
            # would produce a zero vector and silently discard valid arrows.
            origin = figure_end if _point_distance(endpoint, start) <= _point_distance(endpoint, end) else figure_start
            vector = _normalized(_vector(origin, head_point))
            if vector is None:
                continue
            records.append(self._candidate(cluster=cluster, source_type="PDF_VECTOR_PATH", candidate_status="ARROW_DETECTED", shaft_bbox=shaft_figure, arrowhead_bbox=head_box, vector_path=[[start[0], start[1], end[0], end[1]]], start_point=list(origin), end_point=list(head_point), direction_vector=[vector[0], vector[1]], evidence_refs=[*refs, *best[2]], confidence=0.95))
        for tip, head_page, refs in triangles:
            if tip in used_heads:
                continue
            head_box = figure.box_page_to_figure(head_page)
            point = figure.page_to_figure(tip)
            if head_box is not None and point is not None:
                records.append(self._candidate(cluster=cluster, source_type="PDF_VECTOR_PATH", candidate_status="ARROWHEAD_ONLY", shaft_bbox=None, arrowhead_bbox=head_box, vector_path=[], start_point=None, end_point=list(point), direction_vector=None, evidence_refs=refs, confidence=0.3))
        return records

    def _figure_box_to_page(self, box: list[float], figure: _FigureCoordinates) -> list[float] | None:
        left, top, right, bottom = figure.figure_page_bbox
        if figure.width <= 0 or figure.height <= 0:
            return None
        return _bbox([
            left + box[0] * (right - left) / figure.width,
            top + box[1] * (bottom - top) / figure.height,
            left + box[2] * (right - left) / figure.width,
            top + box[3] * (bottom - top) / figure.height,
        ])

    def _image_geometry_candidates(self, cluster: dict[str, Any]) -> list[dict[str, Any]]:
        """Detect a visible shaft + V head inside the existing arrow seed ROI only."""

        figure = self._figures.get(str(cluster.get("figure_id")))
        seed = _bbox(cluster.get("seed_bbox"))
        if figure is None or seed is None:
            return []
        try:
            import cv2  # type: ignore[import-not-found]
            import numpy as np  # type: ignore[import-not-found]
            image, source_ref = self._figure_image_evidence(figure)
            if image is None:
                return []
        except Exception:
            return []
        # Image dimensions can differ from the normalized Figure coordinate
        # system (notably when the source Figure PNG is absent and we render a
        # bounded page clip).  Convert only the existing seed ROI; this never
        # expands the evidence search to the complete page.
        scale_x, scale_y = image.shape[1] / figure.width, image.shape[0] / figure.height
        if scale_x <= 0 or scale_y <= 0:
            return []
        seed_image = [seed[0] * scale_x, seed[1] * scale_y, seed[2] * scale_x, seed[3] * scale_y]
        long_side = max(seed_image[2] - seed_image[0], seed_image[3] - seed_image[1])
        # A bounded, Figure-relative halo; it is not a new page/figure search.
        halo = max(4.0, long_side * 0.08)
        left, top = max(0, int(seed_image[0] - halo)), max(0, int(seed_image[1] - halo))
        right, bottom = min(image.shape[1], int(seed_image[2] + halo)), min(image.shape[0], int(seed_image[3] + halo))
        if right - left < 8 or bottom - top < 8:
            return []
        region = image[top:bottom, left:right]
        threshold = int(np.clip(np.percentile(region, 35), 20, 220))
        binary = cv2.threshold(region, threshold, 255, cv2.THRESH_BINARY_INV)[1]
        # Hough is a proposal generator, not a text recognizer.  Suppress
        # already-known condition and molecular regions before extracting the
        # shaft so their letter strokes, bond lines, and table rules cannot be
        # promoted into false arrowhead arms.  The source raster remains
        # immutable; this mask exists only for bounded geometry inference.
        for blocker in [
            *self.condition_boxes_by_figure.get(figure.figure_id, []),
            *self.structure_boxes_by_figure.get(figure.figure_id, []),
        ]:
            blocker_left = max(left, int(blocker[0] * scale_x))
            blocker_top = max(top, int(blocker[1] * scale_y))
            blocker_right = min(right, int(np.ceil(blocker[2] * scale_x)))
            blocker_bottom = min(bottom, int(np.ceil(blocker[3] * scale_y)))
            if blocker_right > blocker_left and blocker_bottom > blocker_top:
                binary[blocker_top - top:blocker_bottom - top, blocker_left - left:blocker_right - left] = 0
        min_length = max(8, int(long_side * 0.22))
        raw_lines = cv2.HoughLinesP(binary, 1, np.pi / 360, threshold=max(8, min_length // 2), minLineLength=min_length, maxLineGap=max(2, min_length // 8))
        if raw_lines is None:
            return []
        segments = [
            ((float(row[0] + left), float(row[1] + top)), (float(row[2] + left), float(row[3] + top)))
            for row in raw_lines.reshape(-1, 4)
        ]
        shafts = [segment for segment in segments if _length(*segment) >= min_length]
        # A filled arrowhead often does not survive the long-line Hough pass
        # as two arms.  A second, short-line pass is still bounded to the same
        # seed ROI and is used solely to test the two observed arms near a
        # candidate shaft endpoint.
        head_lines = cv2.HoughLinesP(
            binary, 1, np.pi / 360, threshold=max(5, min_length // 12),
            minLineLength=max(4, min_length // 12), maxLineGap=max(1, min_length // 24),
        )
        head_segments = [] if head_lines is None else [
            ((float(row[0] + left), float(row[1] + top)), (float(row[2] + left), float(row[3] + top)))
            for row in head_lines.reshape(-1, 4)
        ]
        contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        records: list[dict[str, Any]] = []
        for start, end in shafts:
            shaft_length = _length(start, end)
            endpoint_radius = max(3.0, shaft_length * 0.08)
            arm_pairs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
            for endpoint, opposite in ((start, end), (end, start)):
                arms: list[tuple[tuple[float, float], tuple[float, float]]] = []
                main = _normalized(_vector(opposite, endpoint))
                if main is None:
                    continue
                for arm_start, arm_end in head_segments:
                    candidates = ((arm_start, arm_end), (arm_end, arm_start))
                    for near, far in candidates:
                        arm_length = _length(near, far)
                        if arm_length < max(2.0, shaft_length * 0.02) or arm_length > shaft_length * 0.25 or _point_distance(near, endpoint) > endpoint_radius:
                            continue
                        arm_unit = _normalized(_vector(near, far))
                        if arm_unit is None:
                            continue
                        # Arrowhead arms point back from its tip, not forward.
                        dot = main[0] * arm_unit[0] + main[1] * arm_unit[1]
                        if -0.95 <= dot <= -0.15:
                            arms.append((near, far))
                # Filled arrowheads can be one connected contour with the
                # shaft, leaving no independent Hough arm.  Its polygon still
                # provides two observed boundary rays from the sharp tip.
                if len(arms) < 2:
                    for contour in contours:
                        perimeter = cv2.arcLength(contour, True)
                        if perimeter <= 0:
                            continue
                        polygon = cv2.approxPolyDP(contour, 0.012 * perimeter, True).reshape(-1, 2)
                        vertices = [(float(point[0] + left), float(point[1] + top)) for point in polygon]
                        if len(vertices) < 3:
                            continue
                        tip = min(vertices, key=lambda point: _point_distance(point, endpoint))
                        if _point_distance(tip, endpoint) > endpoint_radius:
                            continue
                        for far in vertices:
                            arm_length = _point_distance(tip, far)
                            if arm_length < max(2.0, shaft_length * 0.02) or arm_length > shaft_length * 0.25:
                                continue
                            arm_unit = _normalized(_vector(tip, far))
                            if arm_unit is None:
                                continue
                            dot = main[0] * arm_unit[0] + main[1] * arm_unit[1]
                            if -0.95 <= dot <= -0.15:
                                arms.append((tip, far))
                if len(arms) >= 2:
                    # A V must have two materially different rays.  Parallel
                    # duplicate Hough fragments are not arrowhead evidence.
                    for first_index, first_arm in enumerate(arms):
                        first_unit = _normalized(_vector(endpoint, first_arm[1]))
                        if first_unit is None:
                            continue
                        for second_arm in arms[first_index + 1:]:
                            second_unit = _normalized(_vector(endpoint, second_arm[1]))
                            if second_unit is None:
                                continue
                            ray_dot = first_unit[0] * second_unit[0] + first_unit[1] * second_unit[1]
                            if ray_dot <= 0.6:
                                arm_pairs.append((endpoint, first_arm[1], second_arm[1]))
                                break
                        if arm_pairs:
                            break
            shaft_box = _stroke_box(start, end, max(1.0, shaft_length * 0.004))
            if not arm_pairs:
                figure_start, figure_end = self._image_points_to_figure(start, end, scale_x, scale_y)
                figure_shaft = self._image_box_to_figure(shaft_box, scale_x, scale_y)
                records.append(self._candidate(cluster=cluster, source_type="IMAGE_GEOMETRY_CANDIDATE", candidate_status="ARROW_SHAFT_ONLY", shaft_bbox=figure_shaft, arrowhead_bbox=None, vector_path=[[figure_start[0], figure_start[1], figure_end[0], figure_end[1]]], start_point=list(figure_start), end_point=list(figure_end), direction_vector=None, evidence_refs=[source_ref], confidence=0.35))
                continue
            endpoint, arm_one, arm_two = arm_pairs[0]
            origin = end if endpoint == start else start
            vector = _normalized(_vector(origin, endpoint))
            if vector is None:
                continue
            figure_start, figure_end, figure_origin, figure_endpoint, figure_arm_one, figure_arm_two = self._image_points_to_figure(start, end, origin, endpoint, arm_one, arm_two, scale_x, scale_y)
            # A local V alone is not enough: it must explain a substantial
            # portion of the pre-existing arrow seed.  Otherwise it could be
            # a wedge bond or a letter fragment inside an overly broad seed.
            # The ratio is scale-free and intentionally conservative.
            status = "ARROW_DETECTED" if shaft_length / max(long_side, 1.0) >= 0.55 else "ARROW_GEOMETRY_PARTIAL"
            records.append(self._candidate(cluster=cluster, source_type="IMAGE_GEOMETRY_CANDIDATE", candidate_status=status, shaft_bbox=self._image_box_to_figure(shaft_box, scale_x, scale_y), arrowhead_bbox=self._image_box_to_figure(_union([_segment_box(endpoint, arm_one), _segment_box(endpoint, arm_two)]), scale_x, scale_y), vector_path=[[figure_start[0], figure_start[1], figure_end[0], figure_end[1]], [figure_endpoint[0], figure_endpoint[1], figure_arm_one[0], figure_arm_one[1]], [figure_endpoint[0], figure_endpoint[1], figure_arm_two[0], figure_arm_two[1]]], start_point=list(figure_origin), end_point=list(figure_endpoint), direction_vector=[vector[0], vector[1]], evidence_refs=[source_ref], confidence=0.7 if status == "ARROW_DETECTED" else 0.35))
        return records

    def _figure_image_evidence(self, figure: _FigureCoordinates) -> tuple[Any | None, str]:
        """Return an existing Figure image or a bounded raster from its source PDF page.

        The fallback is intentionally an in-memory crop of the already-known
        Figure page bbox.  It is not a full-page OCR or a regenerated Figure
        artifact, and its source remains traceable to the immutable PDF.
        """

        import cv2  # type: ignore[import-not-found]
        import numpy as np  # type: ignore[import-not-found]
        if figure.image_path is not None:
            # ``cv2.imread`` is not reliably Unicode-path-safe on Windows.
            # Read bytes through Python and decode them in OpenCV so Figure
            # paths containing non-ASCII characters remain valid evidence.
            encoded = np.fromfile(str(figure.image_path), dtype=np.uint8)
            image = cv2.imdecode(encoded, cv2.IMREAD_GRAYSCALE) if encoded.size else None
            if image is not None:
                return image, f"figure-image:{figure.figure_id}:{sha256_value(str(figure.image_path))[:16]}"
        source_file = self.document_layout.get("source_file")
        if not isinstance(source_file, str) or not Path(source_file).is_file():
            return None, "SOURCE_IMAGE_UNAVAILABLE"
        try:
            import fitz  # type: ignore[import-not-found]
            import numpy as np  # type: ignore[import-not-found]
            document = fitz.open(source_file)
            page = document[figure.page_number - 1]
            clip = fitz.Rect(*figure.figure_page_bbox)
            # 3x is sufficient to preserve an arrowhead while retaining a
            # bounded and reproducible local operation.
            pixmap = page.get_pixmap(matrix=fitz.Matrix(3.0, 3.0), clip=clip, alpha=False)
            array = np.frombuffer(pixmap.samples, dtype=np.uint8)
            channels = max(1, pixmap.n)
            array = array.reshape(pixmap.height, pixmap.width, channels)
            image = cv2.cvtColor(array[:, :, :3], cv2.COLOR_RGB2GRAY) if channels >= 3 else array[:, :, 0]
            document.close()
            source_sha = self.document_layout.get("source_sha256")
            if not isinstance(source_sha, str):
                source_sha = sha256_value({"source_path": source_file})
            return image, f"pdf-page-raster:{source_sha[:16]}:page:{figure.page_number}:bbox:{','.join(f'{value:.3f}' for value in figure.figure_page_bbox)}:scale:3"
        except Exception:
            return None, "SOURCE_IMAGE_UNAVAILABLE"

    @staticmethod
    def _image_points_to_figure(*points: tuple[float, float] | float) -> tuple[tuple[float, float], ...]:
        *coordinate_points, scale_x, scale_y = points
        return tuple((float(point[0]) / float(scale_x), float(point[1]) / float(scale_y)) for point in coordinate_points if isinstance(point, tuple))

    @staticmethod
    def _image_box_to_figure(box: list[float] | None, scale_x: float, scale_y: float) -> list[float] | None:
        if box is None:
            return None
        return _bbox([box[0] / scale_x, box[1] / scale_y, box[2] / scale_x, box[3] / scale_y])

    def resolve(
        self,
        clusters: list[dict[str, Any]],
        candidates: list[dict[str, Any]],
        selected_candidate_ids: set[str] | None = None,
        *,
        refined_shafts: list[dict[str, Any]] | None = None,
        arrowhead_clusters: list[dict[str, Any]] | None = None,
        associations: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Resolve only a uniquely observed shaft-head association.

        The optional legacy path retains the public unit API.  The topology
        resume path supplies refinements and associations, so a head observed
        somewhere in a broad RxnScribe seed is never enough by itself.
        """

        selected_candidate_ids = selected_candidate_ids or set()
        by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for candidate in candidates:
            by_cluster[str(candidate["physical_arrow_cluster_id"])].append(candidate)
        shafts_by_id = {str(item.get("refined_shaft_id")): item for item in refined_shafts or [] if isinstance(item, dict)}
        heads_by_id = {str(item.get("arrowhead_cluster_id")): item for item in arrowhead_clusters or [] if isinstance(item, dict)}
        associations_by_cluster: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for association in associations or []:
            if isinstance(association, dict) and isinstance(association.get("physical_arrow_cluster_id"), str):
                associations_by_cluster[association["physical_arrow_cluster_id"]].append(association)
        output: list[dict[str, Any]] = []
        for cluster in clusters:
            cluster_id = str(cluster["physical_arrow_cluster_id"])
            complete = [item for item in by_cluster[cluster_id] if item.get("candidate_status") == "ARROW_DETECTED"]
            selected = [item for item in complete if item.get("candidate_id") in selected_candidate_ids]
            chosen: dict[str, Any] | None = None
            reversible = False
            selected_shaft_id: str | None = None
            selected_head_id: str | None = None
            association_id: str | None = None
            if associations is None:
                chosen = selected[0] if len(selected) == 1 else complete[0] if len(complete) == 1 else None
                if len(complete) == 2:
                    first, second = complete
                    first_vector, second_vector = first.get("direction_vector"), second.get("direction_vector")
                    if isinstance(first_vector, list) and isinstance(second_vector, list) and len(first_vector) == len(second_vector) == 2:
                        dot = float(first_vector[0]) * float(second_vector[0]) + float(first_vector[1]) * float(second_vector[1])
                        reversible = dot < -0.9 and _iou(_bbox(first.get("shaft_bbox")), _bbox(second.get("shaft_bbox"))) >= 0.5
                if len(cluster["candidate_template_ids"]) != 1:
                    status, chosen = "MULTIPLE_ARROW_CONFLICT", None
                elif reversible:
                    status, chosen = "PHYSICAL_ARROW_DETECTED_REVERSIBLE", complete[0]
                elif len(selected) > 1 or len(complete) > 1:
                    status, chosen = "MULTIPLE_ARROW_CANDIDATES", None
                elif chosen is None:
                    statuses = {item.get("candidate_status") for item in by_cluster[cluster_id]}
                    status = (
                        "SHAFT_HEAD_ASSOCIATION_UNRESOLVED" if {"ARROW_SHAFT_ONLY", "ARROWHEAD_ONLY"} <= statuses
                        else "ARROWHEAD_ONLY" if statuses == {"ARROWHEAD_ONLY"}
                        else "ARROW_GEOMETRY_PARTIAL" if "ARROW_GEOMETRY_PARTIAL" in statuses
                        else "ARROW_SHAFT_ONLY" if "ARROW_SHAFT_ONLY" in statuses
                        else "NO_PHYSICAL_ARROW_EVIDENCE"
                    )
            else:
                association_records = associations_by_cluster.get(cluster_id, [])
                confirmed_associations = [item for item in association_records if item.get("resolution_status") == "SHAFT_HEAD_ASSOCIATION_CONFIRMED"]
                if len(cluster["candidate_template_ids"]) != 1:
                    status = "MULTIPLE_ARROW_CONFLICT"
                elif len(confirmed_associations) == 1:
                    association = confirmed_associations[0]
                    shaft = shafts_by_id.get(str(association.get("refined_shaft_id")))
                    head = heads_by_id.get(str(association.get("arrowhead_cluster_id")))
                    start = _point(shaft.get("start_point")) if shaft is not None else None
                    end = _point(shaft.get("end_point")) if shaft is not None else None
                    tip = _point(head.get("tip_point")) if head is not None else None
                    if shaft is None or head is None or start is None or end is None or tip is None:
                        status = "SHAFT_HEAD_ASSOCIATION_UNRESOLVED"
                    else:
                        origin = end if association.get("endpoint") == "START" else start
                        vector = _normalized(_vector(origin, tip))
                        if vector is None:
                            status = "SHAFT_HEAD_ASSOCIATION_UNRESOLVED"
                        else:
                            chosen = {
                                "candidate_id": shaft.get("shaft_candidate_id"),
                                "source_type": "+".join(sorted({str(shaft.get("source_type") or "UNKNOWN"), *[str(value) for value in head.get("source_types", [])]})),
                                "shaft_bbox": shaft.get("refined_shaft_bbox"),
                                "arrowhead_bbox": head.get("arrowhead_bbox"),
                                "vector_path": [[start[0], start[1], end[0], end[1]]],
                                "start_point": [origin[0], origin[1]],
                                "end_point": [tip[0], tip[1]],
                                "direction_vector": [vector[0], vector[1]],
                                "confidence": association.get("final_score"),
                                "evidence_refs": sorted({*shaft.get("evidence_refs", []), *head.get("evidence_refs", []), *association.get("evidence_refs", [])}),
                            }
                            selected_shaft_id = str(shaft.get("refined_shaft_id"))
                            selected_head_id = str(head.get("arrowhead_cluster_id"))
                            association_id = str(association.get("association_id"))
                            status = "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
                elif len(confirmed_associations) == 2 and {item.get("endpoint") for item in confirmed_associations} == {"START", "END"}:
                    reversible = True
                    status = "PHYSICAL_ARROW_DETECTED_REVERSIBLE"
                    association_id = ",".join(sorted(str(item.get("association_id")) for item in confirmed_associations))
                elif any(item.get("resolution_status") == "MULTIPLE_ARROW_CONFLICT" for item in association_records):
                    status = "MULTIPLE_ARROW_CONFLICT"
                elif association_records or any(item.get("arrowhead_bbox") is not None for item in by_cluster[cluster_id]):
                    status = "SHAFT_HEAD_ASSOCIATION_UNRESOLVED"
                else:
                    status = "ARROW_SHAFT_ONLY"
            reactions = [reaction for member in cluster["member_arrow_object_ids"] for reaction in self._linked_reactions(self.arrows[member]) if member in self.arrows]
            reaction_ids = sorted({str(item.get("reaction_id")) for item in reactions if isinstance(item.get("reaction_id"), str)})
            reactants = sorted({object_id for reaction in reactions for object_id in reaction.get("reactant_object_ids", []) if isinstance(object_id, str)})
            products = sorted({object_id for reaction in reactions for object_id in reaction.get("product_object_ids", []) if isinstance(object_id, str)})
            sides_are_disjoint = not set(reactants).intersection(products)
            if (
                chosen is not None and not reversible and len(reaction_ids) == 1
                and bool(reactants) and bool(products) and sides_are_disjoint
            ):
                status = "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
            elif chosen is not None and not reversible:
                # A unique approved template still establishes the role
                # relation (for example, 1 + 4 -> 5) even where the physical
                # scene does not uniquely bind its displayed sides.  Preserve
                # that useful, non-releasing fact without claiming arrow
                # direction confirmation.
                status = "TEMPLATE_ROLE_ASSOCIATED"
            output.append({
                "physical_arrow_id": f"physical-arrow-{sha256_value({'cluster': cluster_id, 'candidate': None if chosen is None else chosen['candidate_id'], 'association': association_id})[:16]}",
                "arrow_id": None if chosen is None else chosen["candidate_id"],
                "refined_shaft_id": selected_shaft_id,
                "arrowhead_cluster_id": selected_head_id,
                "shaft_head_association_id": association_id,
                "member_arrow_object_ids": cluster["member_arrow_object_ids"],
                "figure_id": cluster["figure_id"],
                "template_id": cluster["candidate_template_ids"][0] if len(cluster["candidate_template_ids"]) == 1 else None,
                "template_reaction_ids": reaction_ids,
                "arrow_type": "REVERSIBLE" if reversible else "SINGLE_DIRECTION",
                "source_type": None if chosen is None else chosen["source_type"],
                "shaft_bbox": None if chosen is None else chosen["shaft_bbox"],
                "arrowhead_bbox": None if chosen is None else chosen["arrowhead_bbox"],
                "vector_path": [] if chosen is None else [path for candidate in complete for path in candidate["vector_path"]] if reversible else chosen["vector_path"],
                "start_point": None if chosen is None or reversible else chosen["start_point"],
                "end_point": None if chosen is None or reversible else chosen["end_point"],
                "direction_vector": None if chosen is None or reversible else chosen["direction_vector"],
                "direction": "REVERSIBLE" if reversible else "UNKNOWN" if chosen is None or chosen.get("direction_vector") is None else _direction_name((float(chosen["direction_vector"][0]), float(chosen["direction_vector"][1]))),
                "reactant_side_object_ids": reactants,
                "product_side_object_ids": products,
                "reactant_side_region": self._objects_bbox(reactants),
                "product_side_region": self._objects_bbox(products),
                "confidence": None if chosen is None else chosen.get("confidence"),
                "evidence_refs": sorted({ref for item in [cluster, *(complete if chosen is None else [chosen])] for ref in item.get("evidence_refs", []) if isinstance(ref, str)}),
                "arrow_status": status,
                "release_to_scope": False,
                "release_to_graph": False,
                "release_to_csv": False,
            })
        return output

    def _objects_bbox(self, object_ids: list[str]) -> list[float] | None:
        objects = [item for item in self.topology.get("structure_objects", []) if isinstance(item, dict) and item.get("structure_object_id") in object_ids]
        return _union([box for item in objects if (box := _bbox(item.get("bbox"))) is not None])

    def build(self, selected_candidate_ids: set[str] | None = None) -> dict[str, list[dict[str, Any]]]:
        clusters = self.clusters()
        requirements = self.requirements(clusters)
        candidates = self.candidates(clusters)
        refined_shafts = self.refine_shafts(clusters, candidates)
        arrowhead_observations = self.arrowhead_observations(clusters, candidates, refined_shafts)
        arrowhead_clusters = self.cluster_arrowheads(arrowhead_observations)
        associations = self.associate_shafts_and_heads(
            clusters, refined_shafts, arrowhead_clusters, selected_candidate_ids,
        )
        arrows = self.resolve(
            clusters, candidates, selected_candidate_ids,
            refined_shafts=refined_shafts,
            arrowhead_clusters=arrowhead_clusters,
            associations=associations,
        )
        return {
            "clusters": clusters,
            "requirements": requirements,
            "candidates": candidates,
            "refined_shafts": refined_shafts,
            "arrowhead_observations": arrowhead_observations,
            "arrowhead_clusters": arrowhead_clusters,
            "associations": associations,
            "arrows": arrows,
        }


def status_summary(records: list[dict[str, Any]], field: str) -> dict[str, int]:
    return dict(Counter(str(item.get(field) or "UNKNOWN") for item in records))
