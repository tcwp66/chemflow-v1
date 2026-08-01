"""Fail-closed preflight for the isolated Scope Reaction Instance v2 contract."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.io import load_json
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.schemas.scope_instances_v2 import (
    MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA,
    MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME,
    REACTION_INSTANCES_V2_SCHEMA,
    REACTION_INSTANCES_V2_SCHEMA_NAME,
    SCOPE_SEMANTICS_V2_SCHEMA,
    SCOPE_SEMANTICS_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
    SCOPE_PAIR_TASKS_V2_SCHEMA,
    SCOPE_PAIR_TASKS_V2_SCHEMA_NAME,
)


CONTRACT_MISMATCH = "SCOPE_INSTANCE_CONTRACT_MISMATCH"


def _read(path: Path) -> dict[str, Any] | None:
    try:
        value = load_json(path)
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def validate_v2_artifact(path: Path, expected_schema: str) -> dict[str, Any]:
    """Return a structured, stable mismatch result instead of upgrading v1.

    This deliberately validates the envelope as well as the public payload.
    A bare projection cannot enter a v2 Graph or CSV entrance because it loses
    the producer and fingerprint proof required by the frozen workflow.
    """

    value = _read(path)
    actual_schema = value.get("schema_name") if value else None
    if actual_schema != expected_schema:
        return {
            "status": CONTRACT_MISMATCH,
            "path": str(path),
            "expected_schema": expected_schema,
            "actual_schema": actual_schema,
            "reason": "V1_OR_UNDECLARED_SCOPE_INSTANCE_ARTIFACT",
        }
    schemas = {
        SCOPE_SEMANTICS_V2_SCHEMA_NAME: SCOPE_SEMANTICS_V2_SCHEMA,
        MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME: MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA,
        SCOPE_PAIR_TASKS_V2_SCHEMA_NAME: SCOPE_PAIR_TASKS_V2_SCHEMA,
        REACTION_INSTANCES_V2_SCHEMA_NAME: REACTION_INSTANCES_V2_SCHEMA,
    }
    schema = schemas.get(expected_schema)
    if schema is None:
        return {"status": CONTRACT_MISMATCH, "path": str(path), "expected_schema": expected_schema, "actual_schema": actual_schema, "reason": "UNREGISTERED_V2_SCOPE_SCHEMA"}
    try:
        validate_artifact(value, schema)
    except Exception as exc:
        return {"status": CONTRACT_MISMATCH, "path": str(path), "expected_schema": expected_schema, "actual_schema": actual_schema, "reason": "V2_ENVELOPE_OR_SCHEMA_INVALID", "detail": type(exc).__name__}
    data = value.get("data")
    if not isinstance(data, dict) or data.get("v2_contract_version") != SCOPE_INSTANCE_V2_VERSION or value.get("payload") != data:
        return {"status": CONTRACT_MISMATCH, "path": str(path), "expected_schema": expected_schema, "actual_schema": actual_schema, "reason": "V2_VERSION_OR_PAYLOAD_MISMATCH"}
    return {"status": "PASS", "path": str(path), "schema_name": expected_schema}


def audit_v1_pair_tasks(path: Path) -> dict[str, Any]:
    """Make legacy Scope pairs audit-visible without creating v2 participants."""

    value = _read(path)
    return {
        "source_path": str(path),
        "source_schema": value.get("schema_name") if value else None,
        "legacy_relation": "SERIES_TEMPLATE_INFERRED_PAIR",
        "status": "LEGACY_INSTANCE_MIGRATION_REVIEW_REQUIRED",
        "reason": "V1_SCOPE_PAIR_OR_INSTANCE_IS_READ_ONLY_MIGRATION_AUDIT",
        "participant_created": False,
        "formal_instance_created": False,
        "release_to_graph": False,
        "release_to_csv": False,
    }
