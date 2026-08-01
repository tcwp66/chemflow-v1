from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from typing import Any

from jsonschema import Draft202012Validator

from chem_workflow.statuses.common import ModuleStatus

# 2.0.0 is intentionally a major contract bump.  Every canonical artifact now
# carries the producing module and the producing code version.  Older bare
# projections remain audit-visible but are not replayable in a frozen run.
SCHEMA_VERSION = "2.0.0"

PROVENANCE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["evidence_id", "producer", "source_type", "source_ref", "field_paths"],
    "properties": {
        "evidence_id": {"type": "string", "minLength": 1},
        "producer": {"type": "string", "minLength": 1},
        "source_type": {"type": "string", "minLength": 1},
        "source_ref": {"type": "string", "minLength": 1},
        "source_hash": {"type": ["string", "null"]},
        "page": {"type": ["integer", "null"], "minimum": 1},
        "bbox": {
            "type": ["array", "null"],
            "items": {"type": "number"},
            "minItems": 4,
            "maxItems": 4,
        },
        "field_paths": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}

ISSUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["code", "message", "severity"],
    "properties": {
        "code": {"type": "string", "minLength": 1},
        "message": {"type": "string", "minLength": 1},
        "severity": {"enum": ["INFO", "WARNING", "ERROR"]},
        "details": {"type": "object"},
    },
    "additionalProperties": False,
}

FIELD_VALUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["value", "status", "provenance_ids"],
    "properties": {
        "value": {},
        "status": {
            "enum": [
                "VERIFIED",
                "UNRESOLVED",
                "NOT_APPLICABLE",
                "NOT_EVALUATED",
                "CONFLICT",
            ]
        },
        "provenance_ids": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}


def artifact_schema(schema_name: str, data_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": schema_name,
        "type": "object",
        "required": [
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
        ],
        "properties": {
            "schema_name": {"const": schema_name},
            "schema_version": {"const": SCHEMA_VERSION},
            "artifact_id": {"type": "string", "minLength": 16},
            "producer_module": {"type": "string", "minLength": 1},
            "producer_version": {"type": "string", "minLength": 1},
            "run_id": {"type": "string", "minLength": 1},
            "stage_id": {"type": "string", "minLength": 1},
            "input_fingerprints": {"type": "object"},
            "config_fingerprints": {"type": "object"},
            "model_weight_sha256": {"type": "object", "additionalProperties": {"type": ["string", "null"]}},
            "status": {"enum": [item.value for item in ModuleStatus]},
            "created_at": {"type": "string", "format": "date-time"},
            "data": data_schema,
            "payload": data_schema,
            "provenance": {"type": "array", "items": PROVENANCE_SCHEMA},
            "issues": {"type": "array", "items": ISSUE_SCHEMA},
            "warnings": {"type": "array", "items": {"type": "string"}},
            "errors": {"type": "array", "items": {"type": "string"}},
            "metrics": {"type": "object"},
        },
        "additionalProperties": False,
    }


def make_artifact(
    *,
    schema_name: str,
    run_id: str,
    stage_id: str,
    status: ModuleStatus,
    data: dict[str, Any],
    producer_module: str | None = None,
    producer_version: str = "chem-workflow-0.2.0",
    provenance: list[dict[str, Any]] | None = None,
    issues: list[dict[str, Any]] | None = None,
    metrics: dict[str, Any] | None = None,
    input_fingerprints: dict[str, Any] | None = None,
    config_fingerprints: dict[str, Any] | None = None,
    model_weight_sha256: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    issue_rows = issues or []
    body = {
        "schema_name": schema_name,
        "schema_version": SCHEMA_VERSION,
        "producer_module": producer_module or stage_id,
        "producer_version": producer_version,
        "run_id": run_id,
        "stage_id": stage_id,
        "input_fingerprints": input_fingerprints or {},
        "config_fingerprints": config_fingerprints or {},
        "model_weight_sha256": model_weight_sha256 or {},
        "status": status.value,
        "created_at": datetime.now(UTC).isoformat(),
        "data": data,
        # ``data`` remains the compatibility accessor used by all existing
        # consumers.  ``payload`` is the formal public projection specified
        # by the frozen external-artifact contract.  Both are written from
        # the same object and must therefore remain byte-for-byte equivalent.
        "payload": data,
        "provenance": provenance or [],
        "issues": issue_rows,
        "warnings": [str(row["code"]) for row in issue_rows if row.get("severity") == "WARNING"],
        "errors": [str(row["code"]) for row in issue_rows if row.get("severity") == "ERROR"],
        "metrics": metrics or {},
    }
    body["artifact_id"] = _artifact_id(body)
    return body


def refresh_artifact_identity(artifact: dict[str, Any]) -> None:
    """Refresh the deterministic ID after the external cache layer adds hashes.

    The function intentionally mutates only metadata that is part of the
    envelope.  It never mutates the public payload or invents provenance.
    """

    artifact["artifact_id"] = _artifact_id(artifact)


def _artifact_id(value: dict[str, Any]) -> str:
    identity = {key: item for key, item in value.items() if key != "artifact_id"}
    raw = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"artifact-{hashlib.sha256(raw).hexdigest()[:24]}"


def validate_artifact(artifact: dict[str, Any], schema: dict[str, Any]) -> None:
    Draft202012Validator(schema).validate(artifact)
