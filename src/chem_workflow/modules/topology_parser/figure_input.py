"""Resolve public MinerU figure blocks into auditable image inputs."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from chem_workflow.io import sha256_file


_DISPLAY_REF = re.compile(r"\b(?:(?:Scheme|Figure|Fig\.)\s*\d+[A-Za-z]?)\b", re.I)


@dataclass(frozen=True)
class SourceFigure:
    figure_id: str
    page_number: int
    page_bbox: tuple[float, float, float, float]
    image_path: Path
    image_sha256: str
    image_width: int
    image_height: int
    image_origin: str
    caption_block_ids: tuple[str, ...]
    caption_text: tuple[str, ...]
    figure_refs: tuple[str, ...]
    source_block: dict[str, Any]

    def to_schema(self, evidence_id: str) -> dict[str, object]:
        return {
            "figure_id": self.figure_id,
            "page_number": self.page_number,
            "page_bbox": list(self.page_bbox),
            "image_path": str(self.image_path),
            "image_sha256": self.image_sha256,
            "image_width": self.image_width,
            "image_height": self.image_height,
            "image_origin": self.image_origin,
            "caption_block_ids": list(self.caption_block_ids),
            "caption_text": list(self.caption_text),
            "figure_refs": list(self.figure_refs),
            "evidence_refs": [evidence_id],
        }


class FigureInputError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


def display_references(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(match.group(0).replace("Fig.", "Figure") for match in _DISPLAY_REF.finditer(text)))


def _valid_bbox(value: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if not (x1 > x0 and y1 > y0):
        return None
    return x0, y0, x1, y1


def _captions_for(page: dict[str, Any], figure_id: str) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    ids: list[str] = []
    text: list[str] = []
    refs: list[str] = []
    for caption in page.get("captions", []):
        if not isinstance(caption, dict) or figure_id not in caption.get("associated_block_ids", []):
            continue
        block_id = caption.get("block_id")
        content = caption.get("content")
        if isinstance(block_id, str):
            ids.append(block_id)
        if isinstance(content, str) and content.strip():
            text.append(content)
            refs.extend(display_references(content))
    return tuple(ids), tuple(text), tuple(dict.fromkeys(refs))


def _render_crop(*, page: dict[str, Any], figure_bbox: tuple[float, float, float, float], target: Path) -> tuple[int, int]:
    rendered_path = page.get("rendered_image_path")
    if not isinstance(rendered_path, str) or not Path(rendered_path).is_file():
        raise FigureInputError(
            "FIGURE_IMAGE_SOURCE_MISSING",
            "Figure has no usable image_path and the page render required for bbox cropping is missing.",
            {"page_number": page.get("page_number"), "rendered_image_path": rendered_path},
        )
    transform = page.get("coordinate_system", {}).get("canonical_to_rendered", {})
    try:
        scale_x, scale_y = float(transform["scale_x"]), float(transform["scale_y"])
    except (KeyError, TypeError, ValueError) as exc:
        raise FigureInputError("FIGURE_COORDINATE_TRANSFORM_MISSING", "Page has no canonical-to-rendered coordinate transform.") from exc
    x0, y0, x1, y1 = figure_bbox
    crop_box = tuple(round(value) for value in (x0 * scale_x, y0 * scale_y, x1 * scale_x, y1 * scale_y))
    with Image.open(rendered_path) as source:
        image = source.convert("RGB")
        if crop_box[0] < 0 or crop_box[1] < 0 or crop_box[2] > image.width or crop_box[3] > image.height:
            raise FigureInputError(
                "FIGURE_BBOX_OUT_OF_PAGE",
                "Figure bbox cannot be mapped completely inside the rendered page image.",
                {"crop_box": list(crop_box), "rendered_size": [image.width, image.height]},
            )
        crop = image.crop(crop_box)
        if crop.width < 2 or crop.height < 2:
            raise FigureInputError("FIGURE_CROP_EMPTY", "Mapped figure crop is empty.", {"crop_box": list(crop_box)})
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp.png")
        crop.save(temporary, format="PNG")
        temporary.replace(target)
        return crop.width, crop.height


def resolve_figures(layout: dict[str, Any], output_dir: Path) -> tuple[list[SourceFigure], list[dict[str, object]]]:
    """Build Figure inputs from public layout fields only.

    Direct MinerU figure images are preferred.  When absent, the canonical page
    bbox is deterministically cropped from the rendered page and kept as a
    stage artifact.  No raw MinerU private file is opened.
    """

    figures: list[SourceFigure] = []
    issues: list[dict[str, object]] = []
    for page in layout.get("pages", []):
        if not isinstance(page, dict):
            continue
        for block in page.get("figure_blocks", []):
            if not isinstance(block, dict):
                continue
            figure_id = block.get("block_id")
            bbox = _valid_bbox(block.get("bbox"))
            page_number = page.get("page_number")
            if not isinstance(figure_id, str) or not isinstance(page_number, int) or bbox is None:
                issues.append(
                    {
                        "code": "FIGURE_BLOCK_INVALID",
                        "message": "A MinerU figure block is missing block_id, page_number, or a valid bbox.",
                        "severity": "WARNING",
                        "details": {"block_id": figure_id, "page_number": page_number},
                    }
                )
                continue
            image_path_value = block.get("image_path")
            image_path = Path(image_path_value) if isinstance(image_path_value, str) else None
            image_origin = "MINERU_FIGURE_IMAGE"
            try:
                if image_path is None or not image_path.is_file():
                    if image_path is not None:
                        issues.append(
                            {
                                "code": "MINERU_FIGURE_IMAGE_ASSET_MISSING_FALLBACK_CROP",
                                "message": "MinerU declared a figure image path that is unavailable; a page-bbox fallback crop is being used.",
                                "severity": "WARNING",
                                "details": {"block_id": figure_id, "page_number": page_number, "declared_image_path": str(image_path)},
                            }
                        )
                    image_origin = "PAGE_BBOX_CROP"
                    image_path = output_dir / "figure_crops" / f"{figure_id}.png"
                    width, height = _render_crop(page=page, figure_bbox=bbox, target=image_path)
                else:
                    with Image.open(image_path) as source:
                        width, height = source.size
            except (FigureInputError, OSError) as exc:
                if isinstance(exc, FigureInputError):
                    code, message, details = exc.code, str(exc), exc.details
                else:
                    code, message, details = "FIGURE_IMAGE_INVALID", "MinerU figure image cannot be opened.", {"image_path": str(image_path)}
                issues.append({"code": code, "message": message, "severity": "WARNING", "details": details})
                continue
            caption_ids, caption_text, refs = _captions_for(page, figure_id)
            figures.append(
                SourceFigure(
                    figure_id=figure_id,
                    page_number=page_number,
                    page_bbox=bbox,
                    image_path=image_path.resolve(),
                    image_sha256=sha256_file(image_path),
                    image_width=width,
                    image_height=height,
                    image_origin=image_origin,
                    caption_block_ids=caption_ids,
                    caption_text=caption_text,
                    figure_refs=refs,
                    source_block=block,
                )
            )
    return figures, issues
