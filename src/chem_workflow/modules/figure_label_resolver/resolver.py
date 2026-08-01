"""Figure-wide, evidence-first compound-label resolution.

The resolver deliberately separates label observation from global matching.  A
printed token is not a compound identity until its visual evidence, type and
one-to-one geometry are all unique.  It never creates SMILES or changes any
release gate.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
from typing import Any, Protocol

from PIL import Image, ImageDraw, ImageOps

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.figure_labels import (
    FIGURE_LABELS_SCHEMA,
    FIGURE_LAYOUT_SCHEMA,
    FIGURE_TEXT_LINES_SCHEMA,
    LABEL_RESOLUTION_REPORT_SCHEMA,
    LABEL_REVIEW_QUEUE_SCHEMA,
    RESULT_LINE_TOKENS_SCHEMA,
    SCHEMA_NAME,
    SCOPE_CARD_CENSUS_SCHEMA,
    SCOPE_CARD_REGIONS_SCHEMA,
    SCOPE_CARDS_SCHEMA,
    SCOPE_RESOLUTION_REPORT_SCHEMA,
    STRUCTURE_REDETECTION_RESULTS_SCHEMA,
    STRUCTURE_REDETECTION_TASKS_SCHEMA,
    STRUCTURE_LABEL_MAPPING_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus

from chem_workflow.modules.figure_label_resolver.general import (
    bbox,
    build_exclusion_masks,
    build_layout,
    center,
    classify_label,
    generate_label_rois,
    intersects,
    iou,
    normalise_label,
    overlap_fraction,
    resolve_global_mapping,
    sequence_hints,
)
from chem_workflow.modules.figure_label_resolver.scope_record_assembler import ScopeRecordAssembler
from chem_workflow.modules.figure_label_resolver.structure_detector_adapter import (
    DisabledStructureDetector,
    JsonlPersistentLocalStructureDetector,
    RemoteStructureDetector,
    StructureDetectorAdapter,
)
from chem_workflow.modules.topology_parser.openchemie_adapter import OpenChemIEImageCandidateProvider


RESOLVER_VERSION = "figure-label-resolver-3.2.1"
NORMALIZATION_RULE_VERSION = "generic-label-normalization-3.0.0"
# OCR is a Figure-wide text detector here, not a compound-number guesser.  It
# therefore retains result and condition punctuation so those tokens can be
# explicitly classified and rejected instead of being silently truncated.
_GLOBAL_TEXT_ALLOWLIST = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-'()%.°/+"
_LABEL_TOKEN_ALLOWLIST = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-'()"


@dataclass(frozen=True)
class FigureLabelSettings:
    document_layout_path: Path
    reaction_topology_path: Path
    structure_segments_path: Path | None = None
    ocr_command: tuple[str, ...] = ()
    ocr_timeout_seconds: int = 60
    ocr_scale: int = 1
    figure_ids: tuple[str, ...] = ()
    segment_ids: tuple[str, ...] = ()
    binding_min_score: float = 0.42
    binding_min_margin: float = 0.10
    minimum_label_confidence: float = 0.60
    structure_redetect_endpoint: str | None = None
    structure_detector_command: tuple[str, ...] = ()
    render_visualization: bool = True
    ocr_checkpoint_every: int = 5
    resume_partial: bool = True


class LabelOcrProvider(Protocol):
    def detect(self, request: dict[str, object]) -> tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]: ...


class DisabledLabelOcr:
    def detect(self, request: dict[str, object]) -> tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]:
        del request
        return "NOT_CONFIGURED", [], {"name": "LOCAL_LABEL_OCR", "status": "NOT_CONFIGURED"}, [{"code": "LABEL_OCR_NOT_CONFIGURED", "message": "No local label OCR worker was configured; no label was fabricated.", "severity": "WARNING", "details": {}}]


class JsonCommandLabelOcr:
    """Strict UTF-8 JSONL adapter for a persistent label OCR worker."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int) -> None:
        self.command, self.timeout_seconds = command, timeout_seconds
        self._process: subprocess.Popen[bytes] | None = None
        self._output: queue.Queue[bytes | None] | None = None

    def _failure(self, status: str, code: str, message: str) -> tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]:
        return status, [], {"name": "LOCAL_LABEL_OCR", "status": status, "command": list(self.command)}, [{"code": code, "message": message, "severity": "WARNING", "details": {}}]

    def _parse(self, payload: dict[str, object]) -> tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]:
        status = str(payload.get("status") or "INVALID_OUTPUT")
        words = [dict(item) for item in payload.get("words", []) if isinstance(item, dict)] if isinstance(payload.get("words"), list) else []
        if status == "CANDIDATES_AVAILABLE" and not words:
            return self._failure("INVALID_OUTPUT", "LABEL_OCR_EMPTY_SUCCESS", "OCR claimed success but emitted no word boxes.")
        error = payload.get("error")
        issues = ([{"code": "LABEL_OCR_WORKER_ERROR", "message": str(error)[:500], "severity": "WARNING", "details": {"status": status}}] if isinstance(error, str) and error else [])
        return status, words, {"name": str(payload.get("engine") or "LOCAL_LABEL_OCR"), "status": status, "command": list(self.command), "runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}}, issues

    def detect(self, request: dict[str, object]) -> tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]:
        if not self.command:
            return self._failure("NOT_CONFIGURED", "LABEL_OCR_NOT_CONFIGURED", "No OCR command was configured.")
        environment = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            result = subprocess.run(list(self.command), input=json.dumps(request, ensure_ascii=False), stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="strict", timeout=self.timeout_seconds, check=False, env=environment)
        except subprocess.TimeoutExpired:
            return self._failure("OCR_TIMEOUT", "LABEL_OCR_TIMEOUT", "Local label OCR timed out.")
        except (OSError, UnicodeError) as exc:
            return self._failure("OCR_FAILED", "LABEL_OCR_RUNNER_FAILED", f"Unable to execute local label OCR: {type(exc).__name__}: {exc}")
        if result.returncode != 0:
            return self._failure("OCR_FAILED", "LABEL_OCR_RUNNER_FAILED", (result.stderr or result.stdout or "OCR worker failed.").strip()[:500])
        try:
            payload = json.loads(result.stdout)
        except (json.JSONDecodeError, UnicodeError):
            return self._failure("INVALID_OUTPUT", "LABEL_OCR_INVALID_OUTPUT", "OCR worker did not return a UTF-8 JSON object.")
        return self._parse(payload) if isinstance(payload, dict) else self._failure("INVALID_OUTPUT", "LABEL_OCR_INVALID_OUTPUT", "OCR worker returned a non-object JSON value.")

    def _start(self) -> tuple[subprocess.Popen[bytes], queue.Queue[bytes | None]]:
        if self._process is not None and self._process.poll() is None and self._output is not None:
            return self._process, self._output
        command = [*self.command]
        if "--serve" not in command:
            command.append("--serve")
        environment = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
        except OSError as exc:
            raise RuntimeError(f"Unable to start persistent OCR worker: {exc}") from exc
        assert process.stdin is not None and process.stdout is not None
        output: queue.Queue[bytes | None] = queue.Queue()

        def collect() -> None:
            try:
                for line in iter(process.stdout.readline, b""):
                    output.put(line)
            finally:
                output.put(None)

        thread = threading.Thread(target=collect, name="label-ocr-jsonl-reader", daemon=True)
        thread.start()
        self._process, self._output = process, output
        return process, output

    def close(self) -> None:
        process, self._process = self._process, None
        self._output = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.write(b'{"command":"shutdown"}\n')
                process.stdin.flush()
        except OSError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()

    def detect_many(self, requests: list[dict[str, object]], *, on_result: Any | None = None) -> list[tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]]:
        if not requests:
            return []
        try:
            process, output = self._start()
        except RuntimeError as exc:
            failure = self._failure("OCR_FAILED", "LABEL_OCR_RUNNER_FAILED", str(exc))
            return [failure for _ in requests]
        results: list[tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]] = []
        try:
            for index, request in enumerate(requests):
                try:
                    process.stdin.write(json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n")
                    process.stdin.flush()
                    raw = output.get(timeout=self.timeout_seconds)
                    payload = json.loads(raw.decode("utf-8", errors="strict")) if raw is not None else None
                    if not isinstance(payload, dict) or payload.get("request_id") != request.get("request_id"):
                        result = self._failure("INVALID_OUTPUT", "LABEL_OCR_REQUEST_ID_MISMATCH", "Persistent OCR worker response ID did not match the request.")
                    else:
                        result = self._parse(payload)
                except queue.Empty:
                    result = self._failure("OCR_TIMEOUT", "LABEL_OCR_TIMEOUT", "Persistent label OCR timed out for one bounded ROI.")
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    result = self._failure("OCR_FAILED", "LABEL_OCR_RUNNER_FAILED", f"Persistent OCR communication failed: {type(exc).__name__}: {exc}")
                results.append(result)
                if callable(on_result):
                    on_result(index, request, result)
        except Exception:
            self.close()
            raise
        return results


def _data(path: Path, expected_schema: str) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict) or value.get("schema_name") not in {None, expected_schema}:
        raise ValueError(f"{path} is not a {expected_schema} artifact.")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"{path} has no public data payload.")
    return data


def _as_box(value: object) -> tuple[float, float, float, float] | None:
    return bbox(value)


class FigureLabelResolver(BaseModule):
    stage_id = "figure_label_resolver"
    schema_name = SCHEMA_NAME
    output_schema = FIGURE_LABELS_SCHEMA
    public_artifact_filename = "figure_labels.json"

    def __init__(self, settings: FigureLabelSettings, *, ocr_provider: LabelOcrProvider | None = None, structure_redetect_provider: OpenChemIEImageCandidateProvider | StructureDetectorAdapter | None = None) -> None:
        self.settings = settings
        self.ocr_provider = ocr_provider or (JsonCommandLabelOcr(settings.ocr_command, settings.ocr_timeout_seconds) if settings.ocr_command else DisabledLabelOcr())
        if settings.structure_detector_command and settings.structure_redetect_endpoint:
            raise ValueError("Configure either a persistent local structure detector or a remote endpoint, not both.")
        self.structure_redetect_provider = structure_redetect_provider or (
            JsonlPersistentLocalStructureDetector(settings.structure_detector_command, settings.ocr_timeout_seconds)
            if settings.structure_detector_command else RemoteStructureDetector(settings.structure_redetect_endpoint, settings.ocr_timeout_seconds)
            if settings.structure_redetect_endpoint else DisabledStructureDetector()
        )
        self.scope_record_assembler = ScopeRecordAssembler()

    def empty_data(self) -> dict[str, Any]:
        unavailable = "unavailable"
        return {"document_id": unavailable, "source_layout_path": unavailable, "source_topology_path": unavailable, "source_segments_path": None, "resolver_version": RESOLVER_VERSION, "ocr_backend": {"name": "LOCAL_LABEL_OCR", "status": "NOT_RUN"}, "figure_layout_path": unavailable, "figure_text_lines_path": unavailable, "result_line_tokens_path": unavailable, "scope_card_census_path": unavailable, "scope_card_regions_path": unavailable, "structure_redetection_tasks_path": unavailable, "structure_redetection_results_path": unavailable, "scope_resolution_report_path": unavailable, "scope_cards_path": unavailable, "structure_label_mapping_path": unavailable, "label_review_queue_path": unavailable, "label_resolution_report_path": unavailable, "figure_label_resolution_report_path": unavailable, "labels": [], "bindings": [], "unresolved_objects": [], "visualization_paths": [], "status_summary": {"NO_LABELS_DETECTED": 1}, "document_status": "NO_LABELS_DETECTED"}

    @staticmethod
    def _structures(topology: dict[str, Any], segments: dict[str, Any] | None, figure_id: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        segment_boxes: list[tuple[float, float, float, float]] = []
        if segments is not None:
            for item in segments.get("segments", []):
                box = _as_box(item.get("bbox_figure")) if isinstance(item, dict) and item.get("figure_id") == figure_id else None
                if box is None or not isinstance(item.get("segment_id"), str):
                    continue
                segment_boxes.append(box)
                rows.append({"structure_id": str(item["segment_id"]), "segment_id": str(item["segment_id"]), "figure_object_id": item.get("figure_object_id") if isinstance(item.get("figure_object_id"), str) else None, "bbox": box})
        for item in topology.get("structure_objects", []):
            box = _as_box(item.get("bbox")) if isinstance(item, dict) and item.get("figure_id") == figure_id else None
            object_id = item.get("structure_object_id") if isinstance(item, dict) else None
            if box is None or not isinstance(object_id, str) or any(iou(box, existing) >= 0.45 for existing in segment_boxes):
                continue
            rows.append({"structure_id": object_id, "segment_id": None, "figure_object_id": object_id, "bbox": box})
        return sorted(rows, key=lambda row: (row["bbox"][1], row["bbox"][0], row["structure_id"]))

    @staticmethod
    def _regions(figure: dict[str, Any], reactions: list[dict[str, Any]], topology: dict[str, Any]) -> dict[str, list[list[float]]]:
        """Collect only evidence-backed non-label regions for one Figure."""

        figure_id = str(figure.get("figure_id") or "")
        groups: dict[str, list[list[float]]] = {"arrow_region": [], "condition_region": [], "result_text_region": [], "table_region": [], "caption_region": [], "native_text_region": []}
        arrow_objects = [item for item in topology.get("arrow_objects", []) if isinstance(item, dict) and item.get("figure_id") == figure_id]
        condition_objects = [item for item in topology.get("condition_regions", []) if isinstance(item, dict) and item.get("figure_id") == figure_id]
        for item in arrow_objects:
            box = _as_box(item.get("bbox"))
            if box is not None:
                groups["arrow_region"].append([round(value, 4) for value in box])
        for item in condition_objects:
            box = _as_box(item.get("bbox"))
            if box is not None:
                groups["condition_region"].append([round(value, 4) for value in box])
        for source in [figure, *reactions]:
            if not isinstance(source, dict):
                continue
            for key, value in source.items():
                lower = str(key).casefold()
                target = "arrow_region" if "arrow" in lower else "condition_region" if "condition" in lower else "result_text_region" if any(token in lower for token in ("yield", "ee", "result", "dr")) else "table_region" if "table" in lower else "caption_region" if "caption" in lower and "bbox" in lower else None
                if target is None:
                    continue
                values = value if isinstance(value, list) and value and isinstance(value[0], (list, tuple, dict)) else [value]
                for item in values:
                    box = _as_box(item.get("bbox") if isinstance(item, dict) else item)
                    if box is not None:
                        groups[target].append([round(value, 4) for value in box])
        return groups

    @staticmethod
    def _table_line_masks(image: Image.Image) -> list[dict[str, Any]]:
        """Find only long, thin Figure rules; ordinary bonds cannot qualify.

        This conservative raster check supplements topology table boxes.  It
        operates on a bounded downsample and requires a line to span a large
        portion of its row or column, so it cannot erase chemical strokes.
        """

        width, height = image.size
        scale = min(1.0, 1200.0 / max(width, height, 1))
        sample = ImageOps.grayscale(image)
        if scale < 1.0:
            sample = sample.resize((max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.BILINEAR)
        pixels = sample.load()
        masks: list[dict[str, Any]] = []
        min_horizontal = max(40, round(sample.width * 0.58))
        min_vertical = max(40, round(sample.height * 0.35))
        for y in range(sample.height):
            dark = sum(1 for x in range(sample.width) if pixels[x, y] < 85)
            if dark >= min_horizontal:
                source_y = y / scale if scale else y
                thickness = max(1.0, 2.0 / scale) if scale else 2.0
                masks.append({"mask_type": "TABLE_OR_RULE", "bbox": [0.0, round(max(0.0, source_y - thickness), 4), float(width), round(min(float(height), source_y + thickness), 4)], "source_id": f"raster-horizontal:{y}"})
        for x in range(sample.width):
            dark = sum(1 for y in range(sample.height) if pixels[x, y] < 85)
            if dark >= min_vertical:
                source_x = x / scale if scale else x
                thickness = max(1.0, 2.0 / scale) if scale else 2.0
                masks.append({"mask_type": "TABLE_OR_RULE", "bbox": [round(max(0.0, source_x - thickness), 4), 0.0, round(min(float(width), source_x + thickness), 4), float(height)], "source_id": f"raster-vertical:{x}"})
        return masks

    def _native_words(self, layout: dict[str, Any], figure: dict[str, Any]) -> list[dict[str, Any]]:
        source, page_number, figure_box = layout.get("source_file"), figure.get("page_number"), _as_box(figure.get("page_bbox"))
        if not isinstance(source, str) or not Path(source).is_file() or not isinstance(page_number, int) or figure_box is None:
            return []
        try:
            import fitz  # type: ignore[import-not-found]
            document = fitz.open(source)
            if not 1 <= page_number <= len(document):
                document.close()
                return []
            page = document[page_number - 1]
            raw = page.get_text("dict")
            document.close()
        except Exception:
            return []
        width, height = int(figure["image_width"]), int(figure["image_height"])
        page_width, page_height = figure_box[2] - figure_box[0], figure_box[3] - figure_box[1]
        result: list[dict[str, Any]] = []
        for block in raw.get("blocks", []) if isinstance(raw, dict) else []:
            if not isinstance(block, dict):
                continue
            for line in block.get("lines", []) if isinstance(block.get("lines"), list) else []:
                if not isinstance(line, dict):
                    continue
                for span in line.get("spans", []) if isinstance(line.get("spans"), list) else []:
                    span_box = _as_box(span.get("bbox") if isinstance(span, dict) else None)
                    text = span.get("text") if isinstance(span, dict) else None
                    if span_box is None or not isinstance(text, str) or not text.strip() or not intersects(span_box, figure_box):
                        continue
                    clipped = (max(span_box[0], figure_box[0]), max(span_box[1], figure_box[1]), min(span_box[2], figure_box[2]), min(span_box[3], figure_box[3]))
                    image_box = (
                        max(0.0, (clipped[0] - figure_box[0]) / page_width * width), max(0.0, (clipped[1] - figure_box[1]) / page_height * height),
                        min(float(width), (clipped[2] - figure_box[0]) / page_width * width), min(float(height), (clipped[3] - figure_box[1]) / page_height * height),
                    )
                    if image_box[2] > image_box[0] and image_box[3] > image_box[1]:
                        result.append({"raw_text": text, "bbox": image_box, "confidence": 1.0, "source": "PDF_NATIVE_GLYPH", "preprocess_variant": "PDF_NATIVE_SPAN", "roi_bbox": None, "candidate_structure_ids": []})
        return result

    @staticmethod
    def _masked_global_input(*, image_path: Path, masks: list[dict[str, Any]], output_dir: Path) -> tuple[Path, Path]:
        """Persist an auditable exclusion mask and the exact fallback OCR input."""

        with Image.open(image_path) as raw:
            image = raw.convert("RGB")
        mask = Image.new("L", image.size, 0)
        mask_draw = ImageDraw.Draw(mask)
        for item in masks:
            box = _as_box(item.get("bbox")) if isinstance(item, dict) else None
            if box is not None:
                mask_draw.rectangle(box, fill=255)
        masked = image.copy()
        masked.paste((255, 255, 255), mask=mask)
        output_dir.mkdir(parents=True, exist_ok=True)
        input_path, mask_path = output_dir / "global_text_input.png", output_dir / "exclusion_mask.png"
        masked.save(input_path, format="PNG", optimize=False)
        mask.save(mask_path, format="PNG", optimize=False)
        return input_path, mask_path

    @staticmethod
    def _materialize_card_regions(*, image_path: Path, regions: list[dict[str, Any]], cards: list[dict[str, Any]], output_dir: Path) -> None:
        """Persist the exact card-region crops used for targeted recovery."""

        if not regions:
            return
        with Image.open(image_path) as source:
            image = source.convert("RGB")
        for region in regions:
            box = _as_box(region.get("bbox"))
            if box is None:
                continue
            x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
            x1, y1 = min(image.width, int(box[2] + 0.999)), min(image.height, int(box[3] + 0.999))
            if x1 <= x0 or y1 <= y0:
                region["overlap_status"] = "EMPTY_REGION"
                continue
            target = output_dir / str(region["figure_id"]) / f"{region['card_region_id']}.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            image.crop((x0, y0, x1, y1)).save(target, format="PNG", optimize=False)
            region["crop_path"] = str(target.resolve())
            region["region_sha256"] = sha256_file(target)
        by_id = {str(item["card_region_id"]): item for item in regions}
        for card in cards:
            region = by_id.get(str(card.get("card_region_id")))
            if region is not None:
                card["card_region_sha256"] = str(region["region_sha256"])

    def _redetect_from_result_anchors(self, *, figure: dict[str, Any], tasks: list[dict[str, Any]], output_dir: Path) -> list[dict[str, Any]]:
        """Run the configured real detector only on evidence-anchored crops.

        A returned box is a *candidate* structure region.  It is marked as
        pending normal segmentation/crop QC and therefore cannot release a
        Scope card or alter the production structure dependency graph.
        """

        if not tasks:
            return []
        image_path = Path(str(figure.get("image_path") or ""))
        if not image_path.is_file():
            for task in tasks:
                task["status"] = "STRUCTURE_MISSING_REVIEW_REQUIRED"
                task["reason"] = "FIGURE_IMAGE_MISSING"
            return []
        candidates: list[dict[str, Any]] = []
        with Image.open(image_path) as source:
            image = source.convert("RGB")
        for task in tasks:
            task.setdefault("requires_real_structure_detector", True)
            task.setdefault("requires_crop_qc", True)
            # A detector is deliberately bounded to the independently formed
            # card region.  ``search_bbox`` remains accepted only for legacy
            # test fixtures, never emitted by the current assembler.
            raw_box = _as_box(task.get("card_region") or task.get("search_bbox"))
            if raw_box is None:
                task["status"] = "STRUCTURE_MISSING_REVIEW_REQUIRED"
                task["reason"] = "INVALID_REDETECTION_SEARCH_REGION"
                continue
            x0, y0 = max(0, int(raw_box[0])), max(0, int(raw_box[1]))
            x1, y1 = min(image.width, int(raw_box[2] + 0.999)), min(image.height, int(raw_box[3] + 0.999))
            if x1 <= x0 or y1 <= y0:
                task["status"] = "STRUCTURE_MISSING_REVIEW_REQUIRED"
                task["reason"] = "EMPTY_REDETECTION_SEARCH_REGION"
                continue
            crop_path = output_dir / str(task["figure_id"]) / str(task["task_id"]) / "source_crop.png"
            crop_path.parent.mkdir(parents=True, exist_ok=True)
            image.crop((x0, y0, x1, y1)).save(crop_path, format="PNG", optimize=False)
            crop_hash = sha256_file(crop_path)
            task.update({"local_crop_path": str(crop_path.resolve()), "local_crop_sha256": crop_hash, "local_crop_origin": [x0, y0], "local_crop_scale": 1, "detector_invoked": False})
            request = {"request_id": task["task_id"], "image_path": str(crop_path.resolve()), "image_sha256": crop_hash, "source_figure_bbox": [x0, y0, x1, y1], "purpose": "RESULT_LINE_ANCHORED_STRUCTURE_REDETECTION"}
            detector = self.structure_redetect_provider
            if hasattr(detector, "detect"):
                response = detector.detect(request)  # type: ignore[union-attr]
            else:
                # Compatibility only for explicit injected adapters used by
                # tests/integrators.  Production settings always instantiate
                # a StructureDetectorAdapter above.
                response = detector.extract(request)  # type: ignore[union-attr]
            task["detector_backend"] = response.backend
            task["detector_issues"] = response.issues
            task["detector_input_sha256"] = crop_hash
            task["detector_invoked"] = response.status != "STRUCTURE_DETECTOR_UNAVAILABLE"
            if response.status not in {"CANDIDATES_AVAILABLE", "CANDIDATES_PARTIAL"}:
                task["status"] = "STRUCTURE_DETECTOR_UNAVAILABLE" if response.status == "STRUCTURE_DETECTOR_UNAVAILABLE" else "STRUCTURE_MISSING_REVIEW_REQUIRED"
                task["reason"] = f"REDETECTOR_{response.status}"
                continue
            task_candidates: list[str] = []
            for index, region in enumerate(response.structure_regions):
                local_box = _as_box(region.get("bbox") if isinstance(region, dict) else None)
                if local_box is None:
                    continue
                # The endpoint contract reports pixels in its supplied crop.
                figure_box = (local_box[0] + x0, local_box[1] + y0, local_box[2] + x0, local_box[3] + y0)
                if figure_box[0] < 0 or figure_box[1] < 0 or figure_box[2] > image.width or figure_box[3] > image.height:
                    continue
                structure_id = f"redetected-{sha256_value({'task': task['task_id'], 'bbox': figure_box})[:16]}"
                candidates.append({"structure_id": structure_id, "segment_id": None, "figure_object_id": None, "bbox": figure_box, "redetected_pending_qc": True, "crop_qc_status": "PENDING_FORMAL_PIPELINE", "redetection_task_id": task["task_id"]})
                task_candidates.append(structure_id)
            if task_candidates:
                task["status"] = "STRUCTURE_REDETECTED_FROM_RESULT_ANCHOR"
                task["candidate_structure_ids"] = task_candidates
                task["crop_qc_status"] = "PENDING_FORMAL_PIPELINE"
                task["reason"] = "REAL_DETECTOR_CANDIDATE_REQUIRES_SEGMENTATION_AND_CROP_QC"
            else:
                task["status"] = "STRUCTURE_MISSING_REVIEW_REQUIRED"
                task["reason"] = "REDETECTOR_RETURNED_NO_STRUCTURE_REGION"
        return candidates

    @staticmethod
    def _word_to_figure(word: dict[str, object], *, width: int, height: int, origin: tuple[float, float]) -> tuple[str, tuple[float, float, float, float], float] | None:
        raw = word.get("text", word.get("label"))
        box = _as_box(word.get("bbox"))
        if not isinstance(raw, str) or not raw.strip() or box is None:
            return None
        coordinate = str(word.get("coordinate_system") or "FIGURE_IMAGE_PX_TOP_LEFT").upper()
        if coordinate in {"NORMALIZED_TOP_LEFT", "NORMALIZED_0_1"}:
            box = (box[0] * width, box[1] * height, box[2] * width, box[3] * height)
        elif coordinate in {"CROP_IMAGE_PX_TOP_LEFT", "ROI_IMAGE_PX_TOP_LEFT"}:
            box = (box[0] + origin[0], box[1] + origin[1], box[2] + origin[0], box[3] + origin[1])
        if box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
            return None
        confidence = word.get("confidence", word.get("ocr_confidence", 0.0))
        value = float(confidence) if isinstance(confidence, (float, int)) and 0 <= float(confidence) <= 1 else 0.0
        return raw, box, value

    @staticmethod
    def _composite_label_prefix(raw_text: str) -> tuple[str, float] | None:
        """Find a directly read leading token before a visible qualifier.

        This is not sequence inference: the token is a literal OCR observation
        in the same Figure-wide text box.  Its proportional crop is only a
        follow-up image request; the crop must independently OCR back to the
        same token before it can participate in global matching.
        """

        import re

        qualified = re.match(
            r"^(?P<prefix>[A-Za-z0-9][A-Za-z0-9'()\-]{0,31}?)(?=\s*(?:[/,:;]\s*)?\(\s*\d+(?:\.\d+)?\s*(?:equiv|mol%|mmol|ml|μl)\b)",
            raw_text,
            re.I,
        )
        if qualified is not None:
            prefix = str(qualified.group("prefix"))
            boundary = qualified.end("prefix")
        else:
            metric = re.search(r"[.,;:/\s]*\d+(?:\.\d+)?\s*%", raw_text)
            if metric is None or metric.start() <= 0:
                return None
            prefix = raw_text[:metric.start()].rstrip(".,;:/ -")
            boundary = metric.start()
        normalized, _ = normalise_label(prefix)
        if normalized is None:
            return None
        visible_fraction = max(0.05, min(0.9, boundary / max(len(raw_text), 1)))
        return prefix, visible_fraction

    @staticmethod
    def _aggregate(figure_id: str, page_number: int, candidates: list[dict[str, Any]], *, structures: list[dict[str, Any]], regions: dict[str, list[list[float]]]) -> list[dict[str, Any]]:
        groups: list[list[dict[str, Any]]] = []
        for candidate in sorted(candidates, key=lambda item: (-float(item["confidence"]), item["bbox"][1], item["bbox"][0])):
            # A second-pass token confirmation is deliberately a tight crop
            # nested inside its lower-confidence Figure-wide OCR box.  IoU
            # alone is small in that legitimate case, so also merge near-full
            # containment.  This remains geometry-only: touching or merely
            # adjacent text boxes do not satisfy the 0.90 containment rule.
            matching = next(
                (
                    group
                    for group in groups
                    if iou(candidate["bbox"], group[0]["bbox"]) >= 0.45
                    or max(
                        overlap_fraction(candidate["bbox"], group[0]["bbox"]),
                        overlap_fraction(group[0]["bbox"], candidate["bbox"]),
                    ) >= 0.90
                ),
                None,
            )
            if matching is None:
                groups.append([candidate])
            else:
                matching.append(candidate)
        labels: list[dict[str, Any]] = []
        for group in groups:
            normalized_candidates = [item for item in group if isinstance(item.get("normalized_text"), str)]
            weights: Counter[str] = Counter()
            variants: defaultdict[str, set[str]] = defaultdict(set)
            for item in normalized_candidates:
                value = str(item["normalized_text"])
                weights[value] += float(item["confidence"])
                variants[value].add(str(item["preprocess_variant"]))
            chosen = max(weights, key=lambda value: (weights[value], value)) if weights else None
            conflicting = len(weights) > 1 and len({value for value, weight in weights.items() if weight >= max(weights.values()) * 0.75}) > 1
            # A global OCR observation may contain both an instance number
            # and its yield/ee (for example ``1 95% yield``).  When the
            # bounded token-confirmation pass then reads the leading ``1``,
            # that tight, independently read token is the label evidence;
            # the composite observation remains available to the result-line
            # assembler.  Selecting the first equal-confidence whole line
            # here would incorrectly classify the confirmed token as result
            # text and make an otherwise unambiguous template label fail
            # mapping.
            direct_label_candidates = [
                item
                for item in group
                if chosen is not None
                and item.get("normalized_text") == chosen
                and normalise_label(str(item.get("raw_text") or ""))[0] == chosen
            ]
            if direct_label_candidates:
                winner = max(
                    direct_label_candidates,
                    key=lambda item: (
                        float(item["confidence"]),
                        1 if item.get("preprocess_variant") == "GLOBAL_TEXT_TOKEN_CONFIRMATION" else 0,
                        -((float(item["bbox"][2]) - float(item["bbox"][0])) * (float(item["bbox"][3]) - float(item["bbox"][1]))),
                    ),
                )
            else:
                winner = max(group, key=lambda item: float(item["confidence"]))
            evidence_status = "LABEL_CONFLICT" if conflicting else "MULTIVARIANT_OCR_CONFIRMED" if chosen is not None and len(variants[chosen]) >= 2 else "DIRECT_OCR_CONFIRMED" if chosen is not None else "LABEL_UNRESOLVED"
            label_type = classify_label(raw_text=str(winner["raw_text"]), normalized=chosen, box=winner["bbox"], structures=structures, regions=regions)
            if label_type not in {"COMPOUND_LABEL", "PRODUCT_LABEL", "REACTANT_LABEL", "INTERMEDIATE_LABEL"} and evidence_status != "LABEL_CONFLICT":
                evidence_status = "LABEL_UNRESOLVED"
            label_id = f"figure-label-{sha256_value({'figure': figure_id, 'bbox': winner['bbox'], 'raw': winner['raw_text']})[:16]}"
            source = "PDF_NATIVE_GLYPH" if any(item["source"] == "PDF_NATIVE_GLYPH" for item in group) else "GLOBAL_FIGURE_OCR" if any(item["source"] == "GLOBAL_FIGURE_OCR" for item in group) else "LOCAL_LABEL_OCR"
            refs = [f"{label_id}:candidate:{index + 1}" for index in range(len(group))]
            ocr_candidates = [{"raw_text": str(item["raw_text"]), "normalized_text": item.get("normalized_text"), "ocr_confidence": round(float(item["confidence"]), 6), "preprocess_variant": str(item["preprocess_variant"]), "roi_path": str(item["roi_path"]), "roi_sha256": str(item["roi_sha256"]), "rule_match": str(item["rule_match"]), "rejection_reason": item.get("rejection_reason"), "bbox": [round(value, 4) for value in item["bbox"]]} for item in group]
            labels.append({
                "label_id": label_id, "figure_id": figure_id, "page_number": page_number, "raw_text": str(winner["raw_text"]), "normalized_text": chosen,
                "label_type": label_type, "bbox": [round(value, 4) for value in winner["bbox"]], "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                "ocr_candidates": ocr_candidates, "evidence_status": evidence_status, "confidence": round(float(winner["confidence"]), 6), "evidence_refs": refs,
                "label_observation_id": label_id, "label_raw": str(winner["raw_text"]), "label_normalized": chosen, "source": source,
                "roi_bbox": [round(value, 4) for value in winner["roi_bbox"]] if winner.get("roi_bbox") is not None else None, "status": evidence_status,
                "candidate_structure_ids": sorted({str(identifier) for item in group for identifier in item.get("candidate_structure_ids", [])}),
            })
        return labels

    @staticmethod
    def _role_lookup(topology_reactions: list[dict[str, Any]]) -> dict[str, str]:
        roles: defaultdict[str, set[str]] = defaultdict(set)
        for reaction in topology_reactions:
            for identifier in reaction.get("reactant_object_ids", []):
                if isinstance(identifier, str):
                    roles[identifier].add("REACTANT")
            for identifier in reaction.get("product_object_ids", []):
                if isinstance(identifier, str):
                    roles[identifier].add("PRODUCT")
        return {identifier: next(iter(values)) if len(values) == 1 else "UNKNOWN" for identifier, values in roles.items()}

    @staticmethod
    def _render(figure: dict[str, Any], structures: list[dict[str, Any]], masks: list[dict[str, Any]], labels: list[dict[str, Any]], mappings: list[dict[str, Any]], layout: dict[str, Any], output: Path, scope_cards: list[dict[str, Any]] | None = None) -> None:
        try:
            image = Image.open(Path(str(figure["image_path"]))).convert("RGB")
        except OSError:
            return
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        mask_draw = ImageDraw.Draw(overlay)
        for item in masks:
            box = _as_box(item.get("bbox")) if isinstance(item, dict) else None
            if box is not None:
                mask_draw.rectangle(box, fill=(70, 70, 70, 74), outline=(70, 70, 70, 180), width=1)
        image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
        draw = ImageDraw.Draw(image)
        for structure in structures:
            draw.rectangle(structure["bbox"], outline="#1976d2", width=2)
        for baseline in layout.get("regions", {}).get("label_baselines", []):
            if isinstance(baseline, dict) and isinstance(baseline.get("baseline_y"), (int, float)):
                draw.line((0, float(baseline["baseline_y"]), image.width, float(baseline["baseline_y"])), fill="#f9a825", width=1)
        colours = {"DIRECT_OCR_CONFIRMED": "#2e7d32", "MULTIVARIANT_OCR_CONFIRMED": "#2e7d32", "GEOMETRY_CONFIRMED": "#2e7d32", "LABEL_CONFLICT": "#c62828", "LABEL_UNRESOLVED": "#ef6c00"}
        by_label = {row["label_id"]: row for row in labels}
        by_structure = {row["structure_id"]: row for row in structures}
        for label in labels:
            is_rejected = str(label.get("label_type")) not in {"COMPOUND_LABEL", "PRODUCT_LABEL", "REACTANT_LABEL", "INTERMEDIATE_LABEL", "STEP_LABEL"}
            colour = "#b71c1c" if is_rejected else "#1565c0" if label.get("source") == "PDF_NATIVE_GLYPH" else colours.get(str(label["evidence_status"]), "#6a1b9a")
            draw.rectangle(label["bbox"], outline=colour, width=2)
            draw.text((label["bbox"][0], label["bbox"][1]), str(label.get("normalized_text") or label["raw_text"]), fill=colour)
        for mapping in mappings:
            if mapping.get("mapping_status") != "MAPPING_CONFIRMED":
                continue
            label, structure = by_label.get(str(mapping["label_id"])), by_structure.get(str(mapping.get("segment_id") or mapping.get("figure_object_id") or mapping.get("structure_object_id")))
            if label is not None and structure is not None:
                draw.line((*((label["bbox"][0] + label["bbox"][2]) / 2, (label["bbox"][1] + label["bbox"][3]) / 2), *((structure["bbox"][0] + structure["bbox"][2]) / 2, (structure["bbox"][1] + structure["bbox"][3]) / 2)), fill="#2e7d32", width=2)
        for card in scope_cards or []:
            card_region = _as_box(card.get("card_region"))
            if card_region is not None:
                draw.rectangle(card_region, outline="#6a1b9a", width=1)
            line_box = _as_box(card.get("result_line_region"))
            if line_box is None:
                continue
            confirmed = card.get("mapping_status") == "INSTANCE_CONFIRMED"
            colour = "#00695c" if confirmed else "#ef6c00" if card.get("mapping_status") == "INSTANCE_REVIEW_REQUIRED" else "#c62828"
            draw.rectangle(line_box, outline=colour, width=2)
            draw.text((line_box[0], line_box[1]), str(card.get("compound_label") or "?"), fill=colour)
            structure = by_structure.get(str(card.get("structure_object_id")))
            if structure is not None:
                draw.line((*center(line_box), *center(structure["bbox"])), fill=colour, width=2)
        output.parent.mkdir(parents=True, exist_ok=True)
        image.save(output, format="PNG", optimize=False)

    @staticmethod
    def _contact_sheet(*, figure: dict[str, Any], structure: dict[str, Any] | None, labels: list[dict[str, Any]], masks: list[dict[str, Any]], layout: dict[str, Any], output: Path) -> None:
        """Create a bounded review package, never an automatic decision."""

        try:
            image = Image.open(Path(str(figure["image_path"]))).convert("RGB")
        except OSError:
            return
        if structure is not None:
            target = structure["bbox"]
            radius_x, radius_y = target[2] - target[0], target[3] - target[1]
            local_window = (max(0.0, target[0] - radius_x), max(0.0, target[1] - radius_y), min(float(image.width), target[2] + radius_x), min(float(image.height), target[3] + radius_y))
            nearby = [box for item in labels if (box := bbox(item.get("bbox"))) is not None and intersects(box, local_window)]
            boxes = [target, *[item for item in nearby if item is not None]]
            x0, y0 = max(0.0, min(item[0] for item in boxes) - 32), max(0.0, min(item[1] for item in boxes) - 32)
            x1, y1 = min(float(image.width), max(item[2] for item in boxes) + 32), min(float(image.height), max(item[3] for item in boxes) + 32)
            local = image.crop((int(x0), int(y0), int(x1), int(y1)))
        else:
            x0 = y0 = 0.0
            local = image.copy()
        max_width, max_height = 1200, 800
        scale = min(max_width / max(local.width, 1), max_height / max(local.height, 1), 1.0)
        if scale < 1.0:
            local = local.resize((max(1, round(local.width * scale)), max(1, round(local.height * scale))), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(local)
        for item in masks:
            box = _as_box(item.get("bbox")) if isinstance(item, dict) else None
            if box is not None and intersects(box, (x0, y0, x0 + local.width / scale, y0 + local.height / scale)):
                draw.rectangle(((box[0] - x0) * scale, (box[1] - y0) * scale, (box[2] - x0) * scale, (box[3] - y0) * scale), outline="#616161", width=1)
        if structure is not None:
            box = structure["bbox"]
            draw.rectangle(((box[0] - x0) * scale, (box[1] - y0) * scale, (box[2] - x0) * scale, (box[3] - y0) * scale), outline="#1976d2", width=2)
        for label in labels:
            box = _as_box(label.get("bbox"))
            if box is not None and intersects(box, (x0, y0, x0 + local.width / scale, y0 + local.height / scale)):
                colour = "#b71c1c" if str(label.get("label_type")) not in {"COMPOUND_LABEL", "PRODUCT_LABEL", "REACTANT_LABEL", "INTERMEDIATE_LABEL", "STEP_LABEL"} else "#6a1b9a"
                draw.rectangle(((box[0] - x0) * scale, (box[1] - y0) * scale, (box[2] - x0) * scale, (box[3] - y0) * scale), outline=colour, width=2)
                draw.text(((box[0] - x0) * scale, (box[1] - y0) * scale), str(label.get("normalized_text") or label.get("raw_text") or "?"), fill=colour)
        output.parent.mkdir(parents=True, exist_ok=True)
        local.save(output, format="PNG", optimize=False)

    @staticmethod
    def _load_partial_progress(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {"version": 3, "requests": {}}
        try:
            value = load_json(path)
        except Exception:
            return {"version": 3, "requests": {}}
        return value if isinstance(value, dict) and value.get("version") == 3 and isinstance(value.get("requests"), dict) else {"version": 3, "requests": {}}

    @staticmethod
    def _write_partial_progress(path: Path, progress: dict[str, Any], *, figure_id: str, total: int) -> None:
        atomic_write_json(path, {**progress, "partial": True, "figure_id": figure_id, "total_roi_count": total, "completed_roi_count": len(progress["requests"]), "updated_at_monotonic": round(time.monotonic(), 6)})

    @staticmethod
    def _worker_load_count(rows: list[dict[str, Any]]) -> int:
        values = [row.get("runtime") for row in rows if isinstance(row.get("runtime"), dict)]
        return max((int(item.get("model_load_count", 0)) for item in values if isinstance(item.get("model_load_count"), int)), default=0)

    def _write_sidecar(self, *, context: Any, path: Path, schema_name: str, schema: dict[str, Any], status: ModuleStatus, data: dict[str, Any], provenance: list[dict[str, Any]], input_hashes: dict[str, str]) -> None:
        artifact = make_artifact(schema_name=schema_name, run_id=context.run_id, stage_id=self.stage_id, status=status, data=data, producer_version=RESOLVER_VERSION, provenance=provenance, input_fingerprints=input_hashes, model_weight_sha256={})
        validate_artifact(artifact, schema)
        atomic_write_json(path, artifact)

    @staticmethod
    def _compact_review_items(
        items: list[dict[str, Any]],
        *,
        layout_path: Path,
        layout_sha256: str,
        audit_path: Path,
        audit_sha256: str,
    ) -> list[dict[str, Any]]:
        """Keep review packets bounded without dropping their evidence.

        The old implementation copied the complete Figure layout and the
        complete rejected-OCR list into every review item.  A paper with many
        unresolved tokens therefore produced a quadratic-sized JSON queue and
        could spend many minutes writing a single atomic temporary file.  The
        complete evidence remains in the formal layout/report sidecars; each
        packet now carries content-addressed references to those sidecars.
        """

        layout_ref = {"path": str(layout_path.resolve()), "sha256": layout_sha256}
        audit_ref = {"path": str(audit_path.resolve()), "sha256": audit_sha256}
        compact: list[dict[str, Any]] = []
        for item in items:
            row = dict(item)
            row.pop("layout", None)
            row.pop("rejected_ocr_words", None)
            row["layout_ref"] = {**layout_ref, "figure_id": row.get("figure_id")}
            row["figure_audit_ref"] = {**audit_ref, "figure_id": row.get("figure_id")}
            row["review_context_version"] = "SIDECAR_REFERENCES_V1"
            row["omitted_inline_context"] = ["layout", "rejected_ocr_words"]
            compact.append(row)
        return compact

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        layout_path, topology_path = self.settings.document_layout_path.resolve(), self.settings.reaction_topology_path.resolve()
        segment_path = self.settings.structure_segments_path.resolve() if self.settings.structure_segments_path else None
        layout, topology = _data(layout_path, "chem_workflow.document_layout"), _data(topology_path, "chem_workflow.reaction_topology")
        segments = _data(segment_path, "chem_workflow.structure_segments") if segment_path else None
        document_ids = {str(item.get("document_id")) for item in (layout, topology, segments) if isinstance(item, dict)}
        if len(document_ids) != 1 or "None" in document_ids:
            raise ValueError("document_layout, reaction_topology, and structure_segments must share a document_id.")
        document_id = document_ids.pop()
        context.prepare()
        stage_dir = context.artifact_dir / self.stage_id
        progress_path = stage_dir / "figure_label_ocr.partial.json"
        progress = self._load_partial_progress(progress_path) if self.settings.resume_partial else {"version": 3, "requests": {}}
        if progress.get("version") != 3:
            progress = {"version": 3, "requests": {}}
        labels: list[dict[str, Any]] = []
        bindings: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        backend_rows: list[dict[str, Any]] = []
        layouts: list[dict[str, Any]] = []
        text_detection_records: list[dict[str, Any]] = []
        figure_text_audit: list[dict[str, Any]] = []
        visualizations: list[str] = []
        review_items: list[dict[str, Any]] = []
        figure_text_lines: list[dict[str, Any]] = []
        result_line_tokens: list[dict[str, Any]] = []
        scope_card_census: list[dict[str, Any]] = []
        scope_card_regions: list[dict[str, Any]] = []
        scope_cards: list[dict[str, Any]] = []
        redetection_tasks: list[dict[str, Any]] = []
        redetection_results: list[dict[str, Any]] = []
        role_lookup = self._role_lookup([row for row in topology.get("figure_reactions", []) if isinstance(row, dict)])

        for figure in topology.get("figures", []):
            if not isinstance(figure, dict) or not isinstance(figure.get("figure_id"), str):
                continue
            figure_id = str(figure["figure_id"])
            if self.settings.figure_ids and figure_id not in self.settings.figure_ids:
                continue
            image_path = Path(str(figure.get("image_path") or ""))
            if not image_path.is_file():
                unresolved.append({"figure_id": figure_id, "status": "LABEL_UNRESOLVED", "reason": "FIGURE_IMAGE_MISSING"})
                continue
            with Image.open(image_path) as source_image:
                width, height = source_image.size
            structures = self._structures(topology, segments, figure_id)
            if self.settings.segment_ids:
                requested = set(self.settings.segment_ids)
                structures = [row for row in structures if row.get("segment_id") in requested]
            figure_reactions = [row for row in topology.get("figure_reactions", []) if isinstance(row, dict) and row.get("figure_id") == figure_id]
            region_map = self._regions(figure, figure_reactions, topology)
            image_hash = sha256_file(image_path)
            candidates = self._native_words(layout, figure)
            for candidate in candidates:
                candidate.update({"normalized_text": normalise_label(str(candidate["raw_text"]))[0], "rule_match": normalise_label(str(candidate["raw_text"]))[1], "rejection_reason": None, "roi_path": str(image_path.resolve()), "roi_sha256": image_hash})
            # Native PDF spans are authoritative text evidence.  Only when
            # they cannot uniquely bind every displayed structure do we use a
            # Figure-wide fallback detector; local structure-box OCR is never
            # the primary path.
            native_labels = self._aggregate(figure_id, int(figure["page_number"]), candidates, structures=structures, regions=region_map)
            native_layout = build_layout(figure_id=figure_id, structures=structures, topology_reactions=figure_reactions, exclusion_regions=region_map, text_boxes=native_labels)
            native_mappings, native_unresolved = resolve_global_mapping(labels=native_labels, structures=structures, layout=native_layout, min_score=self.settings.binding_min_score, min_margin=self.settings.binding_min_margin, min_evidence_confidence=self.settings.minimum_label_confidence)
            native_bound = {str(row.get("structure_object_id")) for row in native_mappings if row.get("mapping_status") == "MAPPING_CONFIRMED"}
            needs_global_ocr = bool(structures) and (len(native_bound) != len(structures) or bool(native_unresolved))
            native_boxes = [tuple(item["bbox"]) for item in candidates if _as_box(item.get("bbox")) is not None]
            with Image.open(image_path) as raw_image:
                raster_table_masks = self._table_line_masks(raw_image.convert("RGB"))
            masks = build_exclusion_masks(structures=structures, regions=region_map, native_text_boxes=native_boxes, width=width, height=height)
            masks.extend(raster_table_masks)
            region_map["native_text_region"] = [[round(value, 4) for value in item] for item in native_boxes]
            region_map["exclusion_masks"] = [list(item["bbox"]) for item in masks]
            global_dir = stage_dir / "global_text_detection" / figure_id
            global_input_path, mask_path = self._masked_global_input(image_path=image_path, masks=masks, output_dir=global_dir)
            global_input_hash = sha256_file(global_input_path)
            requests: list[dict[str, Any]] = []
            if needs_global_ocr:
                cache_key = sha256_value({"image_sha256": global_input_hash, "mask_sha256": sha256_file(mask_path), "figure_id": figure_id, "ocr_command": list(self.settings.ocr_command), "ocr_scale": self.settings.ocr_scale, "normalization_rule_version": NORMALIZATION_RULE_VERSION, "text_detection_mode": "GLOBAL_MASKED_FIGURE"})
                requests.append({"request_id": f"figure-text-ocr-{sha256_value({'figure': figure_id, 'sha': global_input_hash})[:16]}", "cache_key": cache_key, "figure_id": figure_id, "structure_id": "__FIGURE_TEXT_DETECTION__", "roi_id": f"figure-text-{figure_id}", "image_path": str(global_input_path.resolve()), "image_sha256": global_input_hash, "roi_bbox": [0, 0, width, height], "resize_factor": self.settings.ocr_scale, "coordinate_system_required": "CROP_IMAGE_PX_TOP_LEFT", "allowlist": _GLOBAL_TEXT_ALLOWLIST, "preprocess_variant": "GLOBAL_MASKED_RGB", "figure_roi_bbox": [0, 0, width, height], "requested": ["text", "bbox", "confidence"]})
                text_detection_records.append({"figure_id": figure_id, "roi_id": f"figure-text-{figure_id}", "structure_id": None, "direction": "GLOBAL", "bbox": [0, 0, width, height], "image_path": str(global_input_path.resolve()), "image_sha256": global_input_hash, "mask_path": str(mask_path.resolve()), "mask_sha256": sha256_file(mask_path), "preprocess_variant": "GLOBAL_MASKED_RGB", "page_number": int(figure["page_number"]), "overlaps_other_roi": False})
            missing = [row for row in requests if row["cache_key"] not in progress["requests"]]

            def store(index: int, request: dict[str, Any], result: tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]) -> None:
                status, words, backend, worker_issues = result
                progress["requests"][request["cache_key"]] = {"request_id": request["request_id"], "status": status, "words": words, "backend": backend, "issues": worker_issues}
                if (index + 1) % self.settings.ocr_checkpoint_every == 0 or index + 1 == len(missing):
                    self._write_partial_progress(progress_path, progress, figure_id=figure_id, total=len(requests))

            detect_many = getattr(self.ocr_provider, "detect_many", None)
            if missing and callable(detect_many):
                try:
                    result_rows = detect_many(missing, on_result=store)
                except TypeError:
                    result_rows = detect_many(missing)
            else:
                result_rows = [self.ocr_provider.detect(row) for row in missing]
            if len(result_rows) != len(missing):
                raise ValueError("OCR provider did not return one response per label ROI variant.")
            for index, (request, result) in enumerate(zip(missing, result_rows, strict=True)):
                if request["cache_key"] not in progress["requests"]:
                    store(index, request, result)
            rejected_ocr_words: list[dict[str, Any]] = []
            global_text_words: list[dict[str, Any]] = []
            for request in requests:
                response = progress["requests"].get(request["cache_key"], {})
                status = str(response.get("status") or "OCR_FAILED") if isinstance(response, dict) else "OCR_FAILED"
                words = response.get("words", []) if isinstance(response, dict) and isinstance(response.get("words"), list) else []
                backend = response.get("backend", {}) if isinstance(response, dict) and isinstance(response.get("backend"), dict) else {"name": "LOCAL_LABEL_OCR", "status": status}
                backend_rows.append({"figure_id": figure_id, "roi_id": request["roi_id"], "structure_id": request["structure_id"], "preprocess_variant": request["preprocess_variant"], "input_sha256": request["image_sha256"], "cache_key": request["cache_key"], "cache_hit": request not in missing, **backend})
                if isinstance(response, dict):
                    issues.extend(item for item in response.get("issues", []) if isinstance(item, dict))
                if status not in {"CANDIDATES_AVAILABLE", "NO_TEXT"}:
                    unresolved.append({"figure_id": figure_id, "segment_id": request["structure_id"], "status": "LABEL_UNRESOLVED", "reason": status, "preprocess_variant": request["preprocess_variant"]})
                    continue
                origin = (0.0, 0.0)
                for word in words:
                    parsed = self._word_to_figure(word, width=width, height=height, origin=origin)
                    if parsed is None:
                        continue
                    raw_text, word_box, confidence = parsed
                    overlapping_masks = [item for item in masks if _as_box(item.get("bbox")) is not None and overlap_fraction(word_box, _as_box(item["bbox"]) or word_box) >= 0.5]
                    if overlapping_masks:
                        rejected_ocr_words.append({"raw_text": raw_text, "bbox": [round(value, 4) for value in word_box], "reason": "OCR_WORD_OVERLAPS_EXCLUSION_MASK", "mask_types": sorted({str(item["mask_type"]) for item in overlapping_masks})})
                        continue
                    normalized, rule = normalise_label(raw_text)
                    candidates.append({"raw_text": raw_text, "normalized_text": normalized, "rule_match": rule, "rejection_reason": None if normalized is not None else rule, "bbox": word_box, "confidence": confidence, "source": "GLOBAL_FIGURE_OCR", "preprocess_variant": request["preprocess_variant"], "roi_bbox": [0, 0, width, height], "roi_path": request["image_path"], "roi_sha256": request["image_sha256"], "candidate_structure_ids": []})
                    global_text_words.append({"raw_text": raw_text, "bbox": word_box, "confidence": confidence})

            # A global detector may correctly locate a line yet return its
            # leading label and adjacent yield/ee as one word box.  Refine
            # only those detected composite boxes, never every structure.
            refinement_requests: list[dict[str, Any]] = []
            refinement_origin: dict[str, tuple[float, float]] = {}
            for observation in global_text_words:
                composite = self._composite_label_prefix(str(observation["raw_text"]))
                if composite is None:
                    continue
                observed_prefix, fraction = composite
                word_box = observation["bbox"]
                padding = max(2.0, min(12.0, (word_box[3] - word_box[1]) * 0.18))
                token_box = (max(0.0, word_box[0] - padding), max(0.0, word_box[1] - padding), min(float(width), word_box[0] + (word_box[2] - word_box[0]) * fraction + padding), min(float(height), word_box[3] + padding))
                if token_box[2] <= token_box[0] or token_box[3] <= token_box[1]:
                    continue
                token_id = sha256_value({"figure": figure_id, "word_box": word_box, "prefix": observed_prefix})[:20]
                token_path = stage_dir / "label_token_crops" / figure_id / token_id / "rgb.png"
                token_path.parent.mkdir(parents=True, exist_ok=True)
                with Image.open(image_path) as original:
                    original.convert("RGB").crop((int(token_box[0]), int(token_box[1]), int(token_box[2] + 0.999), int(token_box[3] + 0.999))).save(token_path, format="PNG", optimize=False)
                token_hash = sha256_file(token_path)
                cache_key = sha256_value({"image_sha256": token_hash, "observed_text": observation["raw_text"], "observed_prefix": observed_prefix, "mode": "GLOBAL_TEXT_TOKEN_CONFIRMATION", "ocr_command": list(self.settings.ocr_command), "normalization_rule_version": NORMALIZATION_RULE_VERSION})
                request = {"request_id": f"figure-text-token-{token_id[:16]}", "cache_key": cache_key, "figure_id": figure_id, "structure_id": "__GLOBAL_TEXT_LABEL_REFINEMENT__", "roi_id": f"text-token-{token_id}", "image_path": str(token_path.resolve()), "image_sha256": token_hash, "roi_bbox": [0, 0, max(1, int(token_box[2] - token_box[0])), max(1, int(token_box[3] - token_box[1]))], "resize_factor": self.settings.ocr_scale, "coordinate_system_required": "CROP_IMAGE_PX_TOP_LEFT", "allowlist": _LABEL_TOKEN_ALLOWLIST, "preprocess_variant": "GLOBAL_TEXT_TOKEN_CONFIRMATION", "figure_roi_bbox": list(token_box), "observed_global_text": observation["raw_text"], "observed_prefix": observed_prefix, "requested": ["text", "bbox", "confidence"]}
                refinement_requests.append(request)
                refinement_origin[str(request["request_id"])] = (token_box[0], token_box[1])
                text_detection_records.append({"figure_id": figure_id, "roi_id": request["roi_id"], "structure_id": None, "direction": "GLOBAL_TEXT_TOKEN", "bbox": list(token_box), "image_path": str(token_path.resolve()), "image_sha256": token_hash, "mask_path": str(mask_path.resolve()), "mask_sha256": sha256_file(mask_path), "preprocess_variant": "GLOBAL_TEXT_TOKEN_CONFIRMATION", "page_number": int(figure["page_number"]), "overlaps_other_roi": False, "observed_global_text": observation["raw_text"]})
            missing_refinement = [row for row in refinement_requests if row["cache_key"] not in progress["requests"]]

            def store_refinement(index: int, request: dict[str, Any], result: tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]) -> None:
                status, words, backend, worker_issues = result
                progress["requests"][request["cache_key"]] = {"request_id": request["request_id"], "status": status, "words": words, "backend": backend, "issues": worker_issues}
                if (index + 1) % self.settings.ocr_checkpoint_every == 0 or index + 1 == len(missing_refinement):
                    self._write_partial_progress(progress_path, progress, figure_id=figure_id, total=len(requests) + len(refinement_requests))

            if missing_refinement and callable(detect_many):
                try:
                    refinement_rows = detect_many(missing_refinement, on_result=store_refinement)
                except TypeError:
                    refinement_rows = detect_many(missing_refinement)
            else:
                refinement_rows = [self.ocr_provider.detect(row) for row in missing_refinement]
            if len(refinement_rows) != len(missing_refinement):
                raise ValueError("OCR provider did not return one response per Figure text-token confirmation request.")
            for index, (request, result) in enumerate(zip(missing_refinement, refinement_rows, strict=True)):
                if request["cache_key"] not in progress["requests"]:
                    store_refinement(index, request, result)
            for request in refinement_requests:
                response = progress["requests"].get(request["cache_key"], {})
                status = str(response.get("status") or "OCR_FAILED") if isinstance(response, dict) else "OCR_FAILED"
                words = response.get("words", []) if isinstance(response, dict) and isinstance(response.get("words"), list) else []
                backend = response.get("backend", {}) if isinstance(response, dict) and isinstance(response.get("backend"), dict) else {"name": "LOCAL_LABEL_OCR", "status": status}
                backend_rows.append({"figure_id": figure_id, "roi_id": request["roi_id"], "structure_id": request["structure_id"], "preprocess_variant": request["preprocess_variant"], "input_sha256": request["image_sha256"], "cache_key": request["cache_key"], "cache_hit": request not in missing_refinement, **backend})
                if isinstance(response, dict):
                    issues.extend(item for item in response.get("issues", []) if isinstance(item, dict))
                if status not in {"CANDIDATES_AVAILABLE", "NO_TEXT"}:
                    rejected_ocr_words.append({"raw_text": str(request["observed_global_text"]), "bbox": request["figure_roi_bbox"], "reason": status, "mask_types": []})
                    continue
                origin = refinement_origin.get(str(request["request_id"]), (0.0, 0.0))
                for word in words:
                    parsed = self._word_to_figure(word, width=width, height=height, origin=origin)
                    if parsed is None:
                        continue
                    raw_text, word_box, confidence = parsed
                    normalized, rule = normalise_label(raw_text)
                    if normalized is None:
                        rejected_ocr_words.append({"raw_text": raw_text, "bbox": [round(value, 4) for value in word_box], "reason": rule, "mask_types": []})
                        continue
                    candidates.append({"raw_text": raw_text, "normalized_text": normalized, "rule_match": rule, "rejection_reason": None, "bbox": word_box, "confidence": confidence, "source": "GLOBAL_FIGURE_OCR", "preprocess_variant": request["preprocess_variant"], "roi_bbox": request["figure_roi_bbox"], "roi_path": request["image_path"], "roi_sha256": request["image_sha256"], "candidate_structure_ids": []})

            # A masked Figure-wide scan deliberately suppresses molecular ink,
            # but that can also suppress a compound number touching a structure
            # box.  For structures still unbound after native/global evidence,
            # run only midpoint-bounded directional crops from the original
            # raster.  The crop is evidence for its owner only; OCR must still
            # read a valid token and the normal one-to-one mapping gate remains.
            pre_local_labels = self._aggregate(figure_id, int(figure["page_number"]), candidates, structures=structures, regions=region_map)
            pre_local_layout = build_layout(figure_id=figure_id, structures=structures, topology_reactions=figure_reactions, exclusion_regions=region_map, text_boxes=pre_local_labels)
            pre_local_mappings, _pre_local_unresolved = resolve_global_mapping(labels=pre_local_labels, structures=structures, layout=pre_local_layout, min_score=self.settings.binding_min_score, min_margin=self.settings.binding_min_margin, min_evidence_confidence=self.settings.minimum_label_confidence)
            pre_local_bound = {
                str(row.get("structure_object_id"))
                for row in pre_local_mappings
                if row.get("mapping_status") == "MAPPING_CONFIRMED"
            }
            local_owner_ids = {str(structure["structure_id"]) for structure in structures if str(structure["structure_id"]) not in pre_local_bound}
            global_scan_available = all(
                str((progress["requests"].get(request["cache_key"], {}) or {}).get("status") or "OCR_FAILED")
                in {"CANDIDATES_AVAILABLE", "NO_TEXT"}
                for request in requests
                if request["structure_id"] == "__FIGURE_TEXT_DETECTION__"
            )
            if not global_scan_available:
                # A failed Figure-wide worker is not license to issue a silent
                # per-structure fallback.  Preserve the original OCR failure
                # for review; directional crops are only a second pass after
                # an available global observation.
                local_owner_ids = set()
            if isinstance(self.ocr_provider, DisabledLabelOcr):
                # Do not turn a deliberately disabled backend into four noisy
                # per-structure failures; the existing global no-backend issue
                # remains the formal explanation.
                local_owner_ids = set()
            directional_exclusions = [
                tuple(item["bbox"])
                for item in masks
                if item.get("mask_type") != "MOLECULAR_STRUCTURE" and _as_box(item.get("bbox")) is not None
            ]
            local_rois = [
                row
                for row in generate_label_rois(structures=structures, width=width, height=height, exclusions=directional_exclusions)
                if str(row["structure_id"]) in local_owner_ids
            ]
            local_requests: list[dict[str, Any]] = []
            with Image.open(image_path) as original:
                rgb_original = original.convert("RGB")
                for roi in local_rois:
                    roi_left, roi_top, roi_right, roi_bottom = roi["bbox"]
                    crop_box = (
                        max(0, int(roi_left)),
                        max(0, int(roi_top)),
                        min(width, max(int(roi_left) + 1, int(roi_right + 0.999))),
                        min(height, max(int(roi_top) + 1, int(roi_bottom + 0.999))),
                    )
                    if crop_box[2] <= crop_box[0] or crop_box[3] <= crop_box[1]:
                        continue
                    # Topology object IDs commonly contain ``:``.  Preserve
                    # that full ID in the request/provenance, but materialize
                    # the crop under a deterministic Windows-safe directory.
                    roi_directory = sha256_value({"figure_id": figure_id, "roi_id": str(roi["roi_id"])})[:24]
                    crop_path = stage_dir / "structure_label_rois" / figure_id / roi_directory / "rgb.png"
                    crop_path.parent.mkdir(parents=True, exist_ok=True)
                    rgb_original.crop(crop_box).save(crop_path, format="PNG", optimize=False)
                    crop_hash = sha256_file(crop_path)
                    figure_roi_bbox = [crop_box[0], crop_box[1], crop_box[2], crop_box[3]]
                    cache_key = sha256_value({
                        "image_sha256": crop_hash,
                        "figure_id": figure_id,
                        "structure_id": roi["structure_id"],
                        "direction": roi["direction"],
                        "figure_roi_bbox": figure_roi_bbox,
                        "ocr_command": list(self.settings.ocr_command),
                        "ocr_scale": self.settings.ocr_scale,
                        "normalization_rule_version": NORMALIZATION_RULE_VERSION,
                        "text_detection_mode": "STRUCTURE_ADJACENT_LABEL_ROI",
                    })
                    request = {
                        "request_id": f"structure-label-ocr-{sha256_value({'figure': figure_id, 'roi': roi['roi_id'], 'sha': crop_hash})[:16]}",
                        "cache_key": cache_key,
                        "figure_id": figure_id,
                        "structure_id": roi["structure_id"],
                        "roi_id": roi["roi_id"],
                        "image_path": str(crop_path.resolve()),
                        "image_sha256": crop_hash,
                        "roi_bbox": [0, 0, crop_box[2] - crop_box[0], crop_box[3] - crop_box[1]],
                        "resize_factor": self.settings.ocr_scale,
                        "coordinate_system_required": "CROP_IMAGE_PX_TOP_LEFT",
                        "allowlist": _LABEL_TOKEN_ALLOWLIST,
                        "preprocess_variant": "STRUCTURE_ADJACENT_LABEL_ROI_RGB",
                        "figure_roi_bbox": figure_roi_bbox,
                        "direction": roi["direction"],
                        "requested": ["text", "bbox", "confidence"],
                    }
                    local_requests.append(request)
                    text_detection_records.append({
                        "figure_id": figure_id,
                        "roi_id": request["roi_id"],
                        "structure_id": request["structure_id"],
                        "direction": request["direction"],
                        "bbox": figure_roi_bbox,
                        "image_path": request["image_path"],
                        "image_sha256": crop_hash,
                        "mask_path": None,
                        "mask_sha256": None,
                        "preprocess_variant": request["preprocess_variant"],
                        "page_number": int(figure["page_number"]),
                        "overlaps_other_roi": bool(roi["overlaps_other_roi"]),
                    })
            missing_local = [row for row in local_requests if row["cache_key"] not in progress["requests"]]

            def store_local(index: int, request: dict[str, Any], result: tuple[str, list[dict[str, object]], dict[str, object], list[dict[str, object]]]) -> None:
                status, words, backend, worker_issues = result
                progress["requests"][request["cache_key"]] = {"request_id": request["request_id"], "status": status, "words": words, "backend": backend, "issues": worker_issues}
                if (index + 1) % self.settings.ocr_checkpoint_every == 0 or index + 1 == len(missing_local):
                    self._write_partial_progress(progress_path, progress, figure_id=figure_id, total=len(requests) + len(refinement_requests) + len(local_requests))

            if missing_local and callable(detect_many):
                try:
                    local_rows = detect_many(missing_local, on_result=store_local)
                except TypeError:
                    local_rows = detect_many(missing_local)
            else:
                local_rows = [self.ocr_provider.detect(row) for row in missing_local]
            if len(local_rows) != len(missing_local):
                raise ValueError("OCR provider did not return one response per structure-adjacent label ROI request.")
            for index, (request, result) in enumerate(zip(missing_local, local_rows, strict=True)):
                if request["cache_key"] not in progress["requests"]:
                    store_local(index, request, result)
            for request in local_requests:
                response = progress["requests"].get(request["cache_key"], {})
                status = str(response.get("status") or "OCR_FAILED") if isinstance(response, dict) else "OCR_FAILED"
                words = response.get("words", []) if isinstance(response, dict) and isinstance(response.get("words"), list) else []
                backend = response.get("backend", {}) if isinstance(response, dict) and isinstance(response.get("backend"), dict) else {"name": "LOCAL_LABEL_OCR", "status": status}
                backend_rows.append({"figure_id": figure_id, "roi_id": request["roi_id"], "structure_id": request["structure_id"], "preprocess_variant": request["preprocess_variant"], "input_sha256": request["image_sha256"], "cache_key": request["cache_key"], "cache_hit": request not in missing_local, **backend})
                if isinstance(response, dict):
                    issues.extend(item for item in response.get("issues", []) if isinstance(item, dict))
                if status not in {"CANDIDATES_AVAILABLE", "NO_TEXT"}:
                    unresolved.append({"figure_id": figure_id, "segment_id": request["structure_id"], "status": "LABEL_UNRESOLVED", "reason": status, "preprocess_variant": request["preprocess_variant"]})
                    continue
                origin = (float(request["figure_roi_bbox"][0]), float(request["figure_roi_bbox"][1]))
                for word in words:
                    parsed = self._word_to_figure(word, width=width, height=height, origin=origin)
                    if parsed is None:
                        continue
                    raw_text, word_box, confidence = parsed
                    non_structure_masks = [
                        item
                        for item in masks
                        if item.get("mask_type") != "MOLECULAR_STRUCTURE"
                        and _as_box(item.get("bbox")) is not None
                        and overlap_fraction(word_box, _as_box(item["bbox"]) or word_box) >= 0.5
                    ]
                    if non_structure_masks:
                        rejected_ocr_words.append({"raw_text": raw_text, "bbox": [round(value, 4) for value in word_box], "reason": "OCR_WORD_OVERLAPS_NON_STRUCTURE_EXCLUSION", "mask_types": sorted({str(item["mask_type"]) for item in non_structure_masks})})
                        continue
                    normalized, rule = normalise_label(raw_text)
                    if normalized is None:
                        rejected_ocr_words.append({"raw_text": raw_text, "bbox": [round(value, 4) for value in word_box], "reason": rule, "mask_types": []})
                        continue
                    candidates.append({"raw_text": raw_text, "normalized_text": normalized, "rule_match": rule, "rejection_reason": None, "bbox": word_box, "confidence": confidence, "source": "LOCAL_LABEL_OCR", "preprocess_variant": request["preprocess_variant"], "roi_bbox": request["figure_roi_bbox"], "roi_path": request["image_path"], "roi_sha256": request["image_sha256"], "candidate_structure_ids": [request["structure_id"]]})
            # Result lines are first-class Figure evidence.  They are parsed
            # before generic label aggregation so a whole OCR line can never
            # be silently promoted as a compound-number observation.
            lines_for_figure, tokens_for_figure = self.scope_record_assembler.result_lines(
                figure_id=figure_id, page_number=int(figure["page_number"]), candidates=candidates,
            )
            figure_labels = self._aggregate(figure_id, int(figure["page_number"]), candidates, structures=structures, regions=region_map)
            # Keep every rejected textual observation auditable.  These are
            # deliberately retained in ``figure_labels`` for visualisation and
            # provenance, but cannot participate in compound matching.
            for label in figure_labels:
                label_type = str(label.get("label_type") or "UNKNOWN_TEXT")
                if label_type in {"ATOM_LABEL", "STRUCTURE_TEXT", "RESULT_TEXT", "CONDITION_TEXT", "UNKNOWN_TEXT"}:
                    rejected_ocr_words.append({
                        "raw_text": str(label.get("raw_text") or ""),
                        "bbox": list(label["bbox"]),
                        "reason": f"CLASSIFIED_{label_type}",
                        "mask_types": [],
                    })
            figure_layout = build_layout(figure_id=figure_id, structures=structures, topology_reactions=figure_reactions, exclusion_regions=region_map, text_boxes=figure_labels)
            condition_boxes = [tuple(box) for box in region_map.get("condition_region", []) if _as_box(box) is not None]
            census_for_figure, lines_for_figure = self.scope_record_assembler.scope_card_census(
                figure_id=figure_id, candidates=candidates, lines=lines_for_figure, structures=structures,
                layout=figure_layout, condition_boxes=condition_boxes,
            )
            scope_assembly = self.scope_record_assembler.assemble(
                figure_id=figure_id, figure_image_path=str(image_path.resolve()), figure_image_sha256=image_hash,
                lines=lines_for_figure, tokens=tokens_for_figure, structures=structures, layout=figure_layout,
                min_score=self.settings.binding_min_score, min_margin=self.settings.binding_min_margin,
                census=census_for_figure, figure_size=(width, height),
                exclusion_regions=[tuple(box) for values in region_map.values() for box in values if _as_box(box) is not None],
            )
            self._materialize_card_regions(image_path=image_path, regions=scope_assembly.card_regions, cards=scope_assembly.cards, output_dir=stage_dir / "scope_card_regions")
            # A reliable result line with no detected structure can request a
            # bounded real-detector recrop.  The resulting candidate remains
            # pending segmentation/crop QC and is therefore review-only.
            redetected = self._redetect_from_result_anchors(
                figure=figure, tasks=scope_assembly.redetection_tasks,
                output_dir=stage_dir / "result_anchor_redetection",
            )
            redetection_results.extend([dict(task) for task in scope_assembly.redetection_tasks])
            if redetected:
                structures = sorted([*structures, *redetected], key=lambda row: (row["bbox"][1], row["bbox"][0], row["structure_id"]))
                figure_layout = build_layout(figure_id=figure_id, structures=structures, topology_reactions=figure_reactions, exclusion_regions=region_map, text_boxes=figure_labels)
                scope_assembly = self.scope_record_assembler.assemble(
                    figure_id=figure_id, figure_image_path=str(image_path.resolve()), figure_image_sha256=image_hash,
                    lines=lines_for_figure, tokens=tokens_for_figure, structures=structures, layout=figure_layout,
                    min_score=self.settings.binding_min_score, min_margin=self.settings.binding_min_margin,
                    census=census_for_figure, figure_size=(width, height),
                    exclusion_regions=[tuple(box) for values in region_map.values() for box in values if _as_box(box) is not None],
                )
                self._materialize_card_regions(image_path=image_path, regions=scope_assembly.card_regions, cards=scope_assembly.cards, output_dir=stage_dir / "scope_card_regions")
            layouts.append(figure_layout)
            labels.extend(figure_labels)
            figure_text_lines.extend(scope_assembly.lines)
            result_line_tokens.extend(scope_assembly.tokens)
            scope_card_census.extend(scope_assembly.census)
            scope_card_regions.extend(scope_assembly.card_regions)
            scope_cards.extend(scope_assembly.cards)
            redetection_tasks.extend(scope_assembly.redetection_tasks)
            generic_mappings, generic_unresolved = resolve_global_mapping(labels=figure_labels, structures=structures, layout=figure_layout, min_score=self.settings.binding_min_score, min_margin=self.settings.binding_min_margin, min_evidence_confidence=self.settings.minimum_label_confidence)
            layout_by_structure = {str(item["structure_object_id"]): item for item in figure_layout.get("objects", []) if isinstance(item, dict) and isinstance(item.get("structure_object_id"), str)}
            # Instance labels are consumed only through Scope cards.  Generic
            # mapping remains for templates and non-scope figures.
            if scope_assembly.cards:
                scope_labels = {str(card["compound_label"]) for card in scope_assembly.cards if isinstance(card.get("compound_label"), str)}
                mappings = [item for item in generic_mappings if layout_by_structure.get(str(item.get("segment_id") or item.get("figure_object_id") or item.get("structure_object_id")), {}).get("region_role") != "INSTANCE" and str(item.get("compound_label")) not in scope_labels]
                retained_ids = {str(item["label_id"]) for item in mappings}
                mapping_unresolved = [item for item in generic_unresolved if str(item.get("label_id")) in retained_ids]
                mappings.extend(scope_assembly.mappings)
                mapping_unresolved.extend(scope_assembly.unresolved)
            else:
                mappings, mapping_unresolved = generic_mappings, generic_unresolved
            for mapping in mappings:
                target = mapping.get("figure_object_id") or mapping.get("segment_id")
                mapping["reaction_role"] = role_lookup.get(str(target), "UNKNOWN")
                if mapping["mapping_status"] == "MAPPING_CONFIRMED":
                    mapping["structure_object_id"] = str(target or mapping["structure_object_id"])
            bindings.extend(mappings)
            unresolved.extend(mapping_unresolved)
            bound_structure_ids = {
                str(row.get("segment_id") or row.get("figure_object_id") or row.get("structure_object_id"))
                for row in mappings
                if row.get("mapping_status") == "MAPPING_CONFIRMED"
            }
            for structure in structures:
                identifier = str(structure.get("segment_id") or structure.get("figure_object_id") or structure["structure_id"])
                if scope_assembly.cards and layout_by_structure.get(str(structure["structure_id"]), {}).get("region_role") == "INSTANCE":
                    continue
                if identifier not in bound_structure_ids:
                    unresolved.append({"figure_id": figure_id, "structure_object_id": identifier, "status": "LABEL_UNRESOLVED", "reason": "NO_FORMAL_LABEL_MAPPING"})
                    local_candidates = [
                        candidate for candidate in candidates
                        if structure["structure_id"] in candidate.get("candidate_structure_ids", [])
                    ]
                    review_items.append({
                        "review_id": f"label-review-{sha256_value({'figure': figure_id, 'structure': structure['structure_id']})[:16]}",
                        "figure_id": figure_id,
                        "status": "LABEL_REVIEW_REQUIRED",
                        "reason": "NO_FORMAL_LABEL_MAPPING",
                        "original_figure_path": str(image_path.resolve()),
                        "local_structure_bbox": list(structure["bbox"]),
                        "label_roi_candidates": [str(candidate["roi_path"]) for candidate in local_candidates] or [str(global_input_path.resolve())],
                        "local_structure_candidates": [structure["structure_id"]],
                        "ocr_candidates": [
                            {"raw_text": str(candidate["raw_text"]), "normalized_text": candidate.get("normalized_text"), "bbox": list(candidate["bbox"])}
                            for candidate in local_candidates
                        ],
                        "layout": figure_layout, "exclusion_mask_path": str(mask_path.resolve()), "rejected_ocr_words": rejected_ocr_words,
                        "allowed_actions": ["SELECT_EXISTING_CANDIDATE", "REJECT_ROI_ALIGNMENT", "REQUEST_RECAPTURE", "EVIDENCE_INSUFFICIENT"],
                        "prohibited_actions": ["INVENT_LABEL", "GENERATE_SMILES", "CHANGE_TOPOLOGY", "CHANGE_RELEASE_GATE"],
                    })
            cards_by_id = {str(card["scope_card_id"]): card for card in scope_assembly.cards}
            for item in scope_assembly.unresolved:
                card = cards_by_id.get(str(item.get("scope_card_id")))
                if card is None:
                    continue
                review_items.append({
                    "review_id": f"scope-card-review-{sha256_value(item)[:16]}", "figure_id": figure_id,
                    "status": "LABEL_REVIEW_REQUIRED", "reason": item["reason"], "original_figure_path": str(image_path.resolve()),
                    "result_line": {"result_line_id": card["result_line_id"], "bbox": card["result_line_region"], "compound_label": card.get("compound_label")},
                    "card_region": card.get("card_region"),
                    "neighboring_card_ids": [
                        other["scope_card_id"] for other in scope_assembly.cards
                        if other["scope_card_id"] != card["scope_card_id"] and other.get("card_region_id") == card.get("card_region_id")
                    ],
                    "token_candidates": [token for token in scope_assembly.tokens if token["parent_line_id"] == card["result_line_id"]],
                    "local_structure_candidates": list(card["candidate_structure_ids"]), "scope_card": card,
                    "layout": figure_layout, "exclusion_mask_path": str(mask_path.resolve()), "rejected_ocr_words": rejected_ocr_words,
                    "allowed_actions": ["SELECT_EXISTING_CANDIDATE", "REJECT_ROI_ALIGNMENT", "REQUEST_RECAPTURE", "EVIDENCE_INSUFFICIENT"],
                    "prohibited_actions": ["INVENT_LABEL", "GENERATE_SMILES", "CHANGE_TOPOLOGY", "CHANGE_RELEASE_GATE"],
                })
            for item in mapping_unresolved:
                label = next((row for row in figure_labels if row["label_id"] == item.get("label_id")), None)
                if label is not None:
                    review_items.append({"review_id": f"label-review-{sha256_value(item)[:16]}", "figure_id": figure_id, "status": "LABEL_REVIEW_REQUIRED", "reason": item["reason"], "original_figure_path": str(image_path.resolve()), "label_roi_candidates": [candidate["roi_path"] for candidate in label["ocr_candidates"]], "local_structure_candidates": item["candidate_structure_ids"], "ocr_candidates": label["ocr_candidates"], "layout": figure_layout, "exclusion_mask_path": str(mask_path.resolve()), "rejected_ocr_words": rejected_ocr_words, "allowed_actions": ["SELECT_EXISTING_CANDIDATE", "REJECT_ROI_ALIGNMENT", "REQUEST_RECAPTURE", "EVIDENCE_INSUFFICIENT"], "prohibited_actions": ["INVENT_LABEL", "GENERATE_SMILES", "CHANGE_TOPOLOGY", "CHANGE_RELEASE_GATE"]})
            for label in figure_labels:
                source_type = "PDF_NATIVE_GLYPH_WITH_FIGURE_IMAGE" if label["source"] == "PDF_NATIVE_GLYPH" else "GLOBAL_MASKED_FIGURE_OCR" if label["source"] == "GLOBAL_FIGURE_OCR" else "LOCAL_LABEL_OCR"
                provenance.append({"evidence_id": label["evidence_refs"][0], "producer": self.stage_id, "source_type": source_type, "source_ref": str(image_path.resolve()), "source_hash": image_hash, "page": int(figure["page_number"]), "bbox": list(label["bbox"]), "field_paths": ["data.labels", "data.bindings"], "notes": "Label token retained as evidence only; global one-to-one mapping controls downstream consumption."})
            review_contexts: set[str] = set()
            for item in review_items:
                if item.get("figure_id") != figure_id:
                    continue
                candidates_for_item = [str(value) for value in item.get("local_structure_candidates", []) if isinstance(value, str)]
                structure = next((row for row in structures if row["structure_id"] in candidates_for_item), None)
                review_key = str(structure["structure_id"] if structure is not None else item["review_id"])
                if review_key in review_contexts:
                    continue
                review_contexts.add(review_key)
                sheet_path = stage_dir / "contact_sheets" / figure_id / f"{sha256_value({'review': review_key})[:20]}.png"
                self._contact_sheet(figure=figure, structure=structure, labels=figure_labels, masks=masks, layout=figure_layout, output=sheet_path)
                item["contact_sheet_path"] = str(sheet_path.resolve()) if sheet_path.is_file() else None
            if self.settings.render_visualization:
                output = stage_dir / "visualizations" / f"{figure_id}-labels.png"
                self._render(figure, structures, masks, figure_labels, mappings, figure_layout, output, scope_assembly.cards)
                if output.is_file():
                    visualizations.append(str(output.resolve()))
                visualizations.append(str(mask_path.resolve()))
            figure_text_audit.append({
                "figure_id": figure_id,
                "native_pdf_text_boxes": [{"raw_text": item["raw_text"], "bbox": [round(value, 4) for value in item["bbox"]]} for item in candidates if item.get("source") == "PDF_NATIVE_GLYPH"],
                "global_ocr_text_boxes": [{"raw_text": item["raw_text"], "bbox": [round(value, 4) for value in item["bbox"]], "confidence": round(float(item["confidence"]), 6)} for item in candidates if item.get("source") == "GLOBAL_FIGURE_OCR"],
                "structure_adjacent_ocr_text_boxes": [{"raw_text": item["raw_text"], "bbox": [round(value, 4) for value in item["bbox"]], "confidence": round(float(item["confidence"]), 6), "candidate_structure_ids": list(item.get("candidate_structure_ids", []))} for item in candidates if item.get("source") == "LOCAL_LABEL_OCR"],
                "rejected_ocr_words": rejected_ocr_words,
                "exclusion_masks": masks,
                "label_baselines": figure_layout.get("regions", {}).get("label_baselines", []),
                "global_ocr_input_path": str(global_input_path.resolve()),
                "exclusion_mask_path": str(mask_path.resolve()),
            })

        confirmed = [row for row in bindings if row.get("mapping_status") == "MAPPING_CONFIRMED"]
        if not labels and not figure_text_lines and any(str(row.get("status")) not in {"NO_TEXT", "CANDIDATES_AVAILABLE"} for row in backend_rows):
            document_status, module_status = "OCR_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif not labels and not figure_text_lines:
            document_status, module_status = "NO_LABELS_DETECTED", ModuleStatus.NO_DATA
        elif unresolved:
            document_status, module_status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, module_status = "LABELS_RESOLVED", ModuleStatus.SUCCESS
        detector_preflight = self.structure_redetect_provider.preflight() if hasattr(self.structure_redetect_provider, "preflight") else {"selected_backend": "injected_legacy_adapter", "endpoint_status": "UNKNOWN", "detector_version": None, "model_load_seconds": 0.0, "worker_reuse_count": 0}
        input_hashes = {"document_layout": sha256_file(layout_path), "reaction_topology": sha256_file(topology_path), "structure_segments": sha256_file(segment_path) if segment_path else ""}
        layout_path_out = stage_dir / "figure_layout.json"
        lines_path_out = stage_dir / "figure_text_lines.json"
        tokens_path_out = stage_dir / "result_line_tokens.json"
        census_path_out = stage_dir / "scope_card_census.json"
        card_regions_path_out = stage_dir / "scope_card_regions.json"
        redetection_tasks_path_out = stage_dir / "structure_redetection_tasks.json"
        redetection_results_path_out = stage_dir / "structure_redetection_results.json"
        scope_resolution_path_out = stage_dir / "scope_resolution_report.json"
        scope_cards_path_out = stage_dir / "scope_cards.json"
        mapping_path_out = stage_dir / "structure_label_mapping.json"
        queue_path_out = stage_dir / "label_review_queue.json"
        report_path_out = stage_dir / "label_resolution_report.json"
        figure_report_path_out = stage_dir / "figure_label_resolution_report.json"
        roi_rows = [{key: (list(value) if isinstance(value, tuple) else value) for key, value in row.items()} for row in text_detection_records]
        self._write_sidecar(context=context, path=layout_path_out, schema_name="chem_workflow.figure_layout", schema=FIGURE_LAYOUT_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "figures": layouts}, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=lines_path_out, schema_name="chem_workflow.figure_text_lines", schema=FIGURE_TEXT_LINES_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "lines": figure_text_lines}, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=tokens_path_out, schema_name="chem_workflow.result_line_tokens", schema=RESULT_LINE_TOKENS_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "tokens": result_line_tokens}, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=census_path_out, schema_name="chem_workflow.scope_card_census", schema=SCOPE_CARD_CENSUS_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "lines": scope_card_census}, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=card_regions_path_out, schema_name="chem_workflow.scope_card_regions", schema=SCOPE_CARD_REGIONS_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "regions": scope_card_regions}, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=redetection_tasks_path_out, schema_name="chem_workflow.structure_redetection_tasks", schema=STRUCTURE_REDETECTION_TASKS_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "tasks": redetection_tasks, "detector_preflight": detector_preflight}, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=redetection_results_path_out, schema_name="chem_workflow.structure_redetection_results", schema=STRUCTURE_REDETECTION_RESULTS_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "results": redetection_results, "detector_preflight": detector_preflight}, provenance=provenance, input_hashes=input_hashes)
        scope_release = bool(scope_cards) and all(card.get("mapping_status") == "INSTANCE_CONFIRMED" for card in scope_cards) and not any(item.get("status") in {"STRUCTURE_MISSING", "RESULT_LINE_UNRESOLVED", "LABEL_CONFLICT", "INSTANCE_REVIEW_REQUIRED"} for item in unresolved)
        self._write_sidecar(context=context, path=scope_cards_path_out, schema_name="chem_workflow.scope_cards", schema=SCOPE_CARDS_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "cards": scope_cards, "redetection_tasks": redetection_tasks, "release_to_scope": scope_release}, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=mapping_path_out, schema_name="chem_workflow.structure_label_mapping", schema=STRUCTURE_LABEL_MAPPING_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "mappings": bindings, "unresolved_objects": unresolved, "release_to_scope": bool(confirmed) and not unresolved and (not scope_cards or scope_release)}, provenance=provenance, input_hashes=input_hashes)
        report_data = {"document_id": document_id, "resolver_version": RESOLVER_VERSION, "summary": {"evidence_status": dict(Counter(str(row["evidence_status"]) for row in labels)), "label_type": dict(Counter(str(row["label_type"]) for row in labels)), "text_source": dict(Counter(str(row["source"]) for row in labels)), "mapping_status": dict(Counter(str(row["mapping_status"]) for row in bindings)), "result_line_status": dict(Counter(str(row["line_type"]) for row in figure_text_lines)), "scope_card_status": dict(Counter(str(row["mapping_status"]) for row in scope_cards)), "redetection_status": dict(Counter(str(row.get("status")) for row in redetection_tasks)), "visible_sequence_hints": sequence_hints(labels), "text_detection_records": roi_rows, "figures": figure_text_audit}, "formal_mapping_count": len(confirmed), "review_required_count": len(unresolved)}
        scope_report_data = {
            "document_id": document_id, "resolver_version": RESOLVER_VERSION,
            "detected_text_line_count": len(scope_card_census),
            "valid_instance_line_count": sum(row.get("line_type") == "INSTANCE_RESULT_LINE" for row in scope_card_census),
            "duplicate_line_count": sum(row.get("line_type") == "DUPLICATE_RESULT_LINE" for row in scope_card_census),
            "rejected_non_instance_count": sum(row.get("line_type") not in {"INSTANCE_RESULT_LINE", "DUPLICATE_RESULT_LINE"} for row in scope_card_census),
            "confirmed_card_count": sum(row.get("mapping_status") == "INSTANCE_CONFIRMED" for row in scope_cards),
            "structure_missing_count": sum(row.get("mapping_status") == "STRUCTURE_MISSING" for row in scope_cards),
            "unresolved_result_line_count": sum(row.get("mapping_status") == "RESULT_LINE_UNRESOLVED" for row in scope_cards),
            "conflict_count": sum(row.get("mapping_status") in {"LABEL_CONFLICT", "INSTANCE_REVIEW_REQUIRED"} for row in scope_cards),
            "detector_backend": detector_preflight,
            "false_release_count": sum(bool(row.get("release_to_graph")) or bool(row.get("release_to_csv")) or bool(row.get("release_to_scope")) for row in scope_cards),
        }
        self._write_sidecar(context=context, path=scope_resolution_path_out, schema_name="chem_workflow.scope_resolution_report", schema=SCOPE_RESOLUTION_REPORT_SCHEMA, status=module_status, data=scope_report_data, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=report_path_out, schema_name="chem_workflow.label_resolution_report", schema=LABEL_RESOLUTION_REPORT_SCHEMA, status=module_status, data=report_data, provenance=provenance, input_hashes=input_hashes)
        self._write_sidecar(context=context, path=figure_report_path_out, schema_name="chem_workflow.label_resolution_report", schema=LABEL_RESOLUTION_REPORT_SCHEMA, status=module_status, data=report_data, provenance=provenance, input_hashes=input_hashes)
        compact_review_items = self._compact_review_items(
            review_items,
            layout_path=layout_path_out,
            layout_sha256=sha256_file(layout_path_out),
            audit_path=figure_report_path_out,
            audit_sha256=sha256_file(figure_report_path_out),
        )
        self._write_sidecar(context=context, path=queue_path_out, schema_name="chem_workflow.label_review_queue", schema=LABEL_REVIEW_QUEUE_SCHEMA, status=module_status, data={"document_id": document_id, "resolver_version": RESOLVER_VERSION, "review_items": compact_review_items, "test_only": False}, provenance=provenance, input_hashes=input_hashes)
        data = {"document_id": document_id, "source_layout_path": str(layout_path), "source_topology_path": str(topology_path), "source_segments_path": str(segment_path) if segment_path else None, "resolver_version": RESOLVER_VERSION, "ocr_backend": {"configured": bool(self.settings.ocr_command), "calls": backend_rows}, "figure_layout_path": str(layout_path_out.resolve()), "figure_text_lines_path": str(lines_path_out.resolve()), "result_line_tokens_path": str(tokens_path_out.resolve()), "scope_card_census_path": str(census_path_out.resolve()), "scope_card_regions_path": str(card_regions_path_out.resolve()), "structure_redetection_tasks_path": str(redetection_tasks_path_out.resolve()), "structure_redetection_results_path": str(redetection_results_path_out.resolve()), "scope_resolution_report_path": str(scope_resolution_path_out.resolve()), "scope_cards_path": str(scope_cards_path_out.resolve()), "structure_label_mapping_path": str(mapping_path_out.resolve()), "label_review_queue_path": str(queue_path_out.resolve()), "label_resolution_report_path": str(report_path_out.resolve()), "figure_label_resolution_report_path": str(figure_report_path_out.resolve()), "labels": labels, "bindings": bindings, "unresolved_objects": unresolved, "visualization_paths": visualizations, "status_summary": dict(sorted(Counter(str(row["status"]) for row in bindings).items())), "document_status": document_status}
        closer = getattr(self.ocr_provider, "close", None)
        if callable(closer):
            closer()
        detector_closer = getattr(self.structure_redetect_provider, "close", None)
        if callable(detector_closer):
            detector_closer()
        return ModuleExecution(status=module_status, data=data, provenance=provenance, issues=issues, metrics={"label_count": len(labels), "binding_count": len(bindings), "resolved_binding_count": len(confirmed), "unresolved_binding_count": len(unresolved), "ocr_roi_count": len(backend_rows), "ocr_worker_load_count": self._worker_load_count(backend_rows), "ocr_partial_checkpoint_path": str(progress_path.resolve())})
