"""BBox-overlay diagnostic artifacts for manual document-layout verification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


class LayoutVisualizationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


_COLORS = {
    "TEXT": "#1677ff",
    "FIGURE": "#d4380d",
    "TABLE": "#389e0d",
    "CAPTION": "#722ed1",
}


def _blocks(page: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for key in ("text_blocks", "figure_blocks", "table_blocks", "captions"):
        entries = page.get(key, [])
        if isinstance(entries, list):
            result.extend(entry for entry in entries if isinstance(entry, dict))
    return sorted(result, key=lambda entry: (entry["reading_order_index"], entry["block_id"]))


def render_layout_overlays(layout_data: dict[str, Any], output_dir: Path) -> dict[int, Path]:
    """Draw block bbox and stable block ID on each already-rendered selected page."""

    output_dir.mkdir(parents=True, exist_ok=True)
    font = ImageFont.load_default()
    outputs: dict[int, Path] = {}
    for page in layout_data.get("pages", []):
        page_number = page["page_number"]
        source_path = Path(page["rendered_image_path"])
        if not source_path.is_file():
            raise LayoutVisualizationError(
                "LAYOUT_VISUALIZATION_SOURCE_MISSING",
                f"Rendered image for page {page_number} is missing: {source_path}",
            )
        try:
            with Image.open(source_path) as source:
                canvas = source.convert("RGB")
        except OSError as exc:
            raise LayoutVisualizationError(
                "LAYOUT_VISUALIZATION_SOURCE_INVALID",
                f"Rendered image for page {page_number} cannot be opened.",
            ) from exc
        draw = ImageDraw.Draw(canvas)
        transform = page["coordinate_system"]["canonical_to_rendered"]
        scale_x, scale_y = float(transform["scale_x"]), float(transform["scale_y"])
        for block in _blocks(page):
            x0, y0, x1, y1 = block["bbox"]
            bbox = (round(x0 * scale_x), round(y0 * scale_y), round(x1 * scale_x), round(y1 * scale_y))
            color = _COLORS[block["block_type"]]
            draw.rectangle(bbox, outline=color, width=3)
            label = block["block_id"]
            text_box = draw.textbbox((bbox[0], bbox[1]), label, font=font)
            label_box = (bbox[0], max(0, bbox[1] - (text_box[3] - text_box[1]) - 4), text_box[2] + 4, bbox[1])
            draw.rectangle(label_box, fill=color)
            draw.text((bbox[0] + 2, label_box[1] + 1), label, fill="white", font=font)
        target = output_dir / f"page-{page_number:04d}-layout.png"
        temporary = target.with_suffix(".tmp.png")
        canvas.save(temporary, format="PNG")
        temporary.replace(target)
        outputs[page_number] = target.resolve()
    return outputs
