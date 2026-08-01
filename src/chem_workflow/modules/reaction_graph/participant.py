"""Strict topology + mapping + validation participant binding."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ParticipantBindingResult:
    participants: list[dict[str, Any]]
    placeholder_specs: list[dict[str, Any]]
    statuses: list[str]
    evidence_refs: list[str]


def _unique(values: list[object]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if isinstance(item, str) and item))


def _reaction_has_mcs_ambiguity(reaction: dict[str, Any]) -> bool:
    if isinstance(reaction.get("provenance"), dict) and reaction["provenance"].get("mcs_mapping_ambiguous") is True:
        return True
    return any(isinstance(item, dict) and item.get("code") == "MCS_MAPPING_AMBIGUOUS" for item in reaction.get("validation_messages", []))


def bind_reaction_participants(
    *,
    validated_reaction: dict[str, Any],
    topology: dict[str, Any] | None,
    mappings_by_object: dict[str, list[dict[str, Any]]],
    formal_records_by_structure_id: dict[str, dict[str, Any]],
    node_by_structure_id: dict[str, str],
    semantic_scene: dict[str, Any] | None = None,
) -> ParticipantBindingResult:
    """Require a unique compatible visual-label-to-validated-structure path.

    A ``semantic_scene`` is the template-free entrance.  Its text event has
    already established reactant/product roles, while the visual binding only
    resolves the displayed structure bearing each label.  Physical topology is
    therefore not required for this branch.
    """
    participants: list[dict[str, Any]] = []
    placeholders: list[dict[str, Any]] = []
    statuses: list[str] = []
    evidence: list[str] = _unique(list(validated_reaction.get("evidence_refs", [])))
    if semantic_scene is not None:
        return _bind_semantic_scene_participants(
            validated_reaction=validated_reaction,
            semantic_scene=semantic_scene,
            formal_records_by_structure_id=formal_records_by_structure_id,
            node_by_structure_id=node_by_structure_id,
            evidence=evidence,
        )
    if topology is None or topology.get("status") != "TOPOLOGY_CONFIRMED":
        fallback = [
            {
                "structure_id": str(structure_id),
                "segment_id": formal_records_by_structure_id.get(str(structure_id), {}).get("segment_id"),
                "compound_label": formal_records_by_structure_id.get(str(structure_id), {}).get("compound_label"),
                "role": role,
                "reason": "REACTION_TOPOLOGY_NOT_CONFIRMED",
                "evidence_refs": evidence,
            }
            for role, key in (("REACTANT", "reactant_structure_ids"), ("PRODUCT", "product_structure_ids"))
            for structure_id in validated_reaction.get(key, [])
            if isinstance(structure_id, str)
        ]
        return ParticipantBindingResult([], fallback, ["PARTICIPANT_BINDING_AMBIGUOUS"], evidence)
    if _reaction_has_mcs_ambiguity(validated_reaction):
        statuses.append("PARTICIPANT_BINDING_AMBIGUOUS")
    for expected_role, object_key, structure_key in (
        ("REACTANT", "reactant_object_ids", "reactant_structure_ids"),
        ("PRODUCT", "product_object_ids", "product_structure_ids"),
    ):
        expected_structures = {str(item) for item in validated_reaction.get(structure_key, []) if isinstance(item, str)}
        bound_structures: set[str] = set()
        for object_id in topology.get(object_key, []):
            rows = mappings_by_object.get(str(object_id), [])
            if len(rows) != 1:
                statuses.append("PARTICIPANT_BINDING_AMBIGUOUS")
                placeholders.append({"structure_id": f"object:{object_id}", "segment_id": None, "compound_label": None, "role": expected_role, "reason": "TOPOLOGY_OBJECT_MAPPING_NOT_UNIQUE", "evidence_refs": evidence})
                continue
            mapping = rows[0]
            evidence.extend(mapping.get("mapping_evidence", []))
            if mapping.get("status") != "MULTIMODAL_CONFIRMED" or mapping.get("reaction_role") != expected_role:
                statuses.append("PARTICIPANT_ROLE_CONFLICT" if mapping.get("reaction_role") not in {expected_role, None} else "PARTICIPANT_BINDING_AMBIGUOUS")
                placeholders.append({"structure_id": f"object:{object_id}", "segment_id": None, "compound_label": mapping.get("compound_label"), "role": expected_role, "reason": "MULTIMODAL_MAPPING_NOT_CONFIRMED_OR_ROLE_CONFLICT", "evidence_refs": _unique([*evidence, *mapping.get("mapping_evidence", [])])})
                continue
            label = mapping.get("compound_label")
            matches = [
                structure_id
                for structure_id in expected_structures
                if structure_id in formal_records_by_structure_id
                and formal_records_by_structure_id[structure_id].get("compound_label") == label
            ]
            if len(matches) != 1:
                statuses.append("PARTICIPANT_BINDING_AMBIGUOUS" if matches else "PARTICIPANT_MISSING")
                placeholders.append({"structure_id": matches[0] if len(matches) == 1 else f"object:{object_id}", "segment_id": formal_records_by_structure_id[matches[0]].get("segment_id") if len(matches) == 1 else None, "compound_label": label if isinstance(label, str) else None, "role": expected_role, "reason": "VALIDATED_STRUCTURE_LABEL_BINDING_NOT_UNIQUE", "evidence_refs": _unique([*evidence, *mapping.get("mapping_evidence", [])])})
                continue
            structure_id = matches[0]
            node_id = node_by_structure_id.get(structure_id)
            if node_id is None:
                statuses.append("PARTICIPANT_MISSING")
                placeholders.append({"structure_id": structure_id, "segment_id": formal_records_by_structure_id[structure_id].get("segment_id"), "compound_label": label, "role": expected_role, "reason": "FORMAL_COMPOUND_NODE_NOT_RELEASED", "evidence_refs": _unique([*evidence, *mapping.get("mapping_evidence", [])])})
                continue
            bound_structures.add(structure_id)
            participants.append({"node_id": node_id, "role": expected_role, "coefficient": None, "mapping_source": "reaction_topology+multimodal_mapping+validated_reactions", "evidence_refs": _unique([*evidence, *mapping.get("mapping_evidence", [])]), "binding_status": "PARTICIPANT_BINDING_CONFIRMED"})
        unbound = expected_structures - bound_structures
        for structure_id in sorted(unbound):
            statuses.append("PARTICIPANT_MISSING")
            record = formal_records_by_structure_id.get(structure_id, {})
            placeholders.append({"structure_id": structure_id, "segment_id": record.get("segment_id"), "compound_label": record.get("compound_label"), "role": expected_role, "reason": "VALIDATED_REACTION_STRUCTURE_NOT_BOUND_TO_UNIQUE_TOPOLOGY_OBJECT", "evidence_refs": evidence})
    if not statuses:
        statuses.append("PARTICIPANT_BINDING_CONFIRMED")
    return ParticipantBindingResult(participants, placeholders, sorted(set(statuses)), _unique(evidence))


def _bind_semantic_scene_participants(
    *,
    validated_reaction: dict[str, Any],
    semantic_scene: dict[str, Any],
    formal_records_by_structure_id: dict[str, dict[str, Any]],
    node_by_structure_id: dict[str, str],
    evidence: list[str],
) -> ParticipantBindingResult:
    """Bind direct semantic-scene roles without an arrow/topology gate."""

    participants: list[dict[str, Any]] = []
    placeholders: list[dict[str, Any]] = []
    statuses: list[str] = []
    role_evidence = semantic_scene.get("semantic_role_evidence")
    if not isinstance(role_evidence, dict) or role_evidence.get("status") != "TEXT_REACTION_ROLE_CONFIRMED":
        return ParticipantBindingResult(
            [],
            [
                {
                    "structure_id": str(structure_id),
                    "segment_id": formal_records_by_structure_id.get(str(structure_id), {}).get("segment_id"),
                    "compound_label": formal_records_by_structure_id.get(str(structure_id), {}).get("compound_label"),
                    "role": role,
                    "reason": "TEXT_SEMANTIC_ROLE_EVIDENCE_UNRESOLVED",
                    "evidence_refs": evidence,
                }
                for role, key in (("REACTANT", "reactant_structure_ids"), ("PRODUCT", "product_structure_ids"))
                for structure_id in validated_reaction.get(key, [])
                if isinstance(structure_id, str)
            ],
            ["PARTICIPANT_BINDING_AMBIGUOUS"],
            evidence,
        )
    scene_provenance = semantic_scene.get("provenance_ids") if isinstance(semantic_scene.get("provenance_ids"), list) else []
    role_refs = role_evidence.get("evidence_refs") if isinstance(role_evidence.get("evidence_refs"), list) else []
    evidence = _unique([*evidence, *scene_provenance, *role_refs])
    for expected_role, structure_key, binding_key in (
        ("REACTANT", "reactant_structure_ids", "reactant_bindings"),
        ("PRODUCT", "product_structure_ids", "product_bindings"),
    ):
        expected_structures = {
            str(structure_id)
            for structure_id in validated_reaction.get(structure_key, [])
            if isinstance(structure_id, str)
        }
        bindings = semantic_scene.get(binding_key)
        if not isinstance(bindings, list) or not bindings:
            statuses.append("PARTICIPANT_MISSING")
            for structure_id in sorted(expected_structures):
                record = formal_records_by_structure_id.get(structure_id, {})
                placeholders.append({
                    "structure_id": structure_id,
                    "segment_id": record.get("segment_id"),
                    "compound_label": record.get("compound_label"),
                    "role": expected_role,
                    "reason": "SEMANTIC_SCENE_ROLE_HAS_NO_VISUAL_BINDING",
                    "evidence_refs": evidence,
                })
            continue
        seen_object_ids: set[str] = set()
        bound_structures: set[str] = set()
        for binding in bindings:
            if not isinstance(binding, dict):
                statuses.append("PARTICIPANT_BINDING_AMBIGUOUS")
                continue
            object_id = binding.get("figure_object_id")
            label = binding.get("compound_label")
            binding_evidence = _unique([*evidence, *binding.get("mapping_evidence", [])])
            if (
                not isinstance(object_id, str)
                or object_id in seen_object_ids
                or binding.get("status") != "MULTIMODAL_CONFIRMED"
                or binding.get("reaction_role") != expected_role
                or not isinstance(label, str)
                or not label
            ):
                statuses.append("PARTICIPANT_ROLE_CONFLICT")
                placeholders.append({
                    "structure_id": f"object:{object_id}" if isinstance(object_id, str) else "object:unavailable",
                    "segment_id": None,
                    "compound_label": label if isinstance(label, str) else None,
                    "role": expected_role,
                    "reason": "SEMANTIC_SCENE_VISUAL_BINDING_NOT_UNIQUE_OR_ROLE_CONFLICT",
                    "evidence_refs": binding_evidence,
                })
                continue
            seen_object_ids.add(object_id)
            matches = [
                structure_id
                for structure_id in expected_structures
                if structure_id in formal_records_by_structure_id
                and formal_records_by_structure_id[structure_id].get("compound_label") == label
            ]
            if len(matches) != 1:
                statuses.append("PARTICIPANT_BINDING_AMBIGUOUS" if matches else "PARTICIPANT_MISSING")
                placeholders.append({
                    "structure_id": matches[0] if len(matches) == 1 else f"object:{object_id}",
                    "segment_id": formal_records_by_structure_id[matches[0]].get("segment_id") if len(matches) == 1 else None,
                    "compound_label": label,
                    "role": expected_role,
                    "reason": "SEMANTIC_SCENE_VALIDATED_STRUCTURE_LABEL_BINDING_NOT_UNIQUE",
                    "evidence_refs": binding_evidence,
                })
                continue
            structure_id = matches[0]
            node_id = node_by_structure_id.get(structure_id)
            if node_id is None:
                statuses.append("PARTICIPANT_MISSING")
                placeholders.append({
                    "structure_id": structure_id,
                    "segment_id": formal_records_by_structure_id[structure_id].get("segment_id"),
                    "compound_label": label,
                    "role": expected_role,
                    "reason": "SEMANTIC_SCENE_FORMAL_COMPOUND_NODE_NOT_RELEASED",
                    "evidence_refs": binding_evidence,
                })
                continue
            bound_structures.add(structure_id)
            participants.append({
                "node_id": node_id,
                "role": expected_role,
                "coefficient": None,
                "mapping_source": "text_semantic_scene+visual_label_mapping+validated_reactions",
                "evidence_refs": binding_evidence,
                "binding_status": "PARTICIPANT_BINDING_CONFIRMED",
            })
        for structure_id in sorted(expected_structures - bound_structures):
            statuses.append("PARTICIPANT_MISSING")
            record = formal_records_by_structure_id.get(structure_id, {})
            placeholders.append({
                "structure_id": structure_id,
                "segment_id": record.get("segment_id"),
                "compound_label": record.get("compound_label"),
                "role": expected_role,
                "reason": "VALIDATED_REACTION_STRUCTURE_NOT_BOUND_TO_SEMANTIC_SCENE",
                "evidence_refs": evidence,
            })
    if not statuses:
        statuses.append("PARTICIPANT_BINDING_CONFIRMED")
    return ParticipantBindingResult(participants, placeholders, sorted(set(statuses)), _unique(evidence))


class ParticipantBinder:
    """Replaceable participant-binder interface with no chemistry fallback."""

    def bind(self, **kwargs: Any) -> ParticipantBindingResult:
        return bind_reaction_participants(**kwargs)
