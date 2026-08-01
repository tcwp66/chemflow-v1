from __future__ import annotations

import json
from pathlib import Path

from chem_workflow.modules.entity_registry import EntityRegistry
from chem_workflow.modules.reaction_graph import ReactionGraphBuilder, ReactionGraphSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact
from chem_workflow.schemas.scope_instances_v2 import REACTION_INSTANCES_V2_SCHEMA_NAME, SCOPE_INSTANCE_V2_VERSION
from chem_workflow.statuses.common import ModuleStatus


def _structure(structure_id: str, label: str, smiles: str) -> dict:
    return {
        "structure_id": structure_id,
        "segment_id": f"segment-{structure_id}",
        "compound_label": label,
        "canonical_smiles_isomeric": smiles,
        "canonical_smiles_connectivity": smiles,
        "inchi": None,
        "inchikey": f"KEY-{structure_id}",
        "molecular_formula": "C2H6",
        "formal_charge": 0,
        "component_type": "SINGLE_COMPONENT",
        "connectivity_status": "CONNECTIVITY_VALID",
        "stereo_status": "STEREO_NOT_APPLICABLE",
        "release_connectivity": True,
        "release_to_graph": True,
        "input_gate_status": "ACCEPTED",
        "validation_messages": [],
        "evidence_refs": [f"validated-{structure_id}"],
    }


def _semantic(event_id: str, reactants: list[str], products: list[str], *, conditions: dict | None = None, scope: str | None = None) -> dict:
    result = {
        "event_id": event_id,
        "reactant_labels": reactants,
        "product_labels": products,
        "reaction_type": "hydrogenation",
        "metal": [], "catalysts": [], "ligand": [], "solvents": ["THF"], "additives": [], "gases": [],
        "conditions": {"temperature_c": 25, "pressure_atm": None, "time_h": 2, "equivalents": [], "mol_percent": [], "yield_percent": 95, "ee_percent": None, "dr": None, "inherited_from": None, **(conditions or {})},
        "field_confidences": {}, "evidence_refs": [f"event-{event_id}"], "status": "TEXT_CONFIRMED", "coreference_status": "RESOLVED",
    }
    if scope:
        result["reaction_scope"] = scope
    return result


def _reaction(reaction_id: str, reactants: list[str], products: list[str]) -> dict:
    return {
        "reaction_id": reaction_id,
        "reactant_structure_ids": reactants,
        "product_structure_ids": products,
        "reaction_type": "hydrogenation",
        "reaction_type_compatibility": "REACTION_TYPE_COMPATIBLE",
        "structure_consistency_status": "REACTION_STRUCTURE_VALID",
        "release_to_graph": True,
        "validation_messages": [],
        "provenance": {"mcs_mapping_ambiguous": False},
        "evidence_refs": [f"reaction-{reaction_id}"],
    }


def _write_inputs(tmp_path: Path, *, structures: list[dict] | None = None, reactions: list[dict] | None = None, event_scopes: dict[str, str] | None = None, visual_fail_ids: set[str] | None = None, mcs_ambiguous_ids: set[str] | None = None, inherited_conflict: bool = False) -> dict[str, Path]:
    structures = structures or [_structure("s-a", "A", "CC"), _structure("s-b", "B", "CCC")]
    reactions = reactions or [_reaction("R001", ["s-a"], ["s-b"])]
    visual_fail_ids = visual_fail_ids or set()
    mcs_ambiguous_ids = mcs_ambiguous_ids or set()
    for item in reactions:
        if item["reaction_id"] in mcs_ambiguous_ids:
            item["provenance"] = {"mcs_mapping_ambiguous": True}
    visual = {
        "document_id": "paper",
        "reviews": [
            {
                "structure_id": item["structure_id"],
                "review_status": "VISUAL_REVIEW_FAIL" if item["structure_id"] in visual_fail_ids else "VISUAL_REVIEW_PASS",
                "release_to_graph": item["structure_id"] not in visual_fail_ids,
                "visual_stereo_pass": True,
                "stereo_match": None,
                "rdkit_stereo_status": "RDKIT_STEREO_PASS",
                "evidence_refs": [f"visual-{item['structure_id']}"],
            }
            for item in structures
        ],
    }
    topology_reactions, mappings, provisional, events = [], [], [], []
    for index, item in enumerate(reactions, start=1):
        rid = item["reaction_id"]
        reactant_objects = [f"obj-{rid}-r-{offset}" for offset, _ in enumerate(item["reactant_structure_ids"], start=1)]
        product_objects = [f"obj-{rid}-p-{offset}" for offset, _ in enumerate(item["product_structure_ids"], start=1)]
        topology_reactions.append({"reaction_id": rid, "figure_id": f"scheme-{index}", "reactant_object_ids": reactant_objects, "product_object_ids": product_objects, "arrow_ids": [f"arrow-{rid}"], "condition_region_ids": [f"condition-{rid}"], "direction": "LEFT_TO_RIGHT", "status": "TOPOLOGY_CONFIRMED", "evidence_refs": [f"topology-{rid}"]})
        for object_id, structure_id, role in [*zip(reactant_objects, item["reactant_structure_ids"], ["REACTANT"] * len(reactant_objects), strict=True), *zip(product_objects, item["product_structure_ids"], ["PRODUCT"] * len(product_objects), strict=True)]:
            label = next(structure["compound_label"] for structure in structures if structure["structure_id"] == structure_id)
            mappings.append({"figure_object_id": object_id, "compound_label": label, "reaction_role": role, "text_event_id": f"event-{rid}", "mapping_evidence": [f"mapping-{object_id}"], "confidence": 0.99, "status": "MULTIMODAL_CONFIRMED"})
        provisional.append({"provisional_reaction_id": f"mapped-{rid}", "topology_reaction_id": rid, "text_event_id": f"event-{rid}", "figure_id": f"scheme-{index}", "status": "MULTIMODAL_CONFIRMED", "provenance_ids": [f"mapping-reaction-{rid}"]})
        event = _semantic(f"event-{rid}", [next(structure["compound_label"] for structure in structures if structure["structure_id"] == sid) for sid in item["reactant_structure_ids"]], [next(structure["compound_label"] for structure in structures if structure["structure_id"] == sid) for sid in item["product_structure_ids"]], scope=(event_scopes or {}).get(rid))
        if inherited_conflict and index == 1:
            event["inherited_conditions"] = {"temperature_c": 20}
        events.append(event)
    objects = {
        "validated_structures": {"document_id": "paper", "validated_structures": structures},
        "validated_reactions": {"document_id": "paper", "validated_reactions": reactions},
        "visual_reviews": visual,
        "resolved_structures": {"document_id": "paper", "structures": [{"structure_id": item["structure_id"], "reaction_role": "reactant", "evidence_refs": [f"resolved-{item['structure_id']}"]} for item in structures]},
        "reaction_topology": {"document_id": "paper", "figure_reactions": topology_reactions, "condition_regions": [{"condition_region_id": f"condition-{item['reaction_id']}", "text": "25 C, 2 h", "evidence_refs": [f"condition-{item['reaction_id']}"], "status": "CONDITION_REGION_DETECTED"} for item in reactions]},
        "multimodal_mapping": {"document_id": "paper", "mappings": mappings, "provisional_reactions": provisional},
        "chemical_semantics": {"document_id": "paper", "reaction_events": events},
        "symbol_definitions": {"document_id": "paper", "definitions": []},
        "stereo_evidence": {
            "document_id": "paper",
            "records": [
                {
                    "structure_id": item["structure_id"],
                    "stereo_status": "STEREO_NOT_APPLICABLE",
                    "release_connectivity": True,
                    "release_stereo": True,
                    "release_to_graph": True,
                    "release_to_csv": True,
                    "evidence_refs": [f"stereo-{item['structure_id']}"],
                }
                for item in structures
            ],
        },
    }
    paths = {name: tmp_path / f"{name}.json" for name in objects}
    for name, value in objects.items():
        paths[name].write_text(json.dumps(value), encoding="utf-8")
    return paths


def _run(tmp_path: Path, default_config, paths: dict[str, Path], *, reaction_instances_path: Path | None = None):
    return ReactionGraphBuilder(
        ReactionGraphSettings(
            validated_structures_path=paths["validated_structures"], validated_reactions_path=paths["validated_reactions"],
            visual_reviews_path=paths["visual_reviews"], resolved_structures_path=paths["resolved_structures"],
            reaction_topology_path=paths["reaction_topology"], multimodal_mapping_path=paths["multimodal_mapping"],
            chemical_semantics_path=paths["chemical_semantics"], symbol_definitions_path=paths["symbol_definitions"],
            stereo_evidence_path=paths["stereo_evidence"],
            reaction_instances_path=reaction_instances_path,
        )
    ).run(context=RunContext("reaction-graph", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_graph_builds_ready_single_reaction_and_reuses_checkpoint(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    first = _run(tmp_path, default_config, paths)
    second = _run(tmp_path, default_config, paths)
    assert first.status is ModuleStatus.SUCCESS
    graph = first.artifact["data"]
    assert graph["graph_status"] == "GRAPH_COMPLETE"
    assert len(graph["compound_nodes"]) == 3  # A, B, plus text-only THF solvent
    assert graph["reaction_nodes"][0]["export_status"] == "READY_FOR_EXPORT"
    assert {item["relation_type"] for item in graph["relations"]} >= {"REACTANT_IN", "PRODUCES", "USES_SOLVENT"}
    assert Path(graph["outputs"]["reaction_graph"]).is_file()
    assert second.artifact["metrics"]["checkpoint_hit"] is True


def test_graph_blocks_visual_failure_mcs_ambiguity_and_condition_conflict(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path, visual_fail_ids={"s-a"}, mcs_ambiguous_ids={"R001"}, inherited_conflict=True)
    result = _run(tmp_path, default_config, paths)
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    reaction = result.artifact["data"]["reaction_nodes"][0]
    assert reaction["export_status"] == "BLOCKED_FROM_EXPORT"
    assert {"PARTICIPANT_MISSING", "PARTICIPANT_BINDING_AMBIGUOUS", "CONDITION_CONFLICT"} & set(reaction["blocking_statuses"])
    assert any(node["node_status"] == "PLACEHOLDER_UNRESOLVED" for node in result.artifact["data"]["compound_nodes"])


def test_graph_builds_multistep_route_and_keeps_mechanistic_event_blocked(tmp_path, default_config) -> None:
    structures = [_structure("s-a", "A", "CC"), _structure("s-b", "B", "CCC"), _structure("s-c", "C", "CCCC"), _structure("s-m", "M", "CO")]
    reactions = [_reaction("R001", ["s-a"], ["s-b"]), _reaction("R002", ["s-b"], ["s-c"]), _reaction("R003", ["s-m"], ["s-a"])]
    paths = _write_inputs(tmp_path, structures=structures, reactions=reactions, event_scopes={"R003": "MECHANISTIC"})
    result = _run(tmp_path, default_config, paths)
    graph = result.artifact["data"]
    route = next(item for item in graph["routes"] if item["ordered_reaction_ids"] == ["R001", "R002"])
    assert route["route_type"] == "LINEAR"
    by_id = {item["reaction_id"]: item for item in graph["reaction_nodes"]}
    assert by_id["R003"]["export_status"] == "BLOCKED_FROM_EXPORT"
    assert "NON_EXPORTABLE_REACTION_SCOPE" in by_id["R003"]["blocking_statuses"]


def test_graph_requires_stereo_evidence_and_retains_only_a_connectivity_placeholder_when_policy_allows(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    evidence = json.loads(paths["stereo_evidence"].read_text(encoding="utf-8"))
    evidence["records"][0].update({"stereo_status": "STEREO_UNRESOLVED", "release_stereo": False, "release_to_graph": True, "release_to_csv": False})
    paths["stereo_evidence"].write_text(json.dumps(evidence), encoding="utf-8")
    result = _run(tmp_path, default_config, paths)
    graph = result.artifact["data"]
    reaction = graph["reaction_nodes"][0]
    assert reaction["export_status"] == "BLOCKED_FROM_EXPORT"
    assert "PARTICIPANT_MISSING" in reaction["blocking_statuses"]
    node = next(item for item in graph["compound_nodes"] if item["structure_id"] == "s-a")
    assert node["node_status"] == "STEREO_UNRESOLVED"
    assert node["canonical_smiles_isomeric"] is None


def test_v2_scope_entrance_never_projects_legacy_reactions_as_formal(tmp_path, default_config) -> None:
    """A v2 input switches the formal graph entrance to v2 instances only."""
    paths = _write_inputs(tmp_path)
    instances_path = tmp_path / "reaction_instances_v2.json"
    artifact = make_artifact(
        schema_name=REACTION_INSTANCES_V2_SCHEMA_NAME,
        run_id="v2-graph",
        stage_id="scope_reaction_instance_builder_v2",
        status=ModuleStatus.NO_DATA,
        data={
            "document_id": "paper",
            "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
            "builder_version": "test-v2",
            "migration_complete": False,
            "reaction_instances": [],
            "status_summary": {},
            "release_to_graph": False,
            "release_to_csv": False,
            "false_release_count": 0,
        },
    )
    instances_path.write_text(json.dumps(artifact), encoding="utf-8")
    result = _run(tmp_path, default_config, paths, reaction_instances_path=instances_path)
    assert result.status is ModuleStatus.NO_DATA
    assert result.artifact["data"]["reaction_nodes"] == []
    assert "FORMAL_RELEASED" not in result.artifact["data"]["status_summary"]


def test_v2_scope_uses_uniquely_evidenced_document_doi_for_aho_metadata() -> None:
    """The v2 graph may carry only an explicit public document-layout DOI."""
    doi = ReactionGraphBuilder._document_doi({
        "pages": [{"text_blocks": [{
            "block_id": "doi-card",
            "content": "How to cite: Example. doi.org/10.1002/example.12345",
        }], "captions": []}],
    })
    assert doi == {
        "value": "10.1002/example.12345",
        "evidence_refs": ["document-layout:doi-card:doi"],
        "source_type": "DOCUMENT_LAYOUT_TEXT",
        "confidence": None,
    }
    _, reactions, _, queue = ReactionGraphBuilder._scope_instance_rows({"reaction_instances": [{
        "reaction_instance_id": "instance-v2", "instance_status": "FORMAL_REACTION_READY",
        "release_to_graph": True, "release_to_csv": True, "provenance": ["v2-evidence"], "figure_id": "scheme-1",
        "reactant_participant": {"participant_id": "reactant", "structure_object_id": "reactant-object", "canonical_smiles": "CC", "label": None},
        "product_participant": {"participant_id": "product", "structure_object_id": "product-object", "canonical_smiles": "CCC", "label": "2a"},
        "condition_layers": [{"fields": {
            "conditions": {"value": {"temperature_c": 80.0, "pressure_atm": 70.0, "time_h": 24.0}, "provenance_ids": ["condition-evidence"]},
        }}],
        "result_fields": {
            "yield": {"value": 95.0, "provenance_ids": ["yield-evidence"]},
            "ee": {"value": 93.0, "provenance_ids": ["ee-evidence"]},
        },
    }]}, document_doi=doi)
    assert queue == []
    assert reactions[0]["aho_fields"]["doi"] == doi
    assert reactions[0]["conditions"]["temperature_c"]["value"] == 80.0
    assert reactions[0]["conditions"]["pressure_atm"]["value"] == 70.0
    assert reactions[0]["results"]["yield_percent"]["value"] == 95.0
    assert reactions[0]["results"]["ee_percent"]["value"] == 93.0


def test_v2_scope_retains_textual_condition_nodes_without_promoting_names_to_smiles() -> None:
    """A named condition is graph evidence, not an implicit structure claim."""
    nodes, reactions, relations, queue = ReactionGraphBuilder._scope_instance_rows({"reaction_instances": [{
        "reaction_instance_id": "instance-v2-conditions", "instance_status": "FORMAL_REACTION_READY",
        "release_to_graph": True, "release_to_csv": True, "provenance": ["instance-evidence"], "figure_id": "scheme-1",
        "reactant_participant": {"participant_id": "reactant", "structure_object_id": "reactant-object", "canonical_smiles": "CC", "label": None},
        "product_participant": {"participant_id": "product", "structure_object_id": "product-object", "canonical_smiles": "CCC", "label": "2a"},
        "condition_layers": [{"fields": {
            "metal": {"status": "INHERITED", "value": ["Cu"], "provenance_ids": ["metal-evidence"]},
            "ligand": {"status": "INHERITED", "value": ["DTBM-GarPhos"], "provenance_ids": ["ligand-evidence"]},
            "solvents": {"status": "INHERITED", "value": ["tBuOH"], "provenance_ids": ["solvent-evidence"]},
            "additives": {"status": "INHERITED", "value": ["tBuONa"], "provenance_ids": ["additive-evidence"]},
            "gases": {"status": "INHERITED", "value": ["H2"], "provenance_ids": ["gas-evidence"]},
            "conditions": {"value": {"mol_percent": [{"value": 3.0, "unit": "mol%"}]}, "provenance_ids": ["condition-evidence"]},
        }}],
        "footnote_overrides": [],
        "result_fields": {},
    }]})
    assert queue == []
    reaction = reactions[0]
    assert reaction["conditions"]["catalyst_node_ids"] == ["agent:metal:cu"]
    assert reaction["conditions"]["ligand_node_ids"] == ["agent:ligand:dtbm-garphos"]
    assert reaction["conditions"]["solvent_node_ids"] == ["agent:solvent:tbuoh"]
    assert reaction["conditions"]["additive_node_ids"] == ["agent:additive:tbuona"]
    assert reaction["conditions"]["reagent_node_ids"] == ["agent:gas:h2"]
    assert {item["condition_kind"] for item in reaction["conditions"]["other_conditions"]} == {"GAS", "MOL_PERCENT"}
    textual_nodes = [item for item in nodes if item["node_status"] == "TEXTUAL_ROLE_ONLY"]
    assert len(textual_nodes) == 5
    assert all(item["canonical_smiles_isomeric"] is None and item["release_to_export"] is False for item in textual_nodes)
    assert {item["relation_type"] for item in relations} >= {"CATALYZES", "USES_LIGAND", "USES_SOLVENT", "USES_ADDITIVE", "USES_REAGENT"}


def test_v2_scope_uses_doi_bound_condition_structure_only_with_matching_text_evidence() -> None:
    root = Path(__file__).resolve().parents[2]
    registry = EntityRegistry([
        root / "knowledge_base" / "ligand_entity_registry.jsonl",
        root / "knowledge_base" / "catalyst_entity_registry.jsonl",
        root / "knowledge_base" / "condition_entity_registry.jsonl",
    ], root / "knowledge_base" / "doi_entity_bindings.jsonl")
    binding_ref = "text-evidence-fb6ef71f5d0d03d1"
    source = {"reaction_instances": [{
        "reaction_instance_id": "instance-v2-controlled-conditions",
        "instance_status": "FORMAL_REACTION_READY",
        "release_to_graph": True,
        "release_to_csv": True,
        "provenance": ["instance-evidence"],
        "figure_id": "scheme-1",
        "reactant_participant": {
            "participant_id": "reactant",
            "structure_object_id": "reactant-object",
            "canonical_smiles": "CC",
            "label": None,
        },
        "product_participant": {
            "participant_id": "product",
            "structure_object_id": "product-object",
            "canonical_smiles": "CCC",
            "label": "2a",
        },
        "condition_layers": [{"fields": {
            "ligand": {"status": "INHERITED", "value": ["DTBM-GarPhos"], "provenance_ids": [binding_ref]},
            "solvents": {"status": "INHERITED", "value": ["tBuOH"], "provenance_ids": [binding_ref]},
            "additives": {"status": "INHERITED", "value": ["tBuONa"], "provenance_ids": [binding_ref]},
        }}],
        "footnote_overrides": [],
        "result_fields": {},
    }]}
    doi = {
        "value": "10.1002/anie.202416313",
        "evidence_refs": ["document-layout:doi-card:doi"],
        "source_type": "DOCUMENT_LAYOUT_TEXT",
        "confidence": None,
    }
    nodes, reactions, relations, queue = ReactionGraphBuilder._scope_instance_rows(
        source,
        document_doi=doi,
        entity_registry=registry,
    )
    assert queue == []
    formal = {item["compound_label"]: item for item in nodes if item["node_status"] == "FORMAL_RELEASED"}
    assert formal["tBuOH"]["canonical_smiles_isomeric"] == "CC(C)(C)O"
    assert formal["tBuONa"]["canonical_smiles_isomeric"] == "CC(C)(C)O.[Na]"
    assert formal["DTBM-GarPhos"]["stereo_status"] == "STEREO_TEXT_CONFIRMED"
    assert all(item["status"] == "DOI_ENTITY_VERIFIED" for item in relations if item["relation_type"] in {"USES_LIGAND", "USES_SOLVENT", "USES_ADDITIVE"})
    assert all(item["node_status"] != "TEXTUAL_ROLE_ONLY" for item in nodes)
    assert reactions[0]["conditions"]["ligand_node_ids"][0].startswith("external-agent:ligand:")

    source["reaction_instances"][0]["condition_layers"][0]["fields"]["solvents"]["provenance_ids"] = ["unrelated-evidence"]
    nodes, _, _, _ = ReactionGraphBuilder._scope_instance_rows(source, document_doi=doi, entity_registry=registry)
    text_only = next(item for item in nodes if item["compound_label"] == "tBuOH")
    assert text_only["node_status"] == "TEXTUAL_ROLE_ONLY"
    assert text_only["canonical_smiles_isomeric"] is None
