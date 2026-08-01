"""Fail-closed inspection for frozen public artifact contracts.

The auditor never modifies an artifact.  In particular, it does not add a
version field to an older JSON projection: that would create a misleading
claim that the old producer obeyed the current contract.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import SCHEMA_VERSION


CANONICAL_ENVELOPE_FIELDS = {
    "schema_name",
    "schema_version",
    "artifact_id",
    "producer_module",
    "producer_version",
    "run_id",
    "stage_id",
    "input_fingerprints",
    "config_fingerprints",
    "model_weight_sha256",
    "status",
    "created_at",
    "data",
    "payload",
    "provenance",
    "issues",
    "warnings",
    "errors",
    "metrics",
}


class SchemaAuditError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def load_freeze(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle) or {}
    if not isinstance(value, dict):
        raise ValueError(f"Schema-freeze root must be an object: {path}")
    if value.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(
            f"Schema-freeze version {value.get('schema_version')!r} does not match runtime {SCHEMA_VERSION!r}."
        )
    return value


def unwrap_module_result(value: dict[str, Any]) -> dict[str, Any]:
    """Accept a checkpoint's ModuleResult wrapper, never a bare projection."""

    nested = value.get("artifact")
    if isinstance(nested, dict):
        return nested
    return value


class FrozenSchemaAuditor:
    def __init__(self, freeze_path: Path) -> None:
        self.freeze_path = freeze_path.resolve()
        self.freeze = load_freeze(self.freeze_path)
        artifacts = self.freeze.get("artifacts")
        if not isinstance(artifacts, dict):
            raise ValueError("schema_freeze.yaml must contain an artifacts object.")
        self.specs = {str(name): value for name, value in artifacts.items() if isinstance(value, dict)}

    def inspect(self, logical_name: str, path: Path) -> dict[str, Any]:
        spec = self.specs.get(logical_name)
        if spec is None:
            return {
                "artifact": logical_name,
                "path": str(path),
                "passed": False,
                "classification": "UNDECLARED_ARTIFACT",
                "code": "ARTIFACT_NOT_IN_FREEZE",
                "rebuild_action": "ADD_TO_SCHEMA_FREEZE_OR_REMOVE_BINDING",
            }
        if not path.is_file():
            return {
                "artifact": logical_name,
                "path": str(path),
                "passed": False,
                "classification": "MISSING",
                "code": "ARTIFACT_MISSING",
                "rebuild_action": "RERUN_DECLARED_PRODUCER",
            }
        try:
            raw = load_json(path)
            if not isinstance(raw, dict):
                raise SchemaAuditError("ARTIFACT_ROOT_NOT_OBJECT", "Artifact root is not a JSON object.")
            envelope = unwrap_module_result(raw)
            if not CANONICAL_ENVELOPE_FIELDS <= set(envelope):
                raise SchemaAuditError(
                    "LEGACY_UNENVELOPED_ARTIFACT",
                    "Artifact lacks the frozen canonical envelope; it must be rebuilt rather than metadata-patched.",
                )
            schema_name = str(spec["schema_name"])
            if envelope.get("schema_name") != schema_name:
                raise SchemaAuditError("SCHEMA_NAME_MISMATCH", f"Expected {schema_name!r}.")
            if envelope.get("schema_version") != SCHEMA_VERSION:
                raise SchemaAuditError("SCHEMA_VERSION_MISMATCH", f"Expected schema version {SCHEMA_VERSION!r}.")
            schema = SCHEMA_REGISTRY.get(schema_name)
            if schema is None:
                raise SchemaAuditError("SCHEMA_UNAVAILABLE", f"Schema registry does not contain {schema_name!r}.")
            Draft202012Validator(schema).validate(envelope)
            if envelope.get("payload") != envelope.get("data"):
                raise SchemaAuditError("PAYLOAD_DATA_MISMATCH", "Envelope payload must equal the compatibility data projection.")
            expected_producer = str(spec["producer_module"])
            if envelope.get("producer_module") != expected_producer:
                raise SchemaAuditError(
                    "PRODUCER_MODULE_MISMATCH",
                    f"Expected producer {expected_producer!r}, received {envelope.get('producer_module')!r}.",
                )
            data = envelope["data"]
            version_field = str(spec["version_field"])
            producer_version = data.get(version_field)
            if not isinstance(producer_version, str) or not producer_version:
                raise SchemaAuditError("PRODUCER_VERSION_MISSING", f"Missing declared data version {version_field!r}.")
            return {
                "artifact": logical_name,
                "path": str(path.resolve()),
                "passed": True,
                "classification": "FROZEN_COMPATIBLE",
                "schema_name": schema_name,
                "schema_version": SCHEMA_VERSION,
                "schema_sha256": sha256_value(schema),
                "producer_module": expected_producer,
                "producer_version": producer_version,
                "producer_code_version": envelope["producer_version"],
                "content_sha256": sha256_file(path),
                "rebuild_action": "REUSE_ALLOWED",
            }
        except SchemaAuditError as exc:
            return {
                "artifact": logical_name,
                "path": str(path.resolve()),
                "passed": False,
                "classification": "LEGACY_OR_INCOMPATIBLE",
                "code": exc.code,
                "detail": str(exc),
                "content_sha256": sha256_file(path),
                "rebuild_action": "RERUN_DECLARED_PRODUCER",
            }
        except Exception as exc:
            return {
                "artifact": logical_name,
                "path": str(path.resolve()),
                "passed": False,
                "classification": "LEGACY_OR_INCOMPATIBLE",
                "code": "SCHEMA_INCOMPATIBLE",
                "detail": f"{type(exc).__name__}: {exc}",
                "content_sha256": sha256_file(path),
                "rebuild_action": "RERUN_DECLARED_PRODUCER",
            }

    def audit(self, bindings: dict[str, Path]) -> dict[str, Any]:
        records = [
            self.inspect(name, bindings[name])
            if name in bindings
            else {
                "artifact": name,
                "path": None,
                # A frozen contract can declare a non-formal, opt-in sidecar.
                # Its absence must not turn a formal Graph/CSV readiness audit
                # into a failure; if present it remains fully schema-checked.
                "passed": bool(self.specs[name].get("optional") is True),
                "classification": "OPTIONAL_NOT_PROVIDED" if self.specs[name].get("optional") is True else "NOT_PROVIDED",
                "code": "OPTIONAL_ARTIFACT_NOT_PROVIDED" if self.specs[name].get("optional") is True else "ARTIFACT_NOT_PROVIDED",
                "rebuild_action": "RUN_OPTIONAL_PARTIAL_PROJECTION" if self.specs[name].get("optional") is True else "RERUN_DECLARED_PRODUCER",
            }
            for name in self.specs
        ]
        records.extend(
            self.inspect(name, bindings[name])
            for name in sorted(set(bindings) - set(self.specs))
        )
        policy = self.freeze.get("legacy_policy", {})
        return {
            "audit_version": "schema-audit-1.0.0",
            "freeze_path": str(self.freeze_path),
            "release_id": self.freeze.get("release_id"),
            "schema_version": SCHEMA_VERSION,
            "legacy_policy": policy,
            "records": records,
            "passed": all(record["passed"] for record in records),
            "legacy_artifacts_reused": False,
        }

    def write(self, bindings: dict[str, Path], destination: Path) -> dict[str, Any]:
        report = self.audit(bindings)
        atomic_write_json(destination, report)
        return report
