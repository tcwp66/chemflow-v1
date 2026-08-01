"""Evidence-preserving structure crops and deterministic object alignment.

The legacy DECIMER instance-segmentation boundary remains supported when it is
explicitly configured.  When it is intentionally disabled, the segmenter can
instead materialize crops from already-public, figure-local structure-object
geometry emitted by the topology stage.  That bridge never detects a new
object: every fallback crop is a rectangular mask of one explicit topology
object and carries its source in the archived metadata/provenance.
"""

from __future__ import annotations

import base64
import io
import math
import re
import time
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
    DecimerSegmentationCandidateResult,
    DisabledDecimerSegmentationAdapter,
    JsonCommandDecimerSegmentationAdapter,
    PersistentJsonlDecimerSegmentationAdapter,
)
from chem_workflow.statuses.common import ModuleStatus

SEGMENTER_VERSION = "structure-segmenter-1.5.0"


@dataclass(frozen=True)
class SegmentationSettings:
    document_layout_path: Path | None = None
    reaction_topology_path: Path | None = None
    multimodal_mapping_path: Path | None = None
    reaction_scene_path: Path | None = None
    ai_scene_plan_path: Path | None = None
    decimer_command: tuple[str, ...] = ()
    decimer_worker_command: tuple[str, ...] = ()
    decimer_worker_model_paths: tuple[Path, ...] = ()
    decimer_runtime_manifest_path: Path | None = None
    allow_one_shot_compatibility: bool = False
    decimer_worker_startup_timeout_seconds: int = 360
    decimer_worker_inference_timeout_seconds: int = 300
    prefer_ai_scene_plan: bool = True
    use_topology_geometry_fallback: bool = True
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


def _topology_bbox_mask_payload(bbox: tuple[float, float, float, float], width: int, height: int) -> str:
    """Encode a full-figure binary mask for one already-validated topology bbox."""

    bounds = _bounds(bbox, width, height, pad=0)
    mask = Image.new("L", (width, height), 0)
    # PIL rectangles include their end coordinates.  Convert half-open crop
    # bounds back to inclusive drawing coordinates so the later mask bbox is
    # deterministic and remains within the source figure.
    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        raise ValueError("Topology structure bbox has no drawable area.")
    from PIL import ImageDraw

    ImageDraw.Draw(mask).rectangle((bounds[0], bounds[1], bounds[2] - 1, bounds[3] - 1), fill=255)
    buffer = io.BytesIO()
    mask.save(buffer, format="PNG", optimize=False)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _topology_geometry_candidate(
    *,
    figure_id: str,
    objects: list[dict[str, Any]],
    width: int,
    height: int,
) -> DecimerSegmentationCandidateResult:
    """Project explicit topology objects into crop candidates without detection.

    The result type is deliberately shared with the legacy adapter so crop-QC
    receives the exact same mask/crop contract.  ``instances`` are not model
    predictions: their IDs, bboxes, and optional scores originate solely from
    ``reaction_topology.structure_objects``.
    """

    instances: list[dict[str, Any]] = []
    invalid_object_ids: list[str] = []
    for item in objects:
        bbox = _valid_bbox(item.get("bbox"))
        object_id = item.get("structure_object_id")
        if bbox is None or not isinstance(object_id, str):
            invalid_object_ids.append(str(object_id or "unidentified"))
            continue
        try:
            encoded = _topology_bbox_mask_payload(bbox, width, height)
        except ValueError:
            invalid_object_ids.append(object_id)
            continue
        raw_score = item.get("raw_score")
        score = float(raw_score) if isinstance(raw_score, (int, float)) and 0.0 <= float(raw_score) <= 1.0 else None
        detection_source = str(item.get("detection_source") or "REACTION_TOPOLOGY")
        instances.append(
            {
                "bbox": list(bbox),
                "detection_score": score,
                "raw_mask_png_base64": encoded,
                "expanded_mask_png_base64": encoded,
                "classifier_hints": ["TOPOLOGY_GEOMETRY_ONLY", detection_source],
                "topology_structure_object_id": object_id,
                "instance_source_type": "REACTION_TOPOLOGY_STRUCTURE_OBJECT",
            }
        )
    issues: list[dict[str, Any]] = []
    if invalid_object_ids:
        issues.append(
            {
                "code": "TOPOLOGY_STRUCTURE_BBOX_INVALID",
                "message": "A topology structure object had no usable figure-local bbox and was not converted into a crop.",
                "severity": "WARNING",
                "details": {"figure_id": figure_id, "structure_object_ids": invalid_object_ids},
            }
        )
    status = "CANDIDATES_AVAILABLE" if instances else "NO_STRUCTURES"
    return DecimerSegmentationCandidateResult(
        status=status,
        backend={
            "name": "reaction-topology-geometry-bridge",
            "status": status,
            "mode": "EXPLICIT_TOPOLOGY_BBOX",
            "figure_id": figure_id,
            "input_structure_object_count": len(objects),
            "emitted_crop_candidate_count": len(instances),
        },
        instances=instances,
        issues=issues,
    )


def _ai_scene_plan_candidate(
    *,
    figure_id: str,
    instance_regions: list[dict[str, Any]],
    width: int,
    height: int,
) -> DecimerSegmentationCandidateResult:
    """Materialize only AI-planned instance boxes into normal crop candidates.

    The scene planner is deliberately unable to assign topology identity or a
    reaction role.  Its boxes are re-aligned below and then pass the unchanged
    crop-QC/symbol/OCSR gates.  Template boxes are never sent here.
    """

    instances: list[dict[str, Any]] = []
    invalid_region_ids: list[str] = []
    for item in instance_regions:
        region_id = item.get("region_id")
        bbox = _valid_bbox(item.get("structure_bbox"))
        score = item.get("plan_confidence")
        if not isinstance(region_id, str) or bbox is None or not isinstance(score, (int, float)) or not 0 <= float(score) <= 1:
            invalid_region_ids.append(str(region_id or "unidentified"))
            continue
        try:
            encoded = _topology_bbox_mask_payload(bbox, width, height)
        except ValueError:
            invalid_region_ids.append(region_id)
            continue
        instances.append(
            {
                "bbox": list(bbox),
                "detection_score": float(score),
                "raw_mask_png_base64": encoded,
                "expanded_mask_png_base64": encoded,
                "classifier_hints": ["AI_SCENE_PLAN", "AI_SCENE_INSTANCE"],
                "scene_plan_region_id": region_id,
                "instance_source_type": "AI_SCENE_PLANNED_INSTANCE",
            }
        )
    issues: list[dict[str, Any]] = []
    if invalid_region_ids:
        issues.append(
            {
                "code": "AI_SCENE_PLAN_STRUCTURE_BBOX_INVALID",
                "message": "An AI scene-plan instance had no usable Figure-local structure bbox and was not converted into a crop.",
                "severity": "WARNING",
                "details": {"figure_id": figure_id, "region_ids": invalid_region_ids},
            }
        )
    status = "CANDIDATES_AVAILABLE" if instances else "NO_STRUCTURES"
    return DecimerSegmentationCandidateResult(
        status=status,
        backend={
            "name": "ai-scene-plan-geometry-bridge",
            "status": status,
            "mode": "AI_SCENE_PLAN_BBOX",
            "figure_id": figure_id,
            "input_instance_region_count": len(instance_regions),
            "emitted_crop_candidate_count": len(instances),
        },
        instances=instances,
        issues=issues,
    )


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


def _reaction_participations(
    topology: dict[str, Any],
    object_id: str | None,
) -> list[dict[str, Any]]:
    if object_id is None:
        return []
    result: list[dict[str, Any]] = []
    for item in topology.get("figure_reactions", []):
        if not isinstance(item, dict) or not isinstance(item.get("reaction_id"), str):
            continue
        in_reactants = object_id in item.get("reactant_object_ids", [])
        in_products = object_id in item.get("product_object_ids", [])
        if not in_reactants and not in_products:
            continue
        role = "reactant" if in_reactants and not in_products else "product" if in_products and not in_reactants else "unknown"
        result.append({
            "reaction_id": item["reaction_id"],
            "reaction_role": role,
            "evidence_refs": [
                str(value)
                for value in item.get("evidence_refs", [])
                if isinstance(value, str)
            ],
        })
    return sorted(result, key=lambda row: (str(row["reaction_id"]), str(row["reaction_role"])))


def _role_context(topology: dict[str, Any], mappings: dict[str, dict[str, Any]], object_id: str | None) -> tuple[str | None, str, str | None]:
    if object_id is None:
        return None, "unknown", None
    mapping = mappings.get(object_id, {})
    mapped_role = str(mapping.get("reaction_role") or "UNKNOWN").upper()
    role = "reactant" if mapped_role == "REACTANT" else "product" if mapped_role == "PRODUCT" else "unknown"
    label = mapping.get("compound_label") if isinstance(mapping.get("compound_label"), str) else None
    participations = _reaction_participations(topology, object_id)
    reaction_id = str(participations[0]["reaction_id"]) if len(participations) == 1 else None
    if len(participations) == 1 and role == "unknown":
        role = str(participations[0]["reaction_role"])
    return reaction_id, role, label


class DecimerStructureSegmenter(StructureSegmenterModule):
    def __init__(self, settings: SegmentationSettings, candidate_provider: DecimerSegmentationCandidateProvider | None = None) -> None:
        self.settings = settings
        if candidate_provider is None and settings.decimer_command and settings.decimer_worker_command:
            raise ValueError("Configure either a persistent DECIMER worker or a one-shot DECIMER command, not both.")
        if candidate_provider is None and (settings.decimer_command or settings.decimer_worker_command):
            runtime_manifest = settings.decimer_runtime_manifest_path
            if runtime_manifest is None or not runtime_manifest.resolve().is_file():
                raise ValueError("Configured DECIMER backends require an immutable runtime manifest file.")
        if candidate_provider is None and settings.decimer_command and not settings.allow_one_shot_compatibility:
            raise ValueError("The one-shot DECIMER backend requires explicit compatibility opt-in.")
        if candidate_provider is not None:
            self.candidate_provider = candidate_provider
        elif settings.decimer_worker_command:
            self.candidate_provider = PersistentJsonlDecimerSegmentationAdapter(
                settings.decimer_worker_command,
                model_paths=settings.decimer_worker_model_paths,
                startup_timeout_seconds=settings.decimer_worker_startup_timeout_seconds,
                inference_timeout_seconds=settings.decimer_worker_inference_timeout_seconds,
            )
        elif settings.decimer_command:
            self.candidate_provider = JsonCommandDecimerSegmentationAdapter(settings.decimer_command)
        else:
            self.candidate_provider = DisabledDecimerSegmentationAdapter()

    def _inputs(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any] | None, dict[str, Any] | None, str | None, str | None, str | None, str | None, str | None]:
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
        if self.settings.reaction_scene_path is not None:
            scene_path = self.settings.reaction_scene_path.resolve()
            scene = _artifact_data(scene_path, "chem_workflow.reaction_scene")
        else:
            dependency = inputs.get("reaction_scene", {})
            scene = dependency.get("data") if isinstance(dependency, dict) else None
            scene_path = None
        if self.settings.ai_scene_plan_path is not None:
            plan_path = self.settings.ai_scene_plan_path.resolve()
            scene_plan = _artifact_data(plan_path, "chem_workflow.ai_scene_plan")
        else:
            dependency = inputs.get("ai_scene_planner", {})
            scene_plan = dependency.get("data") if isinstance(dependency, dict) else None
            plan_path = None
        if not all(isinstance(item, dict) for item in (layout, topology, mapping)):
            raise ValueError("Structure segmentation requires document_layout, reaction_topology, and multimodal_mapping public artifacts.")
        if scene is not None and not isinstance(scene, dict):
            raise ValueError("reaction_scene must contain a public chem_workflow.reaction_scene payload.")
        if scene_plan is not None and not isinstance(scene_plan, dict):
            raise ValueError("ai_scene_plan must contain a public chem_workflow.ai_scene_plan payload.")
        document_ids = {str(item.get("document_id")) for item in (layout, topology, mapping, *([scene] if isinstance(scene, dict) else []), *([scene_plan] if isinstance(scene_plan, dict) else []))}
        if len(document_ids) != 1:
            raise ValueError("Segmentation inputs have different document_id values.")
        return layout, topology, mapping, scene, scene_plan, str(layout_path) if layout_path else None, str(topology_path) if topology_path else None, str(mapping_path) if mapping_path else None, str(scene_path) if scene_path else None, str(plan_path) if plan_path else None

    def execute(self, context, inputs) -> ModuleExecution:
        try:
            self._validate_runtime_fingerprint(context)
            return self._execute_with_provider(context, inputs)
        finally:
            close = getattr(self.candidate_provider, "close", None)
            if callable(close):
                close()

    def _validate_runtime_fingerprint(self, context: object) -> None:
        if not (self.settings.decimer_command or self.settings.decimer_worker_command):
            return
        manifest = self.settings.decimer_runtime_manifest_path
        if manifest is None or not manifest.resolve().is_file():
            raise ValueError("Configured DECIMER backend lost its immutable runtime manifest.")
        expected_sha256 = sha256_file(manifest.resolve())
        runtime_fingerprints = getattr(context, "runtime_fingerprints", None)
        identity = runtime_fingerprints.get("decimer_segmentation") if isinstance(runtime_fingerprints, dict) else None
        if not isinstance(identity, dict) or identity.get("manifest_sha256") != expected_sha256:
            raise ValueError("Configured DECIMER backend requires a matching decimer_segmentation runtime fingerprint.")

    def _execute_with_provider(self, context, inputs) -> ModuleExecution:
        stage_started = time.perf_counter()
        layout, topology, mapping, scene, scene_plan, layout_path, topology_path, mapping_path, scene_path, plan_path = self._inputs(inputs)
        artifact_dir = context.artifact_dir / self.stage_id
        output_path = artifact_dir / "structure_segments.json"
        mappings = {str(item["figure_object_id"]): item for item in mapping.get("mappings", []) if isinstance(item, dict) and isinstance(item.get("figure_object_id"), str)}
        objects_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in topology.get("structure_objects", []):
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str):
                objects_by_figure[str(item["figure_id"])].append(item)
        scene_by_figure = {
            str(item["figure_id"]): item
            for item in (scene or {}).get("figures", [])
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
        }
        plan_by_figure = {
            str(item["figure_id"]): item
            for item in (scene_plan or {}).get("figures", [])
            if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
        }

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
            scene_row = scene_by_figure.get(figure_id)
            if scene is not None and (
                scene_row is None
                or scene_row.get("selection_status") != "SELECTED_FOR_SEGMENTATION"
                or scene_row.get("ocsr_eligible") is not True
            ):
                backend_rows.append(
                    {
                        "figure_id": figure_id,
                        "status": "SKIPPED_BY_REACTION_SCENE",
                        "scene_kind": scene_row.get("scene_kind") if isinstance(scene_row, dict) else "SCENE_EVIDENCE_MISSING",
                        "decision_reasons": scene_row.get("decision_reasons", []) if isinstance(scene_row, dict) else ["SCENE_EVIDENCE_MISSING"],
                    }
                )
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
            provenance.append({"evidence_id": evidence_id, "producer": self.stage_id, "source_type": "MINERU_FIGURE_IMAGE", "source_ref": str(image_path), "source_hash": sha256_file(image_path), "page": figure["page_number"], "bbox": figure["page_bbox"], "field_paths": ["data.figures", "data.segments"], "notes": "The segmenter received the public topology Figure asset; no PDF was opened."})
            selected_object_ids = set(scene_row.get("selected_structure_object_ids", [])) if isinstance(scene_row, dict) else set()
            figure_objects = [
                item
                for item in objects_by_figure.get(figure_id, [])
                if not selected_object_ids or str(item.get("structure_object_id")) in selected_object_ids
            ]
            plan_row = plan_by_figure.get(figure_id)
            if plan_row is not None and plan_row.get("plan_status") == "PLAN_CONFIRMED" and self.settings.prefer_ai_scene_plan:
                candidate = _ai_scene_plan_candidate(
                    figure_id=figure_id,
                    instance_regions=[item for item in plan_row.get("instance_regions", []) if isinstance(item, dict)],
                    width=width,
                    height=height,
                )
            elif scene_plan is not None and self.settings.prefer_ai_scene_plan:
                backend_rows.append(
                    {
                        "figure_id": figure_id,
                        "status": "SKIPPED_BY_AI_SCENE_PLAN",
                        "scene_plan_status": plan_row.get("plan_status") if isinstance(plan_row, dict) else "PLAN_MISSING",
                    }
                )
                unresolved.append({"figure_id": figure_id, "reason": "AI_SCENE_PLAN_NOT_CONFIRMED"})
                continue
            else:
                request_id = "segment-" + sha256_value(
                    {"figure_id": figure_id, "image_sha256": figure["image_sha256"]}
                )[:24]
                candidate = self.candidate_provider.extract({"request_id": request_id, "figure_id": figure_id, "image_path": str(image_path), "image_sha256": figure["image_sha256"], "image_width": width, "image_height": height, "coordinate_system_required": "FIGURE_IMAGE_PX_TOP_LEFT"})
            if (
                candidate.status == "NOT_CONFIGURED"
                and self.settings.use_topology_geometry_fallback
                and not self.settings.decimer_command
                and not self.settings.decimer_worker_command
            ):
                candidate = _topology_geometry_candidate(
                    figure_id=figure_id,
                    objects=figure_objects,
                    width=width,
                    height=height,
                )
            backend_rows.append(candidate.backend)
            issues.extend(candidate.issues)
            if candidate.status != "CANDIDATES_AVAILABLE":
                unresolved.append(
                    {
                        "figure_id": figure_id,
                        "reason": "NO_EXPLICIT_TOPOLOGY_STRUCTURE_CANDIDATES"
                        if candidate.backend.get("mode") == "EXPLICIT_TOPOLOGY_BBOX" and candidate.status == "NO_STRUCTURES"
                        else candidate.status,
                    }
                )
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
                alignment = _alignment_candidates(raw_bbox, figure_objects, width, height)
                best = alignment[0] if alignment else None
                explicit_object_id = instance.get("topology_structure_object_id")
                if isinstance(explicit_object_id, str):
                    # The fallback's instance was created from this exact
                    # topology object, so retain that explicit identity rather
                    # than re-choosing a nearby candidate by score.
                    object_id = explicit_object_id
                    alignment_status = "OBJECT_ALIGNMENT_CONFIRMED"
                    alignment = [
                        {"figure_object_id": object_id, "score": 1.0, "iou": 1.0, "center_distance": 0.0},
                        *[item for item in alignment if item["figure_object_id"] != object_id],
                    ]
                    best = alignment[0]
                else:
                    unique = best is not None and float(best["score"]) >= self.settings.alignment_min_score and (len(alignment) == 1 or float(best["score"]) - float(alignment[1]["score"]) >= self.settings.alignment_min_margin)
                    object_id = str(best["figure_object_id"]) if unique and best is not None else None
                    # A hash-bound AI scene plan may provide only Figure
                    # geometry.  When topology emitted no object at all,
                    # preserve that narrow crop route without inventing an
                    # object identity, label, role, or reaction binding.
                    planner_geometry = candidate.backend.get("mode") == "AI_SCENE_PLAN_BBOX"
                    alignment_status = (
                        "OBJECT_ALIGNMENT_CONFIRMED"
                        if object_id
                        else "AI_SCENE_GEOMETRY_CONFIRMED"
                        if planner_geometry and not figure_objects and not alignment
                        else "OBJECT_ALIGNMENT_CONFLICT"
                    )
                reaction_id, role, label = _role_context(topology, mappings, object_id)
                hints = [str(value) for value in instance.get("classifier_hints", []) if isinstance(value, str)] if isinstance(instance.get("classifier_hints"), list) else []
                segment_evidence_id = f"segment-instance-{sha256_value({'segment': segment_id, 'raw_bbox': raw_bbox})[:16]}"
                metadata_path = asset_dir / "metadata.json"
                topology_geometry = candidate.backend.get("mode") == "EXPLICIT_TOPOLOGY_BBOX"
                planner_geometry = candidate.backend.get("mode") == "AI_SCENE_PLAN_BBOX"
                metadata = {"segment_id": segment_id, "figure_id": figure_id, "source_figure_path": str(image_path), "source_figure_sha256": figure["image_sha256"], "raw_mask_bbox_figure": list(raw_bbox), "expanded_mask_bbox_figure": list(expanded_bbox), "bbox_crop_bounds": list(bbox_bounds), "context_crop_bounds": list(context_bounds), "candidate_backend": candidate.backend, "scene_plan_region_id": instance.get("scene_plan_region_id"), "raw_mask_operation": "AI_SCENE_PLAN_RECTANGLE" if planner_geometry else "TOPOLOGY_BBOX_RECTANGLE" if topology_geometry else "DECIMER_MASK_AS_RETURNED", "expanded_mask_operation": "AI_SCENE_PLAN_RECTANGLE" if planner_geometry else "TOPOLOGY_BBOX_RECTANGLE" if topology_geometry else "DECIMER_EXPANDED_MASK_AS_RETURNED", "crop_operations": [{"kind": "bbox_crop", "padding_px": self.settings.bbox_padding_px}, {"kind": "context_crop", "padding_px": context_pad}], "alignment_candidates": alignment, "alignment_status": alignment_status, "classifier_hints": hints}
                atomic_write_json(metadata_path, metadata)
                segments.append({"segment_id": segment_id, "figure_id": figure_id, "page_number": figure["page_number"], "figure_object_id": object_id, "reaction_id": reaction_id, "reaction_role": role, "reaction_participations": _reaction_participations(topology, object_id), "compound_label": label, "raw_mask_path": str(raw_path.resolve()), "expanded_mask_path": str(expanded_path.resolve()), "bbox_crop_path": str(bbox_crop_path.resolve()), "structure_crop_path": str(raw_crop_path.resolve()), "context_crop_path": str(context_crop_path.resolve()), "candidate_crop_paths": {"raw_masked": str(raw_crop_path.resolve()), "expanded_masked": str(expanded_crop_path.resolve()), "bbox": str(bbox_crop_path.resolve())}, "metadata_path": str(metadata_path.resolve()), "bbox_figure": list(raw_bbox), "bbox_page": _page_bbox(figure, raw_bbox), "raw_mask_bbox_figure": list(raw_bbox), "expanded_mask_bbox_figure": list(expanded_bbox), "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT", "detection_score": float(instance["detection_score"]) if isinstance(instance.get("detection_score"), (int, float)) and 0 <= float(instance["detection_score"]) <= 1 else None, "alignment_confidence": float(best["score"]) if best else 0.0, "alignment_status": alignment_status, "alignment_candidates": alignment, "context_regions": regions, "classifier_hints": hints, "segment_status": alignment_status, "provenance_ids": [evidence_id, segment_evidence_id]})
                provenance.append({"evidence_id": segment_evidence_id, "producer": self.stage_id, "source_type": str(instance.get("instance_source_type") or "DECIMER_SEGMENTATION"), "source_ref": str(image_path), "source_hash": figure["image_sha256"], "page": figure["page_number"], "bbox": _page_bbox(figure, raw_bbox), "field_paths": ["data.segments"], "notes": "AI scene-plan instance geometry was materialized into a rectangular crop and deterministically re-aligned; the model supplied no chemistry, identity, role, or release value." if planner_geometry else "Topology bbox-derived rectangular masks and deterministic alignment were archived; no segmentation model was called." if topology_geometry else "Raw and expanded masks, all candidate crops, and deterministic alignment were archived."})

        provider_config: dict[str, object] = {}
        config = getattr(self.candidate_provider, "provenance_config", None)
        if callable(config):
            value = config()
            provider_config = value if isinstance(value, dict) else {}
        summary = Counter([str(item["alignment_status"]) for item in segments] + [str(item.get("reason")) for item in unresolved])
        geometry_confirmed_statuses = {"OBJECT_ALIGNMENT_CONFIRMED", "AI_SCENE_GEOMETRY_CONFIRMED"}
        document_status = "NO_SEGMENTS" if not segments else ("SEGMENT_CLEAN" if not unresolved and all(item["alignment_status"] in geometry_confirmed_statuses for item in segments) else "REVIEW_REQUIRED")
        data = {"document_id": layout["document_id"], "source_layout_path": layout_path, "source_topology_path": topology_path, "source_mapping_path": mapping_path, "source_reaction_scene_path": scene_path, "source_ai_scene_plan_path": plan_path, "segment_output_path": str(output_path.resolve()), "segmenter_version": SEGMENTER_VERSION, "candidate_backend": {"figures": backend_rows, "worker": provider_config}, "figures": figures_out, "segments": segments, "unresolved_objects": unresolved, "status_summary": dict(sorted(summary.items())), "document_status": document_status}
        atomic_write_json(output_path, data)
        if self.settings.render_visualization:
            from chem_workflow.modules.structure_segmenter.visualize import render_segmentation_overlays

            render_segmentation_overlays(data, artifact_dir / "visualizations")
        status = ModuleStatus.NO_DATA if not segments else (ModuleStatus.SUCCESS if document_status == "SEGMENT_CLEAN" else ModuleStatus.REVIEW_REQUIRED)
        return ModuleExecution(status=status, data=data, provenance=provenance, issues=issues, metrics={"figure_count": len(figures_out), "segment_count": len(segments), "alignment_confirmed_count": sum(item["alignment_status"] == "OBJECT_ALIGNMENT_CONFIRMED" for item in segments), "ai_scene_geometry_confirmed_count": sum(item["alignment_status"] == "AI_SCENE_GEOMETRY_CONFIRMED" for item in segments), "alignment_conflict_count": sum(item["alignment_status"] == "OBJECT_ALIGNMENT_CONFLICT" for item in segments), "stage_elapsed_seconds": round(time.perf_counter() - stage_started, 6), "worker_start_count": int(provider_config.get("worker_start_count", 0)), "worker_restart_count": int(provider_config.get("worker_restart_count", 0)), "worker_request_count": int(provider_config.get("worker_request_count", 0)), "worker_failure_count": int(provider_config.get("worker_failure_count", 0))})
