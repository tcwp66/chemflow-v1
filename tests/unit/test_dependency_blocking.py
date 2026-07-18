from datetime import UTC, datetime

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.io import sha256_value
from chem_workflow.mocks.mock_semantic_parser import MockSemanticParser
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact
from chem_workflow.schemas.document_layout import SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


def test_failed_upstream_blocks_module_without_executing(tmp_path, default_config):
    now = datetime.now(UTC).isoformat()
    failed_artifact = make_artifact(
        schema_name=SCHEMA_NAME,
        run_id="blocked-test",
        stage_id="document_parser",
        status=ModuleStatus.FAILED,
        data={"documents": []},
        issues=[
            {"code": "SYNTHETIC_FAILURE", "message": "test failure", "severity": "ERROR", "details": {}}
        ],
    )
    failed_result = ModuleResult(
        stage_id="document_parser",
        status=ModuleStatus.FAILED,
        artifact=failed_artifact,
        started_at=now,
        finished_at=now,
        input_fingerprint="test",
    )
    context = RunContext("blocked-test", tmp_path / "blocked-test", default_config)
    result = MockSemanticParser().run(
        context=context,
        dependencies={"document_parser": failed_result},
        input_fingerprint=sha256_value(failed_artifact),
    )

    assert result.status == ModuleStatus.BLOCKED_DEPENDENCY
    assert result.artifact["data"]["entities"] == []
    assert result.artifact["data"]["text_reactions"] == []
    assert result.artifact["data"]["reaction_events"] == []
    assert result.artifact["data"]["document_status"] == "NO_REACTION_EVIDENCE"
    assert result.artifact["issues"][0]["code"] == "UPSTREAM_DEPENDENCY_BLOCKED"
