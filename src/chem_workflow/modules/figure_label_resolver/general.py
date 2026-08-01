"""Geometry-first utilities for paper-agnostic Figure label resolution.

Nothing in this module knows a paper, page, compound prefix, expected sequence,
or grid size.  Sequence observations are intentionally advisory: they can
describe a visible pattern but cannot materialise a missing label.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import math
import re
from typing import Any


_TRANSLATION = str.maketrans({"–": "-", "—": "-", "−": "-", "′": "'", "’": "'", "Ⅰ": "I"})
_ELEMENTS = {"h", "he", "li", "be", "b", "c", "n", "o", "f", "ne", "na", "mg", "al", "si", "p", "s", "cl", "ar", "k", "ca", "br", "i"}
_CONDITION_RE = re.compile(r"(?:^|\s)(?:\d+(?:\.\d+)?\s*(?:mol%|equiv|atm|bar|psi|°c|k|h|min|d|ml|mmol|μl)|rt|reflux|yield)(?:\s|$)", re.I)
_YIELD_RE = re.compile(r"\b\d+(?:\.\d+)?\s*%\s*(?:yield)?\b", re.I)
_EE_RE = re.compile(r"\b\d+(?:\.\d+)?\s*%\s*e\.?e\.?\b", re.I)
_RESULT_RE = re.compile(r"(?:\b\d+(?:\.\d+)?\s*%|\b(?:yield|e\.?e\.?|d\.?r\.?|er)\b)", re.I)
_LABEL_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9'()\-]{0,31}$")
# OCR frequently joins a printed compound label to its visible equivalent or
# loading annotation, for example ``2a/(2.5equiv)``.  This rule is deliberately
# narrower than a substring search: the label must begin the OCR observation,
# contain alphabetic identity text, and be immediately followed by a numeric
# chemical-quantity qualifier.
_QUALIFIED_LABEL_PREFIX = re.compile(
    r"^(?P<label>(?=[A-Za-z0-9'()\-]*[A-Za-z])[A-Za-z0-9][A-Za-z0-9'()\-]{0,31})\s*(?:[/,:;]\s*)?\(\s*\d+(?:\.\d+)?\s*(?:equiv|mol%|mmol|ml|μl)\b",
    re.I,
)
_PREFIX_ROLE = re.compile(r"^(?P<prefix>int|intermediate|ts|cat|lig|l)[\- ]?\d", re.I)
_CHEMICAL_ABBREVIATION = re.compile(r"^(?:[A-Z][a-z]?){1,4}$")
_ORGANIC_SHORT_FORMS = frozenset({"me", "et", "pr", "ipr", "bu", "tbu", "ph", "bn", "ac", "boc"})


def bbox(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        row = tuple(float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in row) or row[2] <= row[0] or row[3] <= row[1]:
        return None
    return row


def intersects(left: tuple[float, float, float, float], right: tuple[float, float, float, float]) -> bool:
    return min(left[2], right[2]) > max(left[0], right[0]) and min(left[3], right[3]) > max(left[1], right[1])


def iou(left: tuple[float, float, float, float], right: tuple[float, float, float, float]) -> float:
    width, height = max(0.0, min(left[2], right[2]) - max(left[0], right[0])), max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    overlap = width * height
    union = (left[2] - left[0]) * (left[3] - left[1]) + (right[2] - right[0]) * (right[3] - right[1]) - overlap
    return overlap / union if union else 0.0


def overlap_fraction(left: tuple[float, float, float, float], right: tuple[float, float, float, float]) -> float:
    """Return the fraction of ``left`` covered by ``right``.

    This is deliberately asymmetric: a short printed label may touch a large
    structure mask without being hidden by it, whereas a word that is mostly
    inside the molecular drawing must never become a compound label.
    """

    overlap_width = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    overlap_height = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    area = max(0.0, (left[2] - left[0]) * (left[3] - left[1]))
    return (overlap_width * overlap_height) / area if area else 0.0


def _edge_distance(left: tuple[float, float, float, float], right: tuple[float, float, float, float]) -> float:
    """Distance between two closed bounding boxes (zero when they touch)."""

    dx = max(right[0] - left[2], left[0] - right[2], 0.0)
    dy = max(right[1] - left[3], left[1] - right[3], 0.0)
    return math.hypot(dx, dy)


def _is_structure_adjacent_text(box: tuple[float, float, float, float], structures: list[dict[str, Any]]) -> bool:
    """Return whether a short text box is visually attached to molecular ink.

    Topology detectors commonly draw a bounding box around bonds but exclude
    external atom and substituent lettering (for example ``Br`` or ``OMe``).
    This is deliberately a *classification* test, not a label-ROI expansion:
    the tolerance follows the observed text height and the local structure
    scale.  A detached row/column label therefore remains available to the
    global matcher.
    """

    text_height = max(1.0, box[3] - box[1])
    for structure in structures:
        structure_box = structure["bbox"]
        if intersects(box, structure_box):
            return True
        structure_short_side = max(1.0, min(structure_box[2] - structure_box[0], structure_box[3] - structure_box[1]))
        attachment_tolerance = min(structure_short_side * 0.08, text_height * 0.85)
        if _edge_distance(box, structure_box) <= attachment_tolerance:
            return True
    return False


def _is_side_attached_chemical_text(box: tuple[float, float, float, float], structures: list[dict[str, Any]]) -> bool:
    """Identify unboxed atom/substituent lettering attached at a structure side.

    A detector can omit a terminal bond and its lettering from a molecular
    bbox.  This test uses the observed text's dimensions plus its projection
    on a structure edge; it never makes a label-search ROI larger.  It is
    limited to chemical-looking alphabetic tokens, so visible labels such as
    ``A1`` or ``Int-2`` remain candidates wherever the Figure places them.
    """

    text_width, text_height = max(1.0, box[2] - box[0]), max(1.0, box[3] - box[1])
    for structure in structures:
        sx0, sy0, sx1, sy1 = structure["bbox"]
        vertical_overlap = max(0.0, min(box[3], sy1) - max(box[1], sy0))
        if vertical_overlap <= 0.45 * text_height:
            continue
        horizontal_gap = min(abs(box[2] - sx0), abs(box[0] - sx1))
        structure_short_side = max(1.0, min(sx1 - sx0, sy1 - sy0))
        attachment_tolerance = min(structure_short_side * 0.18, max(text_width * 0.9, text_height * 1.6))
        if horizontal_gap <= attachment_tolerance:
            return True
    return False


def _looks_like_chemical_short_text(token: str) -> bool:
    """Recognise a chemical-looking short token without a compound-series rule.

    This protects against terminal atom/substituent text when a structure
    detector entirely misses the adjacent molecular box.  It intentionally
    does not match identifiers containing digits (``A1``, ``Int-2``), which
    remain valid generic label candidates.  A bare ambiguous alphabetic token
    is kept as ``UNKNOWN_TEXT`` until review rather than promoted formally.
    """

    if not _CHEMICAL_ABBREVIATION.fullmatch(token):
        return False
    if token.casefold() in _ORGANIC_SHORT_FORMS:
        return True
    parts = re.findall(r"[A-Z][a-z]?", token)
    return bool(parts) and "".join(parts) == token and any(part.casefold() in _ELEMENTS for part in parts)


def center(box: tuple[float, float, float, float]) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


_TEMPERATURE_TOKEN = re.compile(r"\b\d+(?:\.\d+)?\s*(?:[°ºo0'`]\s*)?[cC]\s*[\]\)}]?", re.I)
_DURATION_TOKEN = re.compile(r"\b\d+(?:\.\d+)?\s*(?:h|hr|hrs|min|d)\b", re.I)


def clean_text(value: str) -> str:
    return re.sub(r"\s+", "", value.translate(_TRANSLATION)).strip()


def looks_like_condition_text(value: str) -> bool:
    """Recognise observed condition syntax without treating it as a label.

    Temperature/time pairs are common in scheme arrow lanes, and OCR often
    damages their degree and bracket glyphs (for example ``35'C)24h``).  A
    temperature alone is deliberately not enough: a generic compound label
    may legitimately contain a number followed by ``C``.  Requiring the
    independently visible duration keeps this a conservative text-role rule.
    """

    displayed = value.translate(_TRANSLATION).strip()
    if not displayed:
        return False
    if _CONDITION_RE.search(displayed):
        return True
    return bool(_TEMPERATURE_TOKEN.search(displayed) and _DURATION_TOKEN.search(displayed))


def normalise_label(value: str) -> tuple[str | None, str]:
    """Normalise a visible candidate without applying a paper-specific grammar."""

    displayed = value.translate(_TRANSLATION).strip()
    compact = clean_text(displayed)
    if not compact:
        return None, "EMPTY"
    if looks_like_condition_text(displayed):
        return None, "CONDITION_TEXT"
    if _EE_RE.search(displayed):
        return None, "METRIC_TEXT"
    qualified = _QUALIFIED_LABEL_PREFIX.match(displayed)
    if qualified is not None:
        compact = str(qualified.group("label"))
        return compact, "LEADING_LABEL_WITH_QUANTIFIER"
    # OCR frequently returns a label and adjacent metric as one word group.
    # Retain only a *leading visible token*; no internal substring is used.
    leading = displayed.split(maxsplit=1)[0] if displayed.split() else displayed
    if leading != displayed and _LABEL_TOKEN.fullmatch(leading):
        compact = leading
    elif "%" in compact or _YIELD_RE.search(displayed):
        return None, "METRIC_TEXT"
    if _CONDITION_RE.search(displayed) and leading == displayed:
        return None, "CONDITION_TEXT"
    if not _LABEL_TOKEN.fullmatch(compact):
        return None, "LABEL_GRAMMAR_REJECTED"
    if compact.isdigit() and len(compact) > 8:
        return None, "IMPLAUSIBLE_NUMERIC_TOKEN"
    return compact, "GENERIC_LABEL_TOKEN"


def classify_label(*, raw_text: str, normalized: str | None, box: tuple[float, float, float, float], structures: list[dict[str, Any]], regions: dict[str, list[list[float]]]) -> str:
    """Classify text using generic visual/context evidence, never a prefix list."""

    if _RESULT_RE.search(raw_text):
        return "RESULT_TEXT"
    if normalized is None and looks_like_condition_text(raw_text):
        return "CONDITION_TEXT"
    token = normalized or clean_text(raw_text)
    attached_to_structure = _is_structure_adjacent_text(box, structures)
    if token.casefold() in _ELEMENTS and attached_to_structure:
        return "ATOM_LABEL"
    chemical_abbreviation = _looks_like_chemical_short_text(token)
    if chemical_abbreviation and _is_side_attached_chemical_text(box, structures):
        return "ATOM_LABEL" if token.casefold() in _ELEMENTS else "STRUCTURE_TEXT"
    if chemical_abbreviation and attached_to_structure:
        return "STRUCTURE_TEXT"
    if chemical_abbreviation:
        return "UNKNOWN_TEXT"
    # An unparseable textual observation inside a molecular box cannot become
    # a formal compound label.  A syntactically valid generic label such as
    # ``2a`` remains available: in a dense scope grid it can sit close to the
    # next row's structure without belonging to its drawing.
    if normalized is None and attached_to_structure:
        return "STRUCTURE_TEXT"
    role_match = _PREFIX_ROLE.match(token)
    if role_match:
        kind = role_match.group("prefix").casefold()
        return "INTERMEDIATE_LABEL" if kind in {"int", "intermediate"} else "STEP_LABEL" if kind == "ts" else "CATALYST_LABEL" if kind == "cat" else "LIGAND_LABEL"
    if normalized is None:
        return "UNKNOWN_TEXT"
    if any(intersects(box, tuple(region)) for region in regions.get("condition_region", [])):
        return "CONDITION_TEXT"
    return "COMPOUND_LABEL"


def _bounded_box(box: tuple[float, float, float, float], *, width: int, height: int, padding: float) -> tuple[float, float, float, float] | None:
    x0, y0, x1, y1 = max(0.0, box[0] - padding), max(0.0, box[1] - padding), min(float(width), box[2] + padding), min(float(height), box[3] + padding)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def build_exclusion_masks(*, structures: list[dict[str, Any]], regions: dict[str, list[list[float]]], native_text_boxes: list[tuple[float, float, float, float]], width: int, height: int) -> list[dict[str, Any]]:
    """Build Figure-wide OCR exclusion masks from observed evidence only.

    Masks are not label search boxes.  They remove molecular ink, known
    reaction annotations, table rules, and already authoritative native PDF
    text before the fallback OCR detector observes the Figure.  The padding is
    derived from each observed object size and is capped by the Figure scale;
    no paper-, layout-, or label-series-specific expansion is used.
    """

    masks: list[dict[str, Any]] = []
    for structure in structures:
        box = structure["bbox"]
        short_side = min(box[2] - box[0], box[3] - box[1])
        padding = max(2.0, min(16.0, short_side * 0.025))
        bounded = _bounded_box(box, width=width, height=height, padding=padding)
        if bounded is not None:
            masks.append({"mask_type": "MOLECULAR_STRUCTURE", "bbox": [round(value, 4) for value in bounded], "source_id": structure["structure_id"]})
    names = {
        "arrow_region": "ARROW", "condition_region": "CONDITION", "result_text_region": "RESULT_TEXT",
        "table_region": "TABLE_OR_RULE", "caption_region": "CAPTION", "native_text_region": "PDF_NATIVE_TEXT",
    }
    for key, name in names.items():
        for index, raw_box in enumerate(regions.get(key, [])):
            box = bbox(raw_box)
            if box is None:
                continue
            padding = max(1.0, min(12.0, min(box[2] - box[0], box[3] - box[1]) * 0.02))
            bounded = _bounded_box(box, width=width, height=height, padding=padding)
            if bounded is not None:
                masks.append({"mask_type": name, "bbox": [round(value, 4) for value in bounded], "source_id": f"{key}:{index + 1}"})
    for index, box in enumerate(native_text_boxes):
        bounded = _bounded_box(box, width=width, height=height, padding=1.0)
        if bounded is not None:
            masks.append({"mask_type": "PDF_NATIVE_TEXT", "bbox": [round(value, 4) for value in bounded], "source_id": f"native:{index + 1}"})
    return masks


def _midpoint_boundaries(structure: dict[str, Any], structures: list[dict[str, Any]], width: int, height: int) -> dict[str, float]:
    box = structure["bbox"]
    left, right, top, bottom = 0.0, float(width), 0.0, float(height)
    for other in structures:
        if other["structure_id"] == structure["structure_id"]:
            continue
        ox0, oy0, ox1, oy1 = other["bbox"]
        # Only a *non-overlapping* neighbour can bound free label space in a
        # direction.  A global centre-order test incorrectly lets an object
        # that overlaps vertically (for example a template fragment) collapse
        # the bottom ROI to a strip inside the current structure.
        if ox1 <= box[0]:
            left = max(left, (ox1 + box[0]) / 2.0)
        elif ox0 >= box[2]:
            right = min(right, (box[2] + ox0) / 2.0)
        if oy1 <= box[1]:
            top = max(top, (oy1 + box[1]) / 2.0)
        elif oy0 >= box[3]:
            bottom = min(bottom, (box[3] + oy0) / 2.0)
    return {"left": left, "right": right, "top": top, "bottom": bottom}


def _clip_exclusions(candidate: tuple[float, float, float, float], direction: str, exclusions: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float] | None:
    """Clip rather than expand a candidate ROI around arrows/condition/result areas."""

    x0, y0, x1, y1 = candidate
    for excluded in exclusions:
        if not intersects((x0, y0, x1, y1), excluded):
            continue
        ex0, ey0, ex1, ey1 = excluded
        if direction in {"TOP", "BOTTOM"} and max(0.0, min(x1, ex1) - max(x0, ex0)) >= max(0.0, min(y1, ey1) - max(y0, ey0)):
            if direction == "BOTTOM":
                y1 = min(y1, ey0)
            else:
                y0 = max(y0, ey1)
        elif direction == "RIGHT":
            x1 = min(x1, ex0)
        else:
            x0 = max(x0, ex1)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def generate_label_rois(*, structures: list[dict[str, Any]], width: int, height: int, exclusions: list[tuple[float, float, float, float]]) -> list[dict[str, Any]]:
    """Generate directional, midpoint-bounded label ROIs for every structure.

    The extent comes from figure edges and adjacent-object centre lines.  It is
    never an expansion percentage of a structure bbox.
    """

    provisional: list[dict[str, Any]] = []
    for structure in structures:
        x0, y0, x1, y1 = structure["bbox"]
        bounds = _midpoint_boundaries(structure, structures, width, height)
        # A directional band's long axis is constrained by neighbouring centre
        # lines; its short axis uses the local free-space or column span.  This
        # tolerates labels whose ink was accidentally included in a segment box.
        horizontal_span = max(0.0, bounds["right"] - bounds["left"])
        vertical_span = max(0.0, bounds["bottom"] - bounds["top"])
        candidates = {
            "BOTTOM": (bounds["left"], (y0 + y1) / 2.0, bounds["right"], min(bounds["bottom"], y1 + horizontal_span)),
            "TOP": (bounds["left"], max(bounds["top"], y0 - horizontal_span), bounds["right"], (y0 + y1) / 2.0),
            "RIGHT": ((x0 + x1) / 2.0, bounds["top"], min(bounds["right"], x1 + vertical_span), bounds["bottom"]),
            "LEFT": (max(bounds["left"], x0 - vertical_span), bounds["top"], (x0 + x1) / 2.0, bounds["bottom"]),
        }
        for direction, raw in candidates.items():
            clipped = _clip_exclusions(raw, direction, exclusions)
            if clipped is None:
                continue
            if (clipped[2] - clipped[0]) * (clipped[3] - clipped[1]) <= 0:
                continue
            provisional.append({
                "roi_id": f"roi-{structure['structure_id']}-{direction.casefold()}", "structure_id": structure["structure_id"],
                "figure_object_id": structure.get("figure_object_id"), "segment_id": structure.get("segment_id"),
                "direction": direction, "bbox": clipped, "structure_bbox": structure["bbox"],
            })
    for row in provisional:
        box = row["bbox"]
        owner = next(item for item in structures if item["structure_id"] == row["structure_id"])
        row["distance_to_structure"] = round(math.dist(center(box), center(owner["bbox"])), 4)
        distances = [math.dist(center(box), center(item["bbox"])) for item in structures if item["structure_id"] != row["structure_id"]]
        row["distance_to_nearest_structure"] = round(min(distances), 4) if distances else None
        row["overlaps_other_roi"] = any(other is not row and iou(box, other["bbox"]) > 0.0 for other in provisional)
    return provisional


def build_layout(*, figure_id: str, structures: list[dict[str, Any]], topology_reactions: list[dict[str, Any]], exclusion_regions: dict[str, list[list[float]]], text_boxes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Derive row/column/reading order from observed geometry only."""

    if not structures:
        return {"figure_id": figure_id, "layout_type": "EMPTY", "objects": [], "regions": {**exclusion_regions, "template_region": [], "instance_region": [], "label_baselines": []}}
    heights = sorted(item["bbox"][3] - item["bbox"][1] for item in structures)
    widths = sorted(item["bbox"][2] - item["bbox"][0] for item in structures)
    row_gap = heights[len(heights) // 2]
    column_gap = widths[len(widths) // 2]
    by_y = sorted(structures, key=lambda item: (center(item["bbox"])[1], center(item["bbox"])[0], item["structure_id"]))
    rows: list[list[dict[str, Any]]] = []
    for item in by_y:
        cy = center(item["bbox"])[1]
        if not rows or cy - sum(center(x["bbox"])[1] for x in rows[-1]) / len(rows[-1]) > row_gap:
            rows.append([item])
        else:
            rows[-1].append(item)
    objects: list[dict[str, Any]] = []
    template_ids = {str(identifier) for reaction in topology_reactions for identifier in [*reaction.get("reactant_object_ids", []), *reaction.get("product_object_ids", [])] if isinstance(identifier, str)}
    for row_index, group in enumerate(rows):
        ordered = sorted(group, key=lambda item: (center(item["bbox"])[0], item["structure_id"]))
        column_centres: list[float] = []
        for item in ordered:
            cx = center(item["bbox"])[0]
            column = next((index for index, value in enumerate(column_centres) if abs(value - cx) <= column_gap), None)
            if column is None:
                column_centres.append(cx)
                column = len(column_centres) - 1
            objects.append({
                "structure_object_id": item["structure_id"], "row_id": f"row-{row_index + 1}", "column_id": f"column-{column + 1}",
                "reading_order": len(objects) + 1, "local_group_id": f"group-{row_index + 1}",
                "bbox": [round(value, 4) for value in item["bbox"]],
                "region_role": "TEMPLATE" if str(item.get("figure_object_id") or item["structure_id"]) in template_ids else "INSTANCE", "label_baseline": None,
            })
    distinct_rows = len(rows)
    if len(topology_reactions) > 1:
        layout_type = "MULTI_STEP_ROUTE"
    elif distinct_rows > 1 and topology_reactions:
        layout_type = "SUBSTRATE_SCOPE_OR_TABLE"
    elif topology_reactions:
        layout_type = "SINGLE_REACTION"
    else:
        layout_type = "MIXED_OR_MECHANISM"
    by_structure = {row["structure_object_id"]: row for row in objects}
    template_region = [list(item["bbox"]) for item in structures if by_structure[item["structure_id"]]["region_role"] == "TEMPLATE"]
    instance_region = [list(item["bbox"]) for item in structures if by_structure[item["structure_id"]]["region_role"] == "INSTANCE"]
    allowable = {"COMPOUND_LABEL", "PRODUCT_LABEL", "REACTANT_LABEL", "INTERMEDIATE_LABEL", "STEP_LABEL"}
    by_row: dict[str, list[float]] = defaultdict(list)
    for text in text_boxes or []:
        text_box = bbox(text.get("bbox")) if isinstance(text, dict) else None
        if text_box is None or str(text.get("label_type")) not in allowable:
            continue
        # A baseline is layout metadata, not an identity claim.  Assign a
        # visible short-text box only to its nearest observed structure row.
        nearest = min(objects, key=lambda item: abs(center(tuple(item["bbox"]))[1] - center(text_box)[1]))
        by_row[str(nearest["row_id"])].append(center(text_box)[1])
    baselines = []
    for row_id, values in sorted(by_row.items()):
        values.sort()
        baseline = values[len(values) // 2]
        baselines.append({"row_id": row_id, "baseline_y": round(baseline, 4), "text_count": len(values)})
        for item in objects:
            if item["row_id"] == row_id:
                item["label_baseline"] = round(baseline, 4)
    return {"figure_id": figure_id, "layout_type": layout_type, "objects": objects, "regions": {**exclusion_regions, "template_region": template_region, "instance_region": instance_region, "label_baselines": baselines}}


def label_family(value: str) -> tuple[str, str] | None:
    """Return a generic base/suffix decomposition only when text visibly has one."""

    compact = clean_text(value)
    if len(compact) < 2:
        return None
    # Any terminal alphabetic or numeric run is admissible.  This supports
    # ``1a``, ``A1``, ``Int-2`` and multi-letter suffixes without naming one.
    match = re.fullmatch(r"(?P<base>.*?)(?P<suffix>[A-Za-z]+|\d+)", compact)
    if match is None or not match.group("base") or not match.group("suffix"):
        return None
    return match.group("base"), match.group("suffix")


def sequence_hints(labels: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Describe visible families only; callers must never use this to fill gaps."""

    groups: dict[str, list[str]] = defaultdict(list)
    for label in labels:
        value = label.get("normalized_text")
        if not isinstance(value, str):
            continue
        parts = label_family(value)
        if parts is not None:
            groups[parts[0]].append(value)
    return {base: sorted(set(values)) for base, values in groups.items() if len(set(values)) > 1}


def _local_scale(structure: dict[str, Any], structures: list[dict[str, Any]]) -> float:
    distances = [math.dist(center(structure["bbox"]), center(other["bbox"])) for other in structures if other["structure_id"] != structure["structure_id"]]
    if distances:
        # The nearest independently detected structure is the relevant local
        # layout scale.  A median can span separate Figure groups and make two
        # vertically adjacent labels appear equally plausible.
        return min(distances)
    width, height = structure["bbox"][2] - structure["bbox"][0], structure["bbox"][3] - structure["bbox"][1]
    return math.hypot(width, height)


def matching_score(*, label: dict[str, Any], structure: dict[str, Any], structures: list[dict[str, Any]], layout_objects: dict[str, dict[str, Any]]) -> float:
    lbox, sbox = label["bbox"], structure["bbox"]
    lx, ly = center(lbox)
    sx, sy = center(sbox)
    scale = max(_local_scale(structure, structures), math.hypot(sbox[2] - sbox[0], sbox[3] - sbox[1]), 1.0)
    distance = math.dist((lx, ly), (sx, sy))
    distance_score = max(0.0, 1.0 - distance / (2.0 * scale))
    candidate_ids = set(label.get("candidate_structure_ids", []))
    horizontal_gap = max(0.0, sbox[0] - lbox[2], lbox[0] - sbox[2])
    vertical_gap = max(0.0, sbox[1] - lbox[3], lbox[1] - sbox[3])
    edge_gap = math.hypot(horizontal_gap, vertical_gap)
    # Figure-wide detection has no per-structure ROI hint.  The nearest
    # visible edge is therefore a generic directional cue (above/below/left/
    # right) and not an assumption that labels appear below structures.
    geometric_direction = max(0.0, 1.0 - edge_gap / max(scale, 1.0))
    direction_score = 1.0 if structure["structure_id"] in candidate_ids else geometric_direction
    # A non-overlapping label is normal; matching evaluates directional
    # proximity and the inferred row/column context, not a fixed "below" rule.
    dx, dy = abs(lx - sx), abs(ly - sy)
    alignment = max(0.0, 1.0 - min(dx, dy) / scale)
    layout = layout_objects.get(structure["structure_id"], {})
    row_bonus = 0.08 if layout.get("region_role") in {"TEMPLATE", "INSTANCE"} else 0.0
    baseline = layout.get("label_baseline")
    baseline_bonus = 0.0
    if isinstance(baseline, (int, float)):
        baseline_bonus = 0.06 * max(0.0, 1.0 - abs(ly - float(baseline)) / scale)
    return min(1.0, 0.45 * distance_score + 0.35 * direction_score + 0.20 * alignment + row_bonus + baseline_bonus)


def hungarian_min_cost(costs: list[list[float]]) -> list[int]:
    """Return a minimum-cost assignment for rows where columns >= rows."""

    if not costs:
        return []
    row_count, column_count = len(costs), len(costs[0])
    if column_count < row_count or any(len(row) != column_count for row in costs):
        raise ValueError("Hungarian assignment requires a rectangular matrix with columns >= rows.")
    u, v, p, way = [0.0] * (row_count + 1), [0.0] * (column_count + 1), [0] * (column_count + 1), [0] * (column_count + 1)
    for row in range(1, row_count + 1):
        p[0] = row
        column0, minv, used = 0, [float("inf")] * (column_count + 1), [False] * (column_count + 1)
        while True:
            used[column0] = True
            row0, delta, column1 = p[column0], float("inf"), 0
            for column in range(1, column_count + 1):
                if used[column]:
                    continue
                current = costs[row0 - 1][column - 1] - u[row0] - v[column]
                if current < minv[column]:
                    minv[column], way[column] = current, column0
                if minv[column] < delta:
                    delta, column1 = minv[column], column
            for column in range(column_count + 1):
                if used[column]:
                    u[p[column]] += delta
                    v[column] -= delta
                else:
                    minv[column] -= delta
            column0 = column1
            if p[column0] == 0:
                break
        while True:
            column1 = way[column0]
            p[column0] = p[column1]
            column0 = column1
            if column0 == 0:
                break
    assignment = [-1] * row_count
    for column in range(1, column_count + 1):
        if p[column]:
            assignment[p[column] - 1] = column - 1
    return assignment


def resolve_global_mapping(*, labels: list[dict[str, Any]], structures: list[dict[str, Any]], layout: dict[str, Any], min_score: float, min_margin: float, min_evidence_confidence: float = 0.0) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Assign labels globally; duplicate/ambiguous evidence remains unresolved."""

    mapping_labels = [item for item in labels if item.get("label_type") in {"COMPOUND_LABEL", "PRODUCT_LABEL", "REACTANT_LABEL", "INTERMEDIATE_LABEL"} and isinstance(item.get("normalized_text"), str)]
    layout_objects = {str(item["structure_object_id"]): item for item in layout.get("objects", []) if isinstance(item, dict) and isinstance(item.get("structure_object_id"), str)}

    def permitted(label: dict[str, Any], structure: dict[str, Any]) -> bool:
        owners = {str(value) for value in label.get("candidate_structure_ids", []) if isinstance(value, str)}
        return not owners or structure["structure_id"] in owners

    # A directional local ROI is evidence for its owning structure only.  It
    # still needs a recognized label token and the normal global uniqueness
    # checks, but it must never be reassigned to a neighbouring molecule.
    scores = [
        [
            matching_score(label=label, structure=structure, structures=structures, layout_objects=layout_objects)
            if permitted(label, structure)
            else 0.0
            for structure in structures
        ]
        for label in mapping_labels
    ]
    # One dedicated dummy per label gives every row an explicit, safe unmatched state.
    costs = [[1.0 - score for score in row] + [0.65 if dummy == index else 1.0 for dummy in range(len(mapping_labels))] for index, row in enumerate(scores)]
    assignments = hungarian_min_cost(costs) if mapping_labels else []
    duplicate_texts = {value for value, count in Counter(str(item["normalized_text"]) for item in mapping_labels).items() if count > 1}
    mappings: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for index, label in enumerate(mapping_labels):
        row_scores = scores[index]
        owner_ids = {str(value) for value in label.get("candidate_structure_ids", []) if isinstance(value, str)}
        ordered = sorted(
            ((position, score) for position, score in enumerate(row_scores) if not owner_ids or structures[position]["structure_id"] in owner_ids),
            key=lambda pair: (-pair[1], structures[pair[0]]["structure_id"]),
        )
        selected_index = assignments[index] if index < len(assignments) else -1
        selected = structures[selected_index] if 0 <= selected_index < len(structures) else None
        selected_score = row_scores[selected_index] if selected is not None else 0.0
        raw_margin = selected_score - ordered[1][1] if selected is not None and len(ordered) > 1 else None
        competing = [mapping_labels[other]["label_id"] for other, other_label in enumerate(mapping_labels) if other != index and other_label.get("normalized_text") == label.get("normalized_text")]
        conflict = label.get("evidence_status") == "LABEL_CONFLICT" or str(label.get("normalized_text")) in duplicate_texts
        low_confidence = float(label.get("confidence", 0.0)) < min_evidence_confidence
        unique = "DUPLICATE_LABEL" if competing else "AMBIGUOUS" if selected is None or selected_score < min_score or (raw_margin is not None and raw_margin < min_margin) or low_confidence else "UNIQUE"
        confirmed = selected is not None and unique == "UNIQUE" and not conflict
        status = "MAPPING_CONFIRMED" if confirmed else "MAPPING_CONFLICT" if conflict else "MAPPING_REVIEW_REQUIRED"
        structure_id = selected["structure_id"] if selected is not None else None
        candidates = [{"structure_id": structures[position]["structure_id"], "segment_id": structures[position].get("segment_id"), "figure_object_id": structures[position].get("figure_object_id"), "score": round(score, 6), "bbox": list(structures[position]["bbox"])} for position, score in ordered]
        if selected is None:
            # Preserve the best candidate only as a review hypothesis, never a binding.
            structure_id = None
        mapping = {
            "structure_object_id": str(structure_id or "unresolved-" + label["label_id"]), "label_id": label["label_id"], "compound_label": str(label["normalized_text"]),
            "reaction_role": "UNKNOWN", "matching_score": round(selected_score, 6), "competing_label_ids": competing,
            "uniqueness_status": unique, "mapping_status": status, "evidence_refs": list(label["evidence_refs"]),
            "binding_id": f"label-binding-{label['label_id']}", "figure_id": label["figure_id"], "label_observation_id": label["label_id"],
            "label_raw": label["raw_text"], "label_normalized": label["normalized_text"], "segment_id": selected.get("segment_id") if confirmed else None,
            "figure_object_id": selected.get("figure_object_id") if confirmed else None, "binding_candidates": candidates,
            # A global assignment may deliberately take a non-top local edge
            # to avoid assigning one label/ROI twice.  Preserve that as an
            # ambiguous mapping and keep the public non-negative margin
            # contract rather than serialising a misleading negative value.
            "binding_score": round(selected_score, 6), "score_margin": round(max(0.0, raw_margin), 6) if raw_margin is not None else None,
            "status": "GEOMETRY_CONFIRMED" if confirmed else "LABEL_CONFLICT" if conflict else "LABEL_UNRESOLVED",
        }
        if confirmed:
            mappings.append(mapping)
        else:
            mappings.append(mapping)
            unresolved.append({"label_id": label["label_id"], "figure_id": label["figure_id"], "status": mapping["status"], "reason": "DUPLICATE_LABEL_EVIDENCE" if conflict else "LOW_CONFIDENCE_TEXT_EVIDENCE" if low_confidence else "GLOBAL_MATCH_NOT_UNIQUE", "candidate_structure_ids": [candidate["structure_id"] for candidate in candidates]})
    return mappings, unresolved
