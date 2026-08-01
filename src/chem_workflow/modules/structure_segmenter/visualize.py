"""Non-mutating Figure overlays for DECIMER segmentation inspection."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


def render_segmentation_overlays(data: dict[str, Any], output_dir: Path) -> dict[str, str]:
    output_dir.mkdir(parents=True, exist_ok=True)
    segments_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for segment in data.get("segments", []):
        if isinstance(segment, dict):
            segments_by_figure[str(segment.get("figure_id"))].append(segment)
    font = ImageFont.load_default()
    outputs: dict[str, str] = {}
    for figure in data.get("figures", []):
        if not isinstance(figure, dict):
            continue
        figure_id = figure.get("figure_id")
        source = Path(str(figure.get("image_path") or ""))
        if not isinstance(figure_id, str) or not source.is_file():
            continue
        with Image.open(source) as image:
            canvas = image.convert("RGB")
        draw = ImageDraw.Draw(canvas)
        for segment in segments_by_figure.get(figure_id, []):
            raw = tuple(int(round(value)) for value in segment["raw_mask_bbox_figure"])
            expanded = tuple(int(round(value)) for value in segment["expanded_mask_bbox_figure"])
            color = "#00a651" if segment["alignment_status"] in {"OBJECT_ALIGNMENT_CONFIRMED", "AI_SCENE_GEOMETRY_CONFIRMED"} else "#dc3545"
            draw.rectangle(raw, outline=color, width=2)
            draw.rectangle(expanded, outline="#ff9800", width=1)
            label = f"{segment['segment_id'].rsplit(':', 1)[-1]} {segment['alignment_status']}"
            draw.rectangle((raw[0], max(0, raw[1] - 12), min(canvas.width, raw[0] + len(label) * 6 + 4), raw[1]), fill=color)
            draw.text((raw[0] + 2, max(0, raw[1] - 11)), label, fill="white", font=font)
        destination = output_dir / f"{figure_id}-segments.png"
        canvas.save(destination, format="PNG", optimize=False)
        outputs[figure_id] = str(destination.resolve())
    return outputs
