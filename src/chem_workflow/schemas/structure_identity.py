"""Frozen contracts for orthogonal structure-identity resolution.

These artifacts deliberately separate a molecule's audited identity from its
label, reaction role, and topology.  None of them can release a graph node or
CSV row by themselves.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME = "chem_workflow.confirmed_structure_pool"
STRUCTURE_IDENTITY_RESOLUTION_SCHEMA_NAME = "chem_workflow.structure_identity_resolution"
STRUCTURE_CONFIRMATION_FINGERPRINTS_SCHEMA_NAME = "chem_workflow.structure_confirmation_fingerprints"
STRUCTURE_IDENTITY_RECOVERY_QUEUE_SCHEMA_NAME = "chem_workflow.structure_identity_recovery_queue"
STRUCTURE_LABEL_BINDING_SCHEMA_NAME = "chem_workflow.structure_label_binding"
REACTION_MAPPING_CANDIDATES_SCHEMA_NAME = "chem_workflow.reaction_mapping_candidates"
GRAPH_CSV_RELEASE_REPORT_SCHEMA_NAME = "chem_workflow.graph_csv_release_report"
CONFIRMED_STRUCTURES_EXPORT_REPORT_SCHEMA_NAME = "chem_workflow.confirmed_structures_export_report"


def _schema(name: str, required: list[str]) -> dict[str, Any]:
    return artifact_schema(
        name,
        {
            "type": "object",
            "required": required,
            "properties": {key: {} for key in required},
            "additionalProperties": False,
        },
    )


CONFIRMED_STRUCTURE_POOL_SCHEMA = _schema(
    CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME,
    ["document_id", "resolver_version", "structures", "status_summary", "release_to_graph", "release_to_csv", "false_release_count"],
)
STRUCTURE_IDENTITY_RESOLUTION_SCHEMA = _schema(
    STRUCTURE_IDENTITY_RESOLUTION_SCHEMA_NAME,
    [
        "document_id", "resolver_version", "mode", "structures", "crop_ready_count",
        "structure_identity_confirmed_count", "connectivity_only_count",
        "stereo_unresolved_count", "evidence_recovery_required_count",
        "visual_mismatch_count", "stale_confirmation_count",
        "confirmed_without_label_count", "structure_output_confirmed_count",
        "release_to_structure_output", "false_release_count", "outputs",
    ],
)
STRUCTURE_CONFIRMATION_FINGERPRINTS_SCHEMA = _schema(
    STRUCTURE_CONFIRMATION_FINGERPRINTS_SCHEMA_NAME,
    ["document_id", "resolver_version", "fingerprints", "stale_structure_ids", "release_to_graph", "release_to_csv"],
)
STRUCTURE_IDENTITY_RECOVERY_QUEUE_SCHEMA = _schema(
    STRUCTURE_IDENTITY_RECOVERY_QUEUE_SCHEMA_NAME,
    ["document_id", "resolver_version", "queue", "allowed_actions", "release_to_graph", "release_to_csv"],
)
STRUCTURE_LABEL_BINDING_SCHEMA = _schema(
    STRUCTURE_LABEL_BINDING_SCHEMA_NAME,
    ["document_id", "resolver_version", "bindings", "status_summary", "release_to_mapping", "release_to_graph", "release_to_csv"],
)
REACTION_MAPPING_CANDIDATES_SCHEMA = _schema(
    REACTION_MAPPING_CANDIDATES_SCHEMA_NAME,
    ["document_id", "resolver_version", "candidates", "status_summary", "release_to_graph", "release_to_csv"],
)
GRAPH_CSV_RELEASE_REPORT_SCHEMA = _schema(
    GRAPH_CSV_RELEASE_REPORT_SCHEMA_NAME,
    ["document_id", "resolver_version", "structures", "mapping_candidates", "release_to_graph_count", "release_to_csv_count", "false_release_count"],
)
CONFIRMED_STRUCTURES_EXPORT_REPORT_SCHEMA = _schema(
    CONFIRMED_STRUCTURES_EXPORT_REPORT_SCHEMA_NAME,
    [
        "document_id", "resolver_version", "csv_path", "csv_sha256", "row_count",
        "status_summary", "release_to_structure_output", "release_to_graph",
        "release_to_formal_csv", "false_release_count",
    ],
)
