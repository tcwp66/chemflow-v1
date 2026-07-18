import json

from chem_workflow.mocks import create_mock_registry
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.orchestration.single_stage import run_single_stage


def test_stage_can_run_from_only_declared_checkpoint_inputs(tmp_path, default_config):
    context = RunContext("single-stage", tmp_path / "single-stage", default_config)
    registry = create_mock_registry()

    document = run_single_stage(
        context=context,
        registry=registry,
        stage_id="document_parser",
        force=True,
    )
    semantic = run_single_stage(
        context=context,
        registry=registry,
        stage_id="semantic_parser",
        force=True,
    )

    assert document.status.value == "SUCCESS"
    assert semantic.status.value == "SUCCESS"
    assert semantic.artifact["data"]["text_reactions"][0]["reactant_entity_ids"] == ["entity-A"]
    manifest = json.loads((context.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["overall_status"] == "RUNNING"
    assert set(manifest["stages"]) == {"document_parser", "semantic_parser"}
