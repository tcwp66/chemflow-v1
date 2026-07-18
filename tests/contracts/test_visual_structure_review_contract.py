from __future__ import annotations

from pathlib import Path

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.visual_reviewer import JsonCommandRdkitStructureRenderer, VisualStructureReviewer, VisualStructureReviewSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.visual_structure_review import SCHEMA_NAME, VISUAL_STRUCTURE_REVIEW_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


def test_visual_review_empty_artifact_obeys_public_contract(tmp_path, default_config) -> None:
    module = VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=Path("validated.json"),
            resolved_structures_path=Path("resolved.json"),
            structure_segments_path=Path("segments.json"),
            crop_qc_path=Path("crop_qc.json"),
        ),
        renderer=JsonCommandRdkitStructureRenderer((r"D:\ai4s\rdkit-demo-env\python.exe", "renderer.py")),
    )
    context = RunContext("contract", tmp_path / "run", default_config)
    artifact = make_artifact(
        schema_name=SCHEMA_NAME,
        run_id=context.run_id,
        stage_id=module.stage_id,
        status=ModuleStatus.NO_DATA,
        data=module.empty_data(),
    )
    validate_artifact(artifact, VISUAL_STRUCTURE_REVIEW_SCHEMA)
