"""Evidence-only builder for the isolated Scope Reaction Instance v2 contract."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_file, sha256_value
from chem_workflow.modules.reaction_instances_v2.preflight import CONTRACT_MISMATCH, validate_v2_artifact
from chem_workflow.modules.reaction_instances_v2.validator import ScopeReactionInstanceV2Validator
from chem_workflow.schemas.scope_instances_v2 import (
    REACTION_INSTANCES_V2_SCHEMA,
    REACTION_INSTANCES_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
    SCOPE_PAIR_TASKS_V2_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


BUILDER_VERSION = "scope-reaction-instance-builder-v2.1.0"


@dataclass(frozen=True)
class ScopeReactionInstanceV2Settings:
    pair_tasks_path: Path
    confirmed_structure_pool_path: Path
    rdkit_command: tuple[str, ...] = ()
    timeout_seconds: int = 60
    migration_complete: bool = False


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict) or not isinstance(value.get("data"), dict):
        raise ValueError(f"public artifact envelope required: {path}")
    return value["data"]


def _unique(values: list[Any]) -> list[str]:
    return list(dict.fromkeys(str(value) for value in values if isinstance(value, str) and value))


def _run_rdkit(command: tuple[str, ...], request: dict[str, Any], timeout_seconds: int) -> dict[str, Any]:
    if not command:
        return {"status": "TEMPLATE_INVERSE_NOT_RUN", "reason": "RDKIT_COMMAND_NOT_CONFIGURED"}
    try:
        process = subprocess.run(
            list(command), input=json.dumps(request, ensure_ascii=False).encode("utf-8"), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout_seconds, check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "TEMPLATE_INVERSE_FAILED", "reason": "RDKIT_TIMEOUT"}
    if process.returncode != 0:
        return {"status": "TEMPLATE_INVERSE_FAILED", "reason": "RDKIT_NONZERO_EXIT"}
    try:
        result = json.loads(process.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"status": "TEMPLATE_INVERSE_FAILED", "reason": "RDKIT_INVALID_JSON"}
    return result if isinstance(result, dict) else {"status": "TEMPLATE_INVERSE_FAILED", "reason": "RDKIT_NONOBJECT_OUTPUT"}


class ScopeReactionInstanceBuilderV2(BaseModule):
    stage_id = "scope_reaction_instance_builder_v2"
    schema_name = REACTION_INSTANCES_V2_SCHEMA_NAME
    output_schema = REACTION_INSTANCES_V2_SCHEMA
    public_artifact_filename = "reaction_instances_v2_payload.json"
    public_envelope_filename = "reaction_instances_v2.json"

    def __init__(self, settings: ScopeReactionInstanceV2Settings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "builder_version": BUILDER_VERSION,
            "migration_complete": False, "reaction_instances": [], "status_summary": {"REACTION_INSTANCE_REVIEW_REQUIRED": 1},
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        tasks_path = self.settings.pair_tasks_path.resolve()
        pool_path = self.settings.confirmed_structure_pool_path.resolve()
        preflight = validate_v2_artifact(tasks_path, SCOPE_PAIR_TASKS_V2_SCHEMA_NAME)
        if preflight["status"] != "PASS":
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[self._contract_issue(preflight)])
        if not pool_path.is_file():
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{"code": "CONFIRMED_STRUCTURE_POOL_MISSING", "message": "Scope v2 requires a declared confirmed_structure_pool artifact.", "severity": "ERROR", "details": {"path": str(pool_path)}}])
        pool_envelope = load_json(pool_path)
        if not isinstance(pool_envelope, dict) or pool_envelope.get("schema_name") != "chem_workflow.confirmed_structure_pool" or not isinstance(pool_envelope.get("data"), dict):
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{"code": CONTRACT_MISMATCH, "message": "Scope v2 refuses an undeclared or incompatible structure pool.", "severity": "ERROR", "details": {"path": str(pool_path), "actual_schema": pool_envelope.get("schema_name") if isinstance(pool_envelope, dict) else None}}])
        tasks = _data(tasks_path)
        pool = pool_envelope["data"]
        if tasks.get("document_id") != pool.get("document_id"):
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{"code": "SCOPE_INSTANCE_DOCUMENT_MISMATCH", "message": "v2 pair tasks and structure pool must share document_id.", "severity": "ERROR", "details": {}}])
        structures = self._structure_index(pool)
        rows: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        validator = ScopeReactionInstanceV2Validator(migration_complete=self.settings.migration_complete)
        for task in tasks.get("pair_tasks", []):
            if not isinstance(task, dict):
                continue
            row, row_provenance = self._build_one(task, structures, tasks_path, pool_path, validator)
            rows.append(row)
            provenance.extend(row_provenance)
        summary = Counter(str(row["instance_status"]) for row in rows)
        false_release_count = sum(
            1 for row in rows
            if (row.get("release_to_graph") or row.get("release_to_csv")) and row.get("instance_status") != "FORMAL_REACTION_READY"
        )
        # The v2 schema makes an invalid release impossible; retain the metric
        # as a visible invariant rather than silently correcting it.
        if false_release_count:
            raise AssertionError("v2 validator produced a false release")
        formal_released = [row for row in rows if row["instance_status"] == "FORMAL_REACTION_READY" and row["release_to_graph"] and row["release_to_csv"]]
        data = {
            "document_id": tasks["document_id"], "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "builder_version": BUILDER_VERSION,
            "migration_complete": self.settings.migration_complete, "reaction_instances": rows, "status_summary": dict(sorted(summary.items())),
            "release_to_graph": bool(formal_released), "release_to_csv": bool(formal_released), "false_release_count": 0,
        }
        status = ModuleStatus.SUCCESS if rows and not any(row["instance_status"] == "REACTION_INSTANCE_REVIEW_REQUIRED" for row in rows) else ModuleStatus.REVIEW_REQUIRED if rows else ModuleStatus.NO_DATA
        return ModuleExecution(status=status, data=data, provenance=provenance, metrics={"instance_count": len(rows), "formal_ready_count": sum(row["instance_status"] == "FORMAL_REACTION_READY" for row in rows), "released_count": len(formal_released), "false_release_count": 0, "input_sha256": {"pair_tasks": sha256_file(tasks_path), "confirmed_structure_pool": sha256_file(pool_path)}})

    @staticmethod
    def _structure_index(pool: dict[str, Any]) -> dict[str, dict[str, Any]]:
        rows = pool.get("structures", [])
        output: dict[str, dict[str, Any]] = {}
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get("structure_object_id"), str):
                    output[row["structure_object_id"]] = row
        return output

    def _build_one(self, task: dict[str, Any], structures: dict[str, dict[str, Any]], tasks_path: Path, pool_path: Path, validator: ScopeReactionInstanceV2Validator) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        product = dict(task["product_participant"])
        reactant = dict(task["reactant_participant"])
        refs = _unique([*task.get("evidence_refs", []), *product.get("provenance_ids", []), *reactant.get("provenance_ids", [])])
        product_record = structures.get(str(product.get("structure_object_id")))
        product_ok = self._confirmed_product(product, product_record)
        if product_ok:
            product["structure_status"] = "STRUCTURE_CONFIRMED"
            product["canonical_smiles"] = self._smiles(product_record)
            product["structure_identity_status"] = str(product_record.get("structure_identity_status"))
            product["stereo_status"] = str(product_record.get("stereo_status") or "STEREO_UNRESOLVED")
            refs = _unique([*refs, *product_record.get("evidence_refs", [])])
        else:
            product["structure_status"] = "STRUCTURE_UNRESOLVED"
            product["canonical_smiles"] = None
        transform = self._empty_transform(task, refs)
        if product_ok and self._can_attempt_inverse(task):
            result = _run_rdkit(self.settings.rdkit_command, {
                "operation": "scope_template_inverse_v2", "product_smiles": product["canonical_smiles"],
                "template_id": task["template_id"], "template_membership": task["template_membership"],
                "condition_layers": task["condition_layers"], "result_line_binding": task["result_line_binding"],
            }, self.settings.timeout_seconds)
            transform = self._transform_from_rdkit(result, task, refs)
            if transform["status"] == "TEMPLATE_INVERSE_CONFIRMED":
                reactant["structure_status"] = "STRUCTURE_CONFIRMED"
                reactant["canonical_smiles"] = result.get("reactant_smiles")
                reactant["structure_identity_status"] = "STRUCTURE_IDENTITY_CONFIRMED"
                # An inverse cannot add stereo evidence.  A worker may only
                # claim confirmed stereo if its round-trip validation records
                # it explicitly; otherwise preserve the unresolved state.
                reactant["stereo_status"] = str(result.get("stereo_status") or "STEREO_UNRESOLVED")
            else:
                reactant["structure_status"] = "TEMPLATE_DERIVED_PENDING"
                reactant["canonical_smiles"] = None
        else:
            reactant["structure_status"] = "TEMPLATE_DERIVED_PENDING"
            reactant["canonical_smiles"] = None
        instance_id = "scope-reaction-instance-v2-" + sha256_value({"pair_task_id": task["pair_task_id"], "reactant_participant_id": reactant["participant_id"], "product_participant_id": product["participant_id"]})[:24]
        row = {
            "reaction_instance_id": instance_id, "pair_task_id": task["pair_task_id"], "document_id": task["document_id"], "figure_id": task["figure_id"], "template_id": task["template_id"], "scope_card": task["scope_card"],
            "reactant_label": task["reactant_label"], "product_label": task["product_label"], "reactant_participant_id": reactant["participant_id"], "product_participant_id": product["participant_id"],
            "reactant_participant": reactant, "product_participant": product, "template_membership": task["template_membership"],
            "binding_resolution_id": task["binding_resolution_id"], "binding_status": task["binding_status"],
            "direction_status": task["direction_status"], "direction_source": task["direction_source"], "result_line_binding": task["result_line_binding"],
            "condition_layers": task["condition_layers"], "footnote_overrides": task["footnote_overrides"], "result_fields": task["result_fields"], "transformation_provenance": transform,
            "instance_status": "REACTION_INSTANCE_REVIEW_REQUIRED", "release_to_graph": False, "release_to_csv": False, "blocking_reasons": [], "provenance": _unique([*refs, *transform["provenance_ids"]]),
        }
        status, blockers, release_graph, release_csv = validator.evaluate(row)
        row.update({"instance_status": status, "blocking_reasons": blockers, "release_to_graph": release_graph, "release_to_csv": release_csv})
        evidence = [{
            "evidence_id": f"scope-instance-v2-{sha256_value(instance_id)[:16]}", "producer": self.stage_id,
            "source_type": "DECLARED_V2_PAIR_TASK_AND_CONFIRMED_POOL", "source_ref": f"{tasks_path}|{pool_path}",
            "source_hash": sha256_value({"task": task["pair_task_id"], "product": product.get("structure_object_id")}), "page": None, "bbox": None,
            "field_paths": ["data.reaction_instances"], "notes": "Builder consumed only declared v2 fields; labels, direction, membership, and conditions were not inferred.",
        }]
        return row, evidence

    @staticmethod
    def _confirmed_product(participant: dict[str, Any], record: dict[str, Any] | None) -> bool:
        if not isinstance(record, dict) or not participant.get("structure_confirmation_fingerprint") or not participant.get("selected_crop_sha256"):
            return False
        fingerprint = record.get("confirmation_fingerprint")
        status = record.get("structure_identity_status")
        crop = record.get("selected_crop_sha256") or record.get("source_crop_sha256")
        if not crop and isinstance(record.get("confirmation_fingerprint_inputs"), dict):
            crop = record["confirmation_fingerprint_inputs"].get("source_crop_sha256")
        return (
            fingerprint == participant.get("structure_confirmation_fingerprint")
            and crop == participant.get("selected_crop_sha256")
            and status in {"STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"}
            and record.get("release_connectivity") is True
            and bool(ScopeReactionInstanceBuilderV2._smiles(record))
        )

    @staticmethod
    def _smiles(record: dict[str, Any]) -> str | None:
        for key in ("isomeric_smiles", "canonical_smiles_isomeric", "canonical_smiles", "smiles"):
            value = record.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    @staticmethod
    def _can_attempt_inverse(task: dict[str, Any]) -> bool:
        membership = task.get("template_membership")
        return task.get("binding_status") == "BINDING_RESOLVED" and task.get("status") == "READY_FOR_INSTANCE_BUILD" and isinstance(membership, dict) and membership.get("status") == "TEMPLATE_MEMBERSHIP_CONFIRMED" and task.get("direction_status") in {"PHYSICAL_ARROW_DIRECTION_CONFIRMED", "TEXT_TEMPLATE_DIRECTION_CONFIRMED"}

    @staticmethod
    def _empty_transform(task: dict[str, Any], refs: list[str]) -> dict[str, Any]:
        return {"method": "NOT_RUN", "status": "TEMPLATE_INVERSE_NOT_RUN", "rule_id": None, "atom_mapping": None, "rdkit_validation": {"sanitize_pass": False, "reaction_center_unique": False, "inverse_roundtrip_pass": False}, "provenance_ids": _unique([*refs, str(task["template_membership"]["membership_id"])])}

    @staticmethod
    def _transform_from_rdkit(result: dict[str, Any], task: dict[str, Any], refs: list[str]) -> dict[str, Any]:
        status = str(result.get("status") or "TEMPLATE_INVERSE_FAILED")
        validation = result.get("rdkit_validation") if isinstance(result.get("rdkit_validation"), dict) else {
            "sanitize_pass": result.get("sanitize_pass") is True,
            "reaction_center_unique": result.get("reaction_center_unique") is True,
            "inverse_roundtrip_pass": result.get("inverse_roundtrip_pass") is True,
        }
        confirmed = status in {"INVERSE_CONFIRMED", "TEMPLATE_INVERSE_CONFIRMED"} and isinstance(result.get("reactant_smiles"), str) and bool(result.get("reactant_smiles")) and validation.get("sanitize_pass") is True and validation.get("reaction_center_unique") is True and validation.get("inverse_roundtrip_pass") is True and bool(result.get("atom_mapping")) and isinstance(result.get("rule_id"), str)
        transformed_status = (
            "TEMPLATE_INVERSE_CONFIRMED" if confirmed
            else "TEMPLATE_INVERSE_NOT_RUN" if status == "TEMPLATE_INVERSE_NOT_RUN"
            else "TEMPLATE_TRANSFORMATION_AMBIGUOUS" if status in {"TEMPLATE_TRANSFORMATION_AMBIGUOUS", "REACTION_CENTER_AMBIGUOUS"}
            else "TEMPLATE_INVERSE_FAILED"
        )
        return {
            "method": "REACTANT_STRUCTURE_TEMPLATE_DERIVED" if confirmed else "NOT_RUN", "status": transformed_status,
            "rule_id": result.get("rule_id") if isinstance(result.get("rule_id"), str) else None, "atom_mapping": result.get("atom_mapping"), "rdkit_validation": validation,
            "provenance_ids": _unique([*refs, str(task["template_membership"]["membership_id"]), str(result.get("provenance_id") or "")]),
        }

    @staticmethod
    def _contract_issue(preflight: dict[str, Any]) -> dict[str, Any]:
        return {"code": CONTRACT_MISMATCH, "message": "Scope v2 rejects v1, bare, and mixed instance artifacts.", "severity": "ERROR", "details": preflight}
