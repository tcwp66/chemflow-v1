"""Turn reviewed existing Scope candidates into an auditable V2 artifact.

The receipt may select an explicit semantic relation and conditions, with an
optional already-detected arrow as visual support.  It cannot create labels,
boxes, structures, SMILES, participants, or releases.  Every selected value is
revalidated against declared public upstream artifacts before it is emitted.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_file, sha256_value
from chem_workflow.schemas.scope_instances_v2 import (
    CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA,
    CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
)
from chem_workflow.statuses.common import ModuleStatus


ATTESTATION_VERSION = "scope-semantic-attestation-v2.1.0"


@dataclass(frozen=True)
class ScopeSemanticAttestationV2Settings:
    reaction_topology_path: Path
    chemical_semantics_path: Path
    template_role_resolution_path: Path
    scope_cards_path: Path
    review_choices_path: Path


_STAGE_BY_SCHEMA = {
    "chem_workflow.reaction_topology": "topology_parser",
    "chem_workflow.chemical_semantics": "semantic_parser",
}


def _artifact(path: Path, schema_name: str) -> dict[str, Any]:
    """Load an envelope, or verify the supported public projection against it."""

    raw = load_json(path)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must be a JSON object")
    envelope = raw
    if raw.get("schema_name") is None:
        stage = _STAGE_BY_SCHEMA.get(schema_name)
        checkpoint = path.parent.parent.parent / "checkpoints" / f"{stage}.json" if stage and path.parent.parent.name == "artifacts" else None
        checkpoint_value = load_json(checkpoint) if checkpoint and checkpoint.is_file() else None
        envelope = checkpoint_value.get("artifact") if isinstance(checkpoint_value, dict) else None
        if not isinstance(envelope, dict) or sha256_value(raw) != sha256_value(envelope.get("data")):
            raise ValueError(f"{path} has no authoritative {schema_name} envelope")
    if not isinstance(envelope, dict) or envelope.get("schema_name") != schema_name or not isinstance(envelope.get("data"), dict):
        raise ValueError(f"{path} must be a {schema_name} public artifact envelope")
    if envelope.get("payload") != envelope.get("data"):
        raise ValueError(f"{path} has mismatched envelope payload")
    return envelope["data"]


def _refs(*sources: Any) -> list[str]:
    values: list[str] = []
    for source in sources:
        if isinstance(source, list):
            values.extend(value for value in source if isinstance(value, str) and value)
    return list(dict.fromkeys(values))


def _review_choices(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError("review choices must be a JSON object")
    allowed = {"document_id", "reviewer", "template_choices", "scope_card_choices"}
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"review choices contain unsupported fields: {sorted(unknown)}")
    if not isinstance(value.get("document_id"), str) or not value["document_id"]:
        raise ValueError("review choices require document_id")
    if not isinstance(value.get("reviewer"), str) or not value["reviewer"]:
        raise ValueError("review choices require reviewer")
    for key in ("template_choices", "scope_card_choices"):
        if not isinstance(value.get(key), list):
            raise ValueError(f"review choices require {key}")
    return value


class ScopeSemanticAttestationV2(BaseModule):
    stage_id = "scope_semantic_attestation_v2"
    schema_name = CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA_NAME
    output_schema = CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA
    producer_version = ATTESTATION_VERSION
    public_artifact_filename = "curated_scope_semantic_evidence_v2_payload.json"
    public_envelope_filename = "curated_scope_semantic_evidence_v2.json"

    def __init__(self, settings: ScopeSemanticAttestationV2Settings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "template_attestations": [], "scope_card_attestations": [],
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del context, inputs
        paths = {
            "reaction_topology": self.settings.reaction_topology_path.resolve(),
            "chemical_semantics": self.settings.chemical_semantics_path.resolve(),
            "template_role_resolution": self.settings.template_role_resolution_path.resolve(),
            "scope_cards": self.settings.scope_cards_path.resolve(),
            "review_choices": self.settings.review_choices_path.resolve(),
        }
        topology = _artifact(paths["reaction_topology"], "chem_workflow.reaction_topology")
        semantics = _artifact(paths["chemical_semantics"], "chem_workflow.chemical_semantics")
        roles = _artifact(paths["template_role_resolution"], "chem_workflow.template_role_resolution")
        cards = _artifact(paths["scope_cards"], "chem_workflow.scope_cards")
        choices = _review_choices(paths["review_choices"])
        document_ids = {topology.get("document_id"), semantics.get("document_id"), roles.get("document_id"), cards.get("document_id"), choices.get("document_id")}
        if len(document_ids) != 1 or None in document_ids:
            raise ValueError("attestation inputs must share exactly one document_id")
        document_id = next(iter(document_ids))
        reaction_ids = {
            str(row.get("reaction_id"))
            for row in topology.get("figure_reactions", [])
            if isinstance(row, dict) and isinstance(row.get("reaction_id"), str)
        }
        relations = {
            str(row.get("scope_relation_template_id")): row
            for row in semantics.get("scope_relation_templates", [])
            if isinstance(row, dict) and row.get("status") == "SCOPE_RELATION_TEMPLATE_CONFIRMED"
            and isinstance(row.get("scope_relation_template_id"), str)
        }
        conditions = {
            str(row.get("condition_template_id")): row
            for row in semantics.get("condition_templates", [])
            if isinstance(row, dict) and row.get("status") == "CONDITION_TEMPLATE_CONFIRMED"
            and isinstance(row.get("condition_template_id"), str)
        }
        templates = {
            str(row.get("template_id")): row
            for row in roles.get("templates", [])
            if isinstance(row, dict) and isinstance(row.get("template_id"), str)
        }
        cards_by_id = {
            str(row.get("scope_card_id")): row
            for row in cards.get("cards", [])
            if isinstance(row, dict) and isinstance(row.get("scope_card_id"), str)
        }
        template_attestations = [self._template_attestation(choice, templates, relations, conditions, reaction_ids)
                                 for choice in choices["template_choices"]]
        card_attestations = [self._card_attestation(choice, cards_by_id)
                             for choice in choices["scope_card_choices"]]
        if len({row["template_id"] for row in template_attestations}) != len(template_attestations):
            raise ValueError("each template may be attested only once")
        if len({row["scope_card_id"] for row in card_attestations}) != len(card_attestations):
            raise ValueError("each ScopeCard may be attested only once")
        data = {
            "document_id": document_id, "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "template_attestations": sorted(template_attestations, key=lambda row: row["attestation_id"]),
            "scope_card_attestations": sorted(card_attestations, key=lambda row: row["attestation_id"]),
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }
        provenance = [{
            "evidence_id": f"curated-scope-semantic-v2-{sha256_value(data)[:16]}",
            "producer": self.stage_id, "source_type": "REVIEWED_EXISTING_SCOPE_CANDIDATES",
            "source_ref": "|".join(str(path) for path in paths.values()),
            "source_hash": sha256_value({"reviewer": choices["reviewer"], "choices": choices}),
            "page": None, "bbox": None,
            "field_paths": ["data.template_attestations", "data.scope_card_attestations"],
            "notes": "Selections were revalidated against existing candidates; no label, bbox, SMILES, participant, or release was created.",
        }]
        status = ModuleStatus.SUCCESS if template_attestations and card_attestations else ModuleStatus.REVIEW_REQUIRED
        return ModuleExecution(
            status=status, data=data, provenance=provenance,
            metrics={
                "template_attestation_count": len(template_attestations),
                "scope_card_attestation_count": len(card_attestations), "false_release_count": 0,
                "source_sha256": {name: sha256_file(path) for name, path in paths.items()},
            },
        )

    @staticmethod
    def _template_attestation(choice: Any, templates: dict[str, dict[str, Any]], relations: dict[str, dict[str, Any]], conditions: dict[str, dict[str, Any]], reaction_ids: set[str]) -> dict[str, Any]:
        if not isinstance(choice, dict):
            raise ValueError("template choices must be objects")
        semantic_fields = {"template_id", "scope_relation_template_id", "condition_template_ids"}
        visual_fields = semantic_fields | {"arrow_candidate_id", "direction"}
        if set(choice) not in (semantic_fields, visual_fields):
            raise ValueError("template choices must select template, semantic relation, and conditions; an existing arrow/direction pair is optional")
        template_id = choice.get("template_id")
        relation_id = choice.get("scope_relation_template_id")
        arrow_id = choice.get("arrow_candidate_id")
        direction = choice.get("direction")
        condition_ids = choice.get("condition_template_ids")
        if not all(isinstance(value, str) and value for value in (template_id, relation_id)) or not isinstance(condition_ids, list):
            raise ValueError("template choice has invalid identifiers")
        template, relation = templates.get(template_id), relations.get(relation_id)
        if not isinstance(template, dict) or not isinstance(relation, dict):
            raise ValueError("template choice did not select existing confirmed candidates")
        figure_id, reaction_id = template.get("figure_id"), template.get("topology_reaction_id")
        if not isinstance(figure_id, str) or not isinstance(reaction_id, str) or reaction_id not in reaction_ids:
            raise ValueError("template choice lacks a declared figure/reaction candidate")
        arrow = None
        if set(choice) == visual_fields:
            if not all(isinstance(value, str) and value for value in (arrow_id, direction)):
                raise ValueError("visual template choice has invalid arrow identifiers")
            arrow = next((row for row in template.get("arrow_candidates", []) if isinstance(row, dict) and row.get("arrow_id") == arrow_id), None)
            if not isinstance(arrow, dict) or arrow.get("direction") != direction or direction == "UNKNOWN":
                raise ValueError("template choice direction must equal an existing non-unknown arrow candidate")
        declared_conditions = list(dict.fromkeys(value for value in relation.get("applicable_conditions", []) if isinstance(value, str)))
        selected_conditions = list(dict.fromkeys(value for value in condition_ids if isinstance(value, str) and value))
        if not selected_conditions or selected_conditions != declared_conditions or any(value not in conditions for value in selected_conditions):
            raise ValueError("template choice must select exactly the relation's confirmed condition templates")
        refs = _refs(template.get("evidence_refs"), relation.get("evidence_refs"), *[conditions[value].get("evidence_refs") for value in selected_conditions])
        if not refs:
            raise ValueError("template choice has no source evidence")
        attestation_id = "curated-scope-template-v2-" + sha256_value({"template": template_id, "relation": relation_id, "arrow": arrow_id if arrow else None, "conditions": selected_conditions})[:24]
        return {
            "attestation_id": attestation_id, "template_id": template_id, "figure_id": figure_id,
            "topology_reaction_id": reaction_id, "scope_relation_template_id": relation_id,
            "condition_template_ids": selected_conditions,
            "direction_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED" if arrow else "TEXT_TEMPLATE_DIRECTION_CONFIRMED",
            "direction_source": f"reviewed-source-arrow:{arrow_id}" if arrow else f"semantic-relation:{relation_id}", "evidence_refs": refs,
        }

    @staticmethod
    def _card_attestation(choice: Any, cards_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(choice, dict):
            raise ValueError("ScopeCard choices must be objects")
        allowed = {"scope_card_id", "structure_object_id", "result_line_id", "role"}
        unknown = set(choice) - allowed
        if unknown or set(choice) != allowed:
            raise ValueError("ScopeCard choices must select exactly card, structure, result line, and role")
        card_id, structure_id, line_id, role = (choice.get(key) for key in ("scope_card_id", "structure_object_id", "result_line_id", "role"))
        if not all(isinstance(value, str) and value for value in (card_id, structure_id, line_id)) or role != "PRODUCT_INSTANCE":
            raise ValueError("ScopeCard choice has invalid identifiers or role")
        card = cards_by_id.get(card_id)
        if not isinstance(card, dict) or card.get("mapping_status") != "INSTANCE_CONFIRMED":
            raise ValueError("ScopeCard choice must select an INSTANCE_CONFIRMED card")
        if card.get("structure_object_id") != structure_id or card.get("result_line_id") != line_id or not isinstance(card.get("figure_id"), str):
            raise ValueError("ScopeCard choice does not match the declared card binding")
        refs = _refs(card.get("evidence_refs"))
        if not refs:
            raise ValueError("ScopeCard choice has no source evidence")
        attestation_id = "curated-scope-card-v2-" + sha256_value({"card": card_id, "structure": structure_id, "line": line_id})[:24]
        return {
            "attestation_id": attestation_id, "scope_card_id": card_id, "figure_id": card["figure_id"],
            "structure_object_id": structure_id, "result_line_id": line_id,
            "role": "PRODUCT_INSTANCE", "evidence_refs": refs,
        }
