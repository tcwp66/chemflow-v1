"""Schema for a user-authorized, non-formal Codex CSV delivery."""

from __future__ import annotations

from chem_workflow.schemas.common import artifact_schema


CODEX_DIRECT_DELIVERY_SCHEMA_NAME = "chem_workflow.codex_direct_delivery"
CODEX_DIRECT_DELIVERY_MODE = "CODEX_DIRECT_DELIVERY"

CODEX_DIRECT_DELIVERY_SCHEMA = artifact_schema(
    CODEX_DIRECT_DELIVERY_SCHEMA_NAME,
    {
        "type": "object",
        "required": [
            "exporter_version",
            "delivery_mode",
            "formal_release",
            "document_id",
            "source_pdf_sha256",
            "csv_path",
            "records_jsonl",
            "manifest_json",
            "record_count",
            "repaired_smiles_count",
            "completion_status",
            "is_complete",
            "incomplete_record_count",
            "completion_blockers",
            "review_mode",
            "manual_review_required",
            "reaction_audit_version",
            "structure_audit_version",
        ],
        "properties": {
            "exporter_version": {"type": "string", "minLength": 1},
            "delivery_mode": {"const": CODEX_DIRECT_DELIVERY_MODE},
            "formal_release": {"const": False},
            "document_id": {"type": "string", "minLength": 1},
            "source_pdf_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "csv_path": {"type": "string", "minLength": 1},
            "records_jsonl": {"type": "string", "minLength": 1},
            "manifest_json": {"type": "string", "minLength": 1},
            "record_count": {"type": "integer", "minimum": 0},
            "repaired_smiles_count": {"type": "integer", "minimum": 0},
            "completion_status": {"enum": ["COMPLETE_AUDITED", "PARTIAL_EVIDENCE", "LEGACY_AUDIT_INCOMPLETE"]},
            "is_complete": {"type": "boolean"},
            "incomplete_record_count": {"type": "integer", "minimum": 0},
            "completion_blockers": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "review_mode": {"const": "CODEX_SELF_REVIEW"},
            "manual_review_required": {"const": False},
            "reaction_audit_version": {"type": "string", "minLength": 1},
            "structure_audit_version": {"type": "string", "minLength": 1},
        },
        "additionalProperties": False,
    },
)
