from __future__ import annotations

from typing import Any

from chem_workflow.statuses.chemistry import FieldStatus


def mock_provenance(
    evidence_id: str,
    producer: str,
    field_paths: list[str],
    *,
    source_ref: str = "mock://synthetic",
) -> dict[str, Any]:
    return {
        "evidence_id": evidence_id,
        "producer": producer,
        "source_type": "MOCK_FIXTURE",
        "source_ref": source_ref,
        "source_hash": None,
        "page": 1,
        "bbox": None,
        "field_paths": field_paths,
        "notes": "Synthetic contract fixture; not chemical evidence.",
    }


def field_value(
    value: Any = None,
    status: FieldStatus = FieldStatus.NOT_EVALUATED,
    provenance_ids: list[str] | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "value": value,
        "status": status.value,
        "provenance_ids": provenance_ids or [],
        "reason": reason,
    }
