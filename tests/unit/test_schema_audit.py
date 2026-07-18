from __future__ import annotations

from pathlib import Path

from chem_workflow.io import atomic_write_json
from chem_workflow.mocks.mock_document_parser import MockDocumentParser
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
