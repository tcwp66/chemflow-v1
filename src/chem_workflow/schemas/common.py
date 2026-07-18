from __future__ import annotations

from datetime import UTC, datetime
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
            "producer_module",
            "producer_version",
            "run_id",
            "stage_id",
            "status",
            "created_at",
            "data",
            "provenance",
            "issues",
            "metrics",
        ],
        "properties": {
            "schema_name": {"const": schema_name},
            "schema_version": {"const": SCHEMA_VERSION},
            "producer_module": {"type": "string", "minLength": 1},
            "producer_version": {"type": "string", "minLength": 1},
            "run_id": {"type": "string", "minLength": 1},
            "stage_id": {"type": "string", "minLength": 1},
            "status": {"enum": [item.value for item in ModuleStatus]},
            "created_at": {"type": "string", "format": "date-time"},
            "data": data_schema,
            "provenance": {"type": "array", "items": PROVENANCE_SCHEMA},
            "issues": {"type": "array", "items": ISSUE_SCHEMA},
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
) -> dict[str, Any]:
    return {
        "schema_name": schema_name,
        "schema_version": SCHEMA_VERSION,
        "producer_module": producer_module or stage_id,
        "producer_version": producer_version,
        "run_id": run_id,
        "stage_id": stage_id,
        "status": status.value,
        "created_at": datetime.now(UTC).isoformat(),
        "data": data,
        "provenance": provenance or [],
        "issues": issues or [],
        "metrics": metrics or {},
    }


def validate_artifact(artifact: dict[str, Any], schema: dict[str, Any]) -> None:
    Draft202012Validator(schema).validate(artifact)
