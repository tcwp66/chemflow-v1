from __future__ import annotations

from pathlib import Path

from chem_workflow.io import atomic_write_json
from chem_workflow.mocks.mock_document_parser import MockDocumentParser
from chem_workflow.modules.scope_series_expander import ScopeSeriesExpander, ScopeSeriesExpanderSettings
from chem_workflow.orchestration.checkpoint import run_external_stage
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.orchestration.schema_audit import FrozenSchemaAuditor
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import validate_artifact


def _document_checkpoint(tmp_path: Path, default_config) -> tuple[Path, dict]:
    context = RunContext("schema-audit", tmp_path / "run", default_config)
    result = MockDocumentParser().run(context=context, dependencies={}, input_fingerprint="fixture")
    path = tmp_path / "document_parser.json"
    atomic_write_json(path, result.to_dict())
    return path, result.to_dict()


def test_canonical_envelope_includes_frozen_producer_metadata(tmp_path: Path, default_config) -> None:
    path, checkpoint = _document_checkpoint(tmp_path, default_config)
    artifact = checkpoint["artifact"]
    validate_artifact(artifact, SCHEMA_REGISTRY[artifact["schema_name"]])
    assert artifact["schema_version"] == "2.0.0"
    assert artifact["producer_module"] == "document_parser"
    assert artifact["producer_version"]
    assert path.is_file()


def test_schema_audit_accepts_current_checkpoint_and_rejects_bare_legacy_projection(tmp_path: Path, default_config) -> None:
    checkpoint_path, checkpoint = _document_checkpoint(tmp_path, default_config)
    auditor = FrozenSchemaAuditor(Path(__file__).resolve().parents[2] / "config" / "schema_freeze.yaml")

    current = auditor.inspect("document_layout", checkpoint_path)
    assert current["passed"] is True
    assert current["classification"] == "FROZEN_COMPATIBLE"

    bare_path = tmp_path / "document_layout.json"
    atomic_write_json(bare_path, checkpoint["artifact"]["data"])
    legacy = auditor.inspect("document_layout", bare_path)
    assert legacy["passed"] is False
    assert legacy["code"] == "LEGACY_UNENVELOPED_ARTIFACT"
    assert legacy["rebuild_action"] == "RERUN_DECLARED_PRODUCER"


def test_schema_audit_rejects_metadata_patched_wrong_producer(tmp_path: Path, default_config) -> None:
    checkpoint_path, checkpoint = _document_checkpoint(tmp_path, default_config)
    checkpoint["artifact"]["producer_module"] = "semantic_parser"
    atomic_write_json(checkpoint_path, checkpoint)

    auditor = FrozenSchemaAuditor(Path(__file__).resolve().parents[2] / "config" / "schema_freeze.yaml")
    record = auditor.inspect("document_layout", checkpoint_path)
    assert record["passed"] is False
    assert record["code"] == "PRODUCER_MODULE_MISMATCH"


def test_optional_frozen_partial_sidecars_do_not_block_a_formal_audit_when_absent(tmp_path: Path) -> None:
    auditor = FrozenSchemaAuditor(Path(__file__).resolve().parents[2] / "config" / "schema_freeze.yaml")
    report = auditor.audit({})
    rows = {item["artifact"]: item for item in report["records"]}
    assert rows["verified_partial_records"]["passed"] is True
    assert rows["verified_partial_records"]["classification"] == "OPTIONAL_NOT_PROVIDED"
    assert rows["partial_verified_results_report"]["passed"] is True


def test_external_stage_cache_is_an_envelope_and_public_json_is_only_its_projection(tmp_path: Path, default_config) -> None:
    scope_path = tmp_path / "scope_semantics.json"
    scope_path.write_text(
        '{"document_id":"paper","template_relations":[],"instance_assignments":[]}',
        encoding="utf-8",
    )
    context = RunContext("external-envelope", tmp_path / "run", default_config)
    result = run_external_stage(
        context=context,
        module=ScopeSeriesExpander(ScopeSeriesExpanderSettings(scope_path)),
        explicit_inputs={"scope_semantics": scope_path},
    )
    envelope_path = context.artifact_dir / "scope_series_expander" / "pair_tasks.artifact.json"
    projection_path = context.artifact_dir / "scope_series_expander" / "pair_tasks.json"
    checkpoint_path = context.checkpoint_dir / "scope_series_expander.json"
    envelope = __import__("json").loads(envelope_path.read_text(encoding="utf-8"))
    validate_artifact(envelope, SCHEMA_REGISTRY["chem_workflow.scope_pair_tasks"])
    assert __import__("json").loads(projection_path.read_text(encoding="utf-8")) == envelope["payload"]
    checkpoint = __import__("json").loads(checkpoint_path.read_text(encoding="utf-8"))
    assert checkpoint["artifact"]["artifact_id"] == result.artifact["artifact_id"]
    assert "artifact_id" not in __import__("json").loads(projection_path.read_text(encoding="utf-8"))
