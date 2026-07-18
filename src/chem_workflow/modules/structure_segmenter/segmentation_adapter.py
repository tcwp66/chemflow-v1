"""DECIMER instance segmentation, evidence-preserving crops, and object alignment."""

from __future__ import annotations

import base64
import io
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.structure_segmenter.contract import StructureSegmenterModule
from chem_workflow.modules.structure_segmenter.decimer_adapter import (
    DecimerSegmentationCandidateProvider,
    DisabledDecimerSegmentationAdapter,
    JsonCommandDecimerSegmentationAdapter,
)
from chem_workflow.statuses.common import ModuleStatus

SEGMENTER_VERSION = "decimer-image-segmentation-adapter-1.0.0"


@dataclass(frozen=True)
class SegmentationSettings:
    document_layout_path: Path | None = None
    reaction_topology_path: Path | None = None
    multimodal_mapping_path: Path | None = None
    decimer_command: tuple[str, ...] = ()
    bbox_padding_px: int = 8
    context_padding_ratio: float = 0.22
    alignment_min_score: float = 0.32
    alignment_min_margin: float = 0.12
    render_visualization: bool = True
    figure_ids: tuple[str, ...] = ()


def _artifact_data(path: Path, schema_name: str) -> dict[str, Any]:
    value = load_json(path)
    if value.get("schema_name") == schema_name:
        value = value.get("data")
    if not isinstance(value, dict):
        raise ValueError(f"{path} does not contain a {schema_name} payload.")
    return value


def _valid_bbox(value: object) -> tuple[float, float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        x0, y0, x1, y1 = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in (x0, y0, x1, y1)) or x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _bbox_from_mask(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    ys, xs = np.where(mask)
    if not len(xs):
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _bbox_iou(left: tuple[float, float, float, float], right: tuple[float, float, float, float]) -> float:
    intersection_width = max(0.0, min(left[2], right[2]) - max(left[0], right[0]))
    intersection_height = max(0.0, min(left[3], right[3]) - max(left[1], right[1]))
    intersection = intersection_width * intersection_height
    union = (left[2] - left[0]) * (left[3] - left[1]) + (right[2] - right[0]) * (right[3] - right[1]) - intersection
    return intersection / union if union else 0.0


def _center_distance(left: tuple[float, float, float, float], right: tuple[float, float, float, float], width: int, height: int) -> float:
    left_center = ((left[0] + left[2]) / 2, (left[1] + left[3]) / 2)
    right_center = ((right[0] + right[2]) / 2, (right[1] + right[3]) / 2)
    return math.dist(left_center, right_center) / max(1.0, math.hypot(width, height))


def _contains(outer: tuple[float, float, float, float], inner: tuple[float, float, float, float]) -> float:
    intersection_width = max(0.0, min(outer[2], inner[2]) - max(outer[0], inner[0]))
    intersection_height = max(0.0, min(outer[3], inner[3]) - max(outer[1], inner[1]))
    inner_area = (inner[2] - inner[0]) * (inner[3] - inner[1])
    return intersection_width * intersection_height / inner_area if inner_area else 0.0


def _alignment_candidates(
    segment_bbox: tuple[float, float, float, float],
    objects: list[dict[str, Any]],
    width: int,
    height: int,
) -> list[dict[str, Any]]:
    ranked: list[dict[str, Any]] = []
    for item in objects:
        bbox = _valid_bbox(item.get("bbox"))
        object_id = item.get("structure_object_id")
        if bbox is None or not isinstance(object_id, str):
            continue
        iou = _bbox_iou(segment_bbox, bbox)
        containment = max(_contains(segment_bbox, bbox), _contains(bbox, segment_bbox))
        distance = _center_distance(segment_bbox, bbox, width, height)
        score = max(iou, containment * 0.82) * 0.78 + max(0.0, 1.0 - distance * 3.0) * 0.22
        if score > 0:
            ranked.append(
                {
                    "figure_object_id": object_id,
                    "score": round(min(1.0, score), 4),
                    "iou": round(iou, 4),
                    "center_distance": round(distance, 4),
                }
            )
    return sorted(ranked, key=lambda row: (-float(row["score"]), str(row["figure_object_id"])))


def _page_bbox(figure: dict[str, Any], bbox: tuple[float, float, float, float]) -> list[float]:
    page = _valid_bbox(figure.get("page_bbox"))
    width, height = int(figure["image_width"]), int(figure["image_height"])
    if page is None:
        raise ValueError("Topology figure has invalid page_bbox.")
    x0, y0, x1, y1 = bbox
    scale_x = (page[2] - page[0]) / width
    scale_y = (page[3] - page[1]) / height
    return [round(page[0] + x0 * scale_x, 4), round(page[1] + y0 * scale_y, 4), round(page[0] + x1 * scale_x, 4), round(page[1] + y1 * scale_y, 4)]


def _bounds(bbox: tuple[float, float, float, float], width: int, height: int, pad: int) -> tuple[int, int, int, int]:
    return max(0, math.floor(bbox[0]) - pad), max(0, math.floor(bbox[1]) - pad), min(width, math.ceil(bbox[2]) + pad), min(height, math.ceil(bbox[3]) + pad)


def _safe_component(value: str) -> str:
    """Make a deterministic Windows-safe artifact directory component."""

    return re.sub(r'[<>:"/\\|?*]+', "_", value).strip(". ") or "unnamed"


def _masked_crop(source: Image.Image, mask: np.ndarray, bounds: tuple[int, int, int, int]) -> Image.Image:
    source_array = np.asarray(source.convert("RGB")).copy()
    source_array[~mask] = 255
    return Image.fromarray(source_array, mode="RGB").crop(bounds)


def _decode_mask(value: object, width: int, height: int) -> np.ndarray | None:
    if not isinstance(value, str):
        return None
    try:
        encoded = base64.b64decode(value, validate=True)
        mask = Image.open(io.BytesIO(encoded)).convert("L")
        if mask.size != (width, height):
            return None
        return np.asarray(mask) > 0
    except (ValueError, OSError):
        return None


def _save_mask(path: Path, mask: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray((mask.astype(np.uint8) * 255), mode="L").save(path, format="PNG", optimize=False)


def _context_regions(
    *,
    figure: dict[str, Any],
    topology: dict[str, Any],
    layout: dict[str, Any],
) -> list[dict[str, Any]]:
    figure_id = figure["figure_id"]
    result: list[dict[str, Any]] = []
    for item in topology.get("arrow_objects", []):
        if item.get("figure_id") == figure_id and _valid_bbox(item.get("bbox")) is not None:
            result.append({"region_id": str(item["arrow_id"]), "kind": "ARROW", "bbox": list(item["bbox"]), "source": str(item.get("status") or "TOPOLOGY")})
    for item in topology.get("condition_regions", []):
        if item.get("figure_id") == figure_id and _valid_bbox(item.get("bbox")) is not None:
            result.append({"region_id": str(item["condition_region_id"]), "kind": "CONDITION", "bbox": list(item["bbox"]), "source": "REACTION_TOPOLOGY"})
    for item in topology.get("structure_objects", []):
        if item.get("figure_id") != figure_id:
            continue
        for candidate in item.get("label_candidates", []):
            if isinstance(candidate, dict) and _valid_bbox(candidate.get("bbox")) is not None:
                result.append({"region_id": f"label:{item['structure_object_id']}:{candidate.get('label')}", "kind": "LABEL", "bbox": list(candidate["bbox"]), "source": str(candidate.get("source") or "REACTION_TOPOLOGY")})
    page_number = figure.get("page_number")
    page_bbox = _valid_bbox(figure.get("page_bbox"))
    if not isinstance(page_number, int) or page_bbox is None:
        return result
    page = next((row for row in layout.get("pages", []) if isinstance(row, dict) and row.get("page_number") == page_number), None)
    if not isinstance(page, dict):
        return result
    width, height = int(figure["image_width"]), int(figure["image_height"])
    for block in page.get("text_blocks", []):
        if not isinstance(block, dict):
            continue
        bbox = _valid_bbox(block.get("bbox"))
        if bbox is None or _bbox_iou(page_bbox, bbox) == 0 and not _contains(page_bbox, bbox):
            continue
        x0 = (bbox[0] - page_bbox[0]) / (page_bbox[2] - page_bbox[0]) * width
        y0 = (bbox[1] - page_bbox[1]) / (page_bbox[3] - page_bbox[1]) * height
        x1 = (bbox[2] - page_bbox[0]) / (page_bbox[2] - page_bbox[0]) * width
        y1 = (bbox[3] - page_bbox[1]) / (page_bbox[3] - page_bbox[1]) * height
        mapped = _valid_bbox([max(0, x0), max(0, y0), min(width, x1), min(height, y1)])
        if mapped is not None:
            result.append({"region_id": str(block.get("block_id") or "mineru-text"), "kind": "MINERU_TEXT", "bbox": [round(value, 4) for value in mapped], "source": "DOCUMENT_LAYOUT"})
    return result


def _role_context(topology: dict[str, Any], mappings: dict[str, dict[str, Any]], object_id: str | None) -> tuple[str | None, str, str | None]:
    if object_id is None:
        return None, "unknown", None
    mapping = mappings.get(object_id, {})
    mapped_role = str(mapping.get("reaction_role") or "UNKNOWN").upper()
    role = "reactant" if mapped_role == "REACTANT" else "product" if mapped_role == "PRODUCT" else "unknown"
    label = mapping.get("compound_label") if isinstance(mapping.get("compound_label"), str) else None
    owning = [
        item
        for item in topology.get("figure_reactions", [])
        if object_id in item.get("reactant_object_ids", []) or object_id in item.get("product_object_ids", [])
    ]
    reaction_id = str(owning[0]["reaction_id"]) if len(owning) == 1 else None
    if len(owning) == 1 and role == "unknown":
        role = "reactant" if object_id in owning[0].get("reactant_object_ids", []) else "product"
    return reaction_id, role, label


class DecimerStructureSegmenter(StructureSegmenterModule):
    def __init__(self, settings: SegmentationSettings, candidate_provider: DecimerSegmentationCandidateProvider | None = None) -> None:
        self.settings = settings
        self.candidate_provider = candidate_provider or (
            JsonCommandDecimerSegmentationAdapter(settings.decimer_command) if settings.decimer_command else DisabledDecimerSegmentationAdapter()
        )

    def _inputs(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str | None, str | None, str | None]:
        if self.settings.document_layout_path is not None:
            layout_path = self.settings.document_layout_path.resolve()
            layout = _artifact_data(layout_path, "chem_workflow.document_layout")
        else:
            dependency = inputs.get("document_parser", {})
            layout = dependency.get("data")
            layout_path = None
        if self.settings.reaction_topology_path is not None:
            topology_path = self.settings.reaction_topology_path.resolve()
            topology = _artifact_data(topology_path, "chem_workflow.reaction_topology")
        else:
            dependency = inputs.get("topology_parser", {})
            topology = dependency.get("data")
            topology_path = None
        if self.settings.multimodal_mapping_path is not None:
            mapping_path = self.settings.multimodal_mapping_path.resolve()
            mapping = _artifact_data(mapping_path, "chem_workflow.multimodal_mapping")
        else:
            dependency = inputs.get("multimodal_mapper", {})
            mapping = dependency.get("data")
            mapping_path = None
        if not all(isinstance(item, dict) for item in (layout, topology, mapping)):
            raise ValueError("Structure segmentation requires document_layout, reaction_topology, and multimodal_mapping public artifacts.")
        document_ids = {str(item.get("document_id")) for item in (layout, topology, mapping)}
        if len(document_ids) != 1:
            raise ValueError("Segmentation inputs have different document_id values.")
        return layout, topology, mapping, str(layout_path) if layout_path else None, str(topology_path) if topology_path else None, str(mapping_path) if mapping_path else None

    def execute(self, context, inputs) -> ModuleExecution:
        layout, topology, mapping, layout_path, topology_path, mapping_path = self._inputs(inputs)
        artifact_dir = context.artifact_dir / self.stage_id
        output_path = artifact_dir / "structure_segments.json"
        mappings = {str(item["figure_object_id"]): item for item in mapping.get("mappings", []) if isinstance(item, dict) and isinstance(item.get("figure_object_id"), str)}
        objects_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in topology.get("structure_objects", []):
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str):
                objects_by_figure[str(item["figure_id"])].append(item)

        figures_out: list[dict[str, Any]] = []
        segments: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        backend_rows: list[dict[str, Any]] = []
        for figure in topology.get("figures", []):
            if not isinstance(figure, dict):
                continue
            figure_id = figure.get("figure_id")
            image_value = figure.get("image_path")
            if not isinstance(figure_id, str) or not isinstance(image_value, str):
                continue
            if self.settings.figure_ids and figure_id not in self.settings.figure_ids:
                continue
            image_path = Path(image_value)
            if not image_path.is_file():
                issues.append({"code": "FIGURE_IMAGE_MISSING", "message": "Topology Figure image is unavailable for DECIMER segmentation.", "severity": "WARNING", "details": {"figure_id": figure_id, "image_path": image_value}})
                unresolved.append({"figure_id": figure_id, "reason": "FIGURE_IMAGE_MISSING"})
                continue
            width, height = int(figure["image_width"]), int(figure["image_height"])
            with Image.open(image_path) as source_image:
                source = source_image.convert("RGB")
            if source.size != (width, height):
                issues.append({"code": "FIGURE_IMAGE_DIMENSION_MISMATCH", "message": "Topology image dimensions do not match the file supplied to DECIMER.", "severity": "WARNING", "details": {"figure_id": figure_id, "expected": [width, height], "actual": list(source.size)}})
                unresolved.append({"figure_id": figure_id, "reason": "FIGURE_IMAGE_DIMENSION_MISMATCH"})
                continue
            figures_out.append({key: figure[key] for key in ("figure_id", "page_number", "image_path", "image_sha256", "image_width", "image_height", "page_bbox", "image_origin")})
            evidence_id = f"segment-figure-{sha256_value({'figure_id': figure_id, 'sha256': figure['image_sha256']})[:16]}"
            provenance.append({"evidence_id": evidence_id, "producer": self.stage_id, "source_type": "MINERU_FIGURE_IMAGE", "source_ref": str(image_path), "source_hash": sha256_file(image_path), "page": figure["page_number"], "bbox": figure["page_bbox"], "field_paths": ["data.figures", "data.segments"], "notes": "DECIMER received the public topology Figure asset; no PDF was opened."})
            candidate = self.candidate_provider.extract({"request_id": f"segment-{figure_id}", "figure_id": figure_id, "image_path": str(image_path), "image_sha256": figure["image_sha256"], "image_width": width, "image_height": height, "coordinate_system_required": "FIGURE_IMAGE_PX_TOP_LEFT"})
            backend_rows.append(candidate.backend)
            issues.extend(candidate.issues)
            if candidate.status != "CANDIDATES_AVAILABLE":
                unresolved.append({"figure_id": figure_id, "reason": candidate.status})
                continue
            regions = _context_regions(figure=figure, topology=topology, layout=layout)
            for index, instance in enumerate(candidate.instances, 1):
                raw_mask = _decode_mask(instance.get("raw_mask_png_base64"), width, height)
                expanded_mask = _decode_mask(instance.get("expanded_mask_png_base64"), width, height)
                raw_bbox = _bbox_from_mask(raw_mask) if raw_mask is not None else None
                expanded_bbox = _bbox_from_mask(expanded_mask) if expanded_mask is not None else None
                if raw_mask is None or expanded_mask is None or raw_bbox is None or expanded_bbox is None:
                    issues.append({"code": "DECIMER_MASK_INVALID", "message": "A DECIMER instance did not contain valid full-Figure raw and expanded masks.", "severity": "WARNING", "details": {"figure_id": figure_id, "instance_index": index}})
                    unresolved.append({"figure_id": figure_id, "instance_index": index, "reason": "DECIMER_MASK_INVALID"})
                    continue
                segment_id = f"{figure_id}:segment:{index:03d}"
                asset_dir = artifact_dir / "crops" / _safe_component(figure_id) / f"segment-{index:03d}"
                raw_path = asset_dir / "raw_mask.png"
                expanded_path = asset_dir / "expanded_mask.png"
                bbox_bounds = _bounds(raw_bbox, width, height, self.settings.bbox_padding_px)
                context_pad = max(self.settings.bbox_padding_px, round(max(raw_bbox[2] - raw_bbox[0], raw_bbox[3] - raw_bbox[1]) * self.settings.context_padding_ratio))
                context_bounds = _bounds(raw_bbox, width, height, context_pad)
                bbox_crop_path = asset_dir / "bbox_crop.png"
                raw_crop_path = asset_dir / "structure_crop.png"
                expanded_crop_path = asset_dir / "expanded_structure_crop.png"
                context_crop_path = asset_dir / "context_crop.png"
                _save_mask(raw_path, raw_mask)
                _save_mask(expanded_path, expanded_mask)
                source.crop(bbox_bounds).save(bbox_crop_path, format="PNG", optimize=False)
                _masked_crop(source, raw_mask, bbox_bounds).save(raw_crop_path, format="PNG", optimize=False)
                _masked_crop(source, expanded_mask, _bounds(expanded_bbox, width, height, self.settings.bbox_padding_px)).save(expanded_crop_path, format="PNG", optimize=False)
                source.crop(context_bounds).save(context_crop_path, format="PNG", optimize=False)
                alignment = _alignment_candidates(raw_bbox, objects_by_figure.get(figure_id, []), width, height)
                best = alignment[0] if alignment else None
                unique = best is not None and float(best["score"]) >= self.settings.alignment_min_score and (len(alignment) == 1 or float(best["score"]) - float(alignment[1]["score"]) >= self.settings.alignment_min_margin)
                object_id = str(best["figure_object_id"]) if unique and best is not None else None
                alignment_status = "OBJECT_ALIGNMENT_CONFIRMED" if object_id else "OBJECT_ALIGNMENT_CONFLICT"
                reaction_id, role, label = _role_context(topology, mappings, object_id)
                hints = [str(value) for value in instance.get("classifier_hints", []) if isinstance(value, str)] if isinstance(instance.get("classifier_hints"), list) else []
                segment_evidence_id = f"segment-instance-{sha256_value({'segment': segment_id, 'raw_bbox': raw_bbox})[:16]}"
                metadata_path = asset_dir / "metadata.json"
                metadata = {"segment_id": segment_id, "figure_id": figure_id, "source_figure_path": str(image_path), "source_figure_sha256": figure["image_sha256"], "raw_mask_bbox_figure": list(raw_bbox), "expanded_mask_bbox_figure": list(expanded_bbox), "bbox_crop_bounds": list(bbox_bounds), "context_crop_bounds": list(context_bounds), "candidate_backend": candidate.backend, "raw_mask_operation": "DECIMER_MASK_AS_RETURNED", "expanded_mask_operation": "DECIMER_EXPANDED_MASK_AS_RETURNED", "crop_operations": [{"kind": "bbox_crop", "padding_px": self.settings.bbox_padding_px}, {"kind": "context_crop", "padding_px": context_pad}], "alignment_candidates": alignment, "alignment_status": alignment_status, "classifier_hints": hints}
                atomic_write_json(metadata_path, metadata)
                segments.append({"segment_id": segment_id, "figure_id": figure_id, "page_number": figure["page_number"], "figure_object_id": object_id, "reaction_id": reaction_id, "reaction_role": role, "compound_label": label, "raw_mask_path": str(raw_path.resolve()), "expanded_mask_path": str(expanded_path.resolve()), "bbox_crop_path": str(bbox_crop_path.resolve()), "structure_crop_path": str(raw_crop_path.resolve()), "context_crop_path": str(context_crop_path.resolve()), "candidate_crop_paths": {"raw_masked": str(raw_crop_path.resolve()), "expanded_masked": str(expanded_crop_path.resolve()), "bbox": str(bbox_crop_path.resolve())}, "metadata_path": str(metadata_path.resolve()), "bbox_figure": list(raw_bbox), "bbox_page": _page_bbox(figure, raw_bbox), "raw_mask_bbox_figure": list(raw_bbox), "expanded_mask_bbox_figure": list(expanded_bbox), "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT", "detection_score": float(instance["detection_score"]) if isinstance(instance.get("detection_score"), (int, float)) and 0 <= float(instance["detection_score"]) <= 1 else None, "alignment_confidence": float(best["score"]) if best else 0.0, "alignment_status": alignment_status, "alignment_candidates": alignment, "context_regions": regions, "classifier_hints": hints, "segment_status": alignment_status, "provenance_ids": [evidence_id, segment_evidence_id]})
                provenance.append({"evidence_id": segment_evidence_id, "producer": self.stage_id, "source_type": "DECIMER_SEGMENTATION", "source_ref": str(image_path), "source_hash": figure["image_sha256"], "page": figure["page_number"], "bbox": _page_bbox(figure, raw_bbox), "field_paths": ["data.segments"], "notes": "Raw and expanded masks, all candidate crops, and deterministic alignment were archived."})

        summary = Counter([str(item["alignment_status"]) for item in segments] + [str(item.get("reason")) for item in unresolved])
        document_status = "NO_SEGMENTS" if not segments else ("SEGMENT_CLEAN" if not unresolved and all(item["alignment_status"] == "OBJECT_ALIGNMENT_CONFIRMED" for item in segments) else "REVIEW_REQUIRED")
        data = {"document_id": layout["document_id"], "source_layout_path": layout_path, "source_topology_path": topology_path, "source_mapping_path": mapping_path, "segment_output_path": str(output_path.resolve()), "segmenter_version": SEGMENTER_VERSION, "candidate_backend": {"figures": backend_rows}, "figures": figures_out, "segments": segments, "unresolved_objects": unresolved, "status_summary": dict(sorted(summary.items())), "document_status": document_status}
        atomic_write_json(output_path, data)
        if self.settings.render_visualization:
            from chem_workflow.modules.structure_segmenter.visualize import render_segmentation_overlays

            render_segmentation_overlays(data, artifact_dir / "visualizations")
        status = ModuleStatus.NO_DATA if not segments else (ModuleStatus.SUCCESS if document_status == "SEGMENT_CLEAN" else ModuleStatus.REVIEW_REQUIRED)
        return ModuleExecution(status=status, data=data, provenance=provenance, issues=issues, metrics={"figure_count": len(figures_out), "segment_count": len(segments), "alignment_confirmed_count": sum(item["alignment_status"] == "OBJECT_ALIGNMENT_CONFIRMED" for item in segments), "alignment_conflict_count": sum(item["alignment_status"] == "OBJECT_ALIGNMENT_CONFLICT" for item in segments)})
