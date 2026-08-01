"""Frozen, isolated contracts for Scope Reaction Instance v2.

The v1 ``scope_pair_tasks`` and ``reaction_instances`` contracts remain
read-only migration inputs.  Nothing in this module imports either contract:
mixing them is rejected by the v2 preflight before a graph or CSV can consume
the data.
"""

from __future__ import annotations

from typing import Any

from chem_workflow.schemas.common import artifact_schema


SCOPE_INSTANCE_V2_VERSION = "2.0.0"
SCOPE_PAIR_TASKS_V2_SCHEMA_NAME = "chem_workflow.scope_pair_tasks_v2"
REACTION_INSTANCES_V2_SCHEMA_NAME = "chem_workflow.reaction_instances_v2"
SCOPE_CSV_EXPORT_V2_SCHEMA_NAME = "chem_workflow.scope_csv_export_v2"
SCOPE_SEMANTICS_V2_SCHEMA_NAME = "chem_workflow.scope_semantics_v2"
SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME = "chem_workflow.scope_card_result_bindings_v2"
MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME = "chem_workflow.multimodal_binding_resolution_v2"
CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA_NAME = "chem_workflow.curated_scope_semantic_evidence_v2"

INSTANCE_STATUSES = [
    "PARTIAL_REACTION_VERIFIED",
    "FORMAL_REACTION_READY",
    "TEMPLATE_MEMBERSHIP_UNRESOLVED",
    "CONDITION_TEMPLATE_PARTIAL",
    "TEMPLATE_TRANSFORMATION_AMBIGUOUS",
    "REACTION_INSTANCE_REVIEW_REQUIRED",
]

BINDING_RESOLUTION_STATUSES = [
    "BINDING_RESOLVED",
    "STRUCTURE_RESULT_BINDING_UNRESOLVED",
    "TEMPLATE_MEMBERSHIP_UNRESOLVED",
    "PARTICIPANT_ROLE_UNRESOLVED",
    "LABEL_OPTIONAL_UNRESOLVED",
    "LABEL_REQUIRED_UNRESOLVED",
    "BINDING_CONFLICT",
]


FIELD_VALUE_WITH_PROVENANCE: dict[str, Any] = {
    "type": "object",
    "required": ["value", "status", "provenance_ids"],
    "properties": {
        "value": {},
        "status": {"enum": ["VERIFIED", "INHERITED", "UNRESOLVED", "CONFLICT", "NOT_APPLICABLE"]},
        "provenance_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "source": {"type": ["string", "null"]},
        "reason": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}


CONDITION_LAYER: dict[str, Any] = {
    "type": "object",
    "required": ["layer_id", "layer_type", "fields", "provenance_ids"],
    "properties": {
        "layer_id": {"type": "string", "minLength": 1},
        "layer_type": {"enum": ["SHARED_TEMPLATE", "RESULT_LINE_OVERRIDE", "FOOTNOTE_OVERRIDE"]},
        "fields": {"type": "object", "minProperties": 1, "additionalProperties": FIELD_VALUE_WITH_PROVENANCE},
        "provenance_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


PARTICIPANT_V2: dict[str, Any] = {
    "type": "object",
    "required": [
        "participant_id",
        "document_id",
        "figure_id",
        "template_id",
        "scope_card_id",
        "structure_object_id",
        "structure_confirmation_fingerprint",
        "selected_crop_sha256",
        "label",
        "structure_status",
        "structure_identity_status",
        "stereo_status",
        "provenance_ids",
    ],
    "properties": {
        "participant_id": {"type": "string", "minLength": 16},
        "document_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "template_id": {"type": "string", "minLength": 1},
        "scope_card_id": {"type": "string", "minLength": 1},
        "structure_object_id": {"type": "string", "minLength": 1},
        "structure_confirmation_fingerprint": {"type": "string", "minLength": 16},
        "selected_crop_sha256": {"type": ["string", "null"]},
        "label": {"type": ["string", "null"]},
        "structure_status": {"enum": ["STRUCTURE_CONFIRMED", "TEMPLATE_DERIVED_PENDING", "STRUCTURE_UNRESOLVED"]},
        # ``STRUCTURE_CONFIRMED`` above means that the participant has a
        # declared, fingerprint-bound structure record.  The two fields below
        # retain the distinction required by strict-stereo release policy:
        # connectivity-only evidence is sufficient for a partial result but
        # never for a formal graph/CSV release.
        "structure_identity_status": {"enum": ["STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY", "TEMPLATE_DERIVED_PENDING", "STRUCTURE_UNRESOLVED"]},
        "stereo_status": {"enum": ["STEREO_CONFIRMED", "STEREO_UNRESOLVED", "NOT_APPLICABLE"]},
        "canonical_smiles": {"type": ["string", "null"]},
        "provenance_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


RESULT_FIELDS: dict[str, Any] = {
    "type": "object",
    "required": ["yield", "ee", "dr", "er", "reaction_type"],
    "properties": {
        name: FIELD_VALUE_WITH_PROVENANCE
        for name in ("yield", "ee", "dr", "er", "reaction_type")
    },
    "additionalProperties": False,
}


TEMPLATE_MEMBERSHIP: dict[str, Any] = {
    "type": "object",
    "required": ["membership_id", "status", "role", "evidence_refs"],
    "properties": {
        "membership_id": {"type": "string", "minLength": 1},
        "status": {"enum": ["TEMPLATE_MEMBERSHIP_CONFIRMED", "TEMPLATE_MEMBERSHIP_UNRESOLVED"]},
        "role": {"enum": ["PRODUCT_INSTANCE", "REACTANT_INSTANCE"]},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "source_relation_id": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}


RESULT_LINE_BINDING: dict[str, Any] = {
    "type": "object",
    "required": ["scope_card_id", "result_line_id", "status", "evidence_refs"],
    "properties": {
        "scope_card_id": {"type": "string", "minLength": 1},
        "result_line_id": {"type": "string", "minLength": 1},
        "status": {"enum": ["RESULT_LINE_BOUND", "RESULT_LINE_UNRESOLVED"]},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


# Visual topology is deliberately diagnostic in the chemistry-first branch.
# Text, table, and caption semantics establish a relation; an arrow can
# support it, expose a direct conflict, or remain unavailable (for example,
# for curved or decorative arrows).  It never creates a participant, SMILES,
# or release decision.
VISUAL_TOPOLOGY_EVIDENCE_V2: dict[str, Any] = {
    "type": "object",
    "required": ["status", "evidence_refs", "reason"],
    "properties": {
        "status": {
            "enum": [
                "SUPPORTS_SEMANTIC_RELATION",
                "CONFLICTS_WITH_SEMANTIC_RELATION",
                "NOT_AVAILABLE",
                "NOT_APPLICABLE",
            ]
        },
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "reason": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}


# This is deliberately separate from the legacy ScopeCard contract.  It is an
# auditable v2 interpretation of the already-declared structure/result-line
# fields; it neither supplies a label nor edits the source ScopeCard.
SCOPE_CARD_RESULT_BINDING_V2: dict[str, Any] = {
    "type": "object",
    "required": [
        "binding_id", "document_id", "scope_card_id", "figure_id",
        "structure_object_id", "result_line_id", "label",
        "source_mapping_status", "status", "binding_basis", "card_region",
        "structure_region", "result_line_region", "card_region_sha256",
        "candidate_structure_ids", "evidence_refs", "reason",
    ],
    "properties": {
        "binding_id": {"type": "string", "minLength": 16},
        "document_id": {"type": "string", "minLength": 1},
        "scope_card_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": ["string", "null"]},
        "structure_object_id": {"type": ["string", "null"]},
        "result_line_id": {"type": ["string", "null"]},
        "label": {"type": ["string", "null"]},
        "source_mapping_status": {"type": ["string", "null"]},
        "status": {"enum": ["RESULT_LINE_BOUND", "STRUCTURE_RESULT_BINDING_UNRESOLVED"]},
        "binding_basis": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "card_region": {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
        "structure_region": {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
        "result_line_region": {"type": ["array", "null"], "items": {"type": "number"}, "minItems": 4, "maxItems": 4},
        "card_region_sha256": {"type": ["string", "null"]},
        "candidate_structure_ids": {"type": "array", "items": {"type": "string"}},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "reason": {"type": ["string", "null"]},
    },
    "additionalProperties": False,
}


TRANSFORMATION_PROVENANCE: dict[str, Any] = {
    "type": "object",
    "required": ["method", "status", "rule_id", "atom_mapping", "rdkit_validation", "provenance_ids"],
    "properties": {
        "method": {"enum": ["REACTANT_STRUCTURE_TEMPLATE_DERIVED", "NOT_RUN"]},
        "status": {"enum": ["TEMPLATE_INVERSE_CONFIRMED", "TEMPLATE_INVERSE_NOT_RUN", "TEMPLATE_TRANSFORMATION_AMBIGUOUS", "TEMPLATE_INVERSE_FAILED"]},
        "rule_id": {"type": ["string", "null"]},
        "atom_mapping": {"type": ["object", "array", "null"]},
        "rdkit_validation": {"type": "object"},
        "provenance_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


MEMBERSHIP_EVIDENCE_V2: dict[str, Any] = {
    "type": "object",
    "required": ["membership_id", "template_id", "status", "role", "evidence_refs"],
    "properties": {
        "membership_id": {"type": ["string", "null"]},
        "template_id": {"type": ["string", "null"]},
        "status": {"enum": ["TEMPLATE_MEMBERSHIP_CONFIRMED", "TEMPLATE_MEMBERSHIP_UNRESOLVED"]},
        "role": {"enum": ["PRODUCT_INSTANCE", "REACTANT_INSTANCE", None]},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


BINDING_RESULT_LINE_V2: dict[str, Any] = {
    "type": "object",
    "required": ["scope_card_id", "result_line_id", "status", "evidence_refs"],
    "properties": {
        "scope_card_id": {"type": "string", "minLength": 1},
        "result_line_id": {"type": ["string", "null"]},
        "status": {"enum": ["RESULT_LINE_BOUND", "RESULT_LINE_UNRESOLVED"]},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


MULTIMODAL_BINDING_RECORD_V2: dict[str, Any] = {
    "type": "object",
    "required": [
        "binding_resolution_id", "document_id", "figure_id", "scope_card_id", "template_id",
        "structure_object_id", "result_line_id", "participant_id", "selected_crop_sha256",
        "structure_confirmation_fingerprint", "structure_identity_status", "stereo_status", "label", "label_status", "participant_role",
        "membership_evidence", "result_line_binding", "result_fields", "evidence_refs",
        "review_categories", "resolution_status",
    ],
    "properties": {
        "binding_resolution_id": {"type": "string", "minLength": 16},
        "document_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "scope_card_id": {"type": "string", "minLength": 1},
        "template_id": {"type": ["string", "null"]},
        "structure_object_id": {"type": ["string", "null"]},
        "result_line_id": {"type": ["string", "null"]},
        "participant_id": {"type": ["string", "null"]},
        "selected_crop_sha256": {"type": ["string", "null"]},
        "structure_confirmation_fingerprint": {"type": ["string", "null"]},
        "structure_identity_status": {"enum": ["STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY", "STRUCTURE_UNRESOLVED"]},
        "stereo_status": {"enum": ["STEREO_CONFIRMED", "STEREO_UNRESOLVED", "NOT_APPLICABLE"]},
        "label": {"type": ["string", "null"]},
        "label_status": {"enum": ["LABEL_BOUND", "LABEL_OPTIONAL_UNRESOLVED", "LABEL_REQUIRED_UNRESOLVED"]},
        "participant_role": {"enum": ["PRODUCT_INSTANCE", "REACTANT_INSTANCE", None]},
        "membership_evidence": MEMBERSHIP_EVIDENCE_V2,
        "result_line_binding": BINDING_RESULT_LINE_V2,
        "result_fields": RESULT_FIELDS,
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "review_categories": {"type": "array", "items": {"enum": BINDING_RESOLUTION_STATUSES[1:]}},
        "resolution_status": {"enum": BINDING_RESOLUTION_STATUSES},
    },
    "additionalProperties": False,
}


PAIR_TASK_V2: dict[str, Any] = {
    "type": "object",
    "required": [
        "pair_task_id", "document_id", "figure_id", "template_id", "scope_card", "reactant_label", "product_label",
        "reactant_participant_id", "product_participant_id", "reactant_participant", "product_participant", "template_membership",
        "binding_resolution_id", "binding_status", "direction_status", "direction_source", "result_line_binding", "condition_layers", "footnote_overrides", "result_fields", "evidence_refs", "status",
    ],
    "properties": {
        "pair_task_id": {"type": "string", "minLength": 16},
        "document_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "template_id": {"type": "string", "minLength": 1},
        "scope_card": {"type": "object", "required": ["scope_card_id", "figure_id", "structure_object_id", "evidence_refs"], "properties": {"scope_card_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "structure_object_id": {"type": "string", "minLength": 1}, "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}}, "additionalProperties": False},
        "reactant_label": {"type": ["string", "null"]},
        "product_label": {"type": ["string", "null"]},
        "reactant_participant_id": {"type": "string", "minLength": 16},
        "product_participant_id": {"type": "string", "minLength": 16},
        "reactant_participant": PARTICIPANT_V2,
        "product_participant": PARTICIPANT_V2,
        "template_membership": TEMPLATE_MEMBERSHIP,
        "binding_resolution_id": {"type": "string", "minLength": 16},
        "binding_status": {"const": "BINDING_RESOLVED"},
        "direction_status": {"enum": ["PHYSICAL_ARROW_DIRECTION_CONFIRMED", "TEXT_TEMPLATE_DIRECTION_CONFIRMED", "DIRECTION_UNRESOLVED"]},
        "direction_source": {"type": "string", "minLength": 1},
        "result_line_binding": RESULT_LINE_BINDING,
        "condition_layers": {"type": "array", "items": CONDITION_LAYER, "minItems": 1},
        "footnote_overrides": {"type": "array", "items": CONDITION_LAYER},
        "result_fields": RESULT_FIELDS,
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "status": {"enum": ["READY_FOR_INSTANCE_BUILD", "TEMPLATE_MEMBERSHIP_UNRESOLVED", "CONDITION_TEMPLATE_PARTIAL", "REACTION_INSTANCE_REVIEW_REQUIRED"]},
    },
    "additionalProperties": False,
}


INSTANCE_V2: dict[str, Any] = {
    "type": "object",
    "required": [
        "reaction_instance_id", "pair_task_id", "document_id", "figure_id", "template_id", "scope_card", "reactant_label", "product_label",
        "reactant_participant_id", "product_participant_id", "reactant_participant", "product_participant", "template_membership",
        "binding_resolution_id", "binding_status", "direction_status", "direction_source", "result_line_binding", "condition_layers", "footnote_overrides", "result_fields", "transformation_provenance",
        "instance_status", "release_to_graph", "release_to_csv", "blocking_reasons", "provenance",
    ],
    "properties": {
        "reaction_instance_id": {"type": "string", "minLength": 16},
        "pair_task_id": {"type": "string", "minLength": 16},
        "document_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "template_id": {"type": "string", "minLength": 1},
        "scope_card": PAIR_TASK_V2["properties"]["scope_card"],
        "reactant_label": {"type": ["string", "null"]},
        "product_label": {"type": ["string", "null"]},
        "reactant_participant_id": {"type": "string", "minLength": 16},
        "product_participant_id": {"type": "string", "minLength": 16},
        "reactant_participant": PARTICIPANT_V2,
        "product_participant": PARTICIPANT_V2,
        "template_membership": TEMPLATE_MEMBERSHIP,
        "binding_resolution_id": {"type": "string", "minLength": 16},
        "binding_status": {"const": "BINDING_RESOLVED"},
        "direction_status": PAIR_TASK_V2["properties"]["direction_status"],
        "direction_source": {"type": "string", "minLength": 1},
        "result_line_binding": RESULT_LINE_BINDING,
        "condition_layers": {"type": "array", "items": CONDITION_LAYER, "minItems": 1},
        "footnote_overrides": {"type": "array", "items": CONDITION_LAYER},
        "result_fields": RESULT_FIELDS,
        "transformation_provenance": TRANSFORMATION_PROVENANCE,
        "instance_status": {"enum": INSTANCE_STATUSES},
        "release_to_graph": {"type": "boolean"},
        "release_to_csv": {"type": "boolean"},
        "blocking_reasons": {"type": "array", "items": {"type": "string"}},
        "provenance": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


SCOPE_PAIR_TASKS_V2_SCHEMA = artifact_schema(
    SCOPE_PAIR_TASKS_V2_SCHEMA_NAME,
    {"type": "object", "required": ["document_id", "v2_contract_version", "pair_tasks", "migration_audit", "release_to_graph", "release_to_csv", "false_release_count"], "properties": {
        "document_id": {"type": "string", "minLength": 1}, "v2_contract_version": {"const": SCOPE_INSTANCE_V2_VERSION},
        "pair_tasks": {"type": "array", "items": PAIR_TASK_V2}, "migration_audit": {"type": "array", "items": {"type": "object"}},
        "release_to_graph": {"const": False}, "release_to_csv": {"const": False}, "false_release_count": {"const": 0},
    }, "additionalProperties": False},
)

SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA = artifact_schema(
    SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME,
    {"type": "object", "required": ["document_id", "v2_contract_version", "bindings", "unresolved_bindings", "release_to_graph", "release_to_csv", "false_release_count"], "properties": {
        "document_id": {"type": "string", "minLength": 1}, "v2_contract_version": {"const": SCOPE_INSTANCE_V2_VERSION},
        "bindings": {"type": "array", "items": SCOPE_CARD_RESULT_BINDING_V2},
        "unresolved_bindings": {"type": "array", "items": SCOPE_CARD_RESULT_BINDING_V2},
        "release_to_graph": {"const": False}, "release_to_csv": {"const": False}, "false_release_count": {"const": 0},
    }, "additionalProperties": False},
)

SCOPE_SEMANTICS_V2_SCHEMA = artifact_schema(
    SCOPE_SEMANTICS_V2_SCHEMA_NAME,
    {"type": "object", "required": ["document_id", "v2_contract_version", "shared_templates", "memberships", "condition_layers", "unresolved_objects", "release_to_graph", "release_to_csv", "false_release_count"], "properties": {
        "document_id": {"type": "string", "minLength": 1}, "v2_contract_version": {"const": SCOPE_INSTANCE_V2_VERSION},
        "shared_templates": {"type": "array", "items": {"type": "object", "required": ["template_id", "figure_id", "direction_status", "direction_source", "evidence_refs"], "properties": {"template_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "direction_status": {"enum": ["PHYSICAL_ARROW_DIRECTION_CONFIRMED", "TEXT_TEMPLATE_DIRECTION_CONFIRMED", "DIRECTION_UNRESOLVED"]}, "direction_source": {"type": "string", "minLength": 1}, "visual_topology": VISUAL_TOPOLOGY_EVIDENCE_V2, "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}}, "additionalProperties": False}},
        "memberships": {"type": "array", "items": {"type": "object", "required": ["membership_id", "template_id", "scope_card_id", "figure_id", "structure_object_id", "role", "status", "result_line_binding", "membership_evidence", "evidence_refs"], "properties": {"membership_id": {"type": "string", "minLength": 1}, "template_id": {"type": "string", "minLength": 1}, "scope_card_id": {"type": "string", "minLength": 1}, "figure_id": {"type": "string", "minLength": 1}, "structure_object_id": {"type": "string", "minLength": 1}, "role": {"enum": ["PRODUCT_INSTANCE", "REACTANT_INSTANCE"]}, "status": {"enum": ["TEMPLATE_MEMBERSHIP_CONFIRMED", "TEMPLATE_MEMBERSHIP_UNRESOLVED"]}, "result_line_binding": RESULT_LINE_BINDING, "membership_evidence": {"type": "object", "required": ["source_relation_id", "scope_card_evidence_refs", "template_evidence_refs"], "properties": {"source_relation_id": {"type": "string", "minLength": 1}, "scope_card_evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "template_evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "binding_basis": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1}}, "additionalProperties": False}, "evidence_refs": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "label": {"type": ["string", "null"]}, "footnotes": {"type": "array", "items": {"type": "string"}}}, "additionalProperties": False}},
        "condition_layers": {"type": "array", "items": CONDITION_LAYER}, "unresolved_objects": {"type": "array", "items": {"type": "object"}},
        "release_to_graph": {"const": False}, "release_to_csv": {"const": False}, "false_release_count": {"const": 0},
    }, "additionalProperties": False},
)


CURATED_SCOPE_TEMPLATE_EVIDENCE_V2: dict[str, Any] = {
    "type": "object",
    "required": [
        "attestation_id", "template_id", "figure_id", "topology_reaction_id",
        "scope_relation_template_id", "condition_template_ids", "direction_status",
        "direction_source", "evidence_refs",
    ],
    "properties": {
        "attestation_id": {"type": "string", "minLength": 16},
        "template_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "topology_reaction_id": {"type": "string", "minLength": 1},
        "scope_relation_template_id": {"type": "string", "minLength": 1},
        "condition_template_ids": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
        "direction_status": {"enum": ["PHYSICAL_ARROW_DIRECTION_CONFIRMED", "TEXT_TEMPLATE_DIRECTION_CONFIRMED"]},
        "direction_source": {"type": "string", "minLength": 1},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


CURATED_SCOPE_CARD_EVIDENCE_V2: dict[str, Any] = {
    "type": "object",
    "required": [
        "attestation_id", "scope_card_id", "figure_id", "structure_object_id",
        "result_line_id", "role", "evidence_refs",
    ],
    "properties": {
        "attestation_id": {"type": "string", "minLength": 16},
        "scope_card_id": {"type": "string", "minLength": 1},
        "figure_id": {"type": "string", "minLength": 1},
        "structure_object_id": {"type": "string", "minLength": 1},
        "result_line_id": {"type": "string", "minLength": 1},
        "role": {"const": "PRODUCT_INSTANCE"},
        "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1},
    },
    "additionalProperties": False,
}


CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA = artifact_schema(
    CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA_NAME,
    {"type": "object", "required": ["document_id", "v2_contract_version", "template_attestations", "scope_card_attestations", "release_to_graph", "release_to_csv", "false_release_count"], "properties": {
        "document_id": {"type": "string", "minLength": 1},
        "v2_contract_version": {"const": SCOPE_INSTANCE_V2_VERSION},
        "template_attestations": {"type": "array", "items": CURATED_SCOPE_TEMPLATE_EVIDENCE_V2},
        "scope_card_attestations": {"type": "array", "items": CURATED_SCOPE_CARD_EVIDENCE_V2},
        "release_to_graph": {"const": False}, "release_to_csv": {"const": False}, "false_release_count": {"const": 0},
    }, "additionalProperties": False},
)

MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA = artifact_schema(
    MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME,
    {"type": "object", "required": ["document_id", "v2_contract_version", "bindings", "unresolved_bindings", "release_to_graph", "release_to_csv", "false_release_count"], "properties": {
        "document_id": {"type": "string", "minLength": 1}, "v2_contract_version": {"const": SCOPE_INSTANCE_V2_VERSION},
        "bindings": {"type": "array", "items": MULTIMODAL_BINDING_RECORD_V2},
        "unresolved_bindings": {"type": "array", "items": MULTIMODAL_BINDING_RECORD_V2},
        "release_to_graph": {"const": False}, "release_to_csv": {"const": False}, "false_release_count": {"const": 0},
    }, "additionalProperties": False},
)

REACTION_INSTANCES_V2_SCHEMA = artifact_schema(
    REACTION_INSTANCES_V2_SCHEMA_NAME,
    {"type": "object", "required": ["document_id", "v2_contract_version", "builder_version", "migration_complete", "reaction_instances", "status_summary", "release_to_graph", "release_to_csv", "false_release_count"], "properties": {
        "document_id": {"type": "string", "minLength": 1}, "v2_contract_version": {"const": SCOPE_INSTANCE_V2_VERSION}, "builder_version": {"type": "string", "minLength": 1},
        "migration_complete": {"type": "boolean"}, "reaction_instances": {"type": "array", "items": INSTANCE_V2}, "status_summary": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
        "release_to_graph": {"type": "boolean"}, "release_to_csv": {"type": "boolean"}, "false_release_count": {"const": 0},
    }, "additionalProperties": False},
)

SCOPE_CSV_EXPORT_V2_SCHEMA = artifact_schema(
    SCOPE_CSV_EXPORT_V2_SCHEMA_NAME,
    {"type": "object", "required": ["exporter_version", "formal_reaction_results_csv", "partial_reaction_results_csv", "audit_csv", "delivery_rows_jsonl", "delivery_manifest_json", "input_instance_count", "formal_row_count", "partial_row_count", "audit_only_count", "false_release_count"], "properties": {
        "exporter_version": {"type": "string", "minLength": 1},
        "formal_reaction_results_csv": {"type": "string", "minLength": 1}, "partial_reaction_results_csv": {"type": "string", "minLength": 1}, "audit_csv": {"type": "string", "minLength": 1},
        "delivery_rows_jsonl": {"type": "string", "minLength": 1}, "delivery_manifest_json": {"type": "string", "minLength": 1},
        "input_instance_count": {"type": "integer", "minimum": 0}, "formal_row_count": {"type": "integer", "minimum": 0}, "partial_row_count": {"type": "integer", "minimum": 0}, "audit_only_count": {"type": "integer", "minimum": 0}, "false_release_count": {"const": 0},
    }, "additionalProperties": False},
)
