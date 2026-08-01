from __future__ import annotations

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.reaction_graph import ReactionGraphBuilder, ReactionGraphSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.reaction_graph import REACTION_GRAPH_SCHEMA, REACTION_GRAPH_SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


def test_reaction_graph_empty_artifact_obeys_extended_public_contract(tmp_path, default_config) -> None:
    module = ReactionGraphBuilder(
        ReactionGraphSettings(
            validated_structures_path=tmp_path / "validated_structures.json",
            validated_reactions_path=tmp_path / "validated_reactions.json",
            visual_reviews_path=tmp_path / "visual_structure_review.json",
            resolved_structures_path=tmp_path / "resolved_structures.json",
            reaction_topology_path=tmp_path / "reaction_topology.json",
            multimodal_mapping_path=tmp_path / "multimodal_mapping.json",
            chemical_semantics_path=tmp_path / "chemical_semantics.json",
            stereo_evidence_path=tmp_path / "stereo_evidence.json",
        )
    )
    context = RunContext("contract", tmp_path / "run", default_config)
    artifact = make_artifact(schema_name=REACTION_GRAPH_SCHEMA_NAME, run_id=context.run_id, stage_id=module.stage_id, status=ModuleStatus.NO_DATA, data=module.empty_data())
    validate_artifact(artifact, REACTION_GRAPH_SCHEMA)
