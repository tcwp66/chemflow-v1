from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.ai_scene_planner.contract import AiScenePlannerModule
from chem_workflow.statuses.common import ModuleStatus


class MockAiScenePlanner(AiScenePlannerModule):
    """Schema-valid placeholder; it never claims a visual AI was invoked."""

    def execute(self, context, inputs) -> ModuleExecution:
        scene = inputs["reaction_scene"]["data"]
        return ModuleExecution(
            status=ModuleStatus.NO_DATA,
            data={
                "document_id": scene["document_id"],
                "source_reaction_scene_path": scene.get("scene_output_path"),
                "source_reaction_topology_path": "mock://reaction_topology.json",
                "scene_plan_output_path": "mock://ai_scene_plan.json",
                "planner_version": "mock-1.0.0",
                "planner_backend": {"name": "mock", "status": "NOT_CONFIGURED"},
                "figures": [],
                "unresolved_figures": [],
                "status_summary": {"NOT_CONFIGURED": 1},
                "document_status": "NO_ELIGIBLE_SCENES",
            },
            issues=[{"code": "MOCK_AI_SCENE_PLANNER_NOT_RUN", "message": "No visual AI is run by the mock pipeline.", "severity": "INFO", "details": {}}],
            metrics={"mock": True, "planned_instance_count": 0},
        )
