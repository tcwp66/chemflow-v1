"""Contracts for bounded, evidence-only topology resume artifacts.

These records deliberately hold review inputs and deterministic fusion results.
They do not carry molecular identities, SMILES, graph objects, or release
decisions that could bypass the fixed production pipeline.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


TOPOLOGY_RESUME_REPORT_SCHEMA_NAME = "chem_workflow.topology_resume_report"
TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME = "chem_workflow.topology_unresolved_objects"
TOPOLOGY_TARGETED_REVIEW_QUEUE_SCHEMA_NAME = "chem_workflow.topology_targeted_review_queue"
TEMPLATE_ROLE_RESOLUTION_SCHEMA_NAME = "chem_workflow.template_role_resolution"
CAPTION_BINDING_AUDIT_SCHEMA_NAME = "chem_workflow.caption_binding_audit"
CAPTION_BINDINGS_SCHEMA_NAME = "chem_workflow.caption_bindings"
PHYSICAL_ARROW_RESOLUTION_SCHEMA_NAME = "chem_workflow.physical_arrow_resolution"
PHYSICAL_ARROW_CLUSTERS_SCHEMA_NAME = "chem_workflow.physical_arrow_clusters"
TEMPLATE_ARROW_REQUIREMENTS_SCHEMA_NAME = "chem_workflow.template_arrow_requirements"
PHYSICAL_ARROW_CANDIDATES_SCHEMA_NAME = "chem_workflow.physical_arrow_candidates"
REFINED_ARROW_SHAFTS_SCHEMA_NAME = "chem_workflow.refined_arrow_shafts"
CLUSTERED_ARROWHEAD_CANDIDATES_SCHEMA_NAME = "chem_workflow.clustered_arrowhead_candidates"
SHAFT_HEAD_ASSOCIATIONS_SCHEMA_NAME = "chem_workflow.shaft_head_associations"
SCOPE_DIRECTION_INHERITANCE_SCHEMA_NAME = "chem_workflow.scope_direction_inheritance"
TOPOLOGY_ROOT_CAUSES_SCHEMA_NAME = "chem_workflow.topology_root_causes"
TOPOLOGY_DEPENDENCY_GRAPH_SCHEMA_NAME = "chem_workflow.topology_dependency_graph"
TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME = "chem_workflow.topology_review_decisions"
TOPOLOGY_REVIEW_DECISION_AUDIT_SCHEMA_NAME = "chem_workflow.topology_review_decision_audit"
TOPOLOGY_FUSION_REPORT_SCHEMA_NAME = "chem_workflow.topology_fusion_report"
TOPOLOGY_REFUSION_REPORT_SCHEMA_NAME = "chem_workflow.topology_refusion_report"
FIXTURE_MANIFEST_VALIDATION_SCHEMA_NAME = "chem_workflow.fixture_manifest_validation"


def _report_schema(name: str, required: list[str]) -> dict[str, Any]:
    return artifact_schema(
        name,
        {
            "type": "object",
            "required": required,
            "properties": {key: {} for key in required},
            "additionalProperties": False,
        },
    )


TOPOLOGY_RESUME_REPORT_SCHEMA = _report_schema(
    TOPOLOGY_RESUME_REPORT_SCHEMA_NAME,
    [
        "document_id",
        "resume_status",
        "input_artifacts",
        "input_validation",
        "unresolved_object_count",
        "targeted_review_count",
        "template_role_status_summary",
        "caption_status_summary",
        "physical_arrow_status_summary",
        "direction_inheritance_status_summary",
        "root_cause_group_count",
        "review_decision_status",
        "topology_fusion_status",
        "release_to_scope",
        "release_to_graph",
        "release_to_csv",
        "false_release_count",
        "outputs",
    ],
)

TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA = _report_schema(
    TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME,
    ["document_id", "objects", "category_counts", "release_to_scope", "release_to_graph", "release_to_csv"],
)

TOPOLOGY_TARGETED_REVIEW_QUEUE_SCHEMA = _report_schema(
    TOPOLOGY_TARGETED_REVIEW_QUEUE_SCHEMA_NAME,
    ["document_id", "review_items", "allowed_ai_actions", "release_to_scope", "release_to_graph", "release_to_csv"],
)

TEMPLATE_ROLE_RESOLUTION_SCHEMA = _report_schema(
    TEMPLATE_ROLE_RESOLUTION_SCHEMA_NAME,
    ["document_id", "templates", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

CAPTION_BINDING_AUDIT_SCHEMA = _report_schema(
    CAPTION_BINDING_AUDIT_SCHEMA_NAME,
    ["document_id", "caption_records", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

# ``caption_bindings`` is the public name used by document consumers.  The
# audit-shaped alias remains for compatibility with earlier resume runs.
CAPTION_BINDINGS_SCHEMA = _report_schema(
    CAPTION_BINDINGS_SCHEMA_NAME,
    ["document_id", "caption_records", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

PHYSICAL_ARROW_RESOLUTION_SCHEMA = _report_schema(
    PHYSICAL_ARROW_RESOLUTION_SCHEMA_NAME,
    ["document_id", "arrows", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

PHYSICAL_ARROW_CLUSTERS_SCHEMA = _report_schema(
    PHYSICAL_ARROW_CLUSTERS_SCHEMA_NAME,
    ["document_id", "clusters", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

TEMPLATE_ARROW_REQUIREMENTS_SCHEMA = _report_schema(
    TEMPLATE_ARROW_REQUIREMENTS_SCHEMA_NAME,
    ["document_id", "requirements", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

PHYSICAL_ARROW_CANDIDATES_SCHEMA = _report_schema(
    PHYSICAL_ARROW_CANDIDATES_SCHEMA_NAME,
    ["document_id", "candidates", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

REFINED_ARROW_SHAFTS_SCHEMA = _report_schema(
    REFINED_ARROW_SHAFTS_SCHEMA_NAME,
    ["document_id", "shafts", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

CLUSTERED_ARROWHEAD_CANDIDATES_SCHEMA = _report_schema(
    CLUSTERED_ARROWHEAD_CANDIDATES_SCHEMA_NAME,
    ["document_id", "arrowhead_clusters", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

SHAFT_HEAD_ASSOCIATIONS_SCHEMA = _report_schema(
    SHAFT_HEAD_ASSOCIATIONS_SCHEMA_NAME,
    ["document_id", "associations", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

SCOPE_DIRECTION_INHERITANCE_SCHEMA = _report_schema(
    SCOPE_DIRECTION_INHERITANCE_SCHEMA_NAME,
    ["document_id", "inheritances", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

TOPOLOGY_ROOT_CAUSES_SCHEMA = _report_schema(
    TOPOLOGY_ROOT_CAUSES_SCHEMA_NAME,
    ["document_id", "root_cause_groups", "status_summary", "release_to_scope", "release_to_graph", "release_to_csv"],
)

TOPOLOGY_DEPENDENCY_GRAPH_SCHEMA = _report_schema(
    TOPOLOGY_DEPENDENCY_GRAPH_SCHEMA_NAME,
    ["document_id", "nodes", "edges", "release_to_scope", "release_to_graph", "release_to_csv"],
)

TOPOLOGY_REVIEW_DECISIONS_SCHEMA = _report_schema(
    TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME,
    ["document_id", "review_queue_sha256", "decisions"],
)

TOPOLOGY_REVIEW_DECISION_AUDIT_SCHEMA = _report_schema(
    TOPOLOGY_REVIEW_DECISION_AUDIT_SCHEMA_NAME,
    ["document_id", "review_queue_sha256", "decision_status", "accepted_decisions", "rejected_decisions", "release_to_scope", "release_to_graph", "release_to_csv"],
)

TOPOLOGY_FUSION_REPORT_SCHEMA = _report_schema(
    TOPOLOGY_FUSION_REPORT_SCHEMA_NAME,
    ["document_id", "topology_fusion_status", "hard_constraint_results", "unresolved_object_count", "release_to_scope", "release_to_graph", "release_to_csv", "false_release_count"],
)

TOPOLOGY_REFUSION_REPORT_SCHEMA = _report_schema(
    TOPOLOGY_REFUSION_REPORT_SCHEMA_NAME,
    ["document_id", "pre_review", "decision_audit_status", "post_review", "topology_fusion_status", "release_to_scope", "release_to_graph", "release_to_csv", "false_release_count"],
)

FIXTURE_MANIFEST_VALIDATION_SCHEMA = _report_schema(
    FIXTURE_MANIFEST_VALIDATION_SCHEMA_NAME,
    [
        "package_root", "manifest_path", "canonical_config_path", "canonical_config_sha256", "manifest_config_sha256",
        "validation_status", "issues", "previous_manifest_sha256", "new_manifest_sha256", "included_config_sections",
    ],
)
