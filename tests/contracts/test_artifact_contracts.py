from chem_workflow.mocks import create_mock_registry
from chem_workflow.orchestration.dependency_graph import STAGE_ORDER
from chem_workflow.orchestration.pipeline import Pipeline
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import validate_artifact


def test_every_mock_stage_emits_schema_valid_artifact(tmp_path, default_config):
    context = RunContext("contract-test", tmp_path / "contract-test", default_config)
    run = Pipeline(create_mock_registry()).run(context, force=True)

    assert len(run.results) == len(STAGE_ORDER)
    for result in run.results.values():
        artifact = result.artifact
        validate_artifact(artifact, SCHEMA_REGISTRY[artifact["schema_name"]])
        assert artifact["status"] == result.status.value
        assert "provenance" in artifact
        assert "issues" in artifact
