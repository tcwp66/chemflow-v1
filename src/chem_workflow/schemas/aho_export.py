"""Schema contract for the deterministic AHO CSV export artifact."""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


AHO_CSV_EXPORT_SCHEMA_NAME = "chem_workflow.aho_csv_export"

AHO_CSV_EXPORT_SCHEMA: dict[str, Any] = artifact_schema(
    AHO_CSV_EXPORT_SCHEMA_NAME,
    {
        "type": "object",
        "required": ["exporter_version", "outputs", "report", "blocked_records", "status_summary"],
        "properties": {
            "exporter_version": {"type": "string", "minLength": 1},
            "outputs": {
                "type": "object",
                "required": [
                    "aho_dataset_csv",
                    "provenance_csv",
                    "report_json",
                    "blocked_records_json",
                    "delivery_rows_jsonl",
                    "delivery_manifest_json",
                ],
                "properties": {
                    "aho_dataset_csv": {"type": "string", "minLength": 1},
                    "provenance_csv": {"type": "string", "minLength": 1},
                    "report_json": {"type": "string", "minLength": 1},
                    "blocked_records_json": {"type": "string", "minLength": 1},
                    "delivery_rows_jsonl": {"type": "string", "minLength": 1},
                    "delivery_manifest_json": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
            "report": {"type": "object"},
            "blocked_records": {"type": "array", "items": {"type": "object"}},
            "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        },
        "additionalProperties": False,
    },
)
