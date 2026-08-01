from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.ai_scene_plan import AI_SCENE_PLAN_SCHEMA, SCHEMA_NAME


class AiScenePlannerModule(BaseModule):
    """Publish AI-proposed Figure geometry only; never chemical identities."""

    stage_id = "ai_scene_planner"
    schema_name = SCHEMA_NAME
    output_schema = AI_SCENE_PLAN_SCHEMA
    public_artifact_filename = "ai_scene_plan.json"

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_reaction_scene_path": None,
            "source_reaction_topology_path": None,
            "scene_plan_output_path": None,
            "planner_version": "ai-scene-planner-1.0.0",
            "planner_backend": {},
            "figures": [],
            "unresolved_figures": [],
            "status_summary": {},
            "document_status": "NO_ELIGIBLE_SCENES",
        }
