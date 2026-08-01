from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from chem_workflow.modules.exporter import AhoCsvExporter, AhoExportSettings, CSV_HEADERS
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


EXPECTED_AHO_HEADERS = [
    "Reactant SMILES", "Product SMILES", "Solvent SMILES", "Additive SMILES", "Metal",
    "Ligand SMILES", "Catalyst SMILES(RDKit)", "Pressure/atm", "Temperature/C", "S/C",
    "ddG", "ee", "Scaffold type", "Multi-scaffold type", "Dihedral Tag", "Match Pattern",
    "Match Pattern Back", "Match Index", "Olefin Type", "DOI",
]

def _node(node_id: str, label: str, smiles: str, *, formal: bool = True) -> dict:
    return {
        "node_id": node_id, "structure_id": node_id, "segment_id": f"seg-{node_id}", "compound_label": label,
        "canonical_smiles_isomeric": smiles if formal else None, "canonical_smiles_connectivity": smiles if formal else None,
        "inchi": None, "inchikey": None, "molecular_formula": None, "formal_charge": 0 if formal else None,
        "component_type": "SINGLE_COMPONENT" if formal else "TEXTUAL_ROLE_ONLY", "connectivity_status": "CONNECTIVITY_VALID" if formal else "NOT_EVALUATED",
        "stereo_status": ("STEREO_TEXT_CONFIRMED" if any(marker in smiles for marker in ("@", "/", "\\")) else "STEREO_NOT_APPLICABLE"), "visual_review_status": "VISUAL_REVIEW_PASS" if formal else "NOT_APPLICABLE", "symbol_status": "NOT_APPLICABLE",
        "aliases": [label], "source_occurrences": [{"structure_id": node_id, "segment_id": f"seg-{node_id}", "compound_label": label, "page": 2, "block_id": "text_2"}],
        "evidence_refs": [f"evidence-{node_id}"], "node_status": "FORMAL_RELEASED" if formal else "TEXTUAL_ROLE_ONLY", "release_to_export": formal,
    }


def _field(value, refs: list[str] | None = None) -> dict:
    return {"value": value, "source_type": "EXPLICIT" if value is not None else "NOT_FOUND", "source_event_id": "event-1" if value is not None else None, "evidence_refs": refs or (["condition-evidence"] if value is not None else []), "confidence": 0.98 if value is not None else None}


def _reaction(reaction_id: str, reactant_id: str, product_id: str, *, label: str = "2a", doi: str = "DOI: 10.1002/chem.201200907") -> dict:
    return {
        "reaction_id": reaction_id, "source_reaction_ids": [f"source-{reaction_id}"], "reaction_scope": "TARGET_REACTION", "reaction_type": "hydrogenation",
        "participants": [
            {"node_id": reactant_id, "role": "REACTANT", "coefficient": None, "mapping_source": "fixture", "evidence_refs": ["participant-r"], "binding_status": "PARTICIPANT_BINDING_CONFIRMED"},
            {"node_id": product_id, "role": "PRODUCT", "coefficient": None, "mapping_source": "fixture", "evidence_refs": ["participant-p"], "binding_status": "PARTICIPANT_BINDING_CONFIRMED"},
        ],
        "conditions": {"temperature_c": _field(25), "pressure_atm": _field(49), "time_h": _field(None), "substrate_catalyst_ratio": _field(200), "solvent_node_ids": ["solvent-1", "solvent-2"], "additive_node_ids": [], "catalyst_node_ids": ["catalyst-1", "agent:metal:ir"], "ligand_node_ids": ["ligand-1"], "reagent_node_ids": [], "other_conditions": [], "conflicts": []},
        "results": {"yield_percent": _field(95), "ee_percent": _field(98), "dr": _field(None), "ddg": _field("2.7209529301")},
        "reaction_type_compatibility": "REACTION_TYPE_COMPATIBLE", "structure_consistency_status": "REACTION_STRUCTURE_VALID", "source_event_ids": ["event-1"], "figure_ids": ["Scheme 2"],
        "evidence_refs": ["reaction-evidence"], "validation_status": "REACTION_VALID", "export_status": "READY_FOR_EXPORT", "blocking_statuses": [],
        "aho_fields": {"doi": {"value": doi, "evidence_refs": ["doi-evidence"], "confidence": 0.99}, "scaffold_type": {"value": "P,N type", "evidence_refs": ["scaffold-evidence"]}, "multi_scaffold_type": {"value": ["P,N type"], "evidence_refs": ["scaffold-evidence"]}, "dihedral_tag": {"value": [-1, 1], "evidence_refs": ["dihedral-evidence"]}, "match_pattern": {"value": "[C:1],[C:2]", "evidence_refs": ["pattern-evidence"]}, "match_pattern_back": {"value": "[C:2],[C:1]", "evidence_refs": ["pattern-evidence"]}, "match_index": {"value": [[2, 6], [9, 13]], "evidence_refs": ["index-evidence"]}, "olefin_type": {"value": "tri-sub", "evidence_refs": ["olefin-evidence"]}},
        "source_order": 1, "page_number": 2, "compound_label": label,
    }


def _write_inputs(tmp_path: Path, graph: dict) -> dict[str, Path]:
    paths = {"graph": tmp_path / "reaction_graph.json", "report": tmp_path / "graph_build_report.json", "queue": tmp_path / "graph_review_queue.json", "reference": tmp_path / "aho_reference.csv"}
    paths["graph"].write_text(json.dumps(graph), encoding="utf-8")
    paths["report"].write_text(json.dumps({"graph_status": "GRAPH_COMPLETE"}), encoding="utf-8")
    paths["queue"].write_text(json.dumps({"queue": [{"object_id": "review-1", "statuses": ["REVIEW_REQUIRED"]}]}), encoding="utf-8")
    with paths["reference"].open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\r\n").writerow(list(CSV_HEADERS))
    return paths


def _run(tmp_path: Path, graph: dict):
    paths = _write_inputs(tmp_path, graph)
    return AhoCsvExporter(AhoExportSettings(paths["graph"], paths["report"], paths["queue"], paths["reference"], force=True)).run(
        context=RunContext("aho", tmp_path / "run", {}), dependencies={}, input_fingerprint="fixture"
    )


def test_aho_export_header_is_the_frozen_user_contract():
    assert list(CSV_HEADERS) == EXPECTED_AHO_HEADERS


def test_aho_export_matches_frozen_20_column_contract_and_preserves_values(tmp_path: Path):
    nodes = [
        _node("reactant-1", "2a", "C/C=C\\C"), _node("product-1", "3a", "CC(C)C"),
        _node("reactant-2", "2b", "CC"),
        _node("solvent-1", "DCM", "ClCCl"), _node("solvent-2", "THF", "C1CCOC1"), _node("ligand-1", "L1", "P(C)(C)C"), _node("catalyst-1", "Ir-cat", "[Ir+]"), _node("agent:metal:ir", "Ir", "", formal=False),
    ]
    reaction = _reaction("R001", "reactant-1", "product-1")
    reaction["participants"].append({"node_id": "reactant-2", "role": "REACTANT", "coefficient": None, "mapping_source": "fixture", "evidence_refs": ["participant-r2"], "binding_status": "PARTICIPANT_BINDING_CONFIRMED"})
    result = _run(tmp_path, {"document_id": "paper", "source_paths": {"chemical_semantics": "semantics.json"}, "compound_nodes": nodes, "reaction_nodes": [reaction], "relations": [], "routes": []})
    assert result.status is ModuleStatus.REVIEW_REQUIRED  # queue object remains outside the formal CSV.
    data = result.artifact["data"]
    assert data["report"]["validation_pass"] is True
    assert data["report"]["physical_column_count"] == 20
    with Path(data["outputs"]["aho_dataset_csv"]).open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0] == list(CSV_HEADERS) and len(rows[1]) == 20
    assert rows[1][0] == "C/C=C\\C.CC" and rows[1][2] == "ClCCl.C1CCOC1" and rows[1][3] == ""
    assert rows[1][4] == "Ir" and rows[1][11] == "0.98" and rows[1][13] == "['P,N type']"
    assert rows[1][14] == "-1,1" and rows[1][17] == "[2,6],[9,13]" and rows[1][19] == "10.1002/chem.201200907"
    assert Path(data["outputs"]["aho_dataset_csv"]).read_bytes().startswith(b"Reactant SMILES,")
    assert b"\n" not in Path(data["outputs"]["aho_dataset_csv"]).read_bytes().replace(b"\r\n", b"")
    assert b'"[C:1],[C:2]"' in Path(data["outputs"]["aho_dataset_csv"]).read_bytes()
    with Path(data["outputs"]["provenance_csv"]).open("r", encoding="utf-8", newline="") as handle:
        assert len(list(csv.DictReader(handle))) == 20
    with Path(data["outputs"]["delivery_rows_jsonl"]).open("r", encoding="utf-8") as handle:
        delivery_rows = [json.loads(line) for line in handle if line.strip()]
    assert len(delivery_rows) == 1
    assert delivery_rows[0]["reaction_id"] == "R001"
    assert delivery_rows[0]["fields"]["Reactant SMILES"]["value"] == "C/C=C\\C.CC"
    assert len(delivery_rows[0]["source_row_sha256"]) == 64
    manifest = json.loads(Path(data["outputs"]["delivery_manifest_json"]).read_text(encoding="utf-8"))
    assert manifest["delivery_status"] == "SEALED_WITH_EXTERNAL_REVIEW_PENDING"
    assert manifest["coverage"]["validation_pass"] is True
    assert manifest["outputs"]["delivery_rows_jsonl"]["sha256"] == hashlib.sha256(
        Path(data["outputs"]["delivery_rows_jsonl"]).read_bytes()
    ).hexdigest()


def test_aho_export_blocks_bad_doi_and_never_emits_review_objects(tmp_path: Path):
    nodes = [_node("reactant-1", "2a", "CC"), _node("product-1", "3a", "CCC")]
    bad = _reaction("R001", "reactant-1", "product-1", doi="10.1002/chem.201200907\ufffdgarbled")
    result = _run(tmp_path, {"document_id": "paper", "source_paths": {}, "compound_nodes": nodes, "reaction_nodes": [bad], "relations": [], "routes": []})
    data = result.artifact["data"]
    assert data["report"]["exported_rows"] == 0
    assert any("DOI does not pass" in reason for item in data["blocked_records"] for reason in item["reasons"])
    with Path(data["outputs"]["aho_dataset_csv"]).open("r", encoding="utf-8", newline="") as handle:
        assert list(csv.reader(handle)) == [list(CSV_HEADERS)]


def test_aho_export_uses_frozen_contract_without_an_external_reference(tmp_path: Path):
    nodes = [_node("reactant-1", "2a", "CC"), _node("product-1", "3a", "CCC")]
    paths = _write_inputs(tmp_path, {"document_id": "paper", "source_paths": {}, "compound_nodes": nodes, "reaction_nodes": [_reaction("R001", "reactant-1", "product-1")], "relations": [], "routes": []})
    result = AhoCsvExporter(
        AhoExportSettings(paths["graph"], paths["report"], paths["queue"], reference_csv_path=None, force=True)
    ).run(context=RunContext("aho", tmp_path / "run-no-reference", {}), dependencies={}, input_fingerprint="fixture")
    assert result.artifact["data"]["report"]["headers_match_contract"] is True
    assert result.artifact["data"]["report"]["headers_match_external_reference"] is True


def test_aho_export_refuses_to_replace_an_existing_sealed_delivery(tmp_path: Path):
    nodes = [_node("reactant-1", "2a", "CC"), _node("product-1", "3a", "CCC")]
    paths = _write_inputs(tmp_path, {"document_id": "paper", "source_paths": {}, "compound_nodes": nodes, "reaction_nodes": [_reaction("R001", "reactant-1", "product-1")], "relations": [], "routes": []})
    context = RunContext("aho", tmp_path / "run-sealed", {})
    settings = AhoExportSettings(paths["graph"], paths["report"], paths["queue"], paths["reference"], resume=False, force=True)
    first = AhoCsvExporter(settings).run(context=context, dependencies={}, input_fingerprint="fixture")
    dataset = Path(first.artifact["data"]["outputs"]["aho_dataset_csv"])
    original_bytes = dataset.read_bytes()

    second = AhoCsvExporter(settings).run(context=context, dependencies={}, input_fingerprint="fixture")

    assert second.status is ModuleStatus.FAILED
    assert any(item["code"] == "DELIVERY_OUTPUT_EXISTS" for item in second.artifact["issues"])
    assert dataset.read_bytes() == original_bytes


def test_aho_export_keeps_textual_condition_evidence_without_serializing_name_as_smiles(tmp_path: Path):
    nodes = [
        _node("reactant-1", "2a", "CC"), _node("product-1", "3a", "CCC"),
        _node("agent:metal:cu", "Cu", "", formal=False),
        _node("agent:solvent:tbuoh", "tBuOH", "", formal=False),
    ]
    reaction = _reaction("R001", "reactant-1", "product-1")
    reaction["conditions"].update({
        "solvent_node_ids": ["agent:solvent:tbuoh"],
        "additive_node_ids": [], "catalyst_node_ids": ["agent:metal:cu"], "ligand_node_ids": [], "reagent_node_ids": [],
    })
    result = _run(tmp_path, {"document_id": "paper", "source_paths": {}, "compound_nodes": nodes, "reaction_nodes": [reaction], "relations": [], "routes": []})
    data = result.artifact["data"]
    with Path(data["outputs"]["aho_dataset_csv"]).open("r", encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert row["Metal"] == "Cu"
    assert row["Solvent SMILES"] == ""
    with Path(data["outputs"]["provenance_csv"]).open("r", encoding="utf-8", newline="") as handle:
        solvent_provenance = next(item for item in csv.DictReader(handle) if item["output_column"] == "Solvent SMILES")
    assert solvent_provenance["missing_reason"] == "TEXT_EVIDENCE_PRESENT_STRUCTURE_UNRELEASED"


def test_aho_export_uses_natural_compound_sorting(tmp_path: Path):
    nodes: list[dict] = []
    reactions: list[dict] = []
    for label in ("2aa", "2z", "2ab"):
        rid = f"R-{label}"
        reactant, product = f"r-{label}", f"p-{label}"
        nodes.extend([_node(reactant, label, "CC"), _node(product, f"3{label[1:]}", "CCC")])
        reaction = _reaction(rid, reactant, product, label=label, doi=f"10.1000/{label}")
        reaction["source_order"] = 1
        reaction["reaction_id"] = "R-same"
        reaction["source_reaction_ids"] = [rid]
        reactions.append(reaction)
    result = _run(tmp_path, {"document_id": "paper", "source_paths": {}, "compound_nodes": nodes, "reaction_nodes": reactions, "relations": [], "routes": []})
    with Path(result.artifact["data"]["outputs"]["aho_dataset_csv"]).open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))[1:]
    assert [row[-1] for row in rows] == ["10.1000/2z", "10.1000/2aa", "10.1000/2ab"]


def test_aho_export_rejects_manually_injected_unconfirmed_stereo_smiles(tmp_path: Path):
    reactant = _node("reactant-1", "2a", "C[C@H](F)Cl")
    product = _node("product-1", "3a", "CC")
    reactant["stereo_status"] = "STEREO_UNRESOLVED"
    result = _run(tmp_path, {"document_id": "paper", "source_paths": {}, "compound_nodes": [reactant, product], "reaction_nodes": [_reaction("R001", "reactant-1", "product-1")], "relations": [], "routes": []})
    assert result.artifact["data"]["report"]["exported_rows"] == 0
    assert any("STEREO_EVIDENCE_NOT_RELEASED_FOR_CSV" in reason for item in result.artifact["data"]["blocked_records"] for reason in item["reasons"])
