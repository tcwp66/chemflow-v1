from __future__ import annotations

from types import SimpleNamespace

from chem_workflow.modules.semantic_parser.condition_evidence import ConditionEvidenceResolver
from chem_workflow.modules.semantic_parser.semantic_adapter import OpenChemIESemanticParser
from chem_workflow.modules.scope_semantic_resolver_v2.resolver import _condition_layer


def _roles(text: str) -> dict[str, list[str]]:
    lowered = text.casefold()
    return {
        "metal": ["Pd"] if "pd" in lowered else [],
        "catalysts": [],
        "ligand": ["Lig-X"] if "lig-x" in lowered else [],
        "solvents": ["Solv-X"] if "solv-x" in lowered else [],
        "additives": ["Base-X"] if "base-x" in lowered else [],
        "gases": [],
    }


def _block(text: str, block_id: str = "condition-block"):
    return SimpleNamespace(
        block_id=block_id,
        page_number=3,
        block_type="TABLE",
        rule_text=text,
        text=text,
    )


def test_condition_graph_binds_unique_agent_loading_and_derives_ratio_without_names_or_smiles():
    text = "Conditions: [PdCl2] (2.5 mol%), Lig-X (5 mol%), Base-X (1.2 equiv), Solv-X (1.0 mL), 60 C."
    graph = ConditionEvidenceResolver().build(
        blocks=[_block(text)],
        evidence_by_block={"condition-block": "text-evidence-condition"},
        condition_values_by_block={"condition-block": {"temperature_c": 60.0, "mol_percent": [], "equivalents": [], "pressure_atm": None, "time_h": None, "yield_percent": None, "ee_percent": None, "dr": None, "substrate_catalyst_ratio": None}},
        classify_roles=_roles,
    )
    assert graph["contexts"][0]["context_type"] == "TABLE_CONDITION"
    catalyst = next(agent for agent in graph["agents"] if agent["normalized_name"].startswith("[PdCl"))
    assert catalyst["role_candidates"] == ["CATALYST"]
    assert catalyst["role_status"] == "ROLE_CONFIRMED"
    catalyst_loading = next(relation for relation in graph["relations"] if relation["agent_id"] == catalyst["agent_id"])
    assert catalyst_loading["quantity"]["value"] == 2.5
    assert catalyst_loading["status"] == "AGENT_QUANTITY_CONFIRMED"
    assert graph["derived_fields"][0]["field"] == "substrate_catalyst_ratio"
    assert graph["derived_fields"][0]["value"] == 40.0
    assert graph["derived_fields"][0]["formula"] == "100 / catalyst_loading_mol_percent"
    assert not any("smiles" in key.casefold() for row in graph["agents"] for key in row)


def test_condition_graph_keeps_multi_role_loading_unresolved_and_does_not_derive_ratio():
    text = "Conditions: [PdCl2]/Lig-X (2.5 mol%), Base-X (1.2 equiv)."
    graph = ConditionEvidenceResolver().build(
        blocks=[_block(text)],
        evidence_by_block={"condition-block": "text-evidence-condition"},
        condition_values_by_block={"condition-block": {"temperature_c": None, "mol_percent": [], "equivalents": [], "pressure_atm": None, "time_h": None, "yield_percent": None, "ee_percent": None, "dr": None, "substrate_catalyst_ratio": None}},
        classify_roles=_roles,
    )
    relation = next(item for item in graph["relations"] if item["relation_type"] == "AGENT_HAS_LOADING")
    assert relation["role_candidates"] == ["CATALYST", "LIGAND"]
    assert relation["status"] == "LOADING_ROLE_UNRESOLVED"
    assert graph["derived_fields"] == []
    assert graph["unresolved_bindings"][0]["status"] == "LOADING_ROLE_UNRESOLVED"


def test_condition_graph_keeps_separate_table_footnotes_as_separate_contexts():
    text = "[a] Conditions: [PdCl2] (2 mol%). [e] Conditions: [RhCl3] (3 mol%)."
    graph = ConditionEvidenceResolver().build(
        blocks=[_block(text)],
        evidence_by_block={"condition-block": "text-evidence-condition"},
        condition_values_by_block={"condition-block": {"temperature_c": None, "mol_percent": [], "equivalents": [], "pressure_atm": None, "time_h": None, "yield_percent": None, "ee_percent": None, "dr": None, "substrate_catalyst_ratio": None}},
        classify_roles=_roles,
    )

    assert [item["context_label"] for item in graph["contexts"]] == ["a", "e"]
    ratios = {
        next(context["context_label"] for context in graph["contexts"] if context["context_id"] == item["context_id"]): item["value"]
        for item in graph["derived_fields"]
    }
    assert ratios == {"a": 50.0, "e": 100.0 / 3.0}


def test_condition_graph_preserves_caption_body_before_trailing_footnote():
    text = "Scheme 7. Conditions: [PdCl2] (2 mol%), Lig-X (4 mol%). [a] 36 h."
    graph = ConditionEvidenceResolver().build(
        blocks=[_block(text)],
        evidence_by_block={"condition-block": "text-evidence-condition"},
        condition_values_by_block={"condition-block": {"temperature_c": None, "mol_percent": [], "equivalents": [], "pressure_atm": None, "time_h": None, "yield_percent": None, "ee_percent": None, "dr": None, "substrate_catalyst_ratio": None}},
        classify_roles=_roles,
    )

    assert [item["context_label"] for item in graph["contexts"]] == [None, "a"]
    primary_context = graph["contexts"][0]
    assert primary_context["normalized_text"].rstrip().endswith("Lig-X (4 mol%).")
    assert len(graph["derived_fields"]) == 1
    assert graph["derived_fields"][0]["context_id"] == primary_context["context_id"]
    assert graph["derived_fields"][0]["value"] == 50.0


def test_v2_condition_layer_preserves_ratio_derivation_provenance():
    layer = _condition_layer(
        "scope-card-1",
        {
            "condition_template_id": "condition-template-1",
            "conditions": {"substrate_catalyst_ratio": 100.0 / 3.0},
            "field_confidences": {"conditions.substrate_catalyst_ratio": {"evidence_refs": ["ratio-field-evidence"]}},
            "derived_condition_fields": [{
                "derived_field_id": "derived-condition-1",
                "field": "substrate_catalyst_ratio",
                "derivation_status": "DERIVED_FROM_EXPLICIT_STOICHIOMETRY",
                "evidence_refs": ["catalyst-loading-evidence"],
            }],
            "evidence_refs": ["template-evidence"],
        },
        {"evidence_refs": ["membership-evidence"]},
        ["shared-template-evidence"],
    )
    ratio = layer["fields"]["substrate_catalyst_ratio"]
    assert ratio["value"] == 100.0 / 3.0
    assert ratio["status"] == "INHERITED"
    assert ratio["source"].endswith("derived_condition_fields.derived-condition-1")
    assert ratio["provenance_ids"] == ["ratio-field-evidence", "catalyst-loading-evidence", "template-evidence"]


def test_condition_role_merger_normalizes_layout_hyphen_wrap_without_creating_another_agent():
    merged = OpenChemIESemanticParser._merge_condition_role_values(
        ["Ligand-X"],
        ["(R)-Ligand- X"],
    )
    assert merged == ["(R)-Ligand-X"]
