"""Expand only explicit v2 semantic and multimodal-binding evidence."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_file, sha256_value
from chem_workflow.modules.reaction_instances_v2.preflight import CONTRACT_MISMATCH, validate_v2_artifact
from chem_workflow.schemas.scope_instances_v2 import (
    MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
    SCOPE_PAIR_TASKS_V2_SCHEMA,
    SCOPE_PAIR_TASKS_V2_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


EXPANDER_VERSION = "scope-series-expander-v2.1.0"


@dataclass(frozen=True)
class ScopeSeriesExpanderV2Settings:
    scope_semantics_v2_path: Path
    multimodal_binding_resolution_v2_path: Path


def deterministic_participant_id(*, document_id: str, figure_id: str, template_id: str, scope_card_id: str, structure_object_id: str, structure_confirmation_fingerprint: str) -> str:
    """Stable participant identity; a printed label is deliberately excluded."""

    return "scope-participant-v2-" + sha256_value({
        "document_id": document_id, "figure_id": figure_id, "template_id": template_id,
        "scope_card_id": scope_card_id, "structure_object_id": structure_object_id,
        "structure_confirmation_fingerprint": structure_confirmation_fingerprint,
    })[:24]


def _artifact(path: Path, name: str) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict) or value.get("schema_name") != name or not isinstance(value.get("data"), dict):
        raise ValueError(f"{path} must be a {name} public artifact envelope")
    return value["data"]


def _refs(*sources: Any) -> list[str]:
    values: list[str] = []
    for source in sources:
        if isinstance(source, list):
            values.extend(value for value in source if isinstance(value, str) and value)
    return list(dict.fromkeys(values))


class ScopeSeriesExpanderV2(BaseModule):
    stage_id = "scope_series_expander_v2"
    schema_name = SCOPE_PAIR_TASKS_V2_SCHEMA_NAME
    output_schema = SCOPE_PAIR_TASKS_V2_SCHEMA
    public_artifact_filename = "scope_pair_tasks_v2_payload.json"
    public_envelope_filename = "scope_pair_tasks_v2.json"

    def __init__(self, settings: ScopeSeriesExpanderV2Settings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {"document_id": "unavailable", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "pair_tasks": [], "migration_audit": [], "release_to_graph": False, "release_to_csv": False, "false_release_count": 0}

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        semantic_path = self.settings.scope_semantics_v2_path.resolve()
        binding_path = self.settings.multimodal_binding_resolution_v2_path.resolve()
        semantic_preflight = validate_v2_artifact(semantic_path, "chem_workflow.scope_semantics_v2")
        binding_preflight = validate_v2_artifact(binding_path, MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME)
        if semantic_preflight["status"] != "PASS" or binding_preflight["status"] != "PASS":
            return ModuleExecution(
                status=ModuleStatus.FAILED, data=self.empty_data(),
                issues=[{"code": CONTRACT_MISMATCH, "message": "Scope v2 expansion accepts only validated v2 semantic and binding artifacts.", "severity": "ERROR", "details": {"scope_semantics_v2": semantic_preflight, "binding_resolution_v2": binding_preflight}}],
            )
        semantics = _artifact(semantic_path, "chem_workflow.scope_semantics_v2")
        resolution = _artifact(binding_path, "chem_workflow.multimodal_binding_resolution_v2")
        if semantics.get("document_id") != resolution.get("document_id"):
            raise ValueError("Scope v2 semantics and binding resolution must share document_id")
        templates = {str(row.get("template_id")): row for row in semantics.get("shared_templates", []) if isinstance(row, dict) and isinstance(row.get("template_id"), str)}
        memberships = {str(row.get("scope_card_id")): row for row in semantics.get("memberships", []) if isinstance(row, dict) and isinstance(row.get("scope_card_id"), str)}
        conditions_by_card: dict[str, list[dict[str, Any]]] = {}
        for layer in semantics.get("condition_layers", []):
            if isinstance(layer, dict) and isinstance(layer.get("layer_id"), str):
                parts = layer["layer_id"].split(":")
                if len(parts) >= 3:
                    conditions_by_card.setdefault(parts[1], []).append(layer)
        tasks: list[dict[str, Any]] = []
        # Carry v1 sequence-only projections into the v2 audit unchanged.
        # There is deliberately no participant or pair task for these rows.
        audit: list[dict[str, Any]] = [
            {
                "scope_card_id": item.get("scope_card_id"),
                "binding_resolution_id": None,
                "status": "LEGACY_INSTANCE_MIGRATION_REVIEW_REQUIRED",
                "reason": item.get("reason"),
                "participant_created": False,
                "formal_instance_created": False,
                "release_to_graph": False,
                "release_to_csv": False,
            }
            for item in semantics.get("unresolved_objects", [])
            if isinstance(item, dict) and item.get("status") == "LEGACY_INSTANCE_MIGRATION_REVIEW_REQUIRED"
        ]
        provenance: list[dict[str, Any]] = []
        for binding in [*resolution.get("bindings", []), *resolution.get("unresolved_bindings", [])]:
            if not isinstance(binding, dict):
                continue
            task, reason = self._make_task(semantics["document_id"], binding, templates, memberships, conditions_by_card)
            if task is None:
                audit.append({
                    "scope_card_id": binding.get("scope_card_id"), "binding_resolution_id": binding.get("binding_resolution_id"),
                    "status": reason, "participant_created": False, "formal_instance_created": False,
                    "release_to_graph": False, "release_to_csv": False,
                })
                continue
            tasks.append(task)
            provenance.append({
                "evidence_id": f"scope-pair-v2-{sha256_value(task['pair_task_id'])[:16]}", "producer": self.stage_id,
                "source_type": "EXPLICIT_V2_SEMANTIC_AND_MULTIMODAL_BINDING", "source_ref": f"{semantic_path}|{binding_path}",
                "source_hash": sha256_value({"task": task["pair_task_id"], "binding": task["binding_resolution_id"]}),
                "page": None, "bbox": None, "field_paths": ["data.pair_tasks"],
                "notes": "The task consumed the declared v2 binding. It did not infer a label, role, direction, membership, result line, or condition.",
            })
        tasks.sort(key=lambda row: row["pair_task_id"])
        data = {"document_id": semantics["document_id"], "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "pair_tasks": tasks, "migration_audit": audit, "release_to_graph": False, "release_to_csv": False, "false_release_count": 0}
        status = ModuleStatus.SUCCESS if tasks and not audit else ModuleStatus.REVIEW_REQUIRED if tasks or audit else ModuleStatus.NO_DATA
        return ModuleExecution(status=status, data=data, provenance=provenance, metrics={"task_count": len(tasks), "migration_audit_count": len(audit), "false_release_count": 0, "source_sha256": {"scope_semantics_v2": sha256_file(semantic_path), "multimodal_binding_resolution_v2": sha256_file(binding_path)}})

    @staticmethod
    def _make_task(document_id: str, binding: dict[str, Any], templates: dict[str, dict[str, Any]], memberships: dict[str, dict[str, Any]], conditions_by_card: dict[str, list[dict[str, Any]]]) -> tuple[dict[str, Any] | None, str]:
        if binding.get("resolution_status") != "BINDING_RESOLVED":
            return None, str(binding.get("resolution_status") or "REACTION_INSTANCE_REVIEW_REQUIRED")
        card_id = binding.get("scope_card_id")
        template_id = binding.get("template_id")
        figure_id = binding.get("figure_id")
        structure_id = binding.get("structure_object_id")
        fingerprint = binding.get("structure_confirmation_fingerprint")
        participant_id = binding.get("participant_id")
        if not all(isinstance(value, str) and value for value in (card_id, template_id, figure_id, structure_id, fingerprint, participant_id)):
            return None, "STRUCTURE_RESULT_BINDING_UNRESOLVED"
        template = templates.get(template_id)
        membership = memberships.get(card_id)
        membership_evidence = binding.get("membership_evidence") if isinstance(binding.get("membership_evidence"), dict) else {}
        line_binding = binding.get("result_line_binding") if isinstance(binding.get("result_line_binding"), dict) else {}
        if not isinstance(template, dict) or not isinstance(membership, dict) or membership_evidence.get("status") != "TEMPLATE_MEMBERSHIP_CONFIRMED":
            return None, "TEMPLATE_MEMBERSHIP_UNRESOLVED"
        if membership_evidence.get("role") != "PRODUCT_INSTANCE":
            return None, "PARTICIPANT_ROLE_UNRESOLVED"
        if template.get("direction_status") not in {"PHYSICAL_ARROW_DIRECTION_CONFIRMED", "TEXT_TEMPLATE_DIRECTION_CONFIRMED"} or not template.get("direction_source"):
            return None, "PARTICIPANT_ROLE_UNRESOLVED"
        if line_binding.get("status") != "RESULT_LINE_BOUND" or not isinstance(line_binding.get("result_line_id"), str):
            return None, "STRUCTURE_RESULT_BINDING_UNRESOLVED"
        refs = _refs(binding.get("evidence_refs"), template.get("evidence_refs"), membership.get("evidence_refs"))
        if not refs:
            return None, "REACTION_INSTANCE_REVIEW_REQUIRED"
        product = ScopeSeriesExpanderV2._participant(
            document_id, figure_id, template_id, card_id, structure_id, fingerprint,
            binding.get("label") if isinstance(binding.get("label"), str) else None,
            "STRUCTURE_CONFIRMED", binding.get("selected_crop_sha256") if isinstance(binding.get("selected_crop_sha256"), str) else None,
            binding.get("structure_identity_status") if isinstance(binding.get("structure_identity_status"), str) else "STRUCTURE_UNRESOLVED",
            binding.get("stereo_status") if isinstance(binding.get("stereo_status"), str) else "STEREO_UNRESOLVED",
            refs,
        )
        derived_object_id = f"template-derived-reactant:{card_id}"
        derived_fingerprint = sha256_value({"product_confirmation_fingerprint": fingerprint, "template_id": template_id, "scope_card_id": card_id})
        reactant = ScopeSeriesExpanderV2._participant(
            document_id, figure_id, template_id, card_id, derived_object_id, derived_fingerprint,
            None, "TEMPLATE_DERIVED_PENDING", None, "TEMPLATE_DERIVED_PENDING", "STEREO_UNRESOLVED", refs,
        )
        footnotes = [value for value in membership.get("footnotes", []) if isinstance(value, str)]
        footnote_layers = [] if not footnotes else [{"layer_id": f"condition-layer:{card_id}:footnotes", "layer_type": "FOOTNOTE_OVERRIDE", "fields": {"footnotes": {"value": footnotes, "status": "VERIFIED", "provenance_ids": refs, "source": "ScopeCard.footnotes", "reason": None}}, "provenance_ids": refs}]
        layers = conditions_by_card.get(card_id, [])
        conditions_complete = bool(layers) and all(
            isinstance(field, dict) and field.get("status") not in {"UNRESOLVED", "CONFLICT"} and bool(field.get("provenance_ids"))
            for layer in [*layers, *footnote_layers] if isinstance(layer, dict)
            for field in (layer.get("fields") or {}).values()
        )
        task_id = "scope-pair-task-v2-" + sha256_value({"document": document_id, "template": template_id, "scope_card": card_id, "product": product["participant_id"], "binding": binding["binding_resolution_id"]})[:24]
        return {
            "pair_task_id": task_id, "document_id": document_id, "figure_id": figure_id, "template_id": template_id,
            "scope_card": {"scope_card_id": card_id, "figure_id": figure_id, "structure_object_id": structure_id, "evidence_refs": refs},
            "reactant_label": None, "product_label": product["label"], "reactant_participant_id": reactant["participant_id"], "product_participant_id": product["participant_id"],
            "reactant_participant": reactant, "product_participant": product,
            "template_membership": {"membership_id": membership_evidence["membership_id"], "status": "TEMPLATE_MEMBERSHIP_CONFIRMED", "role": "PRODUCT_INSTANCE", "evidence_refs": refs, "source_relation_id": template_id},
            "binding_resolution_id": binding["binding_resolution_id"], "binding_status": "BINDING_RESOLVED",
            "direction_status": template["direction_status"], "direction_source": template["direction_source"],
            "result_line_binding": {"scope_card_id": card_id, "result_line_id": line_binding["result_line_id"], "status": "RESULT_LINE_BOUND", "evidence_refs": _refs(line_binding.get("evidence_refs"), refs)},
            "condition_layers": layers or [{"layer_id": f"condition-layer:{card_id}:missing", "layer_type": "SHARED_TEMPLATE", "fields": {"declared_conditions": {"value": None, "status": "UNRESOLVED", "provenance_ids": refs, "source": "ScopeSemanticResolverV2", "reason": "NO_DECLARED_CONDITION_LAYER"}}, "provenance_ids": refs}],
            "footnote_overrides": footnote_layers, "result_fields": binding["result_fields"], "evidence_refs": refs,
            "status": "READY_FOR_INSTANCE_BUILD" if conditions_complete else "CONDITION_TEMPLATE_PARTIAL",
        }, ""

    @staticmethod
    def _participant(document_id: str, figure_id: str, template_id: str, scope_card_id: str, structure_object_id: str, fingerprint: str, label: str | None, status: str, selected_crop_sha256: str | None, identity_status: str, stereo_status: str, refs: list[str]) -> dict[str, Any]:
        return {"participant_id": deterministic_participant_id(document_id=document_id, figure_id=figure_id, template_id=template_id, scope_card_id=scope_card_id, structure_object_id=structure_object_id, structure_confirmation_fingerprint=fingerprint), "document_id": document_id, "figure_id": figure_id, "template_id": template_id, "scope_card_id": scope_card_id, "structure_object_id": structure_object_id, "structure_confirmation_fingerprint": fingerprint, "selected_crop_sha256": selected_crop_sha256, "label": label, "structure_status": status, "structure_identity_status": identity_status, "stereo_status": stereo_status, "canonical_smiles": None, "provenance_ids": refs}
