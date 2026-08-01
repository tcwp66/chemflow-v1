"""Deterministic release calculation for Scope Reaction Instance v2."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ScopeReactionInstanceV2Validator:
    """The only authority that calculates v2 instance release flags.

    ``migration_complete`` is an explicit operational gate.  It never changes
    evidence or statuses: it only prevents an otherwise formal record from
    entering Graph/CSV while the contract migration is still in progress.
    """

    migration_complete: bool = False

    def evaluate(self, row: dict[str, Any]) -> tuple[str, list[str], bool, bool]:
        blockers: list[str] = []
        if row.get("binding_status") != "BINDING_RESOLVED" or not row.get("binding_resolution_id"):
            blockers.append("STRUCTURE_RESULT_BINDING_UNRESOLVED")
        membership = row.get("template_membership") if isinstance(row.get("template_membership"), dict) else {}
        if membership.get("status") != "TEMPLATE_MEMBERSHIP_CONFIRMED":
            return "TEMPLATE_MEMBERSHIP_UNRESOLVED", ["TEMPLATE_MEMBERSHIP_UNRESOLVED"], False, False

        if row.get("direction_status") not in {"PHYSICAL_ARROW_DIRECTION_CONFIRMED", "TEXT_TEMPLATE_DIRECTION_CONFIRMED"} or not row.get("direction_source"):
            blockers.append("DIRECTION_EVIDENCE_UNRESOLVED")
        binding = row.get("result_line_binding") if isinstance(row.get("result_line_binding"), dict) else {}
        if binding.get("status") != "RESULT_LINE_BOUND" or not binding.get("evidence_refs"):
            blockers.append("RESULT_LINE_BINDING_UNRESOLVED")
        condition_layers = row.get("condition_layers") if isinstance(row.get("condition_layers"), list) else []
        if not condition_layers or not self._conditions_provenanced(condition_layers, row.get("footnote_overrides")):
            blockers.append("CONDITION_TEMPLATE_PARTIAL")
        product = row.get("product_participant") if isinstance(row.get("product_participant"), dict) else {}
        reactant = row.get("reactant_participant") if isinstance(row.get("reactant_participant"), dict) else {}
        if not self._participants_are_unique(row, reactant, product):
            blockers.append("PARTICIPANT_IDENTITY_UNRESOLVED")
        if product.get("structure_status") != "STRUCTURE_CONFIRMED" or not product.get("canonical_smiles"):
            blockers.append("PRODUCT_STRUCTURE_NOT_CONFIRMED")
        if product.get("structure_identity_status") != "STRUCTURE_IDENTITY_CONFIRMED" or product.get("stereo_status") not in {"STEREO_CONFIRMED", "NOT_APPLICABLE"}:
            blockers.append("PRODUCT_STEREO_UNRESOLVED")
        transform = row.get("transformation_provenance") if isinstance(row.get("transformation_provenance"), dict) else {}
        if transform.get("status") == "TEMPLATE_TRANSFORMATION_AMBIGUOUS":
            return "TEMPLATE_TRANSFORMATION_AMBIGUOUS", ["TEMPLATE_TRANSFORMATION_AMBIGUOUS"], False, False
        if not self._inverse_is_verified(transform):
            blockers.append("TEMPLATE_INVERSE_NOT_VERIFIED")
        if reactant.get("structure_status") != "STRUCTURE_CONFIRMED" or not reactant.get("canonical_smiles"):
            blockers.append("REACTANT_STRUCTURE_NOT_CONFIRMED")
        if reactant.get("structure_identity_status") != "STRUCTURE_IDENTITY_CONFIRMED" or reactant.get("stereo_status") not in {"STEREO_CONFIRMED", "NOT_APPLICABLE"}:
            blockers.append("REACTANT_STEREO_UNRESOLVED")
        if not row.get("provenance"):
            blockers.append("INSTANCE_PROVENANCE_INCOMPLETE")

        # A partial condition bundle is not a reason to discard a source-bound
        # reaction observation.  Preserve every confirmed field in the
        # partial exit, while retaining the unresolved condition fields and
        # their provenance on the instance.  The event, product identity,
        # result-line binding, direction, and provenance remain mandatory so
        # this never creates a guessed reaction or an unreviewed structure.
        partial_exit_blockers = {
            "CONDITION_TEMPLATE_PARTIAL",
            "TEMPLATE_INVERSE_NOT_VERIFIED",
            "REACTANT_STRUCTURE_NOT_CONFIRMED",
            "PRODUCT_STEREO_UNRESOLVED",
            "REACTANT_STEREO_UNRESOLVED",
        }
        hard_partial_blockers = {
            "PRODUCT_STRUCTURE_NOT_CONFIRMED",
            "DIRECTION_EVIDENCE_UNRESOLVED",
            "RESULT_LINE_BINDING_UNRESOLVED",
            "INSTANCE_PROVENANCE_INCOMPLETE",
        }
        # A confirmed product plus incomplete conditions and/or controlled
        # inverse is a real, auditable partial result; it is never a formal
        # reaction edge.
        if not hard_partial_blockers.intersection(blockers) and partial_exit_blockers.intersection(blockers):
            return "PARTIAL_REACTION_VERIFIED", sorted(set(blockers)), False, False
        if blockers:
            return "REACTION_INSTANCE_REVIEW_REQUIRED", sorted(set(blockers)), False, False
        release = self.migration_complete
        return "FORMAL_REACTION_READY", [], release, release

    @staticmethod
    def _participants_are_unique(row: dict[str, Any], reactant: dict[str, Any], product: dict[str, Any]) -> bool:
        reactant_id, product_id = row.get("reactant_participant_id"), row.get("product_participant_id")
        return (
            isinstance(reactant_id, str) and isinstance(product_id, str) and reactant_id != product_id
            and reactant.get("participant_id") == reactant_id and product.get("participant_id") == product_id
            and isinstance(product.get("structure_confirmation_fingerprint"), str)
            and bool(product.get("structure_confirmation_fingerprint"))
            and isinstance(product.get("selected_crop_sha256"), str)
            and bool(product.get("selected_crop_sha256"))
        )

    @staticmethod
    def _conditions_provenanced(layers: list[Any], overrides: Any) -> bool:
        for layer in [*layers, *(overrides if isinstance(overrides, list) else [])]:
            if not isinstance(layer, dict) or not layer.get("provenance_ids"):
                return False
            fields = layer.get("fields")
            if not isinstance(fields, dict) or not fields:
                return False
            for field in fields.values():
                if not isinstance(field, dict) or not field.get("provenance_ids") or field.get("status") in {"UNRESOLVED", "CONFLICT"}:
                    return False
        return True

    @staticmethod
    def _inverse_is_verified(transform: dict[str, Any]) -> bool:
        validation = transform.get("rdkit_validation") if isinstance(transform.get("rdkit_validation"), dict) else {}
        mapped = transform.get("atom_mapping")
        mapping_present = bool(mapped) if isinstance(mapped, (dict, list)) else False
        return (
            transform.get("method") == "REACTANT_STRUCTURE_TEMPLATE_DERIVED"
            and transform.get("status") == "TEMPLATE_INVERSE_CONFIRMED"
            and isinstance(transform.get("rule_id"), str)
            and bool(transform.get("rule_id"))
            and mapping_present
            and validation.get("sanitize_pass") is True
            and validation.get("reaction_center_unique") is True
            and validation.get("inverse_roundtrip_pass") is True
            and bool(transform.get("provenance_ids"))
        )
