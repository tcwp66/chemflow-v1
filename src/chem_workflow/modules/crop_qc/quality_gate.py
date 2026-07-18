"""Deterministic crop-quality gate; no OCR, OCSR, chemistry, or AI calls."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json
from chem_workflow.modules.crop_qc.contract import CropQcModule
from chem_workflow.statuses.common import ModuleStatus

QC_VERSION = "crop-quality-gate-1.0.0"


@dataclass(frozen=True)
class CropQcSettings:
    structure_segments_path: Path | None = None
    max_mask_difference_ratio: float = 0.42
    context_overlap_ratio: float = 0.015
    mask_overlap_ratio: float = 0.02
    segment_ids: tuple[str, ...] = ()


def _artifact_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if value.get("schema_name") == "chem_workflow.structure_segment":
        value = value.get("data")
    if not isinstance(value, dict):
        raise ValueError(f"{path} does not contain a chem_workflow.structure_segment payload.")
    return value


def _load_mask(path: str) -> np.ndarray:
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"Segment mask is missing: {source}")
    with Image.open(source) as image:
        return np.asarray(image.convert("L")) > 0


def _bbox(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    ys, xs = np.where(mask)
    if not len(xs):
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _mask_overlap(mask: np.ndarray, bbox: list[float]) -> float:
    x0, y0, x1, y1 = (max(0, int(round(value))) for value in bbox)
    x1, y1 = min(mask.shape[1], x1), min(mask.shape[0], y1)
    if x1 <= x0 or y1 <= y0 or not mask.any():
        return 0.0
    return float(mask[y0:y1, x0:x1].sum() / mask.sum())


def _mask_iou(left: np.ndarray, right: np.ndarray) -> float:
    union = np.logical_or(left, right).sum()
    return float(np.logical_and(left, right).sum() / union) if union else 0.0


def _special_type(hints: list[str]) -> str | None:
    supported = {"VALID_MULTICOMPONENT", "METAL_COMPLEX", "GENERIC_SCAFFOLD", "OPEN_FRAGMENT"}
    return next((hint for hint in hints if hint in supported), None)


class CropQualityGate(CropQcModule):
    def __init__(self, settings: CropQcSettings) -> None:
        self.settings = settings

    def _input(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], str | None]:
        if self.settings.structure_segments_path is not None:
            path = self.settings.structure_segments_path.resolve()
            return _artifact_data(path), str(path)
        dependency = inputs.get("structure_segmenter", {})
        data = dependency.get("data")
        if not isinstance(data, dict):
            raise ValueError("Crop QC requires a structure_segments.json artifact or structure_segmenter dependency.")
        return data, None

    def execute(self, context, inputs) -> ModuleExecution:
        segments_data, source_path = self._input(inputs)
        output_path = context.artifact_dir / self.stage_id / "crop_qc.json"
        segments = [
            item
            for item in segments_data.get("segments", [])
            if isinstance(item, dict) and (not self.settings.segment_ids or str(item.get("segment_id")) in self.settings.segment_ids)
        ]
        by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        masks: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        issues: list[dict[str, Any]] = []
        for segment in segments:
            try:
                raw, expanded = _load_mask(str(segment["raw_mask_path"])), _load_mask(str(segment["expanded_mask_path"]))
            except (FileNotFoundError, OSError) as exc:
                issues.append({"code": "SEGMENT_MASK_ASSET_MISSING", "message": str(exc), "severity": "WARNING", "details": {"segment_id": segment.get("segment_id")}})
                continue
            if raw.shape != expanded.shape:
                issues.append({"code": "SEGMENT_MASK_DIMENSION_MISMATCH", "message": "Raw and expanded masks have different dimensions.", "severity": "WARNING", "details": {"segment_id": segment.get("segment_id")}})
                continue
            masks[str(segment["segment_id"])] = (raw, expanded)
            by_figure[str(segment["figure_id"])].append(segment)

        split_ids: set[str] = set()
        for figure_segments in by_figure.values():
            by_object: dict[str, list[str]] = defaultdict(list)
            for segment in figure_segments:
                object_id = segment.get("figure_object_id")
                if isinstance(object_id, str):
                    by_object[object_id].append(str(segment["segment_id"]))
            for items in by_object.values():
                if len(items) > 1:
                    split_ids.update(items)

        crops: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        for segment in segments:
            segment_id = str(segment["segment_id"])
            if segment_id not in masks:
                crops.append(self._failure_record(segment, "SEGMENT_INCOMPLETE", ["SEGMENT_MASK_ASSET_MISSING"]))
                unresolved.append({"segment_id": segment_id, "reason": "SEGMENT_MASK_ASSET_MISSING"})
                continue
            raw, expanded = masks[segment_id]
            raw_bbox, expanded_bbox = _bbox(raw), _bbox(expanded)
            if raw_bbox is None or expanded_bbox is None:
                crops.append(self._failure_record(segment, "SEGMENT_INCOMPLETE", ["EMPTY_DECIMER_MASK"]))
                unresolved.append({"segment_id": segment_id, "reason": "EMPTY_DECIMER_MASK"})
                continue
            border_touch = any((raw_bbox[0] == 0, raw_bbox[1] == 0, raw_bbox[2] == raw.shape[1], raw_bbox[3] == raw.shape[0]))
            difference = round(1.0 - _mask_iou(raw, expanded), 4)
            hints = {str(item) for item in segment.get("classifier_hints", []) if isinstance(item, str)}
            special = _special_type(sorted(hints))
            candidate_rows = segment.get("alignment_candidates", [])
            strong_matches = [row for row in candidate_rows if isinstance(row, dict) and float(row.get("score", 0)) >= 0.42]
            merge_detected = len(strong_matches) > 1
            split_detected = segment_id in split_ids and special != "VALID_MULTICOMPONENT"
            selected_mask, selected_kind = raw, "raw_masked"
            if not border_touch and ("RAW_MASK_INCOMPLETE" in hints or difference > self.settings.max_mask_difference_ratio):
                selected_mask, selected_kind = expanded, "expanded_masked"
            # Expanded masks are accepted only after their own contamination
            # check below.  There is intentionally no unconstrained re-crop.
            text_regions: list[str] = []
            arrow_contamination = False
            for region in segment.get("context_regions", []):
                if not isinstance(region, dict) or not isinstance(region.get("bbox"), list):
                    continue
                overlap = _mask_overlap(selected_mask, region["bbox"])
                if overlap < self.settings.context_overlap_ratio:
                    continue
                kind = region.get("kind")
                if kind == "ARROW" and region.get("source") == "ARROW_DETECTED":
                    arrow_contamination = True
                elif kind in {"CONDITION", "LABEL", "MINERU_TEXT"}:
                    text_regions.append(str(region.get("region_id")))
            neighbor_contamination = merge_detected
            for other in by_figure[str(segment["figure_id"])]:
                other_id = str(other["segment_id"])
                if other_id == segment_id or other_id not in masks:
                    continue
                other_raw, _ = masks[other_id]
                smaller = min(selected_mask.sum(), other_raw.sum())
                if smaller and np.logical_and(selected_mask, other_raw).sum() / smaller >= self.settings.mask_overlap_ratio:
                    neighbor_contamination = True
                    break
            text_loss = "SEGMENT_TEXT_LOSS" in hints
            complete = not border_touch and not text_loss and (difference <= self.settings.max_mask_difference_ratio or selected_kind == "expanded_masked")
            reasons: list[str] = []
            if segment.get("alignment_status") != "OBJECT_ALIGNMENT_CONFIRMED":
                reasons.append("OBJECT_ALIGNMENT_CONFLICT")
            if border_touch:
                reasons.extend(["BORDER_TOUCH", "TRUNCATED_BOND_RISK"])
            if split_detected:
                reasons.append("SEGMENT_SPLIT")
            if merge_detected:
                reasons.append("SEGMENT_MERGED")
            if neighbor_contamination:
                reasons.append("NEIGHBOR_CONTAMINATION")
            if arrow_contamination:
                reasons.append("ARROW_CONTAMINATION")
            if text_regions:
                reasons.append("TEXT_CONTAMINATION")
            if text_loss:
                reasons.append("SEGMENT_TEXT_LOSS")
            if special in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT"}:
                reasons.append(special)
            candidate_paths = segment["candidate_crop_paths"]
            release = (
                complete
                and not border_touch
                and not neighbor_contamination
                and not arrow_contamination
                and not text_regions
                and not split_detected
                and not merge_detected
                and special not in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT"}
                and segment.get("alignment_status") == "OBJECT_ALIGNMENT_CONFIRMED"
                and Path(str(candidate_paths[selected_kind])).is_file()
            )
            selected_path = str(candidate_paths[selected_kind]) if release else None
            if release:
                status = "CROP_PASS"
            elif special in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT", "VALID_MULTICOMPONENT"}:
                status = special
            elif merge_detected:
                status = "SEGMENT_MERGED"
            elif split_detected:
                status = "SEGMENT_SPLIT"
            elif neighbor_contamination or arrow_contamination or text_regions:
                status = "SEGMENT_CONTAMINATED"
            elif text_loss:
                status = "SEGMENT_TEXT_LOSS"
            elif not complete:
                status = "SEGMENT_INCOMPLETE"
            else:
                status = "REVIEW_REQUIRED"
            record = {"segment_id": segment_id, "figure_id": segment["figure_id"], "structure_complete": complete, "border_touch": border_touch, "truncated_bond_risk": border_touch, "neighbor_contamination": neighbor_contamination, "arrow_contamination": arrow_contamination, "text_contamination": sorted(text_regions), "split_detected": split_detected, "merge_detected": merge_detected, "special_type": special, "mask_difference_ratio": difference, "selected_crop_path": selected_path, "selected_crop_kind": selected_kind if release else None, "release_to_ocsr": release, "status": status, "reasons": sorted(set(reasons)), "evidence": [{"raw_mask_path": segment["raw_mask_path"], "expanded_mask_path": segment["expanded_mask_path"], "metadata_path": segment["metadata_path"], "alignment_status": segment["alignment_status"], "context_region_count": len(segment.get("context_regions", []))}], "provenance_ids": list(segment["provenance_ids"])}
            crops.append(record)
            if not release:
                unresolved.append({"segment_id": segment_id, "reason": status, "reasons": record["reasons"]})
            provenance.append({"evidence_id": f"crop-qc-{segment_id}", "producer": self.stage_id, "source_type": "SEGMENT_MASKS", "source_ref": str(segment["metadata_path"]), "source_hash": None, "page": segment.get("page_number"), "bbox": segment.get("bbox_page"), "field_paths": ["data.crops"], "notes": "Deterministic mask/border/context/overlap gate; no OCR, OCSR, or AI call."})

        summary = Counter(str(row["status"]) for row in crops)
        output_status = "NO_SEGMENTS" if not crops else ("CROP_PASS" if all(row["release_to_ocsr"] for row in crops) else "REVIEW_REQUIRED")
        data = {"document_id": segments_data["document_id"], "source_segments_path": source_path or segments_data.get("segment_output_path"), "qc_output_path": str(output_path.resolve()), "qc_version": QC_VERSION, "crops": crops, "unresolved_objects": unresolved, "status_summary": dict(sorted(summary.items())), "document_status": output_status}
        atomic_write_json(output_path, data)
        status = ModuleStatus.NO_DATA if not crops else (ModuleStatus.SUCCESS if output_status == "CROP_PASS" else ModuleStatus.REVIEW_REQUIRED)
        return ModuleExecution(status=status, data=data, provenance=provenance, issues=issues, metrics={"crop_count": len(crops), "ocsr_eligible_count": sum(row["release_to_ocsr"] for row in crops), "review_count": sum(not row["release_to_ocsr"] for row in crops)})

    @staticmethod
    def _failure_record(segment: dict[str, Any], status: str, reasons: list[str]) -> dict[str, Any]:
        return {"segment_id": str(segment["segment_id"]), "figure_id": str(segment["figure_id"]), "structure_complete": False, "border_touch": False, "truncated_bond_risk": True, "neighbor_contamination": False, "arrow_contamination": False, "text_contamination": [], "split_detected": False, "merge_detected": False, "special_type": None, "mask_difference_ratio": 1.0, "selected_crop_path": None, "selected_crop_kind": None, "release_to_ocsr": False, "status": status, "reasons": reasons, "evidence": [], "provenance_ids": list(segment.get("provenance_ids", [])) or ["crop-qc-missing-evidence"]}
