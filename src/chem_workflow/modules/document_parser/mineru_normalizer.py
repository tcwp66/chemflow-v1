"""Pure normalization of MinerU JSON files into the project document-layout contract.

The normalizer deliberately does not infer chemistry, create crops, or repair missing
coordinates.  It preserves raw bbox values and records all coordinate transforms.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from chem_workflow.io import atomic_write_json, load_json, sha256_file

NORMALIZER_VERSION = "mineru-layout-normalizer-1.2.0"


_DISPLAY_REFERENCE = re.compile(r"\b(?P<kind>scheme|fig(?:ure)?\.?)\s*(?P<number>\d+[A-Za-z]?)\b", re.IGNORECASE)


class ContentListAdapter:
    """Explicit field/type contract for one MinerU content-list family.

    The normalizer must never treat a future MinerU block type as ordinary text
    simply because it has a bbox.  Every accepted mapping is declared here;
    otherwise the raw block is retained in the unmapped sidecar for review.
    """

    adapter_id = "mineru-content-list-legacy"
    format_version = "MINERU_CONTENT_LIST_LEGACY"
    mineru_version: str | None = None
    known_fields = frozenset(
        {
            "type", "block_type", "category", "category_name",
            "bbox", "poly", "polygon", "layout_bbox", "box",
            "page_idx", "page_id", "page_no", "page_number",
            "text", "content", "table_body", "html", "latex", "equation", "lines",
            "img_path", "image_path", "image", "path",
            "score", "confidence", "id", "block_id", "index", "uuid", "uid",
            "ref_block_id", "related_block_id", "caption_for", "associated_id",
            "image_caption", "image_footnote",
        }
    )

    _text_types = frozenset(
        {
            "text", "paragraph", "title", "header", "footer", "aside_text",
            "list", "list_item", "equation", "inline_equation", "footnote",
        }
    )
    _figure_types = frozenset({"image", "figure", "fig", "scheme", "picture", "image_body"})
    _caption_types = frozenset({"caption", "image_caption", "table_caption", "table_footnote", "image_footnote"})
    _table_types = frozenset({"table", "table_body"})
    _primary_text_source_types = frozenset({"text", "paragraph"})
    _primary_image_source_types = frozenset({"image", "figure", "fig", "scheme", "picture"})

    @classmethod
    def normalized_block_type(cls, raw_type: str) -> str | None:
        value = raw_type.lower().replace("-", "_").replace(" ", "_")
        if value in cls._caption_types:
            return "CAPTION"
        if value in cls._table_types:
            return "TABLE"
        if value in cls._figure_types:
            return "FIGURE"
        if value in cls._text_types:
            return "TEXT"
        return None

    @classmethod
    def raw_primary_class(cls, raw_type: str) -> str | None:
        value = raw_type.lower().replace("-", "_").replace(" ", "_")
        if value in cls._primary_text_source_types:
            return "TEXT"
        if value in cls._primary_image_source_types:
            return "FIGURE"
        return None


class MinerU343ContentListAdapter(ContentListAdapter):
    """Adapter for the bounded MinerU 3.4.3 pipeline content-list contract.

    Version 3.4.3 emits top-level ``image`` rows together with image-caption
    metadata, while the caption geometry is normally represented in nested
    middle.json blocks.  Both surfaces are accepted only through explicit
    field aliases; unknown fields stay auditable in the unmapped sidecar.
    """

    adapter_id = "mineru-3.4.3-content-list-adapter"
    format_version = "MINERU_CONTENT_LIST_3_4_3"

    @classmethod
    def matches(cls, middle: Any) -> bool:
        return isinstance(middle, dict) and str(middle.get("_version_name") or "").strip().startswith("3.4.3")


def _mineru_version(middle: Any, parse_backend: dict[str, Any]) -> str | None:
    if isinstance(middle, dict):
        for key in ("_version_name", "mineru_version", "version"):
            value = middle.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    value = parse_backend.get("mineru_version")
    return value.strip() if isinstance(value, str) and value.strip() else None


def detect_content_list_adapter(middle: Any, parse_backend: dict[str, Any]) -> ContentListAdapter:
    """Select a declared content-list adapter from raw format metadata only."""

    if MinerU343ContentListAdapter.matches(middle):
        adapter = MinerU343ContentListAdapter()
        adapter.mineru_version = _mineru_version(middle, parse_backend)
        return adapter
    adapter = ContentListAdapter()
    adapter.mineru_version = _mineru_version(middle, parse_backend)
    return adapter


class MinerUOutputError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class MinerURawOutputs:
    content_list_path: Path | None
    middle_json_path: Path | None
    model_json_path: Path | None

    def records(
        self,
        *,
        format_version: str,
        mineru_version: str | None,
        parse_mode: str | None,
    ) -> list[dict[str, str | None]]:
        pairs = [
            ("CONTENT_LIST", self.content_list_path),
            ("MIDDLE_JSON", self.middle_json_path),
            ("MODEL_JSON", self.model_json_path),
        ]
        return [
            {
                "kind": kind,
                "path": str(path.resolve()),
                "sha256": sha256_file(path),
                "format_version": format_version,
                "mineru_version": mineru_version,
                "parse_mode": parse_mode,
            }
            for kind, path in pairs
            if path is not None
        ]


@dataclass(frozen=True)
class RenderedPage:
    page_number: int
    image_path: Path
    image_sha256: str
    width: int
    height: int


def discover_mineru_outputs(raw_root: Path) -> MinerURawOutputs:
    raw_root = raw_root.resolve()
    if not raw_root.exists():
        raise MinerUOutputError("MINERU_OUTPUT_NOT_FOUND", f"MinerU output path does not exist: {raw_root}")
    candidates = [raw_root] if raw_root.is_file() else sorted(raw_root.rglob("*.json"))

    def first_matching(predicate) -> Path | None:
        return next((path for path in candidates if predicate(path.name.lower())), None)

    content = first_matching(lambda name: "content_list" in name)
    middle = first_matching(lambda name: "middle" in name)
    model = first_matching(lambda name: name.endswith("_model.json") or name == "model.json")
    if content is None and middle is None:
        raise MinerUOutputError(
            "MINERU_OUTPUT_INVALID",
            "Expected a MinerU *_content_list.json or *_middle.json file.",
        )
    return MinerURawOutputs(content, middle, model)


def _as_float(value: Any) -> float | None:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def _bbox_from_value(value: Any) -> list[float] | None:
    if isinstance(value, dict):
        for key in ("bbox", "polygon", "poly", "points", "vertices"):
            bbox = _bbox_from_value(value.get(key))
            if bbox is not None:
                return bbox
        return None
    if not isinstance(value, (list, tuple)):
        return None
    numbers = [_as_float(item) for item in value]
    if any(item is None for item in numbers):
        return None
    numeric = [float(item) for item in numbers if item is not None]
    if len(numeric) == 4:
        x0, y0, x1, y1 = numeric
        return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
    if len(numeric) >= 8 and len(numeric) % 2 == 0:
        xs, ys = numeric[0::2], numeric[1::2]
        return [min(xs), min(ys), max(xs), max(ys)]
    return None


def extract_bbox(entry: dict[str, Any]) -> list[float] | None:
    for key in ("bbox", "polygon", "poly", "layout_bbox", "box"):
        bbox = _bbox_from_value(entry.get(key))
        if bbox is not None:
            return bbox
    return None


def _entry_page_index(entry: dict[str, Any]) -> int | None:
    for key in ("page_idx", "page_id", "page_no", "page_number"):
        value = entry.get(key)
        if isinstance(value, int) and value >= 0:
            return value if key != "page_number" else value - 1
    return None


def _string_payload(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def extract_content(entry: dict[str, Any]) -> str | None:
    for key in ("text", "table_body", "html", "latex", "equation"):
        payload = _string_payload(entry.get(key))
        if payload is not None:
            return payload
    content_value = entry.get("content")
    if isinstance(content_value, dict):
        for key in ("text", "content", "value"):
            payload = _string_payload(content_value.get(key))
            if payload is not None:
                return payload
    else:
        payload = _string_payload(content_value)
        if payload is not None:
            return payload
    lines = entry.get("lines")
    if isinstance(lines, list):
        parts: list[str] = []
        for line in lines:
            if not isinstance(line, dict):
                continue
            spans = line.get("spans")
            if isinstance(spans, list):
                for span in spans:
                    if isinstance(span, dict):
                        content = extract_content(span)
                        if content:
                            parts.append(content)
        if parts:
            return "\n".join(parts)
    return None


def _image_path(entry: dict[str, Any], raw_root: Path, raw_file: Path | None) -> str | None:
    """Resolve a MinerU image reference without guessing a different asset.

    MinerU writes paths such as ``images/<hash>.jpg`` relative to the
    ``*_content_list.json`` file (commonly ``paper/auto``), not necessarily
    relative to the invocation output root.  Resolving only against
    ``raw_root`` silently creates a non-existent path and causes downstream
    modules to crop an imprecise page bbox instead of using MinerU's extracted
    figure asset.
    """

    candidates: list[str] = []
    for key in ("img_path", "image_path", "image", "path"):
        candidate = entry.get(key)
        if isinstance(candidate, str) and candidate:
            candidates.append(candidate)
        elif isinstance(candidate, dict):
            for nested_key in ("path", "image_path", "img_path"):
                nested = candidate.get(nested_key)
                if isinstance(nested, str) and nested:
                    candidates.append(nested)
    content = entry.get("content")
    if isinstance(content, dict):
        for nested_key in ("image_path", "img_path", "path"):
            candidate = content.get(nested_key)
            if isinstance(candidate, str) and candidate:
                candidates.append(candidate)
        image_source = content.get("image_source")
        if isinstance(image_source, dict):
            for nested_key in ("path", "image_path", "img_path"):
                candidate = image_source.get(nested_key)
                if isinstance(candidate, str) and candidate:
                    candidates.append(candidate)

    for candidate in candidates:
        path = Path(candidate)
        if path.is_absolute():
            return str(path.resolve())
        search_roots = [raw_file.parent] if raw_file is not None else []
        search_roots.append(raw_root)
        resolved = [(root / path).resolve() for root in search_roots]
        existing = next((item for item in resolved if item.is_file()), None)
        # Retain the content-list-relative path when the asset is absent so a
        # later stage can report that exact missing MinerU asset explicitly.
        return str(existing or resolved[0])
    return None


def _raw_type(entry: dict[str, Any]) -> str:
    for key in ("type", "block_type", "category", "category_name"):
        value = entry.get(key)
        if value is not None:
            return str(value)
    return "unknown"


def normalize_block_type(raw_type: str, adapter: ContentListAdapter) -> str | None:
    return adapter.normalized_block_type(raw_type)


def _raw_block_id(entry: dict[str, Any]) -> str | int | None:
    """Preserve a producer block identifier without inventing one when absent."""

    for key in ("block_id", "id", "index", "uuid", "uid"):
        value = entry.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return value
    return None


def _confidence(entry: dict[str, Any]) -> float | None:
    for key in ("score", "confidence"):
        value = _as_float(entry.get(key))
        if value is not None:
            return value
    return None


def _middle_pages(value: Any) -> dict[int, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    pages = value.get("pdf_info") or value.get("pages") or []
    result: dict[int, dict[str, Any]] = {}
    if isinstance(pages, list):
        for position, page in enumerate(pages):
            if isinstance(page, dict):
                result[_entry_page_index(page) if _entry_page_index(page) is not None else position] = page
    return result


def _model_pages(value: Any) -> dict[int, dict[str, Any]]:
    pages = value if isinstance(value, list) else value.get("pages", []) if isinstance(value, dict) else []
    result: dict[int, dict[str, Any]] = {}
    if isinstance(pages, list):
        for position, page in enumerate(pages):
            if isinstance(page, dict):
                result[_entry_page_index(page) if _entry_page_index(page) is not None else position] = page
    return result


def _selected_raw_page_indices(selected: tuple[int, ...], available_page_indices: set[int]) -> tuple[dict[int, int], str]:
    """Resolve MinerU page indexes without mistaking a selected-page run for page 1.

    New MinerU emits zero-based indexes relative to the submitted page range when
    invoked with ``-s``/``-e``.  A one-page extraction of source page 4 therefore
    legitimately contains only ``page_idx == 0``.  Full-document and precomputed
    outputs retain the source-PDF indexes, which take precedence whenever present.
    """

    source_indices = {page_number: page_number - 1 for page_number in selected}
    if set(source_indices.values()).issubset(available_page_indices):
        return source_indices, "SOURCE_PDF_ZERO_BASED"

    relative_indices = set(range(len(selected)))
    if relative_indices.issubset(available_page_indices):
        return {page_number: position for position, page_number in enumerate(selected)}, "SELECTED_RANGE_ZERO_BASED"

    missing = sorted(set(source_indices.values()) - available_page_indices)
    raise MinerUOutputError(
        "MINERU_SELECTED_PAGE_MISSING",
        f"Selected source pages {list(selected)} cannot be mapped to MinerU page indexes; "
        f"missing source indexes {missing}, available indexes {sorted(available_page_indices)}.",
    )


def _page_size(page: dict[str, Any] | None) -> tuple[float, float] | None:
    if not isinstance(page, dict):
        return None
    candidates: list[Any] = [page.get("page_size"), page.get("size")]
    page_info = page.get("page_info")
    if isinstance(page_info, dict):
        candidates.extend([page_info.get("page_size"), page_info.get("size")])
    for candidate in candidates:
        if isinstance(candidate, (list, tuple)) and len(candidate) >= 2:
            width, height = _as_float(candidate[0]), _as_float(candidate[1])
            if width and height and width > 0 and height > 0:
                return width, height
    for source in (page, page_info if isinstance(page_info, dict) else {}):
        width, height = _as_float(source.get("width")), _as_float(source.get("height"))
        if width and height and width > 0 and height > 0:
            return width, height
    return None


def _stable_block_id(
    document_id: str,
    page_number: int,
    source_type: str,
    raw_index: int,
    raw_type: str,
    raw_bbox: list[float],
    content: str | None,
) -> str:
    material = {
        "document_id": document_id,
        "page_number": page_number,
        "source_type": source_type,
        "raw_index": raw_index,
        "raw_type": raw_type,
        "raw_bbox": [round(value, 6) for value in raw_bbox],
        "content_hash": hashlib.sha256((content or "").encode("utf-8")).hexdigest(),
    }
    digest = hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return f"blk-{digest[:16]}"


def _infer_raw_coordinate_space(
    entries: Iterable[dict[str, Any]],
    page_size: tuple[float, float] | None,
) -> str:
    """Identify known MinerU bbox spaces without guessing away raw coordinates.

    Current MinerU pipeline content lists may use a 1000 x 1000 page canvas even
    when ``middle.json`` reports the true PDF points (for example 595 x 790).
    That canvas must be scaled independently on x/y before overlay or downstream
    spatial use.  The raw values remain available in ``raw_bbox``.
    """

    entry_list = list(entries)
    coordinates = [value for entry in entry_list for value in (extract_bbox(entry) or [])]
    if not coordinates:
        return "UNKNOWN"
    if min(coordinates) >= 0 and max(coordinates) <= 1.000001:
        return "NORMALIZED_0_1"
    if page_size is not None:
        page_width, page_height = page_size
        max_x = max(
            (extract_bbox(entry) or [0.0, 0.0, 0.0, 0.0])[2]
            for entry in entry_list
        )
        max_y = max(
            (extract_bbox(entry) or [0.0, 0.0, 0.0, 0.0])[3]
            for entry in entry_list
        )
        if (
            max(coordinates) <= 1001.0
            and (max_x > page_width * 1.10 or max_y > page_height * 1.10)
        ):
            return "MINERU_CONTENT_LIST_CANVAS_1000"
    return "MINERU_PAGE"


def _candidate_middle_entries(page: dict[str, Any], adapter: ContentListAdapter) -> list[dict[str, Any]]:
    """Collect only spatial figure/table/caption objects from MinerU middle JSON.

    In current MinerU pipeline output, captions can be nested beneath a paragraph
    block's ``blocks`` list rather than exposed as a top-level `images` field.
    We retain those caption bboxes instead of manufacturing geometry from the
    content-list's caption strings.
    """

    candidates: list[dict[str, Any]] = []
    visited: set[tuple[str, tuple[float, float, float, float], str | None]] = set()

    def append_if_spatial(value: dict[str, Any]) -> None:
        raw_type = _raw_type(value)
        block_type = normalize_block_type(raw_type, adapter)
        bbox = extract_bbox(value)
        if block_type not in {"FIGURE", "TABLE", "CAPTION"} or bbox is None:
            return
        content = extract_content(value)
        key = (raw_type, tuple(round(number, 3) for number in bbox), content)
        if key in visited:
            return
        visited.add(key)
        candidates.append(dict(value))

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            append_if_spatial(value)
            nested = value.get("blocks")
            if isinstance(nested, list):
                for item in nested:
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    for key, default_type in (("images", "image"), ("tables", "table")):
        values = page.get(key, [])
        if isinstance(values, list):
            for item in values:
                if isinstance(item, dict):
                    clone = dict(item)
                    clone.setdefault("type", default_type)
                    append_if_spatial(clone)
    visit(page.get("preproc_blocks", []))
    visit(page.get("para_blocks", []))
    return candidates


def _unmapped_record(
    *,
    source_type: str,
    raw_file: Path | None,
    raw_index: int,
    raw_page_index: int,
    entry: dict[str, Any],
    reason: str,
    unrecognized_fields: list[str] | None = None,
) -> dict[str, Any]:
    raw_type = _raw_type(entry)
    return {
        "source_type": source_type,
        "source_locator": {
            "raw_file": str(raw_file.resolve()) if raw_file else None,
            "entry_index": raw_index,
            "raw_page_index": raw_page_index,
            "raw_type": raw_type,
            "raw_block_id": _raw_block_id(entry),
        },
        "raw_type": raw_type,
        "content": extract_content(entry),
        "image_path": _image_path(entry, raw_file.parent if raw_file is not None else Path("."), raw_file),
        "reason": reason,
        "unrecognized_fields": unrecognized_fields or [],
    }


def _write_unmapped_sidecar(
    *,
    destination: Path,
    document_id: str,
    adapter: ContentListAdapter,
    raw_outputs: MinerURawOutputs,
    parse_mode: str | None,
    unmapped_blocks: list[dict[str, Any]],
) -> str:
    """Persist every unmapped source record outside the normalized schema.

    This is an audit sidecar, never a fallback input for chemistry stages.
    It allows a future compatibility update to replay exactly the blocks that
    the current frozen adapter refused to interpret.
    """

    payload = {
        "sidecar_version": "normalizer-unmapped-blocks-1.0.0",
        "normalizer_version": NORMALIZER_VERSION,
        "document_id": document_id,
        "content_list_adapter": adapter.adapter_id,
        "content_list_format": adapter.format_version,
        "mineru_version": adapter.mineru_version,
        "parse_mode": parse_mode,
        "raw_content_list": {
            "path": str(raw_outputs.content_list_path.resolve()) if raw_outputs.content_list_path else None,
            "sha256": sha256_file(raw_outputs.content_list_path) if raw_outputs.content_list_path else None,
        },
        "unmapped_blocks": unmapped_blocks,
    }
    atomic_write_json(destination, payload)
    return sha256_file(destination)


def _caption_association(caption: dict[str, Any], candidates: list[dict[str, Any]]) -> tuple[list[str], str, str]:
    if not candidates:
        return [], "UNASSOCIATED", "UNMATCHED"
    explicit = caption.get("_raw_reference")
    if isinstance(explicit, str):
        matched = [item["block_id"] for item in candidates if item["block_id"] == explicit]
        if matched:
            return matched, "RAW_REFERENCE", "MATCHED"

    # A caption directly below a figure with substantial horizontal overlap is
    # stronger evidence than global reading order.  In two-column papers, every
    # caption may appear after both figures in the flattened content list; choosing
    # the last preceding item would then bind the left caption to the right figure.
    caption_left, caption_top, caption_right, _ = caption["bbox"]
    caption_width = max(caption_right - caption_left, 1.0)
    spatial_below: list[tuple[float, float, float, str, dict[str, Any]]] = []
    for candidate in candidates:
        candidate_left, _, candidate_right, candidate_bottom = candidate["bbox"]
        horizontal_overlap = max(0.0, min(caption_right, candidate_right) - max(caption_left, candidate_left))
        overlap_fraction = horizontal_overlap / caption_width
        vertical_gap = caption_top - candidate_bottom
        candidate_height = max(candidate["bbox"][3] - candidate["bbox"][1], 1.0)
        direct_gap_limit = max(36.0, candidate_height * 0.10)
        if overlap_fraction >= 0.50 and 0.0 <= vertical_gap <= direct_gap_limit:
            caption_center = (caption_left + caption_right) / 2.0
            candidate_center = (candidate_left + candidate_right) / 2.0
            spatial_below.append((-overlap_fraction, vertical_gap, abs(caption_center - candidate_center), candidate["block_id"], candidate))
    if spatial_below:
        winner = min(spatial_below)[-1]
        return [winner["block_id"]], "SPATIAL_NEAREST", "MATCHED"

    preceding = [item for item in candidates if item["reading_order_index"] < caption["reading_order_index"]]
    if preceding:
        winner = max(preceding, key=lambda item: (item["reading_order_index"], item["block_id"]))
        return [winner["block_id"]], "READING_ORDER_PRECEDING", "MATCHED"
    cx = (caption["bbox"][0] + caption["bbox"][2]) / 2
    cy = (caption["bbox"][1] + caption["bbox"][3]) / 2

    def distance(candidate: dict[str, Any]) -> tuple[float, str]:
        bx = (candidate["bbox"][0] + candidate["bbox"][2]) / 2
        by = (candidate["bbox"][1] + candidate["bbox"][3]) / 2
        return ((cx - bx) ** 2 + (cy - by) ** 2, candidate["block_id"])

    winner = min(candidates, key=distance)
    return [winner["block_id"]], "SPATIAL_NEAREST", "MATCHED"


def _caption_display_references(caption: dict[str, Any]) -> set[str]:
    """Return printed Scheme/Figure references without inventing a display ID."""

    content = caption.get("content")
    if not isinstance(content, str):
        return set()
    return {
        f"{match.group('kind').casefold().rstrip('.')} {match.group('number').casefold()}"
        for match in _DISPLAY_REFERENCE.finditer(content)
    }


def _scheme_group_association(
    *,
    caption: dict[str, Any],
    candidates: list[dict[str, Any]],
    associated_ids: list[str],
    association_method: str,
) -> tuple[list[str], str]:
    """Extend one spatially matched figure to its immediately stacked Scheme group.

    MinerU may emit a single printed Scheme as several vertically stacked image
    blocks while retaining only one caption.  This helper is deliberately
    conservative: a group is allowed only for a caption with exactly one
    printed display reference, anchored by the existing spatial/read-order
    association, and extended upward through a same-column adjacency chain.
    It records the *observed* block IDs; it does not infer reaction members.
    """

    if association_method not in {"SPATIAL_NEAREST", "READING_ORDER_PRECEDING"} or len(associated_ids) != 1:
        return associated_ids, association_method
    if len(_caption_display_references(caption)) != 1:
        return associated_ids, association_method
    by_id = {str(item.get("block_id")): item for item in candidates if isinstance(item.get("block_id"), str)}
    anchor = by_id.get(associated_ids[0])
    if anchor is None or anchor.get("block_type") != "FIGURE":
        return associated_ids, association_method

    grouped = [anchor]
    used = {str(anchor["block_id"])}
    while True:
        links: list[tuple[float, float, str, dict[str, Any]]] = []
        for candidate in candidates:
            candidate_id = candidate.get("block_id")
            if not isinstance(candidate_id, str) or candidate_id in used or candidate.get("block_type") != "FIGURE":
                continue
            left, _top, right, bottom = candidate["bbox"]
            candidate_width = max(right - left, 1.0)
            candidate_height = max(candidate["bbox"][3] - candidate["bbox"][1], 1.0)
            for lower in grouped:
                lower_left, lower_top, lower_right, _lower_bottom = lower["bbox"]
                lower_width = max(lower_right - lower_left, 1.0)
                lower_height = max(lower["bbox"][3] - lower["bbox"][1], 1.0)
                horizontal_overlap = max(0.0, min(right, lower_right) - max(left, lower_left))
                same_column_fraction = horizontal_overlap / min(candidate_width, lower_width)
                vertical_gap = lower_top - bottom
                gap_limit = max(36.0, 0.50 * max(candidate_height, lower_height))
                if same_column_fraction >= 0.70 and 0.0 <= vertical_gap <= gap_limit:
                    links.append((vertical_gap, -same_column_fraction, candidate_id, candidate))
        if not links:
            break
        _gap, _overlap, candidate_id, winner = min(links)
        grouped.append(winner)
        used.add(candidate_id)
    if len(grouped) == 1:
        return associated_ids, association_method
    return [str(item["block_id"]) for item in sorted(grouped, key=lambda item: (item["bbox"][1], item["bbox"][0], item["reading_order_index"]))], "SCHEME_GROUP_SPATIAL"


def normalize_mineru_outputs(
    *,
    pdf_path: Path,
    source_sha256: str,
    raw_outputs: MinerURawOutputs,
    raw_root: Path,
    page_numbers: tuple[int, ...],
    rendered_pages: dict[int, RenderedPage],
    layout_json_path: Path,
    parse_backend: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    content_list = load_json(raw_outputs.content_list_path) if raw_outputs.content_list_path else []
    if isinstance(content_list, dict):
        content_list = content_list.get("content_list") or content_list.get("contents") or []
    if not isinstance(content_list, list):
        raise MinerUOutputError("MINERU_CONTENT_LIST_INVALID", "MinerU content list must be a JSON array.")
    middle = load_json(raw_outputs.middle_json_path) if raw_outputs.middle_json_path else {}
    model = load_json(raw_outputs.model_json_path) if raw_outputs.model_json_path else {}
    adapter = detect_content_list_adapter(middle, parse_backend)
    parse_mode = parse_backend.get("method")
    if not isinstance(parse_mode, str) or not parse_mode:
        parse_mode = None
    middle_pages, model_pages = _middle_pages(middle), _model_pages(model)

    content_by_page: dict[int, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for index, entry in enumerate(content_list):
        if not isinstance(entry, dict):
            continue
        page_index = _entry_page_index(entry)
        if page_index is not None:
            content_by_page[page_index].append((index, entry))

    available_page_indices = set(content_by_page) | set(middle_pages) | set(model_pages)
    if not available_page_indices:
        raise MinerUOutputError("MINERU_OUTPUT_EMPTY", "MinerU outputs contain no page-indexed records.")
    selected = tuple(sorted(set(page_numbers)))
    if not selected:
        raise MinerUOutputError("PAGE_SELECTION_REQUIRED", "A bounded page selection is required for this adapter run.")
    selected_raw_page_indices, page_index_strategy = _selected_raw_page_indices(selected, available_page_indices)
    parse_backend = {
        **parse_backend,
        "raw_page_index_mapping": [
            {
                "source_page_number": page_number,
                "raw_page_index": selected_raw_page_indices[page_number],
                "strategy": page_index_strategy,
            }
            for page_number in selected
        ],
    }

    issues: list[dict[str, Any]] = []
    document_id = f"doc-{source_sha256[:16]}"
    pages: list[dict[str, Any]] = []
    unmapped_blocks: list[dict[str, Any]] = []
    raw_valid_counts = {"text": 0, "image": 0}
    for page_number in selected:
        raw_page_index = selected_raw_page_indices[page_number]
        rendered = rendered_pages.get(page_number)
        if rendered is None:
            raise MinerUOutputError("PAGE_RENDER_MISSING", f"Selected page {page_number} was not rendered.")
        source_entries = [entry for _, entry in content_by_page.get(raw_page_index, [])]
        fallback_entries = _candidate_middle_entries(middle_pages.get(raw_page_index, {}), adapter)
        raw_page_size = _page_size(middle_pages.get(raw_page_index)) or _page_size(model_pages.get(raw_page_index))
        if raw_page_size is None:
            raw_page_size = (float(rendered.width), float(rendered.height))
            issues.append(
                {
                    "code": "MINERU_PAGE_SIZE_MISSING",
                    "message": f"Page {page_number} has no MinerU page size; rendered pixels were used as canonical units.",
                    "severity": "WARNING",
                    "details": {"page_number": page_number},
                }
            )
        page_width, page_height = raw_page_size
        raw_space = _infer_raw_coordinate_space(source_entries or fallback_entries, raw_page_size)
        if raw_space == "NORMALIZED_0_1":
            raw_to_canonical = (page_width, page_height)
        elif raw_space == "MINERU_CONTENT_LIST_CANVAS_1000":
            raw_to_canonical = (page_width / 1000.0, page_height / 1000.0)
        else:
            raw_to_canonical = (1.0, 1.0)
        if raw_space == "UNKNOWN":
            issues.append(
                {
                    "code": "MINERU_BBOX_COORDINATE_SPACE_UNKNOWN",
                    "message": f"Page {page_number} has no locatable MinerU bbox; no block coordinates were normalized.",
                    "severity": "WARNING",
                    "details": {"page_number": page_number},
                }
            )

        seen: list[tuple[str, list[float]]] = []
        located: list[dict[str, Any]] = []
        unlocated: list[dict[str, Any]] = []

        def add_entry(entry: dict[str, Any], raw_index: int, source_type: str, raw_file: Path | None, reading_index: int) -> None:
            raw_bbox = extract_bbox(entry)
            raw_type = _raw_type(entry)
            content = extract_content(entry)
            image_path = _image_path(entry, raw_root, raw_file)
            locator = {
                "raw_file": str(raw_file.resolve()) if raw_file else None,
                "entry_index": raw_index,
                "raw_page_index": raw_page_index,
                "raw_type": raw_type,
                "raw_block_id": _raw_block_id(entry),
            }
            if source_type == "MINERU_CONTENT_LIST":
                unknown_fields = sorted(str(key) for key in entry if key not in adapter.known_fields)
                if unknown_fields:
                    unmapped_blocks.append(
                        _unmapped_record(
                            source_type=source_type,
                            raw_file=raw_file,
                            raw_index=raw_index,
                            raw_page_index=raw_page_index,
                            entry=entry,
                            reason="UNRECOGNIZED_BLOCK_FIELDS",
                            unrecognized_fields=unknown_fields,
                        )
                    )
                    issues.append(
                        {
                            "code": "MINERU_BLOCK_FIELDS_UNMAPPED",
                            "message": "MinerU content-list block contains unrecognized fields and was recorded in the unmapped sidecar.",
                            "severity": "WARNING",
                            "details": {"page_number": page_number, "entry_index": raw_index, "fields": unknown_fields},
                        }
                    )
            raw_primary_class = adapter.raw_primary_class(raw_type)
            if source_type == "MINERU_CONTENT_LIST" and raw_bbox is not None:
                if raw_primary_class == "TEXT":
                    raw_valid_counts["text"] += 1
                elif raw_primary_class == "FIGURE":
                    raw_valid_counts["image"] += 1
            block_type = normalize_block_type(raw_type, adapter)
            if block_type is None:
                unmapped_blocks.append(
                    _unmapped_record(
                        source_type=source_type,
                        raw_file=raw_file,
                        raw_index=raw_index,
                        raw_page_index=raw_page_index,
                        entry=entry,
                        reason="UNRECOGNIZED_BLOCK_TYPE",
                    )
                )
                issues.append(
                    {
                        "code": "MINERU_BLOCK_TYPE_UNMAPPED",
                        "message": f"MinerU block type {raw_type!r} is not accepted by {adapter.adapter_id}.",
                        "severity": "WARNING",
                        "details": {"page_number": page_number, "entry_index": raw_index, "raw_type": raw_type},
                    }
                )
                return
            if raw_bbox is None:
                unlocated.append(
                    {
                        "source_type": source_type,
                        "source_locator": locator,
                        "raw_type": raw_type,
                        "content": content,
                        "image_path": image_path,
                        "reason": "MINERU_BLOCK_BBOX_MISSING",
                    }
                )
                issues.append(
                    {
                        "code": "MINERU_BLOCK_BBOX_MISSING",
                        "message": f"Retained unlocated MinerU block on page {page_number}.",
                        "severity": "WARNING",
                        "details": {"page_number": page_number, "entry_index": raw_index, "raw_type": raw_type},
                    }
                )
                return
            entry_raw_space = raw_space if source_type == "MINERU_CONTENT_LIST" else "MINERU_PAGE"
            entry_scale = raw_to_canonical if entry_raw_space == raw_space else (1.0, 1.0)
            canonical_bbox = [
                raw_bbox[0] * entry_scale[0],
                raw_bbox[1] * entry_scale[1],
                raw_bbox[2] * entry_scale[0],
                raw_bbox[3] * entry_scale[1],
            ]
            # MinerU's content-list 1000 canvas and middle JSON PDF-point boxes
            # can differ by sub-point rounding.  Treat same-type boxes within one
            # PDF point on every edge as the same retained source object.
            if any(
                known_type == block_type
                and all(abs(left - right) <= 1.0 for left, right in zip(known_bbox, canonical_bbox))
                for known_type, known_bbox in seen
            ):
                return
            seen.append((block_type, canonical_bbox))
            block = {
                "block_id": _stable_block_id(document_id, page_number, source_type, raw_index, raw_type, raw_bbox, content),
                "block_type": block_type,
                "page_number": page_number,
                "bbox": canonical_bbox,
                "raw_bbox": raw_bbox,
                "raw_coordinate_space": entry_raw_space,
                "reading_order_index": reading_index,
                "confidence": _confidence(entry),
                "source_type": source_type,
                "source_locator": locator,
                "content": content,
                "image_path": image_path,
                "payload_status": "PRESENT" if content is not None or image_path is not None else "MISSING",
                "raw_type": raw_type,
            }
            if block["payload_status"] == "MISSING":
                issues.append(
                    {
                        "code": "MINERU_BLOCK_PAYLOAD_MISSING",
                        "message": f"MinerU block {block['block_id']} has neither text/content nor image path.",
                        "severity": "WARNING",
                        "details": {"page_number": page_number, "block_id": block["block_id"]},
                    }
                )
            if block_type == "FIGURE" and image_path is not None and not Path(image_path).is_file():
                issues.append(
                    {
                        "code": "MINERU_FIGURE_IMAGE_ASSET_MISSING",
                        "message": f"MinerU declared a figure asset that is not present: {image_path}",
                        "severity": "WARNING",
                        "details": {"page_number": page_number, "block_id": block["block_id"], "image_path": image_path},
                    }
                )
            if block_type == "CAPTION":
                for reference_key in ("ref_block_id", "related_block_id", "caption_for", "associated_id"):
                    reference = entry.get(reference_key)
                    if isinstance(reference, str):
                        block["_raw_reference"] = reference
                        break
            located.append(block)

        for reading_index, (raw_index, entry) in enumerate(content_by_page.get(raw_page_index, [])):
            add_entry(entry, raw_index, "MINERU_CONTENT_LIST", raw_outputs.content_list_path, reading_index)
        next_index = len(content_by_page.get(raw_page_index, []))
        for offset, entry in enumerate(sorted(fallback_entries, key=lambda item: ((extract_bbox(item) or [0, 0])[1], (extract_bbox(item) or [0])[0], _raw_type(item)))):
            add_entry(entry, offset, "MINERU_MIDDLE_JSON", raw_outputs.middle_json_path, next_index + offset)

        for caption in [item for item in located if item["block_type"] == "CAPTION"]:
            targets = [item for item in located if item["block_type"] in {"FIGURE", "TABLE"}]
            associated_ids, method, status = _caption_association(caption, targets)
            if status == "MATCHED":
                associated_ids, method = _scheme_group_association(
                    caption=caption,
                    candidates=targets,
                    associated_ids=associated_ids,
                    association_method=method,
                )
            caption["associated_block_ids"] = associated_ids
            caption["association_method"] = method
            caption["association_status"] = status
            caption.pop("_raw_reference", None)
            if status != "MATCHED":
                issues.append(
                    {
                        "code": "MINERU_CAPTION_UNASSOCIATED",
                        "message": f"Caption {caption['block_id']} could not be associated with a figure or table.",
                        "severity": "WARNING",
                        "details": {"page_number": page_number, "caption_id": caption["block_id"]},
                    }
                )

        located.sort(key=lambda item: (item["reading_order_index"], item["block_id"]))
        pages.append(
            {
                "page_number": page_number,
                "raw_page_index": raw_page_index,
                "width": page_width,
                "height": page_height,
                "rendered_image_path": str(rendered.image_path.resolve()),
                "rendered_image_sha256": rendered.image_sha256,
                "rendered_width": rendered.width,
                "rendered_height": rendered.height,
                "visualization_path": None,
                "coordinate_system": {
                    "canonical_units": "MINERU_PAGE",
                    "origin": "TOP_LEFT",
                    "raw_coordinate_space": raw_space,
                    "raw_to_canonical": {"scale_x": raw_to_canonical[0], "scale_y": raw_to_canonical[1]},
                    "canonical_to_rendered": {
                        "scale_x": rendered.width / page_width,
                        "scale_y": rendered.height / page_height,
                    },
                },
                "text_blocks": [item for item in located if item["block_type"] == "TEXT"],
                "figure_blocks": [item for item in located if item["block_type"] == "FIGURE"],
                "table_blocks": [item for item in located if item["block_type"] == "TABLE"],
                "captions": [item for item in located if item["block_type"] == "CAPTION"],
                "unlocated_blocks": unlocated,
                "reading_order": [item["block_id"] for item in located],
            }
        )
        if not located and not unlocated:
            issues.append(
                {
                    "code": "MINERU_PAGE_EMPTY",
                    "message": f"MinerU returned no blocks for selected page {page_number}.",
                    "severity": "WARNING",
                    "details": {"page_number": page_number},
                }
            )

    normalized_counts = {
        "text": sum(len(page["text_blocks"]) for page in pages),
        "image": sum(len(page["figure_blocks"]) for page in pages),
        "table": sum(len(page["table_blocks"]) for page in pages),
        "caption": sum(len(page["captions"]) for page in pages),
    }
    if (raw_valid_counts["text"] > 0 and normalized_counts["text"] == 0) or (
        raw_valid_counts["image"] > 0 and normalized_counts["image"] == 0
    ):
        issues.append(
            {
                "code": "NORMALIZER_COMPATIBILITY_FAILURE",
                "message": "Recognized raw MinerU text/image blocks were present but normalized output lost an entire required block class.",
                "severity": "ERROR",
                "details": {"raw_valid_counts": raw_valid_counts, "normalized_counts": normalized_counts, "adapter": adapter.adapter_id},
            }
        )

    unmapped_path = layout_json_path.parent / "normalizer_unmapped_blocks.json"
    unmapped_sha256 = _write_unmapped_sidecar(
        destination=unmapped_path,
        document_id=document_id,
        adapter=adapter,
        raw_outputs=raw_outputs,
        parse_mode=parse_mode,
        unmapped_blocks=unmapped_blocks,
    )

    return (
        {
            "document_id": document_id,
            "source_file": str(pdf_path.resolve()),
            "source_sha256": source_sha256,
            "source_size_bytes": pdf_path.stat().st_size,
            "raw_mineru_outputs": raw_outputs.records(
                format_version=adapter.format_version,
                mineru_version=adapter.mineru_version,
                parse_mode=parse_mode,
            ),
            "page_selection": list(selected),
            "normalizer_version": NORMALIZER_VERSION,
            "layout_json_path": str(layout_json_path.resolve()),
            "normalizer_unmapped_blocks_path": str(unmapped_path.resolve()),
            "normalizer_unmapped_blocks_sha256": unmapped_sha256,
            "normalization": {
                "content_list_adapter": adapter.adapter_id,
                "content_list_format": adapter.format_version,
                "mineru_version": adapter.mineru_version,
                "parse_mode": parse_mode,
                "raw_valid_counts": raw_valid_counts,
                "normalized_counts": normalized_counts,
                "unmapped_block_count": len(unmapped_blocks),
            },
            "pages": pages,
            "parse_backend": {
                **parse_backend,
                "mineru_version": adapter.mineru_version,
                "content_list_adapter": adapter.adapter_id,
                "content_list_format": adapter.format_version,
            },
        },
        issues,
    )
