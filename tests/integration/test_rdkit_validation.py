from __future__ import annotations

import json
from pathlib import Path

from chem_workflow.modules.validator import JsonCommandRdkitValidationProvider, RdkitChemicalValidator, RdkitValidationSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def _resolved(structure_id: str, label: str, smiles: str, *, selected: bool = True, stereo: str = "MATCH") -> dict:
    return {
        "structure_id": structure_id,
        "segment_id": f"segment-{label}",
        "compound_label": label,
        "selected_candidate_id": f"candidate-{label}" if selected else None,
        "selected_smiles": smiles if selected else None,
        "selection_source": "DUAL_OCSR" if selected else "NONE",
        "comparison_status": "DUAL_OCSR_EXACT_PASS" if selected else "REVIEW_REQUIRED",
        "stereo_status": stereo,
        "backrender_review_status": "NOT_REQUESTED",
        "human_review_status": "NOT_REVIEWED",
        "release_to_final": selected,
        "evidence_refs": [f"evidence-{label}"],
    }


def _write_inputs(tmp_path: Path, *, structures: list[dict], topology_reactions: list[dict] | None = None, mappings: list[dict] | None = None, reaction_events: list[dict] | None = None, definitions: list[dict] | None = None) -> dict[str, Path]:
    paths = {
        "resolved": tmp_path / "resolved_structures.json",
        "topology": tmp_path / "reaction_topology.json",
        "mapping": tmp_path / "multimodal_mapping.json",
        "semantics": tmp_path / "chemical_semantics.json",
        "symbols": tmp_path / "symbol_definitions.json",
    }
    paths["resolved"].write_text(json.dumps({"document_id": "paper", "structures": structures}), encoding="utf-8")
    paths["topology"].write_text(json.dumps({"document_id": "paper", "figure_reactions": topology_reactions or []}), encoding="utf-8")
    paths["mapping"].write_text(json.dumps({"document_id": "paper", "mappings": mappings or [], "provisional_reactions": [{"topology_reaction_id": "topology-hydrogenation", "text_event_id": "text-hydrogenation"}]}), encoding="utf-8")
    paths["semantics"].write_text(json.dumps({"document_id": "paper", "entities": [], "reaction_events": reaction_events or []}), encoding="utf-8")
    paths["symbols"].write_text(json.dumps({"document_id": "paper", "definitions": definitions or []}), encoding="utf-8")
    return paths


def _provider() -> JsonCommandRdkitValidationProvider:
    root = Path(__file__).resolve().parents[2]
    return JsonCommandRdkitValidationProvider((r"D:\ai4s\rdkit-demo-env\python.exe", str(root / "tools" / "local_rdkit_validation_runner.py")), timeout_seconds=60)


def _run(tmp_path: Path, default_config, paths: dict[str, Path], *, symbols: bool = False, force: bool = False):
    return RdkitChemicalValidator(
        RdkitValidationSettings(
            resolved_structures_path=paths["resolved"],
            reaction_topology_path=paths["topology"],
            multimodal_mapping_path=paths["mapping"],
            chemical_semantics_path=paths["semantics"],
            symbol_definitions_path=paths["symbols"] if symbols else None,
            force=force,
        ),
        provider=_provider(),
    ).run(context=RunContext("rdkit-validation", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_hydrogenation_validates_individual_structures_and_bond_order_change(tmp_path, default_config) -> None:
    structures = [_resolved("structure-2a", "2a", "C=CC"), _resolved("structure-3a", "3a", "CCC")]
    topology = [{"reaction_id": "topology-hydrogenation", "reactant_object_ids": ["obj-2a"], "product_object_ids": ["obj-3a"], "evidence_refs": ["topology-evidence"]}]
    mappings = [
        {"figure_object_id": "obj-2a", "compound_label": "2a", "reaction_role": "REACTANT"},
        {"figure_object_id": "obj-3a", "compound_label": "3a", "reaction_role": "PRODUCT"},
    ]
    events = [{"event_id": "text-hydrogenation", "reaction_type": "hydrogenation", "evidence_refs": ["text-evidence"]}]
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, structures=structures, topology_reactions=topology, mappings=mappings, reaction_events=events))
    assert result.status is ModuleStatus.SUCCESS
    validated = result.artifact["data"]["validated_structures"]
    assert all(item["parse_pass"] and item["sanitize_pass"] for item in validated)
    assert all(item["connectivity_status"] == "CONNECTIVITY_VALID" for item in validated)
    assert all(isinstance(item["inchi"], str) and isinstance(item["inchikey"], str) for item in validated)
    reaction = result.artifact["data"]["validated_reactions"][0]
    assert reaction["structure_consistency_status"] == "REACTION_STRUCTURE_VALID"
    assert reaction["reaction_type_compatibility"] == "REACTION_TYPE_COMPATIBLE"
    assert reaction["mapped_atom_fraction"] == 1.0
    assert reaction["bond_order_changes"][0]["reactant_bond_type"] == "DOUBLE"
    assert reaction["bond_order_changes"][0]["product_bond_type"] == "SINGLE"
    assert reaction["release_to_graph"] is True
    assert Path(result.artifact["data"]["outputs"]["rdkit_validation_report"]).is_file()


def test_formal_mapping_keeps_arrow_only_topology_out_of_reaction_validation(tmp_path, default_config) -> None:
    """A physical arrow is audit evidence, not a Graph candidate by itself."""

    structures = [_resolved("structure-2a", "2a", "C=CC"), _resolved("structure-3a", "3a", "CCC")]
    topology = [{"reaction_id": "topology-arrow-only", "reactant_object_ids": ["obj-2a"], "product_object_ids": ["obj-3a"], "evidence_refs": ["topology-evidence"]}]
    mappings = [
        {"figure_object_id": "obj-2a", "compound_label": "2a", "reaction_role": "REACTANT"},
        {"figure_object_id": "obj-3a", "compound_label": "3a", "reaction_role": "PRODUCT"},
    ]
    events = [{"event_id": "text-hydrogenation", "reaction_type": "hydrogenation", "evidence_refs": ["text-evidence"]}]
    paths = _write_inputs(tmp_path, structures=structures, topology_reactions=topology, mappings=mappings, reaction_events=events)
    mapping = json.loads(paths["mapping"].read_text(encoding="utf-8"))
    mapping["document_status"] = "REVIEW_REQUIRED"
    mapping["provisional_reactions"] = [
        {
            "topology_reaction_id": "topology-arrow-only",
            "text_event_id": None,
            "scene_kind": "TOPOLOGY_ASSISTED",
            "status": "REVIEW_REQUIRED",
            "semantic_role_evidence": {"status": "ROLE_UNRESOLVED"},
        }
    ]
    paths["mapping"].write_text(json.dumps(mapping), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)

    assert result.status is ModuleStatus.SUCCESS
    assert result.artifact["data"]["validated_reactions"] == []


def test_parse_failure_pb_dummy_and_unapproved_selection_are_explicitly_withheld(tmp_path, default_config) -> None:
    structures = [
        _resolved("structure-bad", "bad", "C("),
        _resolved("structure-pb", "pb", "[Pb]"),
        _resolved("structure-star", "star", "[*]C"),
        _resolved("structure-unapproved", "pending", "CCO", selected=False),
    ]
    definitions = [
        {
            "symbol_id": "symbol-star",
            "segment_id": "segment-star",
            "role": "DUMMY_ATOM",
            "status": "RESOLVED",
            "resolved_smiles": None,
        }
    ]
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, structures=structures, definitions=definitions), symbols=True)
    by_id = {item["structure_id"]: item for item in result.artifact["data"]["validated_structures"]}
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert by_id["structure-bad"]["validation_status"] == "PARSE_FAILED"
    assert by_id["structure-pb"]["validation_status"] == "ABNORMAL_ELEMENT"
    assert by_id["structure-pb"]["original_smiles"] == "[Pb]"
    assert by_id["structure-star"]["validation_status"] == "MARKUSH_OR_DUMMY"
    assert by_id["structure-star"]["original_smiles"] == "[*]C"
    assert by_id["structure-unapproved"]["validation_status"] == "NO_SELECTED_SMILES"
    assert not any(item["release_to_graph"] for item in by_id.values())


def test_salt_is_preserved_as_valid_multicomponent_not_deleted(tmp_path, default_config) -> None:
    result = _run(
        tmp_path,
        default_config,
        _write_inputs(tmp_path, structures=[_resolved("structure-salt", "salt", "[Na+].[O-]C")]),
    )
    row = result.artifact["data"]["validated_structures"][0]
    assert row["component_type"] == "VALID_SALT"
    assert row["fragment_count"] == 2
    assert row["original_smiles"] == "[Na+].[O-]C"
    assert row["release_connectivity"] is True


def test_source_bound_ai_candidate_enters_the_same_rdkit_validation_path_as_primary_ocsr(tmp_path, default_config) -> None:
    structure = _resolved("structure-ai", "2a", "CCO")
    structure.update(
        {
            "selection_source": "AI_PROPOSED",
            "comparison_status": "AI_VISION_RDKIT_PARSE_PASS",
            "human_review_status": "NOT_REVIEWED",
            "release_to_final": False,
        }
    )
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, structures=[structure]))
    row = result.artifact["data"]["validated_structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert row["input_gate_status"] == "ACCEPTED"
    assert row["validation_status"] == "STRUCTURE_VALID"
    assert row["original_smiles"] == "CCO"
    assert row["source_review_status"] == "NOT_REVIEWED"


def test_stereo_is_a_separate_release_gate_and_connected_isomers_normalize_independently(tmp_path, default_config) -> None:
    structures = [
        _resolved("structure-left", "left", "F[C@H](Cl)Br", stereo="MATCH"),
        _resolved("structure-right", "right", "Br[C@@H](Cl)F", stereo="MATCH"),
        _resolved("structure-conflict", "conflict", "F[C@H](Cl)Br", stereo="CONFLICT"),
        _resolved("structure-cu", "cu", "[Cu]"),
    ]
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, structures=structures))
    by_id = {item["structure_id"]: item for item in result.artifact["data"]["validated_structures"]}
    assert by_id["structure-left"]["canonical_smiles_isomeric"] == by_id["structure-right"]["canonical_smiles_isomeric"]
    assert by_id["structure-left"]["stereo_status"] == "STEREO_VALID"
    assert by_id["structure-left"]["release_connectivity"] is True
    assert by_id["structure-left"]["release_stereo"] is False
    assert by_id["structure-conflict"]["stereo_status"] == "STEREO_CONFLICT"
    assert by_id["structure-conflict"]["release_connectivity"] is True
    assert by_id["structure-conflict"]["release_stereo"] is False
    assert by_id["structure-cu"]["component_type"] == "METAL_COMPLEX"
    assert by_id["structure-cu"]["connectivity_status"] == "CONNECTIVITY_PARTIAL_VALIDATION"
    assert by_id["structure-cu"]["release_to_graph"] is False


def test_nonstereogenic_structure_does_not_inherit_unresolved_arbitration_status(tmp_path, default_config) -> None:
    result = _run(
        tmp_path,
        default_config,
        _write_inputs(
            tmp_path,
            structures=[_resolved("structure-nonstereo", "nonstereo", "Cc1ccccc1", stereo="UNRESOLVED")],
        ),
    )
    row = result.artifact["data"]["validated_structures"][0]
    assert row["validation_status"] == "STRUCTURE_VALID"
    assert row["stereo_status"] == "STEREO_NOT_APPLICABLE"
    assert row["release_connectivity"] is True
    assert row["release_stereo"] is True


def test_structure_checkpoint_reuses_unchanged_selected_evidence(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path, structures=[_resolved("structure-cache", "cache", "CCO")])
    first = _run(tmp_path, default_config, paths)
    second = _run(tmp_path, default_config, paths)
    assert first.status is ModuleStatus.SUCCESS
    assert second.status is ModuleStatus.SUCCESS
    report = json.loads(Path(second.artifact["data"]["outputs"]["rdkit_validation_report"]).read_text(encoding="utf-8"))
    assert report["counts"]["checkpoint_hit_count"] == 1


def test_structure_only_validation_records_unavailable_optional_context(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path, structures=[_resolved("structure-only", "only", "CCO")])
    result = RdkitChemicalValidator(
        RdkitValidationSettings(resolved_structures_path=paths["resolved"]),
        provider=_provider(),
    ).run(
        context=RunContext("rdkit-structure-only", tmp_path / "structure-only-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.status is ModuleStatus.SUCCESS
    data = result.artifact["data"]
    assert data["source_reaction_topology_path"] == "unavailable"
    assert data["source_multimodal_mapping_path"] == "unavailable"
    assert data["source_chemical_semantics_path"] == "unavailable"
