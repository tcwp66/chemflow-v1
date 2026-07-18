from __future__ import annotations

from chem_workflow.modules.reaction_graph.conditions import build_condition_bundle
from chem_workflow.modules.reaction_graph.identity import build_compound_identity_registry
from chem_workflow.modules.reaction_graph.participant import bind_reaction_participants
from chem_workflow.modules.reaction_graph.routes import build_routes


def _record(structure_id: str, label: str, isomeric: str, connectivity: str, *, inchikey: str | None = None) -> dict:
    return {
        "structure_id": structure_id, "segment_id": f"segment-{structure_id}", "compound_label": label,
        "canonical_smiles_isomeric": isomeric, "canonical_smiles_connectivity": connectivity,
        "inchikey": inchikey, "molecular_formula": "C2H6", "formal_charge": 0,
        "component_type": "SINGLE_COMPONENT", "connectivity_status": "CONNECTIVITY_VALID",
        "stereo_status": "STEREO_NOT_APPLICABLE", "visual_review_status": "VISUAL_REVIEW_PASS",
        "symbol_status": "NOT_APPLICABLE", "evidence_refs": [f"evidence-{structure_id}"],
    }


def test_identity_merges_exact_structure_with_different_labels_but_never_label_only() -> None:
    merged = build_compound_identity_registry([_record("a", "2a", "CC", "CC"), _record("b", "7z", "CC", "CC")])
    assert len(merged.compound_nodes) == 1
    assert merged.merge_count == 1
    conflict = build_compound_identity_registry([_record("a", "2a", "CC", "CC"), _record("b", "2a", "CCC", "CCC")])
    assert len(conflict.compound_nodes) == 2
    assert any(item["reason"] == "SAME_COMPOUND_LABEL_DIFFERENT_FORMAL_IDENTITY" for item in conflict.conflicts)


def test_identity_marks_same_connectivity_different_stereo_as_review_not_merge() -> None:
    result = build_compound_identity_registry(
        [
            _record("left", "L", "F[C@H](Cl)Br", "FC(Cl)Br"),
            _record("right", "R", "F[C@@H](Cl)Br", "FC(Cl)Br"),
        ]
    )
    assert len(result.compound_nodes) == 2
    assert result.relations[0]["relation_type"] == "POSSIBLE_SAME_CONNECTIVITY"


def test_condition_inheritance_is_explicit_and_explicit_conflict_is_preserved() -> None:
    inherited = {
        "event_id": "standard", "conditions": {"temperature_c": 80, "pressure_atm": None, "time_h": None, "yield_percent": None, "ee_percent": None, "dr": None, "inherited_from": "standard-definition"},
        "field_confidences": {"temperature_c": {"status": "INHERITED_STANDARD_CONDITION", "confidence": 0.9, "evidence_refs": ["standard-evidence"]}}, "evidence_refs": ["event-evidence"],
    }
    conditions, _, _ = build_condition_bundle(inherited, None)
    assert conditions["temperature_c"]["source_type"] == "INHERITED"
    explicit = {**inherited, "inherited_conditions": {"temperature_c": 70}}
    conditions, _, _ = build_condition_bundle(explicit, None)
    assert conditions["conflicts"][0]["resolution"] == "EXPLICIT_PRECEDENCE_RECORDED"


def test_participant_binder_rejects_role_conflict_and_mcs_ambiguity() -> None:
    reaction = {"reaction_id": "R", "reactant_structure_ids": ["a"], "product_structure_ids": ["b"], "validation_messages": [{"code": "MCS_MAPPING_AMBIGUOUS"}], "evidence_refs": ["reaction-evidence"]}
    topology = {"status": "TOPOLOGY_CONFIRMED", "reactant_object_ids": ["oa"], "product_object_ids": ["ob"]}
    mappings = {
        "oa": [{"compound_label": "A", "reaction_role": "PRODUCT", "status": "MULTIMODAL_CONFIRMED", "mapping_evidence": ["map-a"]}],
        "ob": [{"compound_label": "B", "reaction_role": "PRODUCT", "status": "MULTIMODAL_CONFIRMED", "mapping_evidence": ["map-b"]}],
    }
    records = {"a": _record("a", "A", "CC", "CC"), "b": _record("b", "B", "CCC", "CCC")}
    result = bind_reaction_participants(validated_reaction=reaction, topology=topology, mappings_by_object=mappings, formal_records_by_structure_id=records, node_by_structure_id={"a": "compound:a", "b": "compound:b"})
    assert "PARTICIPANT_ROLE_CONFLICT" in result.statuses
    assert "PARTICIPANT_BINDING_AMBIGUOUS" in result.statuses


def test_routes_build_linear_and_only_allow_explicit_catalytic_cycles() -> None:
    def reaction(rid: str, reactant: str, product: str, scope: str = "TARGET_REACTION") -> dict:
        return {"reaction_id": rid, "participants": [{"node_id": reactant, "role": "REACTANT"}, {"node_id": product, "role": "PRODUCT"}], "export_status": "READY_FOR_EXPORT", "reaction_scope": scope, "evidence_refs": [rid]}

    routes, _ = build_routes([reaction("R1", "A", "B"), reaction("R2", "B", "C")])
    assert routes[0]["ordered_reaction_ids"] == ["R1", "R2"]
    routes, _ = build_routes([reaction("C1", "A", "B", "CATALYTIC_CYCLE"), reaction("C2", "B", "A", "CATALYTIC_CYCLE")])
    assert routes[0]["route_type"] == "CATALYTIC_CYCLE"
    routes, _ = build_routes([reaction("U1", "A", "B"), reaction("U2", "B", "A")])
    assert routes[0]["route_type"] == "REVIEW_REQUIRED"
