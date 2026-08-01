from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.reaction_scene import REACTION_SCENE_SCHEMA, SCHEMA_NAME


class ReactionSceneModule(BaseModule):
    """Publish a non-releasing semantic routing decision for visual scenes."""

    stage_id = "reaction_scene"
    schema_name = SCHEMA_NAME
    output_schema = REACTION_SCENE_SCHEMA
    public_artifact_filename = "reaction_scene.json"

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_chemical_semantics_path": None,
            "source_reaction_topology_path": None,
            "source_multimodal_mapping_path": None,
            "scene_output_path": None,
            "scene_version": "reaction-scene-builder-1.2.1",
            "figures": [],
            "unresolved_figures": [],
            "status_summary": {},
            "document_status": "NO_ELIGIBLE_SCENES",
        }
