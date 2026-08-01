"""Semantic-first, model-assisted crop planning for Scheme and Scope figures."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file
from chem_workflow.modules.ai_scene_planner.adapters import DisabledScenePlanner, ScenePlanner
from chem_workflow.modules.ai_scene_planner.contract import AiScenePlannerModule
from chem_workflow.statuses.common import ModuleStatus


SCENE_PLAN_VERSION = "ai-scene-planner-1.0.0"


@dataclass(frozen=True)
class AiScenePlanSettings:
    reaction_scene_path: Path | None = None
    reaction_topology_path: Path | None = None
    figure_ids: tuple[str, ...] = ()
    min_instance_confidence: float = 0.50


def _artifact_data(path: Path, schema_name: str) -> dict[str, Any]:
    value = load_json(path)
    if isinstance(value, dict) and value.get("schema_name") == schema_name:
        value = value.get("data")
    if not isinstance(value, dict):
        raise ValueError(f"{path} does not contain a {schema_name} payload.")
    return value


def _bbox(value: object, *, width: int, height: int) -> list[float] | None:
    if not isinstance(value, list) or len(value) != 4 or any(not isinstance(item, (int, float)) or isinstance(item, bool) for item in value):
        return None
    x0, y0, x1, y1 = (float(item) for item in value)
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        return None
    return [round(item, 4) for item in (x0, y0, x1, y1)]


def _confidence(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= float(value) <= 1:
        return None
    return round(float(value), 6)


class AiScenePlanner(AiScenePlannerModule):
    """Convert a bounded visual-model response into a geometry-only artifact."""

    def __init__(self, settings: AiScenePlanSettings, planner: ScenePlanner | None = None) -> None:
        self.settings = settings
        self.provider = planner or DisabledScenePlanner()

    def _inputs(self, inputs: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], str | None, str | None]:
        if self.settings.reaction_scene_path is not None:
            scene_path = self.settings.reaction_scene_path.resolve()
            scene = _artifact_data(scene_path, "chem_workflow.reaction_scene")
        else:
            scene = inputs.get("reaction_scene", {}).get("data")
            scene_path = None
        if self.settings.reaction_topology_path is not None:
            topology_path = self.settings.reaction_topology_path.resolve()
            topology = _artifact_data(topology_path, "chem_workflow.reaction_topology")
        else:
            topology = inputs.get("topology_parser", {}).get("data")
            topology_path = None
        if not isinstance(scene, dict) or not isinstance(topology, dict):
            raise ValueError("AI scene planning requires public reaction_scene and reaction_topology artifacts.")
        if scene.get("document_id") != topology.get("document_id"):
            raise ValueError("AI scene plan inputs have different document_id values.")
        return scene, topology, str(scene_path) if scene_path else None, str(topology_path) if topology_path else None

    def _normalise_regions(self, plan: dict[str, Any], *, figure_id: str, width: int, height: int, evidence_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        templates: list[dict[str, Any]] = []
        instances: list[dict[str, Any]] = []
        excluded: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for group, target in (("template_regions", templates), ("instance_regions", instances), ("excluded_regions", excluded)):
            for index, raw in enumerate(plan.get(group, []), 1):
                if not isinstance(raw, dict):
                    issues.append({"code": "SCENE_PLAN_REGION_INVALID", "message": "AI scene-plan region was not an object.", "severity": "WARNING", "details": {"figure_id": figure_id, "group": group, "index": index}})
                    continue
                region_id = raw.get("region_id")
                if not isinstance(region_id, str) or not region_id or region_id in seen_ids:
                    issues.append({"code": "SCENE_PLAN_REGION_ID_INVALID", "message": "AI scene-plan region lacked a unique region_id.", "severity": "WARNING", "details": {"figure_id": figure_id, "group": group, "index": index}})
                    continue
                seen_ids.add(region_id)
                if group == "template_regions":
                    bbox = _bbox(raw.get("bbox"), width=width, height=height)
                    confidence = _confidence(raw.get("plan_confidence"))
                    markush = raw.get("markush_status")
                    if bbox is None or confidence is None or markush not in {"MARKUSH_OR_OPEN", "NO_MARKUSH_OBSERVED", "UNDETERMINED"}:
                        issues.append({"code": "SCENE_PLAN_TEMPLATE_INVALID", "message": "AI template region had invalid geometry or bounded metadata.", "severity": "WARNING", "details": {"figure_id": figure_id, "region_id": region_id}})
                        continue
                    target.append({"region_id": region_id, "bbox": bbox, "plan_confidence": confidence, "markush_status": markush, "evidence_refs": [evidence_id]})
                elif group == "instance_regions":
                    card_bbox = _bbox(raw.get("card_bbox"), width=width, height=height)
                    structure_bbox = _bbox(raw.get("structure_bbox"), width=width, height=height)
                    result_value = raw.get("result_bbox")
                    result_bbox = None if result_value is None else _bbox(result_value, width=width, height=height)
                    confidence = _confidence(raw.get("plan_confidence"))
                    if card_bbox is None or structure_bbox is None or (result_value is not None and result_bbox is None) or confidence is None:
                        issues.append({"code": "SCENE_PLAN_INSTANCE_INVALID", "message": "AI instance region had invalid card, structure, or result geometry.", "severity": "WARNING", "details": {"figure_id": figure_id, "region_id": region_id}})
                        continue
                    target.append({"region_id": region_id, "card_bbox": card_bbox, "structure_bbox": structure_bbox, "result_bbox": result_bbox, "plan_confidence": confidence, "evidence_refs": [evidence_id]})
                else:
                    bbox = _bbox(raw.get("bbox"), width=width, height=height)
                    reason = raw.get("reason")
                    if bbox is None or not isinstance(reason, str) or not reason.strip():
                        issues.append({"code": "SCENE_PLAN_EXCLUSION_INVALID", "message": "AI exclusion region had invalid geometry or reason.", "severity": "WARNING", "details": {"figure_id": figure_id, "region_id": region_id}})
                        continue
                    target.append({"region_id": region_id, "bbox": bbox, "reason": reason.strip(), "evidence_refs": [evidence_id]})
        return templates, instances, excluded, issues

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        scene, topology, scene_path, topology_path = self._inputs(inputs)
        output_path = context.artifact_dir / self.stage_id / "ai_scene_plan.json"
        figures_by_id = {str(item.get("figure_id")): item for item in topology.get("figures", []) if isinstance(item, dict) and isinstance(item.get("figure_id"), str)}
        rows: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        backend_rows: list[dict[str, Any]] = []
        selected = [
            item for item in scene.get("figures", [])
            if isinstance(item, dict)
            and item.get("selection_status") == "SELECTED_FOR_SEGMENTATION"
            and item.get("ocsr_eligible") is True
            and (not self.settings.figure_ids or item.get("figure_id") in self.settings.figure_ids)
        ]
        for scene_row in selected:
            figure_id = str(scene_row["figure_id"])
            figure = figures_by_id.get(figure_id)
            if not isinstance(figure, dict):
                unresolved.append({"figure_id": figure_id, "reason": "SCENE_PLAN_FIGURE_NOT_IN_TOPOLOGY"})
                continue
            image_path = Path(str(figure.get("image_path") or ""))
            width, height = figure.get("image_width"), figure.get("image_height")
            if not image_path.is_file() or not isinstance(width, int) or not isinstance(height, int) or width < 1 or height < 1:
                unresolved.append({"figure_id": figure_id, "reason": "SCENE_PLAN_FIGURE_IMAGE_INVALID"})
                continue
            image_sha256 = str(figure.get("image_sha256") or "")
            if not image_sha256 or sha256_file(image_path) != image_sha256:
                unresolved.append({"figure_id": figure_id, "reason": "SCENE_PLAN_IMAGE_HASH_MISMATCH"})
                continue
            request = {
                "operation": "plan_figure_scene",
                "prompt_version": "ai-scene-plan-geometry-only-v1",
                "instructions": [
                    "Inspect the one Figure image and its declared semantic scene context.",
                    "Locate shared reaction templates separately from repeated product/example cards.",
                    "Return only Figure-image pixel rectangles. Do not return labels, molecular identities, reaction roles, SMILES, chemical graphs, candidate selections, or release decisions.",
                    "For each example card, give card_bbox and the tightly bounded structure_bbox. result_bbox may be null when no result text is visible.",
                    "Classify only the visible template as MARKUSH_OR_OPEN, NO_MARKUSH_OBSERVED, or UNDETERMINED. This is a visual observation, not a release decision.",
                ],
                "figure": {
                    "figure_id": figure_id, "page_number": figure.get("page_number"), "image_path": str(image_path.resolve()),
                    "image_sha256": image_sha256, "image_width": width, "image_height": height,
                    "scene_kind": scene_row.get("scene_kind"), "semantic_event_ids": scene_row.get("semantic_event_ids", []),
                    "scope_template_ids": scene_row.get("scope_template_ids", []),
                },
                "required_output": {
                    "template_regions": [{"region_id": "string", "bbox": ["x0", "y0", "x1", "y1"], "plan_confidence": "0..1", "markush_status": "MARKUSH_OR_OPEN|NO_MARKUSH_OBSERVED|UNDETERMINED"}],
                    "instance_regions": [{"region_id": "string", "card_bbox": ["x0", "y0", "x1", "y1"], "structure_bbox": ["x0", "y0", "x1", "y1"], "result_bbox": ["x0", "y0", "x1", "y1"], "plan_confidence": "0..1"}],
                    "excluded_regions": [{"region_id": "string", "bbox": ["x0", "y0", "x1", "y1"], "reason": "visible non-example content"}],
                },
            }
            result = self.provider.plan_scene(request)
            backend_rows.append({"figure_id": figure_id, "status": result.status, "planner_model": result.planner_model, "prompt_version": result.prompt_version, "error_code": result.error_code})
            raw_path: Path | None = None
            raw_hash: str | None = None
            if result.raw_response is not None:
                raw_path = context.artifact_dir / self.stage_id / "raw_responses" / f"{figure_id}.json"
                atomic_write_json(raw_path, result.raw_response)
                raw_hash = sha256_file(raw_path)
            evidence_id = f"ai-scene-plan:{figure_id}:{image_sha256[:16]}"
            common = {
                "figure_id": figure_id, "page_number": int(figure["page_number"]), "image_path": str(image_path.resolve()),
                "image_sha256": image_sha256, "image_width": width, "image_height": height,
                "raw_response_path": str(raw_path.resolve()) if raw_path else None, "raw_response_sha256": raw_hash,
                "evidence_refs": [evidence_id], "issues": [],
            }
            if result.status != "SUCCESS" or result.plan is None:
                row = {**common, "plan_status": "PLAN_FAILED", "template_regions": [], "instance_regions": [], "excluded_regions": [], "issues": [{"code": result.error_code or "SCENE_PLAN_FAILED", "message": result.error_message or "AI scene planning failed.", "severity": "WARNING", "details": {"figure_id": figure_id}}]}
                rows.append(row); unresolved.append({"figure_id": figure_id, "reason": result.error_code or "SCENE_PLAN_FAILED", "evidence_refs": [evidence_id]}); issues.extend(row["issues"]); continue
            templates, instances, excluded, region_issues = self._normalise_regions(result.plan, figure_id=figure_id, width=width, height=height, evidence_id=evidence_id)
            eligible_instances = [item for item in instances if item["plan_confidence"] >= self.settings.min_instance_confidence]
            status = "PLAN_CONFIRMED" if eligible_instances and not region_issues else "PLAN_REVIEW_REQUIRED"
            row = {**common, "plan_status": status, "template_regions": templates, "instance_regions": eligible_instances, "excluded_regions": excluded, "issues": region_issues}
            rows.append(row); issues.extend(region_issues)
            if status != "PLAN_CONFIRMED":
                unresolved.append({"figure_id": figure_id, "reason": "SCENE_PLAN_INSUFFICIENT_OR_INVALID", "evidence_refs": [evidence_id]})
            provenance.append({"evidence_id": evidence_id, "producer": self.stage_id, "source_type": "AI_VISUAL_SCENE_PLAN", "source_ref": str(image_path.resolve()), "source_hash": image_sha256, "page": int(figure["page_number"]), "bbox": figure.get("page_bbox") if isinstance(figure.get("page_bbox"), list) else None, "field_paths": ["data.figures"], "notes": "AI output is restricted to hash-bound Figure geometry. It has no authority to return chemistry, identities, roles, or release flags."})
        summary = Counter(str(item["plan_status"]) for item in rows)
        document_status = "NO_ELIGIBLE_SCENES" if not selected else ("SCENE_PLAN_READY" if rows and not unresolved and all(item["plan_status"] == "PLAN_CONFIRMED" for item in rows) else "REVIEW_REQUIRED")
        data = {
            "document_id": str(scene["document_id"]), "source_reaction_scene_path": scene_path,
            "source_reaction_topology_path": topology_path, "scene_plan_output_path": str(output_path.resolve()),
            "planner_version": SCENE_PLAN_VERSION, "planner_backend": {"figures": backend_rows}, "figures": rows,
            "unresolved_figures": unresolved, "status_summary": dict(sorted(summary.items())), "document_status": document_status,
        }
        atomic_write_json(output_path, data)
        module_status = ModuleStatus.NO_DATA if not selected else (ModuleStatus.SUCCESS if document_status == "SCENE_PLAN_READY" else ModuleStatus.REVIEW_REQUIRED)
        return ModuleExecution(status=module_status, data=data, provenance=provenance, issues=issues, metrics={"selected_figure_count": len(selected), "planned_figure_count": len(rows), "planned_instance_count": sum(len(item["instance_regions"]) for item in rows), "review_figure_count": len(unresolved)})
