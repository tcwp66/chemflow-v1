from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.reaction_scene import ReactionSceneModule
from chem_workflow.statuses.common import ModuleStatus


class MockReactionScene(ReactionSceneModule):
    """Schema-valid placeholder; it never interprets a real paper."""

    def execute(self, context, inputs) -> ModuleExecution:
        topology = inputs["topology_parser"]["data"]
        rows = []
        for figure in topology.get("figures", []):
            if not isinstance(figure, dict):
                continue
            figure_id = str(figure["figure_id"])
            objects = [
                str(item["structure_object_id"])
                for item in topology.get("structure_objects", [])
                if isinstance(item, dict) and item.get("figure_id") == figure_id and isinstance(item.get("structure_object_id"), str)
            ]
            rows.append({
                "figure_id": figure_id,
                "page_number": int(figure["page_number"]),
                "figure_refs": list(figure.get("figure_refs", [])),
                "scene_kind": "UNRESOLVED_CHEMICAL_SCENE",
                "selection_status": "REVIEW_REQUIRED",
                "ocsr_eligible": False,
                "ai_recovery_eligible": False,
                "selected_structure_object_ids": [],
                "excluded_structure_object_ids": objects,
                "semantic_event_ids": [],
                "scope_template_ids": [],
                "evidence_refs": ["mock-reaction-scene"],
                "decision_reasons": ["MOCK_REACTION_SCENE_NOT_RUN"],
            })
        return ModuleExecution(
            status=ModuleStatus.NO_DATA,
            data={
                "document_id": topology["document_id"],
                "source_chemical_semantics_path": "mock://chemical_semantics.json",
                "source_reaction_topology_path": "mock://reaction_topology.json",
                "source_multimodal_mapping_path": "mock://multimodal_mapping.json",
                "scene_output_path": "mock://reaction_scene.json",
                "scene_version": "mock-1.0.0",
                "figures": rows,
                "unresolved_figures": [{"figure_id": item["figure_id"], "reason": "MOCK_REACTION_SCENE_NOT_RUN"} for item in rows],
                "status_summary": {"REVIEW_REQUIRED": len(rows)},
                "document_status": "NO_ELIGIBLE_SCENES",
            },
            metrics={"mock": True, "selected_figure_count": 0},
        )
