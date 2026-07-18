"""Deterministic image geometry for OCR-located chemistry symbols.

The implementation uses binarisation, OCR-box masking, Zhang--Suen skeleton
endpoints, and local ink-density cues.  It never infers molecular identity:
an endpoint is only a visual endpoint, and every ambiguous relation remains
``GEOMETRY_REQUIRED``.
"""

from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable

import numpy as np
from PIL import Image, ImageDraw


OPEN_SYMBOLS = {"*", "R", "R1", "R2", "R3", "R'", "Ar", "HetAr", "X", "Y", "Z", "LG", "n", "m"}
# OCR commonly returns superscript substituent indexes and any of three prime
# glyphs. Normalize first, then recognize only the deliberately small Markush
# vocabulary. Unicode names avoid Windows console-codepage drift.
_SYMBOL_RE = re.compile(r"^(?:\*|\[\*\]|HetAr|Ar|LG|R(?:[0-9]+|')?|[XYZ]|[nm])$")
_SYMBOL_TRANSLATION = str.maketrans(
    {
        "\N{SUPERSCRIPT ONE}": "1",
        "\N{SUPERSCRIPT TWO}": "2",
        "\N{SUPERSCRIPT THREE}": "3",
        "\N{PRIME}": "'",
        "\N{RIGHT SINGLE QUOTATION MARK}": "'",
    }
)


@dataclass(frozen=True)
class BondEndpoint:
    bond_id: str
    x: int
    y: int
    component_size: int


def normalize_symbol(value: str) -> str:
    return value.strip().translate(_SYMBOL_TRANSLATION)


def is_symbol_token(value: object) -> bool:
    return isinstance(value, str) and _SYMBOL_RE.fullmatch(normalize_symbol(value)) is not None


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


def bbox_center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    return (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2


def point_to_bbox_distance(point: tuple[float, float], bbox: tuple[float, float, float, float]) -> float:
    x, y = point
    dx = max(bbox[0] - x, 0.0, x - bbox[2])
    dy = max(bbox[1] - y, 0.0, y - bbox[3])
    return math.hypot(dx, dy)


def bbox_to_bbox_distance(left: tuple[float, float, float, float], right: tuple[float, float, float, float]) -> float:
    dx = max(left[0] - right[2], 0.0, right[0] - left[2])
    dy = max(left[1] - right[3], 0.0, right[1] - left[3])
    return math.hypot(dx, dy)


def contains_point(bbox: tuple[float, float, float, float], point: tuple[float, float]) -> bool:
    return bbox[0] <= point[0] <= bbox[2] and bbox[1] <= point[1] <= bbox[3]


def _foreground(image: Image.Image, threshold: int = 220) -> np.ndarray:
    # 255 * 587 exceeds uint16.  Use uint32 before applying luminance
    # weights; otherwise white backgrounds wrap around and become false ink.
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint32)
    luminance = (rgb[..., 0] * 299 + rgb[..., 1] * 587 + rgb[..., 2] * 114) // 1000
    return luminance < threshold


def _mask_bboxes(mask: np.ndarray, boxes: Iterable[tuple[float, float, float, float]], pad: int = 1) -> np.ndarray:
    result = mask.copy()
    height, width = result.shape
    for box in boxes:
        x0 = max(0, int(math.floor(box[0])) - pad)
        y0 = max(0, int(math.floor(box[1])) - pad)
        x1 = min(width, int(math.ceil(box[2])) + pad)
        y1 = min(height, int(math.ceil(box[3])) + pad)
        if x1 > x0 and y1 > y0:
            result[y0:y1, x0:x1] = False
    return result


def _neighbors(image: np.ndarray) -> list[np.ndarray]:
    return [
        image[:-2, 1:-1],
        image[:-2, 2:],
        image[1:-1, 2:],
        image[2:, 2:],
        image[2:, 1:-1],
        image[2:, :-2],
        image[1:-1, :-2],
        image[:-2, :-2],
    ]


def skeletonize(binary: np.ndarray, max_iterations: int = 96) -> np.ndarray:
    """Small dependency-free Zhang--Suen thinning implementation."""

    image = binary.astype(np.uint8).copy()
    if image.shape[0] < 3 or image.shape[1] < 3:
        return image.astype(bool)
    image[[0, -1], :] = 0
    image[:, [0, -1]] = 0
    for _ in range(max_iterations):
        changed = False
        for phase in (0, 1):
            center = image[1:-1, 1:-1]
            neighbors = _neighbors(image)
            count = sum(neighbors)
            transitions = sum((neighbors[index] == 0) & (neighbors[(index + 1) % 8] == 1) for index in range(8))
            if phase == 0:
                condition = (neighbors[0] * neighbors[2] * neighbors[4] == 0) & (neighbors[2] * neighbors[4] * neighbors[6] == 0)
            else:
                condition = (neighbors[0] * neighbors[2] * neighbors[6] == 0) & (neighbors[0] * neighbors[4] * neighbors[6] == 0)
            remove = (center == 1) & (count >= 2) & (count <= 6) & (transitions == 1) & condition
            if np.any(remove):
                center[remove] = 0
                changed = True
        if not changed:
            break
    return image.astype(bool)


def _endpoint_pixels(skeleton: np.ndarray) -> list[tuple[int, int]]:
    padded = np.pad(skeleton.astype(np.uint8), 1)
    count = sum(padded[1 + dy : 1 + dy + skeleton.shape[0], 1 + dx : 1 + dx + skeleton.shape[1]] for dy, dx in ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)))
    ys, xs = np.where(skeleton & (count == 1))
    return [(int(x), int(y)) for x, y in zip(xs, ys, strict=True)]


def _component_labels(skeleton: np.ndarray, min_size: int = 8) -> dict[tuple[int, int], tuple[str, int]]:
    height, width = skeleton.shape
    seen = np.zeros_like(skeleton, dtype=bool)
    components: list[list[tuple[int, int]]] = []
    for y, x in zip(*np.where(skeleton), strict=True):
        if seen[y, x]:
            continue
        queue: deque[tuple[int, int]] = deque([(int(x), int(y))])
        seen[y, x] = True
        points: list[tuple[int, int]] = []
        while queue:
            px, py = queue.popleft()
            points.append((px, py))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    nx, ny = px + dx, py + dy
                    if (dx == 0 and dy == 0) or nx < 0 or ny < 0 or nx >= width or ny >= height or seen[ny, nx] or not skeleton[ny, nx]:
                        continue
                    seen[ny, nx] = True
                    queue.append((nx, ny))
        if len(points) >= min_size:
            components.append(points)
    components.sort(key=lambda points: (min(y for _, y in points), min(x for x, _ in points), -len(points)))
    labels: dict[tuple[int, int], tuple[str, int]] = {}
    for index, points in enumerate(components, 1):
        identifier = f"bond:{index:03d}"
        for point in points:
            labels[point] = (identifier, len(points))
    return labels


def _local_stereo_ink(mask: np.ndarray, center: tuple[float, float], radius: int = 25) -> bool:
    """Detect a thick wedge or multiple local hatch strokes, never a chirality sign."""

    x, y = int(round(center[0])), int(round(center[1]))
    y0, y1 = max(0, y - radius), min(mask.shape[0], y + radius + 1)
    x0, x1 = max(0, x - radius), min(mask.shape[1], x + radius + 1)
    local = mask[y0:y1, x0:x1]
    if local.size == 0:
        return False
    density = float(local.mean())
    # A normal 2--3 px bond in this window is sparse; a filled wedge or
    # multiple hashed strokes has materially denser local ink.
    return density >= 0.050


def _annotation_neighbor(symbol_bbox: tuple[float, float, float, float], words: Iterable[dict[str, Any]]) -> bool:
    for word in words:
        text = word.get("text")
        bbox = valid_bbox(word.get("bbox"))
        if not isinstance(text, str) or bbox is None:
            continue
        if bbox_to_bbox_distance(symbol_bbox, bbox) <= 18.0 and re.search(r"(?:\d+\s*%|\bee\b|\bdr\b|yield|scheme|fig(?:ure)?|table|entry|footnote)", text, re.I):
            return True
    return False


class SymbolGeometryAnalyzer:
    """Derive bounded visual relations for OCR word boxes in one crop."""

    def __init__(self, *, endpoint_threshold_px: float = 12.0, uniqueness_margin_px: float = 4.0, ink_threshold: int = 220) -> None:
        self.endpoint_threshold_px = endpoint_threshold_px
        self.uniqueness_margin_px = uniqueness_margin_px
        self.ink_threshold = ink_threshold

    def analyze(
        self,
        *,
        image: Image.Image,
        words: list[dict[str, Any]],
        target: dict[str, Any],
        context_bounds: tuple[float, float, float, float],
        structure_bbox_figure: tuple[float, float, float, float],
        nearest_structure_id: str | None,
        context_regions: list[dict[str, Any]],
        ocr_backend: str,
    ) -> tuple[dict[str, Any], list[BondEndpoint]]:
        target_bbox = valid_bbox(target.get("bbox"))
        if target_bbox is None:
            raise ValueError("target OCR word has no valid local bbox.")
        all_boxes = [box for word in words if (box := valid_bbox(word.get("bbox"))) is not None]
        foreground = _foreground(image, self.ink_threshold)
        bond_mask = _mask_bboxes(foreground, all_boxes)
        skeleton = skeletonize(bond_mask)
        labels = _component_labels(skeleton)
        endpoints: list[BondEndpoint] = []
        for x, y in _endpoint_pixels(skeleton):
            component = labels.get((x, y))
            if component is not None:
                endpoints.append(BondEndpoint(component[0], x, y, component[1]))

        target_center = bbox_center(target_bbox)
        ranked = sorted(
            ((point_to_bbox_distance((endpoint.x, endpoint.y), target_bbox), endpoint) for endpoint in endpoints),
            key=lambda item: (item[0], item[1].bond_id, item[1].y, item[1].x),
        )
        distance_endpoint = ranked[0][0] if ranked else float(max(image.size))
        margin = ranked[1][0] - ranked[0][0] if len(ranked) > 1 else None
        unique_endpoint = bool(ranked) and (margin is None or margin >= self.uniqueness_margin_px)
        at_endpoint = unique_endpoint and distance_endpoint <= self.endpoint_threshold_px
        connected = at_endpoint
        global_bbox = [round(target_bbox[0] + context_bounds[0], 4), round(target_bbox[1] + context_bounds[1], 4), round(target_bbox[2] + context_bounds[0], 4), round(target_bbox[3] + context_bounds[1], 4)]
        global_box = tuple(global_bbox)
        inside = contains_point(structure_bbox_figure, bbox_center(global_box))
        near_wedge = _local_stereo_ink(bond_mask, target_center)
        near_stereo = near_wedge and not at_endpoint
        annotation_region = any(
            valid_bbox(region.get("bbox")) is not None and bbox_to_bbox_distance(global_box, valid_bbox(region["bbox"])) <= 8.0  # type: ignore[arg-type]
            for region in context_regions
            if isinstance(region, dict)
        )
        annotation = annotation_region or (not inside and not connected and _annotation_neighbor(target_bbox, words))
        normalized = normalize_symbol(str(target["text"]))
        footnote = normalized == "*" and not inside and not connected and (_annotation_neighbor(target_bbox, words) or annotation_region)
        open_evidence = connected and at_endpoint and inside and not near_wedge
        if near_stereo:
            status = "STEREOCENTER_MARKER"
        elif normalized in OPEN_SYMBOLS and open_evidence:
            status = "OPEN_CONNECTION_SYMBOL"
        elif annotation:
            status = "ANNOTATION_SYMBOL"
        else:
            status = "GEOMETRY_REQUIRED"
        nearest = ranked[0][1] if at_endpoint else None
        result = {
            "bbox": global_bbox,
            "distance_to_bond_endpoint": round(float(distance_endpoint), 4),
            "endpoint_margin": round(float(margin), 4) if margin is not None else None,
            "nearest_bond_id": nearest.bond_id if nearest else None,
            "is_connected_to_bond": bool(connected),
            "is_at_bond_endpoint": bool(at_endpoint),
            "has_open_valence_evidence": bool(open_evidence),
            "near_stereocenter": bool(near_stereo),
            "near_wedge_or_hash_bond": bool(near_wedge),
            "inside_structure_bbox": bool(inside),
            "possible_annotation": bool(annotation),
            "possible_footnote_marker": bool(footnote),
            "geometry_status": status,
            "nearest_structure_id": nearest_structure_id,
            "distance_to_structure": round(bbox_to_bbox_distance(global_box, structure_bbox_figure), 4),
            "geometry_evidence": {
                "threshold_px": self.endpoint_threshold_px,
                "endpoint_count": len(endpoints),
                "image_width": image.width,
                "image_height": image.height,
                "ocr_backend": ocr_backend,
                "endpoint_candidates": [
                    {"bond_id": endpoint.bond_id, "x": endpoint.x, "y": endpoint.y, "distance": round(distance, 4)}
                    for distance, endpoint in ranked[:8]
                ],
            },
        }
        return result, endpoints


def render_geometry_evidence(image: Image.Image, *, target_bbox: tuple[float, float, float, float], endpoints: Iterable[BondEndpoint], status: str, path: str) -> None:
    canvas = image.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    colors = {"STEREOCENTER_MARKER": "#7e57c2", "OPEN_CONNECTION_SYMBOL": "#2e7d32", "ANNOTATION_SYMBOL": "#ef6c00", "GEOMETRY_REQUIRED": "#c62828"}
    draw.rectangle(target_bbox, outline=colors.get(status, "#c62828"), width=2)
    for endpoint in endpoints:
        draw.ellipse((endpoint.x - 2, endpoint.y - 2, endpoint.x + 2, endpoint.y + 2), fill="#1565c0")
    from pathlib import Path

    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output, format="PNG", optimize=False)
