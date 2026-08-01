from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image, ImageDraw

from chem_workflow.modules.ai_scene_planner import AiScenePlanSettings, AiScenePlanner, ScenePlanResult
from chem_workflow.modules.structure_segmenter import DecimerStructureSegmenter, SegmentationSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class ControlledScenePlanner:
    def provenance_config(self) -> dict[str, object]:
        return {"model_name": "controlled-scene-planner", "checkpoint_hash": "a" * 64}

    def plan_scene(self, request: dict) -> ScenePlanResult:
        assert request["operation"] == "plan_figure_scene"
        return ScenePlanResult(
            "SUCCESS",
            {
                "template_regions": [
                    {"region_id": "template", "bbox": [10, 8, 190, 42], "plan_confidence": 0.97, "markush_status": "MARKUSH_OR_OPEN"},
                ],
                "instance_regions": [
                    {"region_id": "example-a", "card_bbox": [20, 50, 95, 115], "structure_bbox": [28, 60, 62, 93], "result_bbox": [30, 96, 80, 108], "plan_confidence": 0.95},
                ],
                "excluded_regions": [
                    {"region_id": "caption", "bbox": [0, 116, 200, 120], "reason": "caption text"},
                ],
            },
            {"status": "SUCCESS", "planner_model": "controlled-scene-planner", "prompt_version": "ai-scene-plan-geometry-only-v1", "plan": {}},
            "controlled-scene-planner",
            "ai-scene-plan-geometry-only-v1",
            None,
            None,
        )


def _write_inputs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    image_path = tmp_path / "scope.png"
    image = Image.new("RGB", (200, 120), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 8, 190, 42), outline="black", width=2)
    draw.rectangle((28, 60, 62, 93), outline="black", width=2)
    image.save(image_path)
    image_sha = hashlib.sha256(image_path.read_bytes()).hexdigest()
    topology = {
        "document_id": "scene-plan-fixture",
        "figures": [{"figure_id": "scope-1", "page_number": 1, "page_bbox": [0, 0, 200, 120], "image_path": str(image_path), "image_sha256": image_sha, "image_width": 200, "image_height": 120, "image_origin": "MINERU_FIGURE_IMAGE"}],
        "structure_objects": [{"structure_object_id": "product-a", "figure_id": "scope-1", "page_number": 1, "bbox": [28, 60, 62, 93]}],
        "arrow_objects": [], "condition_regions": [], "figure_reactions": [],
    }
    scene = {
        "document_id": "scene-plan-fixture",
        "figures": [{"figure_id": "scope-1", "scene_kind": "SCOPE_SCENE", "selection_status": "SELECTED_FOR_SEGMENTATION", "ocsr_eligible": True, "semantic_event_ids": [], "scope_template_ids": ["scope-template-1"], "selected_structure_object_ids": ["product-a"]}],
    }
    layout = {"document_id": "scene-plan-fixture", "pages": [{"page_number": 1, "text_blocks": []}]}
    mapping = {"document_id": "scene-plan-fixture", "mappings": []}
    paths = (tmp_path / "scene.json", tmp_path / "topology.json", tmp_path / "layout.json", tmp_path / "mapping.json")
    for path, value in zip(paths, (scene, topology, layout, mapping)):
        path.write_text(json.dumps(value), encoding="utf-8")
    return paths


def test_ai_scene_plan_drives_instance_crops_without_decimer(tmp_path, default_config) -> None:
    scene_path, topology_path, layout_path, mapping_path = _write_inputs(tmp_path)
    result = AiScenePlanner(
        AiScenePlanSettings(reaction_scene_path=scene_path, reaction_topology_path=topology_path),
        planner=ControlledScenePlanner(),
    ).run(
        context=RunContext("ai-scene-plan", tmp_path / "scene-plan-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.SUCCESS
    plan = result.artifact["data"]
    assert plan["document_status"] == "SCENE_PLAN_READY"
    assert plan["figures"][0]["template_regions"][0]["markush_status"] == "MARKUSH_OR_OPEN"
    assert plan["figures"][0]["instance_regions"][0]["region_id"] == "example-a"
    assert Path(plan["figures"][0]["raw_response_path"]).is_file()

    plan_path = tmp_path / "ai-scene-plan.artifact.json"
    plan_path.write_text(json.dumps(result.artifact), encoding="utf-8")
    segments = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
            reaction_scene_path=scene_path,
            ai_scene_plan_path=plan_path,
            decimer_command=(),
        )
    ).run(
        context=RunContext("ai-plan-segments", tmp_path / "segments-run", default_config),
        dependencies={}, input_fingerprint="fixture",
    )

    assert segments.status is ModuleStatus.SUCCESS
    data = segments.artifact["data"]
    assert data["source_ai_scene_plan_path"] == str(plan_path.resolve())
    assert data["candidate_backend"]["figures"][0]["mode"] == "AI_SCENE_PLAN_BBOX"
    assert len(data["segments"]) == 1
    assert data["segments"][0]["figure_object_id"] == "product-a"
    metadata = json.loads(Path(data["segments"][0]["metadata_path"]).read_text(encoding="utf-8"))
    assert metadata["scene_plan_region_id"] == "example-a"
    assert metadata["raw_mask_operation"] == "AI_SCENE_PLAN_RECTANGLE"


def test_ai_scene_plan_geometry_can_be_cropped_without_topology_identity(tmp_path, default_config) -> None:
    """A plan may localize a Scope card when topology emitted no object."""
    scene_path, topology_path, layout_path, mapping_path = _write_inputs(tmp_path)
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    topology["structure_objects"] = []
    topology_path.write_text(json.dumps(topology), encoding="utf-8")
    plan_result = AiScenePlanner(
        AiScenePlanSettings(reaction_scene_path=scene_path, reaction_topology_path=topology_path),
        planner=ControlledScenePlanner(),
    ).run(
        context=RunContext("ai-scene-plan-unbound", tmp_path / "scene-plan-unbound-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    plan_path = tmp_path / "ai-scene-plan-unbound.artifact.json"
    plan_path.write_text(json.dumps(plan_result.artifact), encoding="utf-8")
    result = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
            reaction_scene_path=scene_path,
            ai_scene_plan_path=plan_path,
            decimer_command=(),
        )
    ).run(
        context=RunContext("ai-plan-unbound-segments", tmp_path / "segments-unbound-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.SUCCESS
    segment = result.artifact["data"]["segments"][0]
    assert segment["figure_object_id"] is None
    assert segment["alignment_status"] == "AI_SCENE_GEOMETRY_CONFIRMED"
