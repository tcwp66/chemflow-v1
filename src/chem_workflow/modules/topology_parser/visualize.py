"""Inspectable topology overlays; no image recognition happens here."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


_COLORS = {
    "structure": "#1f8a45",
    "arrow": "#c75b12",
    "condition": "#6f42c1",
}


def _label(draw: ImageDraw.ImageDraw, position: tuple[int, int], text: str, color: str, font: ImageFont.ImageFont) -> None:
    box = draw.textbbox(position, text, font=font)
    background = (position[0], max(0, position[1] - (box[3] - box[1]) - 3), box[2] + 4, position[1])
    draw.rectangle(background, fill=color)
    draw.text((position[0] + 2, background[1] + 1), text, fill="white", font=font)


def render_topology_overlays(topology_data: dict[str, Any], output_dir: Path) -> dict[str, Path]:
    """Draw figure-local bbox IDs; returns only generated derivative paths."""

    output_dir.mkdir(parents=True, exist_ok=True)
    font = ImageFont.load_default()
    outputs: dict[str, Path] = {}
    figures = {str(row["figure_id"]): row for row in topology_data.get("figures", []) if isinstance(row, dict)}
    for figure_id, figure in figures.items():
        source_path = Path(str(figure["image_path"]))
        if not source_path.is_file():
            continue
        with Image.open(source_path) as source:
            canvas = source.convert("RGB")
        draw = ImageDraw.Draw(canvas)
        for key, id_key, color in (
            ("structure_objects", "structure_object_id", _COLORS["structure"]),
            ("arrow_objects", "arrow_id", _COLORS["arrow"]),
            ("condition_regions", "condition_region_id", _COLORS["condition"]),
        ):
            for row in topology_data.get(key, []):
                if not isinstance(row, dict) or row.get("figure_id") != figure_id:
                    continue
                bbox = row.get("bbox")
                if not isinstance(bbox, list) or len(bbox) != 4:
                    continue
                box = tuple(round(float(value)) for value in bbox)
                draw.rectangle(box, outline=color, width=3)
                label = str(row[id_key])
                if key == "structure_objects" and row.get("label_candidates"):
                    label += f" [{row['label_candidates'][0]['label']}]"
                if key == "arrow_objects":
                    label += f" {row.get('direction')}"
                _label(draw, (box[0], box[1]), label, color, font)
        target = output_dir / f"{figure_id}-topology.png"
        temporary = target.with_suffix(".tmp.png")
        canvas.save(temporary, format="PNG")
        temporary.replace(target)
        outputs[figure_id] = target.resolve()
    return outputs
