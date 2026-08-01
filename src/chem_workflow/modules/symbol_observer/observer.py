"""Visual symbol-observation adapter: crops + OCR bboxes -> geometry evidence."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.symbol_observer.geometry import (
    SymbolGeometryAnalyzer,
    bbox_to_bbox_distance,
    is_symbol_token,
    normalize_symbol,
    render_geometry_evidence,
    valid_bbox,
)
from chem_workflow.modules.symbol_observer.ocr_adapter import (
    DisabledSymbolOcrAdapter,
    JsonCommandSymbolOcrAdapter,
    PersistentJsonlSymbolOcrAdapter,
    SymbolOcrProvider,
)
from chem_workflow.schemas.symbol_observation import SCHEMA_NAME, SYMBOL_OBSERVATIONS_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


OBSERVER_VERSION = "symbol-observation-visual-adapter-1.0.0"


@dataclass(frozen=True)
class SymbolObservationSettings:
    structure_segments_path: Path
    ocr_command: tuple[str, ...] = ()
    ocr_timeout_seconds: int = 60
    endpoint_threshold_px: float = 12.0
    endpoint_uniqueness_margin_px: float = 4.0
    render_evidence_images: bool = True
    segment_ids: tuple[str, ...] = ()


def _read_public_data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Input JSON must be an object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Input JSON has no data object: {path}")
    return data


def _safe(value: str) -> str:
    return "".join(character if character.isalnum() or character in {"-", "_"} else "_" for character in value)


def _normalize_word(word: dict[str, Any], width: int, height: int) -> dict[str, Any] | None:
    text = word.get("text", word.get("symbol_text", word.get("label")))
    if not isinstance(text, str) or not text.strip():
        return None
    bbox = valid_bbox(word.get("bbox"))
    if bbox is None:
        return None
    coordinate = str(word.get("coordinate_system") or "IMAGE_PX_TOP_LEFT").upper()
    if coordinate in {"NORMALIZED_TOP_LEFT", "NORMALIZED_0_1"}:
        if min(bbox) < 0 or bbox[2] > 1 or bbox[3] > 1:
            return None
        bbox = (bbox[0] * width, bbox[1] * height, bbox[2] * width, bbox[3] * height)
    elif coordinate not in {"IMAGE_PX_TOP_LEFT", "PIXEL_TOP_LEFT", "PX", "CROP_IMAGE_PX_TOP_LEFT"}:
        return None
    if bbox[0] < 0 or bbox[1] < 0 or bbox[2] > width or bbox[3] > height:
        return None
    confidence = word.get("confidence", word.get("ocr_confidence", 0.0))
    confidence = float(confidence) if isinstance(confidence, (int, float)) and 0 <= float(confidence) <= 1 else 0.0
    return {"text": text.strip(), "bbox": [round(value, 4) for value in bbox], "confidence": confidence}


def _context_bounds(segment: dict[str, Any]) -> tuple[float, float, float, float] | None:
    metadata_path = segment.get("metadata_path")
    if not isinstance(metadata_path, str) or not Path(metadata_path).is_file():
        return None
    metadata = load_json(Path(metadata_path))
    if not isinstance(metadata, dict):
        return None
    return valid_bbox(metadata.get("context_crop_bounds"))


def _unique_nearest_segment(
    *,
    target_bbox_figure: tuple[float, float, float, float],
    candidates: list[dict[str, Any]],
    margin_px: float,
) -> tuple[dict[str, Any] | None, float]:
    ranks: list[tuple[float, str, dict[str, Any]]] = []
    for item in candidates:
        bbox = valid_bbox(item.get("bbox_figure"))
        if bbox is None:
            continue
        ranks.append((bbox_to_bbox_distance(target_bbox_figure, bbox), str(item.get("segment_id")), item))
    ranks.sort(key=lambda item: (item[0], item[1]))
    if not ranks:
        return None, math.inf
    if len(ranks) > 1 and ranks[1][0] - ranks[0][0] < margin_px:
        return None, ranks[0][0]
    return ranks[0][2], ranks[0][0]


class SymbolVisualObserver(BaseModule):
    """Run only bounded local OCR and deterministic visual geometry."""

    stage_id = "symbol_observer"
    schema_name = SCHEMA_NAME
    output_schema = SYMBOL_OBSERVATIONS_SCHEMA

    def __init__(self, settings: SymbolObservationSettings, *, ocr_provider: SymbolOcrProvider | None = None) -> None:
        self.settings = settings
        self.ocr_provider = ocr_provider or (
            PersistentJsonlSymbolOcrAdapter(settings.ocr_command, settings.ocr_timeout_seconds)
            if "--serve" in settings.ocr_command
            else JsonCommandSymbolOcrAdapter(settings.ocr_command, settings.ocr_timeout_seconds)
            if settings.ocr_command
            else DisabledSymbolOcrAdapter()
        )
        self.geometry = SymbolGeometryAnalyzer(
            endpoint_threshold_px=settings.endpoint_threshold_px,
            uniqueness_margin_px=settings.endpoint_uniqueness_margin_px,
        )

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "source_segments_path": "unavailable",
            "observer_version": OBSERVER_VERSION,
            "ocr_backend": {"name": "OCR", "status": "NOT_CONFIGURED"},
            "observations": [],
            "unresolved_objects": [],
            "status_summary": {"NO_SYMBOLS_DETECTED": 1},
            "document_status": "NO_SYMBOLS_DETECTED",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        source_path = self.settings.structure_segments_path.resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"Public structure_segments.json does not exist: {source_path}")
        source = _read_public_data(source_path)
        document_id = source.get("document_id")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError("structure_segments.json is missing document_id.")
        all_segments = [item for item in source.get("segments", []) if isinstance(item, dict) and isinstance(item.get("segment_id"), str)]
        selected = all_segments
        if self.settings.segment_ids:
            requested = set(self.settings.segment_ids)
            selected = [item for item in all_segments if str(item["segment_id"]) in requested]
        by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in all_segments:
            if isinstance(item.get("figure_id"), str):
                by_figure[str(item["figure_id"])].append(item)
        figures_by_id = {
            str(item["figure_id"]): item
            for item in source.get("figures", [])
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
        }

        context.prepare()
        output_path = context.artifact_dir / self.stage_id / "symbol_observations.json"
        visualization_dir = context.artifact_dir / self.stage_id / "evidence_images"
        records: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        backend_rows: list[dict[str, Any]] = []
        processed_figure_fallbacks: set[str] = set()
        seen_observation_keys: set[tuple[str, str, tuple[float, float, float, float]]] = set()

        for segment in selected:
            segment_id = str(segment["segment_id"])
            figure_id = str(segment.get("figure_id") or "unavailable")
            page = segment.get("page_number")
            context_path = Path(str(segment.get("context_crop_path") or ""))
            structure_bbox = valid_bbox(segment.get("bbox_figure"))
            bounds = _context_bounds(segment)
            crop_origin = "CONTEXT_CROP"
            if not context_path.is_file() or bounds is None:
                # Public structure_segments.json also archives the original
                # MinerU/Topology Figure assets.  This is a bounded fallback
                # for legacy segments that have no context crop; it does not
                # reopen a PDF or infer any crop coordinate.  Process it once
                # per Figure so a Figure-level OCR result is never duplicated.
                if figure_id in processed_figure_fallbacks:
                    continue
                figure = figures_by_id.get(figure_id)
                image_value = figure.get("image_path") if isinstance(figure, dict) else None
                candidate_path = Path(image_value) if isinstance(image_value, str) else None
                if candidate_path is not None and candidate_path.is_file():
                    context_path = candidate_path
                    try:
                        with Image.open(context_path) as source_image:
                            bounds = (0.0, 0.0, float(source_image.width), float(source_image.height))
                        crop_origin = "FIGURE_IMAGE_FALLBACK"
                        processed_figure_fallbacks.add(figure_id)
                    except OSError:
                        bounds = None
            if not context_path.is_file() or structure_bbox is None or bounds is None or not isinstance(page, int):
                code = "SYMBOL_OBSERVER_INPUT_INVALID"
                unresolved.append({"segment_id": segment_id, "figure_id": figure_id, "status": "GEOMETRY_REQUIRED", "reason": code})
                issues.append({"code": code, "message": "Segment lacks a readable context crop, Figure bbox, page, or crop coordinate metadata.", "severity": "WARNING", "details": {"segment_id": segment_id}})
                continue
            try:
                with Image.open(context_path) as source_image:
                    image = source_image.convert("RGB")
            except OSError as exc:
                issues.append({"code": "SYMBOL_OBSERVER_IMAGE_DECODE_FAILED", "message": str(exc)[:300], "severity": "WARNING", "details": {"segment_id": segment_id}})
                unresolved.append({"segment_id": segment_id, "figure_id": figure_id, "status": "GEOMETRY_REQUIRED", "reason": "CONTEXT_CROP_DECODE_FAILED"})
                continue
            image_hash = sha256_file(context_path)
            ocr_request = {
                "request_id": f"symbol-ocr-{sha256_value({'segment': segment_id, 'image_hash': image_hash})[:16]}",
                "segment_id": segment_id,
                "figure_id": figure_id,
                "image_path": str(context_path.resolve()),
                "image_sha256": image_hash,
                "image_width": image.width,
                "image_height": image.height,
                "crop_origin": crop_origin,
                "coordinate_system_required": "IMAGE_PX_TOP_LEFT_OR_NORMALIZED_TOP_LEFT",
                "requested": ["text", "bbox", "confidence"],
            }
            ocr_result = self.ocr_provider.detect(ocr_request)
            backend_rows.append({"segment_id": segment_id, **ocr_result.backend})
            issues.extend(ocr_result.issues)
            words = [row for item in ocr_result.words if (row := _normalize_word(item, image.width, image.height)) is not None]
            if ocr_result.status not in {"CANDIDATES_AVAILABLE", "NO_TEXT"}:
                unresolved.append({"segment_id": segment_id, "figure_id": figure_id, "status": "GEOMETRY_REQUIRED", "reason": f"OCR_{ocr_result.status}"})
                continue
            for word in words:
                if not is_symbol_token(word["text"]):
                    continue
                local_box = valid_bbox(word["bbox"])
                assert local_box is not None
                figure_box = (local_box[0] + bounds[0], local_box[1] + bounds[1], local_box[2] + bounds[0], local_box[3] + bounds[1])
                observation_key = (figure_id, normalize_symbol(str(word["text"])), tuple(round(value, 4) for value in figure_box))
                # Context crops overlap by design.  Do not duplicate one OCR
                # glyph merely because it appears in two adjacent crop ROIs.
                if observation_key in seen_observation_keys:
                    continue
                seen_observation_keys.add(observation_key)
                nearest_segment, nearest_distance = _unique_nearest_segment(
                    target_bbox_figure=figure_box,
                    candidates=by_figure.get(figure_id, []),
                    margin_px=self.settings.endpoint_uniqueness_margin_px,
                )
                bound_segment = nearest_segment or segment
                bound_bbox = valid_bbox(bound_segment.get("bbox_figure")) or structure_bbox
                nearest_id = bound_segment.get("figure_object_id") if nearest_segment and isinstance(bound_segment.get("figure_object_id"), str) else None
                payload, endpoints = self.geometry.analyze(
                    image=image,
                    words=words,
                    target=word,
                    context_bounds=bounds,
                    structure_bbox_figure=bound_bbox,
                    nearest_structure_id=nearest_id,
                    context_regions=[item for item in segment.get("context_regions", []) if isinstance(item, dict)],
                    ocr_backend=str(ocr_result.backend.get("name") or "OCR"),
                )
                status = str(payload["geometry_status"])
                overlay = visualization_dir / _safe(figure_id) / f"{_safe(segment_id)}_{sha256_value({'text': word['text'], 'bbox': word['bbox']})[:10]}.png"
                if self.settings.render_evidence_images:
                    render_geometry_evidence(image, target_bbox=local_box, endpoints=endpoints, status=status, path=str(overlay))
                record = {
                    "observation_id": f"symbol-observation-{sha256_value({'segment': segment_id, 'text': word['text'], 'bbox': payload['bbox'], 'image': image_hash})[:16]}",
                    "figure_id": figure_id,
                    "page_number": page,
                    "segment_id": str(bound_segment.get("segment_id") or segment_id),
                    "symbol_text": str(word["text"]),
                    "normalized_symbol": normalize_symbol(str(word["text"])),
                    "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                    "ocr_confidence": float(word["confidence"]),
                    "source_image_path": str(context_path.resolve()),
                    "source_image_sha256": image_hash,
                    "evidence_images": [str(context_path.resolve()), str(overlay.resolve())] if self.settings.render_evidence_images else [str(context_path.resolve())],
                    **payload,
                }
                records.append(record)
                evidence_id = f"symbol-observation-{sha256_value(record['observation_id'])[:16]}"
                provenance.append(
                    {
                        "evidence_id": evidence_id,
                        "producer": self.stage_id,
                        "source_type": "OCR_AND_IMAGE_GEOMETRY",
                        "source_ref": str(context_path.resolve()),
                        "source_hash": image_hash,
                        "page": page,
                        "bbox": record["bbox"],
                        "field_paths": ["data.observations"],
                        "notes": f"OCR word plus skeleton endpoint geometry from {crop_origin}; status={status}; nearest_structure_distance={nearest_distance:.4f}.",
                    }
                )
                if status == "GEOMETRY_REQUIRED":
                    unresolved.append({"observation_id": record["observation_id"], "segment_id": record["segment_id"], "figure_id": figure_id, "status": status, "reason": "ENDPOINT_OR_STRUCTURE_BINDING_AMBIGUOUS"})

        close_ocr = getattr(self.ocr_provider, "close", None)
        if callable(close_ocr):
            close_ocr()
        summary = Counter(str(item["geometry_status"]) for item in records)
        configured_failures = [row for row in backend_rows if row.get("status") not in {"CANDIDATES_AVAILABLE", "NO_TEXT"}]
        if not records and configured_failures:
            document_status, module_status = "OCR_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
            summary[document_status] = 1
        elif not records:
            document_status, module_status = "NO_SYMBOLS_DETECTED", ModuleStatus.NO_DATA
            summary[document_status] = 1
        elif unresolved:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "GEOMETRY_CONFIRMED", ModuleStatus.SUCCESS
        data = {
            "document_id": document_id,
            "source_segments_path": str(source_path),
            "observer_version": OBSERVER_VERSION,
            "ocr_backend": {"segments": backend_rows, "configured": bool(self.settings.ocr_command)},
            "observations": records,
            "unresolved_objects": unresolved,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
        }
        atomic_write_json(output_path, data)
        return ModuleExecution(
            status=module_status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "selected_segment_count": len(selected),
                "observation_count": len(records),
                "geometry_required_count": sum(item["geometry_status"] == "GEOMETRY_REQUIRED" for item in records),
                "ocr_backend_call_count": len(backend_rows),
            },
        )
