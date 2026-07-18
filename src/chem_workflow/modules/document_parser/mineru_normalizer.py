"""Pure normalization of MinerU JSON files into the project document-layout contract.

The normalizer deliberately does not infer chemistry, create crops, or repair missing
coordinates.  It preserves raw bbox values and records all coordinate transforms.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from chem_workflow.io import load_json, sha256_file

NORMALIZER_VERSION = "mineru-layout-normalizer-1.0.1"


class MinerUOutputError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class MinerURawOutputs:
    content_list_path: Path | None
    middle_json_path: Path | None
    model_json_path: Path | None

    def records(self) -> list[dict[str, str]]:
        pairs = [
            ("CONTENT_LIST", self.content_list_path),
            ("MIDDLE_JSON", self.middle_json_path),
            ("MODEL_JSON", self.model_json_path),
        ]
        return [
            {"kind": kind, "path": str(path.resolve()), "sha256": sha256_file(path)}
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
    for key in ("bbox", "poly", "layout_bbox", "box"):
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
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return str(value)


def extract_content(entry: dict[str, Any]) -> str | None:
    for key in ("text", "content", "table_body", "html", "latex", "equation"):
        payload = _string_payload(entry.get(key))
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
    content = entry.get("content")
    if isinstance(content, dict):
        image_source = content.get("image_source")
        if isinstance(image_source, dict):
            candidate = image_source.get("path")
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


def normalize_block_type(raw_type: str) -> str:
    value = raw_type.lower().replace("-", "_").replace(" ", "_")
    # MinerU exposes table/image footnotes as spatial sibling blocks.  Generic
    # document footnotes (e.g. author affiliations) remain ordinary text.
    if "caption" in value or value in {"table_footnote", "image_footnote"}:
        return "CAPTION"
    if "table" in value:
        return "TABLE"
    if any(token in value for token in ("image", "figure", "fig", "scheme", "picture")):
        return "FIGURE"
    return "TEXT"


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


def _candidate_middle_entries(page: dict[str, Any]) -> list[dict[str, Any]]:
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
        block_type = normalize_block_type(raw_type)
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


def _caption_association(caption: dict[str, Any], candidates: list[dict[str, Any]]) -> tuple[list[str], str, str]:
    if not candidates:
        return [], "UNASSOCIATED", "UNMATCHED"
    explicit = caption.get("_raw_reference")
    if isinstance(explicit, str):
        matched = [item["block_id"] for item in candidates if item["block_id"] == explicit]
        if matched:
            return matched, "RAW_REFERENCE", "MATCHED"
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

    issues: list[dict[str, Any]] = []
    document_id = f"doc-{source_sha256[:16]}"
    pages: list[dict[str, Any]] = []
    for page_number in selected:
        page_index = page_number - 1
        if page_index not in available_page_indices:
            raise MinerUOutputError("MINERU_SELECTED_PAGE_MISSING", f"Selected page {page_number} is missing from MinerU output.")
        rendered = rendered_pages.get(page_number)
        if rendered is None:
            raise MinerUOutputError("PAGE_RENDER_MISSING", f"Selected page {page_number} was not rendered.")
        source_entries = [entry for _, entry in content_by_page.get(page_index, [])]
        fallback_entries = _candidate_middle_entries(middle_pages.get(page_index, {}))
        raw_page_size = _page_size(middle_pages.get(page_index)) or _page_size(model_pages.get(page_index))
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
                "raw_page_index": page_index,
                "raw_type": raw_type,
            }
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
            block_type = normalize_block_type(raw_type)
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

        for reading_index, (raw_index, entry) in enumerate(content_by_page.get(page_index, [])):
            add_entry(entry, raw_index, "MINERU_CONTENT_LIST", raw_outputs.content_list_path, reading_index)
        next_index = len(content_by_page.get(page_index, []))
        for offset, entry in enumerate(sorted(fallback_entries, key=lambda item: ((extract_bbox(item) or [0, 0])[1], (extract_bbox(item) or [0])[0], _raw_type(item)))):
            add_entry(entry, offset, "MINERU_MIDDLE_JSON", raw_outputs.middle_json_path, next_index + offset)

        for caption in [item for item in located if item["block_type"] == "CAPTION"]:
            targets = [item for item in located if item["block_type"] in {"FIGURE", "TABLE"}]
            associated_ids, method, status = _caption_association(caption, targets)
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
                "raw_page_index": page_index,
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

    return (
        {
            "document_id": document_id,
            "source_file": str(pdf_path.resolve()),
            "source_sha256": source_sha256,
            "source_size_bytes": pdf_path.stat().st_size,
            "raw_mineru_outputs": raw_outputs.records(),
            "page_selection": list(selected),
            "normalizer_version": NORMALIZER_VERSION,
            "layout_json_path": str(layout_json_path.resolve()),
            "pages": pages,
            "parse_backend": parse_backend,
        },
        issues,
    )
