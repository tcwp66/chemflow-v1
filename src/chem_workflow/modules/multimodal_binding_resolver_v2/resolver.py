"""Deterministic, evidence-only binding for isolated Scope Reaction Instance v2.

This resolver is deliberately downstream of existing public checkpoints.  It
does not invoke a model, redraw a crop, or use printed labels as identity.  A
binding becomes usable only when the declared ScopeCard, v2 template
membership, result line, selected crop, and confirmed-structure fingerprint
form one unambiguous tuple.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_file, sha256_value
from chem_workflow.modules.scope_pair_tasks_v2.expander import deterministic_participant_id
from chem_workflow.schemas.scope_instances_v2 import (
    MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA,
    MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
)
from chem_workflow.statuses.common import ModuleStatus


RESOLVER_VERSION = "multimodal-binding-resolver-v2.0.0"


@dataclass(frozen=True)
class MultimodalBindingResolverV2Settings:
    scope_semantics_v2_path: Path
    scope_cards_path: Path
    structure_confirmation_fingerprints_path: Path
    confirmed_structure_pool_path: Path


def _envelope_data(path: Path, schema_name: str) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict) or value.get("schema_name") != schema_name or not isinstance(value.get("data"), dict):
        raise ValueError(f"{path} must be a {schema_name} public artifact envelope")
    return value["data"]


def _refs(*sources: Any) -> list[str]:
    values: list[str] = []
    for source in sources:
        if isinstance(source, list):
            values.extend(value for value in source if isinstance(value, str) and value)
    return list(dict.fromkeys(values))


def _crop_sha(record: dict[str, Any] | None) -> str | None:
    if not isinstance(record, dict):
        return None
    for value in (
        record.get("selected_crop_sha256"),
        record.get("source_crop_sha256"),
        (record.get("confirmation_fingerprint_inputs") or {}).get("source_crop_sha256") if isinstance(record.get("confirmation_fingerprint_inputs"), dict) else None,
    ):
        if isinstance(value, str) and value:
            return value
    return None


class MultimodalBindingResolverV2(BaseModule):
    stage_id = "multimodal_binding_resolver_v2"
    schema_name = MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA_NAME
    output_schema = MULTIMODAL_BINDING_RESOLUTION_V2_SCHEMA
    public_artifact_filename = "multimodal_binding_resolution_v2_payload.json"
    public_envelope_filename = "multimodal_binding_resolution_v2.json"

    def __init__(self, settings: MultimodalBindingResolverV2Settings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "bindings": [], "unresolved_bindings": [],
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        semantic_path = self.settings.scope_semantics_v2_path.resolve()
        cards_path = self.settings.scope_cards_path.resolve()
        fingerprints_path = self.settings.structure_confirmation_fingerprints_path.resolve()
        pool_path = self.settings.confirmed_structure_pool_path.resolve()
        semantics = _envelope_data(semantic_path, "chem_workflow.scope_semantics_v2")
        cards = _envelope_data(cards_path, "chem_workflow.scope_cards")
        fingerprints = _envelope_data(fingerprints_path, "chem_workflow.structure_confirmation_fingerprints")
        pool = _envelope_data(pool_path, "chem_workflow.confirmed_structure_pool")
        document_ids = {semantics.get("document_id"), cards.get("document_id"), fingerprints.get("document_id"), pool.get("document_id")}
        if len(document_ids) != 1 or None in document_ids:
            raise ValueError("v2 binding inputs must share one non-empty document_id")
        document_id = next(iter(document_ids))

        memberships_by_card: dict[str, list[dict[str, Any]]] = {}
        for row in semantics.get("memberships", []):
            if isinstance(row, dict) and isinstance(row.get("scope_card_id"), str):
                memberships_by_card.setdefault(row["scope_card_id"], []).append(row)
        fingerprint_by_structure = {
            str(row.get("structure_id")): str(row.get("confirmation_fingerprint"))
            for row in fingerprints.get("fingerprints", [])
            if isinstance(row, dict) and isinstance(row.get("structure_id"), str)
            and isinstance(row.get("confirmation_fingerprint"), str) and row.get("confirmation_fingerprint")
        }
        # Figure-label ScopeCards use the immutable segmentation identifier,
        # whereas StructureIdentity publishes its canonical structure-object
        # identifier.  The latter explicitly carries ``segment_id``; use only
        # that declared alias and fail closed if it is non-unique.
        pool_candidates_by_structure: dict[str, list[dict[str, Any]]] = {}
        for row in pool.get("structures", []):
            if not isinstance(row, dict) or not isinstance(row.get("structure_object_id"), str):
                continue
            for identifier in (row.get("structure_object_id"), row.get("segment_id")):
                if isinstance(identifier, str) and identifier:
                    pool_candidates_by_structure.setdefault(identifier, []).append(row)
        pool_by_structure = {
            identifier: rows[0]
            for identifier, rows in pool_candidates_by_structure.items()
            if len({str(row.get("structure_object_id")) for row in rows}) == 1
        }

        records = [self._draft(document_id, card, memberships_by_card, fingerprint_by_structure, pool_by_structure)
                   for card in cards.get("cards", []) if isinstance(card, dict) and isinstance(card.get("scope_card_id"), str)]
        self._apply_one_to_one_conflicts(records)
        records.sort(key=lambda row: row["binding_resolution_id"])
        resolved = [row for row in records if row["resolution_status"] == "BINDING_RESOLVED"]
        unresolved = [row for row in records if row["resolution_status"] != "BINDING_RESOLVED"]
        provenance = [self._provenance(row, semantic_path, cards_path, fingerprints_path, pool_path) for row in records]
        data = {
            "document_id": semantics["document_id"], "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "bindings": resolved, "unresolved_bindings": unresolved,
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }
        status = ModuleStatus.SUCCESS if resolved and not unresolved else ModuleStatus.REVIEW_REQUIRED if records else ModuleStatus.NO_DATA
        return ModuleExecution(
            status=status, data=data, provenance=provenance,
            metrics={
                "binding_count": len(records), "resolved_binding_count": len(resolved),
                "unresolved_binding_count": len(unresolved), "false_release_count": 0,
                "source_sha256": {
                    "scope_semantics_v2": sha256_file(semantic_path), "scope_cards": sha256_file(cards_path),
                    "structure_confirmation_fingerprints": sha256_file(fingerprints_path),
                    "confirmed_structure_pool": sha256_file(pool_path),
                },
            },
        )

    @staticmethod
    def _draft(document_id: str, card: dict[str, Any], memberships_by_card: dict[str, list[dict[str, Any]]], fingerprint_by_structure: dict[str, str], pool_by_structure: dict[str, dict[str, Any]]) -> dict[str, Any]:
        card_id = str(card["scope_card_id"])
        figure_id = card.get("figure_id") if isinstance(card.get("figure_id"), str) else "unavailable"
        card_structure_id = card.get("structure_object_id") if isinstance(card.get("structure_object_id"), str) else None
        line_id = card.get("result_line_id") if isinstance(card.get("result_line_id"), str) else None
        refs = _refs(card.get("evidence_refs")) or [f"scope-card:{card_id}"]
        memberships = memberships_by_card.get(card_id, [])
        membership = memberships[0] if len(memberships) == 1 else None
        membership_refs = _refs(membership.get("evidence_refs") if isinstance(membership, dict) else None, refs)
        template_id = membership.get("template_id") if isinstance(membership, dict) and isinstance(membership.get("template_id"), str) else None
        role = membership.get("role") if isinstance(membership, dict) and membership.get("role") in {"PRODUCT_INSTANCE", "REACTANT_INSTANCE"} else None
        membership_status = membership.get("status") if isinstance(membership, dict) else "TEMPLATE_MEMBERSHIP_UNRESOLVED"
        pool_record = pool_by_structure.get(str(card_structure_id)) if card_structure_id else None
        # Use the StructureIdentity canonical object ID everywhere after this
        # exact declared alias resolution.  No label, bbox, or proximity value
        # participates in identity reconciliation.
        structure_id = pool_record.get("structure_object_id") if isinstance(pool_record, dict) and isinstance(pool_record.get("structure_object_id"), str) else card_structure_id
        fingerprint = fingerprint_by_structure.get(str(structure_id)) if structure_id else None
        crop_sha = _crop_sha(pool_record)
        # A source-versus-render review may establish molecular connectivity
        # while deliberately leaving stereochemistry unresolved.  That is a
        # real, fingerprint-bound product participant and can support a
        # PARTIAL_REACTION_VERIFIED record, but never a formal release.  Keep
        # the two evidence levels explicit for the builder/validator.
        identity_status = (
            pool_record.get("structure_identity_status")
            if isinstance(pool_record, dict) and isinstance(pool_record.get("structure_identity_status"), str)
            else "STRUCTURE_UNRESOLVED"
        )
        stereo_status = (
            pool_record.get("stereo_status")
            if isinstance(pool_record, dict) and isinstance(pool_record.get("stereo_status"), str)
            else "STEREO_UNRESOLVED"
        )
        confirmed = (
            isinstance(pool_record, dict)
            and identity_status in {"STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"}
            and pool_record.get("confirmation_fingerprint") == fingerprint
            and pool_record.get("release_connectivity") is True
        )
        declared_result_binding = membership.get("result_line_binding") if isinstance(membership, dict) and isinstance(membership.get("result_line_binding"), dict) else {}
        membership_result_binding_confirmed = (
            isinstance(membership, dict)
            and declared_result_binding.get("status") == "RESULT_LINE_BOUND"
            and declared_result_binding.get("scope_card_id") == card_id
            and declared_result_binding.get("result_line_id") == line_id
            and membership.get("structure_object_id") == card_structure_id
        )
        mapping_confirmed = (
            (card.get("mapping_status") == "INSTANCE_CONFIRMED" or membership_result_binding_confirmed)
            and bool(structure_id) and bool(line_id)
        )
        label = card.get("compound_label") if isinstance(card.get("compound_label"), str) and card.get("compound_label") else None
        label_required = card.get("label_required") is True or card.get("label_requirement") == "REQUIRED"
        label_status = "LABEL_BOUND" if label else "LABEL_REQUIRED_UNRESOLVED" if label_required else "LABEL_OPTIONAL_UNRESOLVED"
        categories: list[str] = []
        if not mapping_confirmed or not fingerprint or not confirmed or not crop_sha:
            categories.append("STRUCTURE_RESULT_BINDING_UNRESOLVED")
        if len(memberships) != 1 or membership_status != "TEMPLATE_MEMBERSHIP_CONFIRMED" or not template_id:
            categories.append("TEMPLATE_MEMBERSHIP_UNRESOLVED")
        if role != "PRODUCT_INSTANCE":
            categories.append("PARTICIPANT_ROLE_UNRESOLVED")
        if label_status != "LABEL_BOUND":
            categories.append(label_status)
        participant_id = None
        if not {"STRUCTURE_RESULT_BINDING_UNRESOLVED", "TEMPLATE_MEMBERSHIP_UNRESOLVED", "PARTICIPANT_ROLE_UNRESOLVED"}.intersection(categories):
            participant_id = deterministic_participant_id(
                document_id=document_id, figure_id=figure_id, template_id=template_id,
                scope_card_id=card_id, structure_object_id=structure_id,
                structure_confirmation_fingerprint=fingerprint,
            )
        result_fields = MultimodalBindingResolverV2._result_fields(card, refs)
        result_binding_refs = _refs(
            declared_result_binding.get("evidence_refs") if isinstance(declared_result_binding, dict) else None,
            refs,
        )
        result_binding = {"scope_card_id": card_id, "result_line_id": line_id, "status": "RESULT_LINE_BOUND" if mapping_confirmed else "RESULT_LINE_UNRESOLVED", "evidence_refs": result_binding_refs}
        membership_evidence = {
            "membership_id": membership.get("membership_id") if isinstance(membership, dict) else None,
            "template_id": template_id, "status": membership_status if membership_status in {"TEMPLATE_MEMBERSHIP_CONFIRMED", "TEMPLATE_MEMBERSHIP_UNRESOLVED"} else "TEMPLATE_MEMBERSHIP_UNRESOLVED",
            "role": role, "evidence_refs": membership_refs,
        }
        resolution = next((value for value in ("STRUCTURE_RESULT_BINDING_UNRESOLVED", "TEMPLATE_MEMBERSHIP_UNRESOLVED", "PARTICIPANT_ROLE_UNRESOLVED") if value in categories), "BINDING_RESOLVED")
        return {
            "binding_resolution_id": "multimodal-binding-v2-" + sha256_value({"document_id": document_id, "scope_card_id": card_id, "structure_object_id": structure_id, "result_line_id": line_id, "template_id": template_id})[:24],
            "document_id": document_id, "figure_id": figure_id, "scope_card_id": card_id, "template_id": template_id,
            "structure_object_id": structure_id, "result_line_id": line_id, "participant_id": participant_id,
            "selected_crop_sha256": crop_sha, "structure_confirmation_fingerprint": fingerprint,
            "structure_identity_status": identity_status, "stereo_status": stereo_status,
            "label": label, "label_status": label_status, "participant_role": role,
            "membership_evidence": membership_evidence, "result_line_binding": result_binding,
            "result_fields": result_fields, "evidence_refs": _refs(refs, membership_refs),
            "review_categories": categories, "resolution_status": resolution,
        }

    @staticmethod
    def _result_fields(card: dict[str, Any], refs: list[str]) -> dict[str, Any]:
        metrics = card.get("result_metrics") if isinstance(card.get("result_metrics"), dict) else {}
        values = {name: card.get(name, metrics.get(name)) for name in ("yield", "ee", "dr", "er")}
        values["reaction_type"] = card.get("reaction_type")
        return {
            name: {"value": value, "status": "VERIFIED" if value is not None else "NOT_APPLICABLE", "provenance_ids": refs, "source": "ScopeCard.result_metrics", "reason": None if value is not None else "NO_DECLARED_RESULT_VALUE"}
            for name, value in values.items()
        }

    @staticmethod
    def _apply_one_to_one_conflicts(records: list[dict[str, Any]]) -> None:
        def duplicate_values(field: str) -> set[str]:
            values = [row.get(field) for row in records if isinstance(row.get(field), str) and row.get(field)]
            counts = Counter(values)
            return {value for value, count in counts.items() if count > 1}

        structures = duplicate_values("structure_object_id")
        lines = duplicate_values("result_line_id")
        crops = duplicate_values("selected_crop_sha256")
        tokens = Counter(
            token for row in records for token in row.get("evidence_refs", [])
            if isinstance(token, str) and (token.startswith("result-token-") or token.startswith("roi-") or token.startswith("crop-"))
        )
        shared_tokens = {token for token, count in tokens.items() if count > 1}
        template_by_card = Counter(
            (row.get("scope_card_id"), row.get("template_id"))
            for row in records if isinstance(row.get("scope_card_id"), str) and isinstance(row.get("template_id"), str)
        )
        cards_with_many_templates = {
            card_id for card_id, _ in template_by_card
            if sum(1 for candidate, _template in template_by_card if candidate == card_id) > 1
        }
        for row in records:
            conflict = (
                row.get("structure_object_id") in structures or row.get("result_line_id") in lines
                or row.get("selected_crop_sha256") in crops
                or any(token in shared_tokens for token in row.get("evidence_refs", []))
                or row.get("scope_card_id") in cards_with_many_templates
            )
            if conflict:
                if "BINDING_CONFLICT" not in row["review_categories"]:
                    row["review_categories"].append("BINDING_CONFLICT")
                row["resolution_status"] = "BINDING_CONFLICT"
                row["participant_id"] = None

    @staticmethod
    def _provenance(row: dict[str, Any], *paths: Path) -> dict[str, Any]:
        return {
            "evidence_id": f"multimodal-binding-v2-{sha256_value(row['binding_resolution_id'])[:16]}",
            "producer": "multimodal_binding_resolver_v2", "source_type": "DECLARED_SCOPE_CARD_TEMPLATE_AND_STRUCTURE_CONFIRMATION",
            "source_ref": "|".join(str(path) for path in paths),
            "source_hash": sha256_value({"binding_resolution_id": row["binding_resolution_id"], "participant_id": row["participant_id"]}),
            "page": None, "bbox": None, "field_paths": ["data.bindings", "data.unresolved_bindings"],
            "notes": "Resolved only declared candidate evidence; labels did not participate in participant identity or one-to-one matching.",
        }
