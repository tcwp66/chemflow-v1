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
from chem_workflow.modules.ocsr.input_quality import OcsrInputPolicy, assess_ocsr_image
from chem_workflow.statuses.common import ModuleStatus

QC_VERSION = "crop-quality-gate-with-mask-integrity-1.3.0"


@dataclass(frozen=True)
class CropQcSettings:
    structure_segments_path: Path | None = None
    figure_labels_path: Path | None = None
    scope_cards_path: Path | None = None
    scope_card_result_bindings_v2_path: Path | None = None
    reaction_scene_path: Path | None = None
    max_mask_difference_ratio: float = 0.42
    context_overlap_ratio: float = 0.015
    mask_overlap_ratio: float = 0.02
    minimum_expanded_ink_retention: float = 0.995
    segment_ids: tuple[str, ...] = ()
    bound_scope_segments_only: bool = False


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
    supported = {"VALID_MULTICOMPONENT", "METAL_COMPLEX", "GENERIC_SCAFFOLD", "OPEN_FRAGMENT", "TRANSITION_STATE"}
    return next((hint for hint in hints if hint in supported), None)


def _image_ink_metrics(path: str) -> dict[str, Any]:
    source = Path(path)
    if not source.is_file():
        return {"status": "MISSING", "path": str(source)}
    try:
        with Image.open(source) as image:
            gray = np.asarray(image.convert("L"))
    except (OSError, ValueError):
        return {"status": "DECODE_FAILED", "path": str(source)}
    return {
        "status": "AVAILABLE",
        "path": str(source.resolve()),
        "width": int(gray.shape[1]),
        "height": int(gray.shape[0]),
        "ink_pixels": int((gray < 220).sum()),
        "dark_pixels": int((gray < 128).sum()),
    }


def _crop_variant_diagnostics(
    segment: dict[str, Any],
    *,
    minimum_expanded_ink_retention: float,
) -> dict[str, Any]:
    paths = segment.get("candidate_crop_paths")
    if not isinstance(paths, dict):
        return {
            "status": "NOT_EVALUATED",
            "variants": {},
            "expanded_ink_retention": None,
            "expanded_dark_retention": None,
            "expanded_inset_px": None,
            "expanded_damage_codes": ["CANDIDATE_CROP_PATHS_MISSING"],
        }
    variants = {
        kind: _image_ink_metrics(str(paths.get(kind) or ""))
        for kind in ("bbox", "raw_masked", "expanded_masked")
    }
    raw = variants["raw_masked"]
    expanded = variants["expanded_masked"]
    ink_retention = None
    dark_retention = None
    if raw.get("status") == "AVAILABLE" and expanded.get("status") == "AVAILABLE":
        raw_ink = int(raw.get("ink_pixels") or 0)
        raw_dark = int(raw.get("dark_pixels") or 0)
        if raw_ink:
            ink_retention = round(float(expanded.get("ink_pixels") or 0) / raw_ink, 6)
        if raw_dark:
            dark_retention = round(float(expanded.get("dark_pixels") or 0) / raw_dark, 6)

    raw_box = segment.get("raw_mask_bbox_figure")
    expanded_box = segment.get("expanded_mask_bbox_figure")
    inset = None
    if (
        isinstance(raw_box, list)
        and isinstance(expanded_box, list)
        and len(raw_box) == 4
        and len(expanded_box) == 4
        and all(isinstance(value, (int, float)) for value in raw_box + expanded_box)
    ):
        inset = [
            round(float(expanded_box[0]) - float(raw_box[0]), 4),
            round(float(expanded_box[1]) - float(raw_box[1]), 4),
            round(float(raw_box[2]) - float(expanded_box[2]), 4),
            round(float(raw_box[3]) - float(expanded_box[3]), 4),
        ]

    damage_codes: list[str] = []
    retention_values = [value for value in (ink_retention, dark_retention) if value is not None]
    if not retention_values:
        damage_codes.append("MASK_INTEGRITY_NOT_EVALUATED")
    elif min(retention_values) < minimum_expanded_ink_retention:
        damage_codes.append("MASK_TOPOLOGY_DAMAGE")
        if isinstance(inset, list) and max(inset, default=0.0) >= 2.0:
            damage_codes.append("TERMINAL_LABEL_LOSS")
    source_mask_metrics = _source_mask_ink_diagnostics(segment)
    panel_marker_cleanup_safe = bool(
        source_mask_metrics.get("status") == "AVAILABLE"
        and int(source_mask_metrics.get("raw_colored_ink_pixels") or 0) >= 100
        and float(source_mask_metrics.get("expanded_colored_ink_retention") or 0.0) >= 0.98
        and int(source_mask_metrics.get("removed_black_ink_pixels") or 0) >= 40
        and isinstance(inset, list)
        and float(inset[0]) >= 5.0
    )
    panel_marker_contamination_risk = bool(
        source_mask_metrics.get("status") == "AVAILABLE"
        and int(source_mask_metrics.get("raw_colored_ink_pixels") or 0) >= 100
        and float(source_mask_metrics.get("expanded_colored_ink_retention") or 0.0) < 0.98
        and int(source_mask_metrics.get("removed_black_ink_pixels") or 0) >= 40
        and isinstance(inset, list)
        and float(inset[0]) >= 5.0
    )
    return {
        "status": "PASS" if not damage_codes else "BLOCKED",
        "variants": variants,
        "expanded_ink_retention": ink_retention,
        "expanded_dark_retention": dark_retention,
        "expanded_inset_px": inset,
        "expanded_damage_codes": sorted(set(damage_codes)),
        "minimum_expanded_ink_retention": minimum_expanded_ink_retention,
        "source_mask_ink": source_mask_metrics,
        "panel_marker_cleanup_safe": panel_marker_cleanup_safe,
        "panel_marker_contamination_risk": panel_marker_contamination_risk,
    }


def _source_mask_ink_diagnostics(segment: dict[str, Any]) -> dict[str, Any]:
    metadata_path = segment.get("metadata_path")
    if not isinstance(metadata_path, str) or not Path(metadata_path).is_file():
        return {"status": "NOT_EVALUATED", "reason": "SEGMENT_METADATA_MISSING"}
    try:
        metadata = load_json(Path(metadata_path))
        source_path = Path(str(metadata.get("source_figure_path") or ""))
        if not source_path.is_file():
            return {"status": "NOT_EVALUATED", "reason": "SOURCE_FIGURE_MISSING"}
        with Image.open(source_path) as image:
            rgb = np.asarray(image.convert("RGB")).astype(np.int16)
        raw = _load_mask(str(segment["raw_mask_path"]))
        expanded = _load_mask(str(segment["expanded_mask_path"]))
    except (FileNotFoundError, OSError, ValueError, KeyError):
        return {"status": "NOT_EVALUATED", "reason": "SOURCE_MASK_DIAGNOSTIC_FAILED"}
    if rgb.shape[:2] != raw.shape or raw.shape != expanded.shape:
        return {"status": "NOT_EVALUATED", "reason": "SOURCE_MASK_DIMENSION_MISMATCH"}
    chroma = rgb.max(axis=2) - rgb.min(axis=2)
    brightness = rgb.mean(axis=2)
    colored_ink = (chroma > 30) & (brightness < 245)
    black_ink = (chroma <= 30) & (brightness < 160)
    raw_colored = int(np.logical_and(raw, colored_ink).sum())
    expanded_colored = int(np.logical_and(expanded, colored_ink).sum())
    removed_black = int(np.logical_and(np.logical_and(raw, np.logical_not(expanded)), black_ink).sum())
    return {
        "status": "AVAILABLE",
        "source_figure_path": str(source_path.resolve()),
        "raw_colored_ink_pixels": raw_colored,
        "expanded_colored_ink_pixels": expanded_colored,
        "expanded_colored_ink_retention": round(expanded_colored / raw_colored, 6) if raw_colored else None,
        "removed_black_ink_pixels": removed_black,
    }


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

    def _label_bindings(self, document_id: str) -> tuple[dict[str, dict[str, Any]], str | None]:
        if self.settings.figure_labels_path is None:
            return {}, None
        path = self.settings.figure_labels_path.resolve()
        value = load_json(path)
        if not isinstance(value, dict) or value.get("schema_name") not in {None, "chem_workflow.figure_labels"}:
            raise ValueError("figure_labels_path must contain a public chem_workflow.figure_labels artifact.")
        data = value.get("data", value)
        if not isinstance(data, dict) or data.get("document_id") != document_id:
            raise ValueError("figure_labels.json must share the structure_segments document_id.")
        # `bindings[*].status` is an evidence status, whereas
        # `mapping_status` and `uniqueness_status` express whether the
        # label-to-segment geometry is established.  Earlier FigureLabel
        # artifacts used LABEL_EXPLICIT_* values; the current public schema
        # emits GEOMETRY_CONFIRMED for a uniquely resolved geometry binding.
        # Keep the legacy values for read compatibility, but require the
        # current explicit mapping invariants in every case.  This evidence is
        # intentionally usable only for selecting an OCSR crop; it neither
        # establishes a reaction role nor releases a structure downstream.
        accepted = {
            "LABEL_EXPLICIT_VECTOR",
            "LABEL_EXPLICIT_OCR",
            "LABEL_SEQUENCE_NORMALIZED",
            "DIRECT_OCR_CONFIRMED",
            "MULTIVARIANT_OCR_CONFIRMED",
            "GEOMETRY_CONFIRMED",
            "VISUAL_REVIEW_CONFIRMED",
        }
        candidates: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for binding in data.get("bindings", []):
            if (
                not isinstance(binding, dict)
                or binding.get("status") not in accepted
                or binding.get("mapping_status") != "MAPPING_CONFIRMED"
                or binding.get("uniqueness_status") != "UNIQUE"
            ):
                continue
            segment_id = binding.get("segment_id")
            label = binding.get("label_normalized")
            if isinstance(segment_id, str) and isinstance(label, str) and label:
                candidates[segment_id].append(binding)
        # Do not use an externally bound label when it itself has a conflict.
        return {segment_id: rows[0] for segment_id, rows in candidates.items() if len(rows) == 1}, str(path)

    def _scope_card_bindings(self, document_id: str) -> tuple[dict[str, dict[str, Any]], str | None]:
        """Return only explicit, unique ScopeCard structure/result-line bindings.

        Scope cards may establish *crop-to-instance geometry* when topology
        object alignment is unavailable.  They never establish a structure's
        reaction role, candidate identity, or release state.
        """
        if self.settings.scope_cards_path is None:
            return {}, None
        path = self.settings.scope_cards_path.resolve()
        value = load_json(path)
        if not isinstance(value, dict) or value.get("schema_name") not in {None, "chem_workflow.scope_cards"}:
            raise ValueError("scope_cards_path must contain a public chem_workflow.scope_cards artifact.")
        data = value.get("data", value)
        if not isinstance(data, dict) or data.get("document_id") != document_id:
            raise ValueError("scope_cards.json must share the structure_segments document_id.")

        candidates: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for card in data.get("cards", []):
            if (
                not isinstance(card, dict)
                or card.get("mapping_status") != "INSTANCE_CONFIRMED"
                or card.get("matching_status") != "INSTANCE_CONFIRMED"
                or card.get("ready_for_structure_extraction") is not True
            ):
                continue
            segment_id = card.get("structure_object_id")
            result_line_id = card.get("result_line_id")
            card_id = card.get("scope_card_id")
            if not all(isinstance(value, str) and value for value in (segment_id, result_line_id, card_id)):
                continue
            candidates[segment_id].append(card)
        # A geometry bridge remains fail-closed if a segment is claimed by
        # more than one ScopeCard, even if each card is otherwise confirmed.
        return {segment_id: rows[0] for segment_id, rows in candidates.items() if len(rows) == 1}, str(path)

    def _scope_card_result_bindings_v2(self, document_id: str) -> tuple[dict[str, dict[str, Any]], str | None]:
        """Load only unique, evidence-complete v2 result-line geometry.

        This is a narrow bridge for Scope instances that are deliberately not
        expected to overlap the figure's top-level template topology objects.
        It authorizes an existing isolated crop as an OCSR input only.  It
        does not assign a reaction role, select a structure candidate, or set
        any structure/graph/CSV release field.
        """
        if self.settings.scope_card_result_bindings_v2_path is None:
            return {}, None
        path = self.settings.scope_card_result_bindings_v2_path.resolve()
        value = load_json(path)
        if not isinstance(value, dict) or value.get("schema_name") != "chem_workflow.scope_card_result_bindings_v2":
            raise ValueError("scope_card_result_bindings_v2_path must contain a chem_workflow.scope_card_result_bindings_v2 artifact envelope.")
        data = value.get("data")
        if not isinstance(data, dict) or data.get("document_id") != document_id:
            raise ValueError("scope_card_result_bindings_v2 must share the structure_segments document_id.")
        if data.get("release_to_graph") is not False or data.get("release_to_csv") is not False:
            raise ValueError("scope_card_result_bindings_v2 must remain a non-releasing geometry artifact.")

        candidates: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for binding in data.get("bindings", []):
            if not isinstance(binding, dict) or binding.get("status") != "RESULT_LINE_BOUND":
                continue
            segment_id = binding.get("structure_object_id")
            result_line_id = binding.get("result_line_id")
            card_id = binding.get("scope_card_id")
            binding_id = binding.get("binding_id")
            refs = binding.get("evidence_refs")
            if not all(isinstance(value, str) and value for value in (segment_id, result_line_id, card_id, binding_id)):
                continue
            if not isinstance(refs, list) or not any(isinstance(value, str) and value for value in refs):
                continue
            candidates[segment_id].append(binding)
        # One segment must map to exactly one declared ScopeCard/result line.
        # Broad candidate lists in legacy ScopeCards are never accepted here.
        return {segment_id: rows[0] for segment_id, rows in candidates.items() if len(rows) == 1}, str(path)

    def _scene_by_figure(self, document_id: str) -> tuple[dict[str, dict[str, Any]], str | None]:
        """Load semantic visual routing as an OCSR eligibility gate only."""

        if self.settings.reaction_scene_path is None:
            return {}, None
        path = self.settings.reaction_scene_path.resolve()
        value = load_json(path)
        if not isinstance(value, dict) or value.get("schema_name") not in {None, "chem_workflow.reaction_scene"}:
            raise ValueError("reaction_scene_path must contain a public chem_workflow.reaction_scene artifact.")
        data = value.get("data", value)
        if not isinstance(data, dict) or data.get("document_id") != document_id:
            raise ValueError("reaction_scene.json must share the structure_segments document_id.")
        rows = {
            str(item["figure_id"]): item
            for item in data.get("figures", [])
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
        }
        return rows, str(path)

    def execute(self, context, inputs) -> ModuleExecution:
        segments_data, source_path = self._input(inputs)
        label_bindings, labels_path = self._label_bindings(str(segments_data.get("document_id") or ""))
        scope_card_bindings, scope_cards_path = self._scope_card_bindings(str(segments_data.get("document_id") or ""))
        scope_card_result_bindings_v2, scope_card_result_bindings_v2_path = self._scope_card_result_bindings_v2(str(segments_data.get("document_id") or ""))
        scene_by_figure, scene_path = self._scene_by_figure(str(segments_data.get("document_id") or ""))
        if self.settings.bound_scope_segments_only and self.settings.scope_card_result_bindings_v2_path is None:
            raise ValueError("bound_scope_segments_only requires a public scope_card_result_bindings_v2 artifact.")
        input_policy = OcsrInputPolicy.from_config(context.config)
        output_path = context.artifact_dir / self.stage_id / "crop_qc.json"
        bound_segment_ids = set(scope_card_result_bindings_v2) if self.settings.bound_scope_segments_only else None
        segments = [
            item
            for item in segments_data.get("segments", [])
            if isinstance(item, dict)
            and (not self.settings.segment_ids or str(item.get("segment_id")) in self.settings.segment_ids)
            and (bound_segment_ids is None or str(item.get("segment_id")) in bound_segment_ids)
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
            variant_diagnostics = _crop_variant_diagnostics(
                segment,
                minimum_expanded_ink_retention=self.settings.minimum_expanded_ink_retention,
            )
            selected_mask, selected_kind = raw, "raw_masked"
            selected_mask_damage_codes: list[str] = []
            selected_variant_reason = "RAW_MASKED_PRIMARY"
            if variant_diagnostics.get("panel_marker_cleanup_safe") is True:
                selected_mask, selected_kind = expanded, "expanded_masked"
                selected_variant_reason = "COLOR_PRESERVING_PANEL_MARKER_CLEANUP"
            elif "RAW_MASK_INCOMPLETE" in hints:
                expanded_damage = list(variant_diagnostics.get("expanded_damage_codes") or [])
                if not border_touch and not expanded_damage:
                    selected_mask, selected_kind = expanded, "expanded_masked"
                    selected_variant_reason = "EXPLICIT_RAW_INCOMPLETE_EXPANDED_INTEGRITY_PASS"
                else:
                    selected_mask_damage_codes.extend(expanded_damage or ["MASK_INTEGRITY_NOT_EVALUATED"])
                    selected_variant_reason = "EXPLICIT_RAW_INCOMPLETE_NO_SAFE_EXPANSION"
            panel_marker_contamination = variant_diagnostics.get("panel_marker_contamination_risk") is True
            # The raw detector crop is the only default OCSR input. Expanded
            # masks are a bounded recovery path and may never be selected
            # merely because they differ strongly from the raw mask: small
            # atom labels such as F, Br, Me, and N(Me)2 are precisely the
            # components most often removed by an aggressive expansion mask.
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
            complete = not border_touch and not text_loss and not selected_mask_damage_codes and not panel_marker_contamination
            reasons: list[str] = []
            external_label = label_bindings.get(segment_id)
            scope_card = scope_card_bindings.get(segment_id)
            scope_card_result_binding_v2 = scope_card_result_bindings_v2.get(segment_id)
            scene = scene_by_figure.get(str(segment.get("figure_id"))) if scene_by_figure else None
            if (
                scope_card_result_binding_v2 is not None
                and scope_card_result_binding_v2.get("figure_id") != segment.get("figure_id")
            ):
                scope_card_result_binding_v2 = None
            ai_scene_geometry = (
                segment.get("alignment_status") == "AI_SCENE_GEOMETRY_CONFIRMED"
                and {"AI_SCENE_PLAN", "AI_SCENE_INSTANCE"}.issubset(
                    {str(item) for item in segment.get("classifier_hints", []) if isinstance(item, str)}
                )
            )
            alignment_for_ocsr = (
                segment.get("alignment_status") == "OBJECT_ALIGNMENT_CONFIRMED"
                or ai_scene_geometry
                or external_label is not None
                or scope_card is not None
                or scope_card_result_binding_v2 is not None
            )
            if not alignment_for_ocsr:
                reasons.append("OBJECT_ALIGNMENT_CONFLICT")
            scene_eligible = True
            if scene_by_figure:
                selected_ids = set(scene.get("selected_structure_object_ids", [])) if isinstance(scene, dict) else set()
                # Scope figures commonly carry only template topology objects.
                # A unique public v2 card/result-line binding is the bounded
                # instance-level geometry bridge, so it may satisfy this
                # object-membership check.  It never supplies a reaction role,
                # chemical identity, or release decision.
                unique_scope_instance = bool(
                    scope_card_result_binding_v2 is not None
                    and isinstance(scene, dict)
                    and scene.get("scene_kind") == "SCOPE_SCENE"
                )
                planned_scope_instance = bool(
                    ai_scene_geometry
                    and isinstance(scene, dict)
                    and scene.get("scene_kind") == "SCOPE_SCENE"
                )
                scene_eligible = bool(
                    isinstance(scene, dict)
                    and scene.get("selection_status") == "SELECTED_FOR_SEGMENTATION"
                    and scene.get("ocsr_eligible") is True
                    and (
                        not selected_ids
                        or str(segment.get("figure_object_id")) in selected_ids
                        or unique_scope_instance
                        or planned_scope_instance
                    )
                )
                if not scene_eligible:
                    reasons.append(
                        "SCENE_ELIGIBILITY_" + str(scene.get("scene_kind")) if isinstance(scene, dict) else "SCENE_ELIGIBILITY_EVIDENCE_MISSING"
                    )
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
            if panel_marker_contamination:
                reasons.append("PANEL_MARKER_CONTAMINATION")
            if text_loss:
                reasons.append("SEGMENT_TEXT_LOSS")
            reasons.extend(selected_mask_damage_codes)
            if special in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT", "TRANSITION_STATE"}:
                reasons.append(special)
            candidate_paths = segment["candidate_crop_paths"]
            selected_candidate_exists = Path(str(candidate_paths[selected_kind])).is_file()
            visual_crop_pass = (
                complete
                and not border_touch
                and not neighbor_contamination
                and not arrow_contamination
                and not text_regions
                and not split_detected
                and not merge_detected
                and special not in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT", "TRANSITION_STATE"}
                and selected_candidate_exists
            )
            release = visual_crop_pass and alignment_for_ocsr and scene_eligible
            selected_path = str(candidate_paths[selected_kind]) if visual_crop_pass else None
            if release:
                status = "CROP_PASS"
            elif special in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT", "TRANSITION_STATE", "VALID_MULTICOMPONENT"}:
                status = special
            elif merge_detected:
                status = "SEGMENT_MERGED"
            elif split_detected:
                status = "SEGMENT_SPLIT"
            elif neighbor_contamination or arrow_contamination or text_regions or panel_marker_contamination:
                status = "SEGMENT_CONTAMINATED"
            elif text_loss:
                status = "SEGMENT_TEXT_LOSS"
            elif not complete:
                status = "SEGMENT_INCOMPLETE"
            else:
                status = "REVIEW_REQUIRED"
            evidence = [{"raw_mask_path": segment["raw_mask_path"], "expanded_mask_path": segment["expanded_mask_path"], "metadata_path": segment["metadata_path"], "alignment_status": segment["alignment_status"], "context_region_count": len(segment.get("context_regions", []))}]
            if ai_scene_geometry:
                evidence.append({"alignment_status": "AI_SCENE_GEOMETRY_CONFIRMED", "classifier_hints": ["AI_SCENE_PLAN", "AI_SCENE_INSTANCE"], "use": "OCSR_INPUT_GEOMETRY_ONLY"})
            if external_label is not None:
                evidence.append({"label_binding_id": external_label.get("binding_id"), "compound_label": external_label.get("label_normalized"), "label_status": external_label.get("status"), "label_evidence_refs": external_label.get("evidence_refs", []), "use": "OCSR_INPUT_GEOMETRY_ONLY"})
            if scope_card is not None:
                evidence.append({"scope_card_id": scope_card.get("scope_card_id"), "structure_object_id": scope_card.get("structure_object_id"), "result_line_id": scope_card.get("result_line_id"), "mapping_status": scope_card.get("mapping_status"), "matching_status": scope_card.get("matching_status"), "scope_card_evidence_refs": scope_card.get("evidence_refs", []), "use": "OCSR_INPUT_GEOMETRY_ONLY"})
            if scope_card_result_binding_v2 is not None:
                evidence.append({"scope_card_result_binding_id": scope_card_result_binding_v2.get("binding_id"), "scope_card_id": scope_card_result_binding_v2.get("scope_card_id"), "structure_object_id": scope_card_result_binding_v2.get("structure_object_id"), "result_line_id": scope_card_result_binding_v2.get("result_line_id"), "result_line_binding_status": scope_card_result_binding_v2.get("status"), "binding_basis": scope_card_result_binding_v2.get("binding_basis", []), "scope_card_evidence_refs": scope_card_result_binding_v2.get("evidence_refs", []), "use": "OCSR_INPUT_GEOMETRY_ONLY"})
            if isinstance(scene, dict):
                evidence.append({"scene_kind": scene.get("scene_kind"), "scene_selection_status": scene.get("selection_status"), "scene_evidence_refs": scene.get("evidence_refs", []), "use": "SEMANTIC_SCENE_OCSR_ELIGIBILITY_ONLY"})
            input_preflight = _ocsr_input_preflight(selected_path, input_policy) if visual_crop_pass else _blocked_input_preflight(input_policy)
            recommended_action = input_preflight["recommended_action"]
            ocsr_input_status = input_preflight["ocsr_input_status"]
            if visual_crop_pass and not alignment_for_ocsr:
                recommended_action = "RESOLVE_OBJECT_ALIGNMENT"
                ocsr_input_status = "ALIGNMENT_BLOCKED"
            elif visual_crop_pass and not scene_eligible:
                recommended_action = "RESOLVE_SCENE_ELIGIBILITY"
                ocsr_input_status = "SCENE_BLOCKED"
            record = {
                "segment_id": segment_id,
                "figure_id": segment["figure_id"],
                "structure_complete": complete,
                "border_touch": border_touch,
                "truncated_bond_risk": border_touch,
                "neighbor_contamination": neighbor_contamination,
                "arrow_contamination": arrow_contamination,
                "text_contamination": sorted(text_regions),
                "panel_marker_contamination": panel_marker_contamination,
                "split_detected": split_detected,
                "merge_detected": merge_detected,
                "special_type": special,
                "mask_difference_ratio": difference,
                "selected_crop_path": selected_path,
                "selected_crop_kind": selected_kind if visual_crop_pass else None,
                "release_to_ocsr": release,
                "status": status,
                "content_crop_status": "PASS" if visual_crop_pass else "BLOCKED",
                "visual_crop_status": "PASS" if visual_crop_pass else "BLOCKED",
                "alignment_status": "PASS" if alignment_for_ocsr else "BLOCKED",
                "scene_status": "PASS" if scene_eligible else "BLOCKED",
                "mask_integrity_status": "PASS" if not selected_mask_damage_codes else "BLOCKED",
                "mask_damage_codes": sorted(set(selected_mask_damage_codes)),
                "crop_variant_diagnostics": variant_diagnostics,
                "selected_variant_reason": selected_variant_reason,
                "native_resolution_status": input_preflight["native_resolution_status"],
                "detail_resolution_status": input_preflight["detail_resolution_status"],
                "margin_status": input_preflight["margin_status"],
                "source_provenance_status": input_preflight["source_provenance_status"],
                "ocsr_input_status": ocsr_input_status,
                "recommended_action": recommended_action,
                "ocsr_input_policy_sha256": input_policy.fingerprint,
                "ocsr_input_preflight": input_preflight["quality"],
                "reasons": sorted(set(reasons)),
                "evidence": evidence,
                "provenance_ids": list(segment["provenance_ids"]),
            }
            crops.append(record)
            if not release:
                unresolved.append({"segment_id": segment_id, "reason": status, "reasons": record["reasons"]})
            evidence_sources = [str(segment["metadata_path"])]
            if external_label is not None and labels_path:
                evidence_sources.append(labels_path)
            if scope_card is not None and scope_cards_path:
                evidence_sources.append(scope_cards_path)
            if scope_card_result_binding_v2 is not None and scope_card_result_bindings_v2_path:
                evidence_sources.append(scope_card_result_bindings_v2_path)
            if scene_path:
                evidence_sources.append(scene_path)
            source_type = "SEGMENT_MASKS"
            if external_label is not None or scope_card is not None or scope_card_result_binding_v2 is not None:
                source_type = "SEGMENT_MASKS_AND_EXPLICIT_GEOMETRY_BINDING"
            provenance.append({"evidence_id": f"crop-qc-{segment_id}", "producer": self.stage_id, "source_type": source_type, "source_ref": "|".join(evidence_sources), "source_hash": None, "page": segment.get("page_number"), "bbox": segment.get("bbox_page"), "field_paths": ["data.crops"], "notes": "Deterministic mask/border/context/overlap gate. Semantic scene eligibility can suppress OCSR for mechanistic, crystal, or unanchored visual scenes; it never assigns a reaction role or releases a structure."})

        summary = Counter(str(row["status"]) for row in crops)
        output_status = "NO_SEGMENTS" if not crops else ("CROP_PASS" if all(row["release_to_ocsr"] for row in crops) else "REVIEW_REQUIRED")
        data = {"document_id": segments_data["document_id"], "source_segments_path": source_path or segments_data.get("segment_output_path"), "source_figure_labels_path": labels_path, "source_scope_cards_path": scope_cards_path, "source_scope_card_result_bindings_v2_path": scope_card_result_bindings_v2_path, "source_reaction_scene_path": scene_path, "qc_output_path": str(output_path.resolve()), "qc_version": QC_VERSION, "crops": crops, "unresolved_objects": unresolved, "status_summary": dict(sorted(summary.items())), "document_status": output_status}
        atomic_write_json(output_path, data)
        status = ModuleStatus.NO_DATA if not crops else (ModuleStatus.SUCCESS if output_status == "CROP_PASS" else ModuleStatus.REVIEW_REQUIRED)
        return ModuleExecution(status=status, data=data, provenance=provenance, issues=issues, metrics={"crop_count": len(crops), "ocsr_eligible_count": sum(row["release_to_ocsr"] for row in crops), "review_count": sum(not row["release_to_ocsr"] for row in crops), "bound_scope_segments_only": self.settings.bound_scope_segments_only})

    @staticmethod
    def _failure_record(segment: dict[str, Any], status: str, reasons: list[str]) -> dict[str, Any]:
        return {"segment_id": str(segment["segment_id"]), "figure_id": str(segment["figure_id"]), "structure_complete": False, "border_touch": False, "truncated_bond_risk": True, "neighbor_contamination": False, "arrow_contamination": False, "text_contamination": [], "panel_marker_contamination": False, "split_detected": False, "merge_detected": False, "special_type": None, "mask_difference_ratio": 1.0, "selected_crop_path": None, "selected_crop_kind": None, "release_to_ocsr": False, "status": status, "content_crop_status": "BLOCKED", "visual_crop_status": "BLOCKED", "alignment_status": "BLOCKED", "scene_status": "BLOCKED", "mask_integrity_status": "NOT_EVALUATED", "mask_damage_codes": [], "crop_variant_diagnostics": {}, "selected_variant_reason": "NO_SAFE_VARIANT", "native_resolution_status": "NOT_EVALUATED", "detail_resolution_status": "NOT_EVALUATED", "margin_status": "NOT_EVALUATED", "source_provenance_status": "NOT_EVALUATED", "ocsr_input_status": "CONTENT_BLOCKED", "recommended_action": "RESOLVE_CROP_QC", "ocsr_input_policy_sha256": OcsrInputPolicy().fingerprint, "ocsr_input_preflight": {}, "reasons": reasons, "evidence": [], "provenance_ids": list(segment.get("provenance_ids", [])) or ["crop-qc-missing-evidence"]}


def _ocsr_input_preflight(selected_path: str | None, policy: OcsrInputPolicy) -> dict[str, Any]:
    if not isinstance(selected_path, str) or not selected_path:
        return _blocked_input_preflight(policy)
    try:
        quality = assess_ocsr_image(Path(selected_path), policy=policy)
    except (OSError, ValueError):
        return {
            "native_resolution_status": "NOT_EVALUATED",
            "detail_resolution_status": "NOT_EVALUATED",
            "margin_status": "NOT_EVALUATED",
            "source_provenance_status": "ADAPTIVE_SOURCE_RENDER_REQUIRED",
            "ocsr_input_status": "ADAPTIVE_RENDER_REQUIRED",
            "recommended_action": "RERENDER_FROM_DECLARED_PDF",
            "quality": {"status": "RECROP_REQUIRED", "flags": ["IMAGE_DECODE_FAILED"]},
        }
    ready = quality["status"] == "SUITABLE"
    return {
        "native_resolution_status": str(quality["native_resolution_status"]),
        "detail_resolution_status": str(quality["detail_resolution_status"]),
        "margin_status": str(quality["margin_status"]),
        "source_provenance_status": "EXISTING_CROP_PROVENANCE" if ready else "ADAPTIVE_SOURCE_RENDER_REQUIRED",
        "ocsr_input_status": "NATIVE_READY" if ready else "ADAPTIVE_RENDER_REQUIRED",
        "recommended_action": "NONE" if ready else "RERENDER_FROM_DECLARED_PDF",
        "quality": quality,
    }


def _blocked_input_preflight(policy: OcsrInputPolicy) -> dict[str, Any]:
    del policy
    return {
        "native_resolution_status": "NOT_EVALUATED",
        "detail_resolution_status": "NOT_EVALUATED",
        "margin_status": "NOT_EVALUATED",
        "source_provenance_status": "NOT_EVALUATED",
        "ocsr_input_status": "CONTENT_BLOCKED",
        "recommended_action": "RESOLVE_CROP_QC",
        "quality": {},
    }
