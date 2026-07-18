from chem_workflow.mocks import create_mock_registry
from chem_workflow.orchestration.pipeline import Pipeline
from chem_workflow.orchestration.run_context import RunContext


def test_second_identical_run_reuses_all_checkpoints(tmp_path, default_config):
    context = RunContext("checkpoint-test", tmp_path / "checkpoint-test", default_config)
    pipeline = Pipeline(create_mock_registry())

    first = pipeline.run(context, force=True)
    second = pipeline.run(context, force=False)

    assert not any(result.checkpoint_hit for result in first.results.values())
    assert all(result.checkpoint_hit for result in second.results.values())
