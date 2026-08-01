"""Build isolated V2 Scope semantics from explicit public evidence.

Text, table, and caption semantics establish the template transformation.
Physical arrows are retained as optional visual support or conflict evidence:
they do not decide a role or block an otherwise explicit semantic relation.
Printed labels remain audit observations and never establish identity.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_file, sha256_value
from chem_workflow.schemas.scope_instances_v2 import (
    CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA_NAME,
    SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
    SCOPE_SEMANTICS_V2_SCHEMA,
    SCOPE_SEMANTICS_V2_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


RESOLVER_VERSION = "scope-semantic-resolver-v2.3.0"


@dataclass(frozen=True)
class ScopeSemanticV2Settings:
    reaction_topology_path: Path
    chemical_semantics_path: Path
    template_role_resolution_path: Path
    physical_arrow_resolution_path: Path
    scope_cards_path: Path
    curated_scope_semantic_evidence_v2_path: Path | None = None
    scope_card_result_bindings_v2_path: Path | None = None


_STAGE_BY_SCHEMA = {
    "chem_workflow.reaction_topology": "topology_parser",
    "chem_workflow.chemical_semantics": "semantic_parser",
}


def _artifact(path: Path, schema_name: str) -> dict[str, Any]:
    """Load a declared envelope, or prove a legacy projection against it.

    Older upstream producers publish a bare JSON projection next to the
    checkpoint envelope.  That projection is only acceptable when it hashes
    exactly to the checkpoint payload; the v2 output itself is always an
    envelope and no v1 Scope instance artifact is admitted here.
    """

    raw = load_json(path)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must be a JSON object")
    envelope = raw
    if raw.get("schema_name") is None:
        stage = _STAGE_BY_SCHEMA.get(schema_name)
        if stage is None or path.parent.parent.name != "artifacts":
            raise ValueError(f"{path} is a bare or undeclared {schema_name} artifact")
        checkpoint = path.parent.parent.parent / "checkpoints" / f"{stage}.json"
        checkpoint_value = load_json(checkpoint) if checkpoint.is_file() else None
        envelope = checkpoint_value.get("artifact") if isinstance(checkpoint_value, dict) else None
        if not isinstance(envelope, dict):
            raise ValueError(f"{path} has no authoritative checkpoint envelope")
        payload = envelope.get("data")
        if not isinstance(payload, dict) or sha256_value(raw) != sha256_value(payload):
            raise ValueError(f"{path} does not equal the checkpoint payload")
    if not isinstance(envelope, dict) or envelope.get("schema_name") != schema_name:
        raise ValueError(f"{path} must be a {schema_name} artifact envelope")
    data = envelope.get("data")
    if not isinstance(data, dict) or envelope.get("payload") != data:
        raise ValueError(f"{path} has mismatched envelope payload")
    return data


def _refs(*sources: Any) -> list[str]:
    result: list[str] = []
    for source in sources:
        if isinstance(source, list):
            result.extend(value for value in source if isinstance(value, str) and value)
    return list(dict.fromkeys(result))


def _bbox(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    try:
        left, top, right, bottom = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    return [left, top, right, bottom] if right > left and bottom > top else None


def _contains(outer: list[float] | None, inner: list[float] | None) -> bool:
    return outer is not None and inner is not None and outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def _condition_layer(card_id: str, condition: dict[str, Any], relation: dict[str, Any], template_refs: list[str]) -> dict[str, Any]:
    condition_id = str(condition["condition_template_id"])
    condition_refs = _refs(condition.get("evidence_refs"))
    provenance = condition.get("provenance") if isinstance(condition.get("provenance"), list) else []
    condition_refs = _refs(condition_refs, [row.get("evidence_ref") for row in provenance if isinstance(row, dict)])
    condition_refs = condition_refs or _refs(relation.get("evidence_refs"), template_refs)
    confidences = condition.get("field_confidences") if isinstance(condition.get("field_confidences"), dict) else {}
    values = {
        "metal": condition.get("metal"), "catalysts": condition.get("catalysts"), "ligand": condition.get("ligand"),
        "solvents": condition.get("solvents"), "additives": condition.get("additives"), "gases": condition.get("gases"),
        "conditions": condition.get("conditions"),
    }


    fields: dict[str, Any] = {}
    for field, value in values.items():
        confidence = confidences.get(field) if isinstance(confidences.get(field), dict) else {}
        field_refs = _refs(confidence.get("evidence_refs"), condition_refs) or condition_refs
        present = value not in (None, [], {})
        fields[field] = {
            "value": value,
            "status": "INHERITED" if present else "NOT_APPLICABLE",
            "provenance_ids": field_refs,
            "source": f"chemical_semantics.condition_templates.{condition_id}.{field}",
            "reason": None if present else "NO_DECLARED_FIELD_VALUE",
        }
    condition_values = condition.get("conditions") if isinstance(condition.get("conditions"), dict) else {}
    ratio_value = condition_values.get("substrate_catalyst_ratio")
    ratio_confidence = confidences.get("conditions.substrate_catalyst_ratio") if isinstance(confidences.get("conditions.substrate_catalyst_ratio"), dict) else {}
    ratio_derivation = next(
        (
            row for row in condition.get("derived_condition_fields", [])
            if isinstance(row, dict) and row.get("field") == "substrate_catalyst_ratio"
            and row.get("derivation_status") == "DERIVED_FROM_EXPLICIT_STOICHIOMETRY"
        ),
        None,
    )
    ratio_refs = _refs(
        ratio_confidence.get("evidence_refs"),
        ratio_derivation.get("evidence_refs") if isinstance(ratio_derivation, dict) else [],
        condition_refs,
    ) or condition_refs
    ratio_source = (
        f"chemical_semantics.condition_templates.{condition_id}.derived_condition_fields.{ratio_derivation.get('derived_field_id')}"
        if isinstance(ratio_derivation, dict) and isinstance(ratio_derivation.get("derived_field_id"), str)
        else f"chemical_semantics.condition_templates.{condition_id}.conditions.substrate_catalyst_ratio"
    )
    fields["substrate_catalyst_ratio"] = {
        "value": ratio_value,
        "status": "INHERITED" if isinstance(ratio_value, (int, float)) and ratio_value > 0 else "NOT_APPLICABLE",
        "provenance_ids": ratio_refs,
        "source": ratio_source,
        "reason": None if isinstance(ratio_value, (int, float)) and ratio_value > 0 else "NO_UNIQUE_EXPLICIT_CATALYST_LOADING",
    }
    return {
        "layer_id": f"condition-layer:{card_id}:shared:{condition_id}",
        "layer_type": "SHARED_TEMPLATE",
        "fields": fields,
        "provenance_ids": condition_refs,
    }


def _visual_topology(valid_arrows: list[dict[str, Any]]) -> dict[str, Any]:
    """Describe arrow evidence without turning it into a semantic gate."""

    if len(valid_arrows) == 1:
        arrow = valid_arrows[0]
        return {
            "status": "SUPPORTS_SEMANTIC_RELATION",
            "evidence_refs": _refs(arrow.get("evidence_refs")),
            "reason": None,
        }
    if not valid_arrows:
        return {
            "status": "NOT_AVAILABLE",
            "evidence_refs": [],
            "reason": "NO_UNIQUE_PHYSICAL_ARROW_DIRECTION",
        }
    return {
        "status": "NOT_AVAILABLE",
        "evidence_refs": _refs(*[row.get("evidence_refs") for row in valid_arrows]),
        "reason": "MULTIPLE_PHYSICAL_ARROW_CANDIDATES",
    }


class ScopeSemanticResolverV2(BaseModule):
    stage_id = "scope_semantic_resolver_v2"
    schema_name = SCOPE_SEMANTICS_V2_SCHEMA_NAME
    output_schema = SCOPE_SEMANTICS_V2_SCHEMA
    public_artifact_filename = "scope_semantics_v2_payload.json"
    public_envelope_filename = "scope_semantics_v2.json"

    def __init__(self, settings: ScopeSemanticV2Settings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "shared_templates": [], "memberships": [], "condition_layers": [], "unresolved_objects": [],
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "reaction_topology": self.settings.reaction_topology_path.resolve(),
            "chemical_semantics": self.settings.chemical_semantics_path.resolve(),
            "template_role_resolution": self.settings.template_role_resolution_path.resolve(),
            "physical_arrow_resolution": self.settings.physical_arrow_resolution_path.resolve(),
            "scope_cards": self.settings.scope_cards_path.resolve(),
        }
        if self.settings.curated_scope_semantic_evidence_v2_path is not None:
            paths["curated_scope_semantic_evidence_v2"] = self.settings.curated_scope_semantic_evidence_v2_path.resolve()
        if self.settings.scope_card_result_bindings_v2_path is not None:
            paths["scope_card_result_bindings_v2"] = self.settings.scope_card_result_bindings_v2_path.resolve()
        topology = _artifact(paths["reaction_topology"], "chem_workflow.reaction_topology")
        semantics = _artifact(paths["chemical_semantics"], "chem_workflow.chemical_semantics")
        role_resolution = _artifact(paths["template_role_resolution"], "chem_workflow.template_role_resolution")
        arrows = _artifact(paths["physical_arrow_resolution"], "chem_workflow.physical_arrow_resolution")
        cards = _artifact(paths["scope_cards"], "chem_workflow.scope_cards")
        curated = (
            _artifact(paths["curated_scope_semantic_evidence_v2"], CURATED_SCOPE_SEMANTIC_EVIDENCE_V2_SCHEMA_NAME)
            if "curated_scope_semantic_evidence_v2" in paths else None
        )
        result_bindings = (
            _artifact(paths["scope_card_result_bindings_v2"], SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME)
            if "scope_card_result_bindings_v2" in paths else None
        )
        source_data = [topology, semantics, role_resolution, arrows, cards]
        if curated is not None:
            source_data.append(curated)
        if result_bindings is not None:
            source_data.append(result_bindings)
        document_ids = {item.get("document_id") for item in source_data}
        if len(document_ids) != 1 or None in document_ids:
            raise ValueError("v2 Scope semantic inputs must share exactly one document_id")
        document_id = next(iter(document_ids))

        reaction_ids = {
            str(row.get("reaction_id")) for row in topology.get("figure_reactions", [])
            if isinstance(row, dict) and isinstance(row.get("reaction_id"), str)
        }
        # ScopeCards refer to immutable segmentation IDs, while topology may
        # refer to its own structure-object IDs.  Reconcile only an already
        # declared one-to-one layout/topology alignment; proximity never
        # creates an alias.
        topology_alias_candidates: dict[str, list[str]] = defaultdict(list)
        for row in topology.get("structure_objects", []):
            if isinstance(row, dict) and isinstance(row.get("structure_object_id"), str):
                topology_alias_candidates[row["structure_object_id"]].append(row["structure_object_id"])
        for row in role_resolution.get("templates", []):
            if not isinstance(row, dict):
                continue
            for alignment in row.get("layout_topology_alignment", []):
                if not isinstance(alignment, dict) or alignment.get("alignment_status") not in {"OBJECT_ID_EXACT", "BBOX_ONE_TO_ONE"}:
                    continue
                layout_id, topology_id = alignment.get("layout_structure_object_id"), alignment.get("topology_structure_object_id")
                if isinstance(layout_id, str) and layout_id and isinstance(topology_id, str) and topology_id:
                    topology_alias_candidates[layout_id].append(topology_id)
        topology_aliases = {
            identifier: set(values)
            for identifier, values in topology_alias_candidates.items()
            if len(set(values)) == 1
        }
        semantic_by_id = {
            str(row.get("scope_relation_template_id")): row
            for row in semantics.get("scope_relation_templates", [])
            if isinstance(row, dict) and row.get("status") == "SCOPE_RELATION_TEMPLATE_CONFIRMED"
            and isinstance(row.get("scope_relation_template_id"), str)
        }
        conditions_by_id = {
            str(row.get("condition_template_id")): row
            for row in semantics.get("condition_templates", [])
            if isinstance(row, dict) and row.get("status") == "CONDITION_TEMPLATE_CONFIRMED"
            and isinstance(row.get("condition_template_id"), str)
        }
        arrows_by_template: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in arrows.get("arrows", []):
            if not isinstance(row, dict) or row.get("arrow_status") != "PHYSICAL_ARROW_DIRECTION_CONFIRMED":
                continue
            if not isinstance(row.get("template_id"), str) or not isinstance(row.get("direction"), str) or row["direction"] == "UNKNOWN":
                continue
            arrows_by_template[row["template_id"]].append(row)

        templates: list[dict[str, Any]] = []
        relation_by_template: dict[str, dict[str, Any]] = {}
        product_topology_ids_by_template: dict[str, set[str]] = {}
        template_regions_by_template: dict[str, list[list[float]]] = {}
        unresolved: list[dict[str, Any]] = []
        for row in role_resolution.get("templates", []):
            if not isinstance(row, dict) or not isinstance(row.get("template_id"), str):
                continue
            template_id, figure_id, reaction_id = row["template_id"], row.get("figure_id"), row.get("topology_reaction_id")
            semantic_ids = list(dict.fromkeys(item for item in row.get("semantic_scope_template_ids", []) if isinstance(item, str)))
            matched = [semantic_by_id[item] for item in semantic_ids if item in semantic_by_id]
            physical = arrows_by_template.get(template_id, [])
            valid_arrow = [item for item in physical if reaction_id in item.get("template_reaction_ids", []) and item.get("figure_id") == figure_id]
            # The template-role sidecar supplies a caption-linked semantic
            # relation.  Its arrow/label status is diagnostic only: a curved,
            # missing, or OCR-obscured arrow must not discard that relation.
            if (
                not isinstance(figure_id, str) or reaction_id not in reaction_ids
                or len(semantic_ids) != 1 or len(matched) != 1
            ):
                reason = (
                    "EXPLICIT_TEMPLATE_SEMANTIC_RELATION_REQUIRED"
                    if len(semantic_ids) != 1 or len(matched) != 1
                    else "DECLARED_TEMPLATE_FIGURE_OR_REACTION_REQUIRED"
                )
                unresolved.append({"template_id": template_id, "figure_id": figure_id, "status": "TEMPLATE_MEMBERSHIP_UNRESOLVED", "reason": reason})
                continue
            relation = matched[0]
            visual_topology = _visual_topology(valid_arrow)
            refs = _refs(row.get("evidence_refs"), relation.get("evidence_refs"), visual_topology.get("evidence_refs"))
            if not refs:
                unresolved.append({"template_id": template_id, "figure_id": figure_id, "status": "TEMPLATE_MEMBERSHIP_UNRESOLVED", "reason": "TEMPLATE_PROVENANCE_REQUIRED"})
                continue
            is_visual_support = visual_topology["status"] == "SUPPORTS_SEMANTIC_RELATION"
            templates.append({
                "template_id": template_id, "figure_id": figure_id,
                "direction_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED" if is_visual_support else "TEXT_TEMPLATE_DIRECTION_CONFIRMED",
                "direction_source": (
                    f"physical-arrow:{valid_arrow[0].get('physical_arrow_id') or valid_arrow[0].get('arrow_id')}"
                    if is_visual_support else f"semantic-relation:{relation['scope_relation_template_id']}"
                ),
                "visual_topology": visual_topology,
                "evidence_refs": refs,
            })
            relation_by_template[template_id] = relation
            product_topology_ids_by_template[template_id] = {
                object_id for object_id in valid_arrow[0].get("product_side_object_ids", [])
                if isinstance(object_id, str) and object_id
            } if is_visual_support else set()
            template_regions_by_template[template_id] = [
                bbox for bbox in (_bbox(value) for value in row.get("template_region", [])) if bbox is not None
            ]

        # A reviewed attestation is a constrained selection of existing
        # candidates.  It is intentionally separate from the automatic
        # topology sidecar: the selection may recover a visible physical
        # arrow that the detector reduced to shaft-only, but it cannot create
        # a direction, relation, condition, card, structure, or release.
        curated_cards: dict[str, dict[str, Any]] = {}
        if curated is not None:
            for card in curated.get("scope_card_attestations", []):
                if isinstance(card, dict) and isinstance(card.get("scope_card_id"), str):
                    curated_cards[card["scope_card_id"]] = card
            for attestation in curated.get("template_attestations", []):
                if not isinstance(attestation, dict):
                    continue
                template_id = attestation.get("template_id")
                relation_id = attestation.get("scope_relation_template_id")
                figure_id = attestation.get("figure_id")
                reaction_id = attestation.get("topology_reaction_id")
                condition_ids = attestation.get("condition_template_ids")
                valid_relation = semantic_by_id.get(str(relation_id))
                declared_conditions = (
                    list(dict.fromkeys(value for value in valid_relation.get("applicable_conditions", []) if isinstance(value, str)))
                    if isinstance(valid_relation, dict) else []
                )
                direction_status = attestation.get("direction_status")
                direction_source = attestation.get("direction_source")
                direction_is_valid = (
                    direction_status == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
                    and isinstance(direction_source, str) and bool(direction_source)
                ) or (
                    direction_status == "TEXT_TEMPLATE_DIRECTION_CONFIRMED"
                    and direction_source == f"semantic-relation:{relation_id}"
                )
                selection_is_valid = (
                    isinstance(template_id, str) and template_id
                    and isinstance(figure_id, str) and figure_id
                    and isinstance(reaction_id, str) and reaction_id in reaction_ids
                    and isinstance(valid_relation, dict)
                    and isinstance(condition_ids, list) and condition_ids == declared_conditions
                    and bool(condition_ids) and all(item in conditions_by_id for item in condition_ids)
                    and direction_is_valid
                    and bool(_refs(attestation.get("evidence_refs")))
                )
                if not selection_is_valid:
                    unresolved.append({"template_id": template_id, "figure_id": figure_id, "status": "TEMPLATE_MEMBERSHIP_UNRESOLVED", "reason": "CURATED_SCOPE_SEMANTIC_EVIDENCE_INVALID"})
                    continue
                templates = [row for row in templates if row["template_id"] != template_id]
                unresolved = [row for row in unresolved if row.get("template_id") != template_id]
                templates.append({
                    "template_id": template_id, "figure_id": figure_id,
                    "direction_status": direction_status,
                    "direction_source": direction_source,
                    "visual_topology": {
                        "status": "SUPPORTS_SEMANTIC_RELATION" if direction_status == "PHYSICAL_ARROW_DIRECTION_CONFIRMED" else "NOT_AVAILABLE",
                        "evidence_refs": _refs(attestation.get("evidence_refs")),
                        "reason": None if direction_status == "PHYSICAL_ARROW_DIRECTION_CONFIRMED" else "REVIEWED_SEMANTIC_RELATION_WITHOUT_UNIQUE_PHYSICAL_ARROW",
                    },
                    "evidence_refs": _refs(attestation.get("evidence_refs")),
                })
                relation_by_template[template_id] = valid_relation
                # A reviewed template selection may recover a source arrow,
                # but it does not manufacture product-side geometry.  Only a
                # separately reviewed ScopeCard candidate may support a
                # membership when that geometry is absent.
                product_topology_ids_by_template.setdefault(template_id, set())
                template_regions_by_template.setdefault(template_id, [])

        templates_by_figure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in templates:
            templates_by_figure[row["figure_id"]].append(row)
        # A v2 result-line binding is a constrained proof over the declared
        # ScopeCard geometry.  It may substitute only for the legacy
        # ``INSTANCE_CONFIRMED`` mapping flag; labels remain optional and no
        # other ScopeCard field is amended here.
        result_bindings_by_card: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if result_bindings is not None:
            for row in result_bindings.get("bindings", []):
                if isinstance(row, dict) and row.get("status") == "RESULT_LINE_BOUND" and isinstance(row.get("scope_card_id"), str):
                    result_bindings_by_card[row["scope_card_id"]].append(row)
        memberships: list[dict[str, Any]] = []
        layers: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        for card in cards.get("cards", []):
            if not isinstance(card, dict):
                continue
            card_id, figure_id = card.get("scope_card_id"), card.get("figure_id")
            structure_id, line_id = card.get("structure_object_id"), card.get("result_line_id")
            candidates = templates_by_figure.get(figure_id, []) if isinstance(figure_id, str) else []
            candidate_bindings = result_bindings_by_card.get(card_id, []) if isinstance(card_id, str) else []
            explicit_binding = candidate_bindings[0] if len(candidate_bindings) == 1 else None
            explicit_binding_matches = (
                isinstance(explicit_binding, dict)
                and explicit_binding.get("figure_id") == figure_id
                and explicit_binding.get("structure_object_id") == structure_id
                and explicit_binding.get("result_line_id") == line_id
                and bool(_refs(explicit_binding.get("evidence_refs")))
            )
            curated_card = curated_cards.get(card_id) if isinstance(card_id, str) else None
            curated_card_matches = (
                isinstance(curated_card, dict)
                and curated_card.get("figure_id") == figure_id
                and curated_card.get("structure_object_id") == structure_id
                and curated_card.get("result_line_id") == line_id
                and curated_card.get("role") == "PRODUCT_INSTANCE"
            )
            refs = _refs(
                card.get("evidence_refs"),
                explicit_binding.get("evidence_refs") if explicit_binding_matches else None,
                curated_card.get("evidence_refs") if isinstance(curated_card, dict) else None,
            )
            declared_topology_ids = topology_aliases.get(structure_id, set()) if isinstance(structure_id, str) else set()
            product_side_support = [
                template for template in candidates
                if declared_topology_ids and declared_topology_ids & product_topology_ids_by_template.get(template["template_id"], set())
            ]
            card_structure_region = _bbox(card.get("structure_region"))
            template_region_support = [
                template for template in candidates
                if any(_contains(region, card_structure_region) for region in template_regions_by_template.get(template["template_id"], []))
            ]
            # A unique semantic template linked to this figure assigns the
            # ScopeCard's already-bound local structure/result line to the
            # product role.  Visual product-side/region geometry may support
            # that assertion, but it must never choose one semantic template
            # over another or block a caption/text/table-derived relation.
            selected_candidates = candidates
            if (
                (card.get("mapping_status") != "INSTANCE_CONFIRMED" and not explicit_binding_matches)
                or not all(isinstance(value, str) and value for value in (card_id, figure_id, structure_id, line_id))
                or len(selected_candidates) != 1 or not refs or (curated_card is not None and not curated_card_matches)
            ):
                reason = (
                    "UNIQUE_SEMANTIC_TEMPLATE_FOR_SCOPE_FIGURE_REQUIRED"
                    if len(selected_candidates) != 1
                    else "EXPLICIT_SCOPE_CARD_RESULT_LINE_AND_SEMANTIC_TEMPLATE_REQUIRED"
                )
                unresolved.append({"scope_card_id": card_id, "structure_object_id": structure_id, "status": "TEMPLATE_MEMBERSHIP_UNRESOLVED", "reason": reason})
                continue
            template = selected_candidates[0]
            relation = relation_by_template[template["template_id"]]
            all_refs = _refs(refs, template["evidence_refs"], relation.get("evidence_refs"))
            visual_basis = (
                "VISUAL_TOPOLOGY_PRODUCT_SIDE_SUPPORT"
                if template in product_side_support
                else "VISUAL_TEMPLATE_REGION_SUPPORT"
                if template in template_region_support
                else "VISUAL_TOPOLOGY_NOT_REQUIRED"
            )
            membership_id = "scope-membership-v2-" + sha256_value({"card": card_id, "template": template["template_id"], "structure": structure_id, "result_line": line_id})[:24]
            memberships.append({
                "membership_id": membership_id, "template_id": template["template_id"], "scope_card_id": card_id,
                "figure_id": figure_id, "structure_object_id": structure_id, "role": "PRODUCT_INSTANCE",
                "status": "TEMPLATE_MEMBERSHIP_CONFIRMED",
                "result_line_binding": {"scope_card_id": card_id, "result_line_id": line_id, "status": "RESULT_LINE_BOUND", "evidence_refs": refs},
                "membership_evidence": {"source_relation_id": relation["scope_relation_template_id"], "scope_card_evidence_refs": refs, "template_evidence_refs": template["evidence_refs"], "binding_basis": [*( ["SCOPE_CARD_RESULT_BINDING_V2"] if explicit_binding_matches else ["CURRENT_SCOPE_CARD_RESULT_LINE"]), "SEMANTIC_SCOPE_TEMPLATE_UNIQUE", "SEMANTIC_PRODUCT_ROLE_FROM_SCOPE_RELATION", *( ["CURATED_SCOPE_CARD_CANDIDATE_SELECTION"] if curated_card_matches else []), visual_basis, "LABEL_OPTIONAL"]},
                "evidence_refs": all_refs,
                "label": card.get("compound_label") if isinstance(card.get("compound_label"), str) else None,
                "footnotes": [value for value in card.get("footnotes", []) if isinstance(value, str)],
            })
            condition_ids = list(dict.fromkeys(item for item in relation.get("applicable_conditions", []) if isinstance(item, str)))
            applicable = [conditions_by_id[item] for item in condition_ids if item in conditions_by_id]
            if not condition_ids or len(applicable) != len(condition_ids):
                unresolved.append({"scope_card_id": card_id, "template_id": template["template_id"], "status": "CONDITION_TEMPLATE_PARTIAL", "reason": "DECLARED_CONDITION_TEMPLATE_EVIDENCE_REQUIRED"})
            for condition in applicable:
                layers.append(_condition_layer(card_id, condition, relation, template["evidence_refs"]))
            provenance.append({
                "evidence_id": f"scope-semantic-v2-{sha256_value(membership_id)[:16]}", "producer": self.stage_id,
                "source_type": "SEMANTIC_SCOPE_CARD_TEMPLATE_WITH_OPTIONAL_VISUAL_TOPOLOGY",
                "source_ref": "|".join(str(path) for path in paths.values()), "source_hash": sha256_value({"membership": membership_id, "template": template["template_id"]}),
                "page": None, "bbox": None, "field_paths": ["data.shared_templates", "data.memberships", "data.condition_layers"],
                "notes": "Caption/text/table scope semantics established the product role. Visual topology and OCR labels were retained only as support, conflict, or audit evidence; no suffix sequence created a participant.",
            })

        data = {
            "document_id": document_id, "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "shared_templates": sorted(templates, key=lambda row: row["template_id"]),
            "memberships": sorted(memberships, key=lambda row: row["membership_id"]),
            "condition_layers": sorted(layers, key=lambda row: row["layer_id"]),
            "unresolved_objects": unresolved,
            "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
        }
        status = ModuleStatus.SUCCESS if memberships and not unresolved else ModuleStatus.REVIEW_REQUIRED if templates or unresolved else ModuleStatus.NO_DATA
        return ModuleExecution(
            status=status, data=data, provenance=provenance,
            metrics={
                "template_count": len(templates), "membership_count": len(memberships),
                "condition_layer_count": len(layers), "unresolved_count": len(unresolved), "false_release_count": 0,
                "source_sha256": {name: sha256_file(path) for name, path in paths.items()},
            },
        )
