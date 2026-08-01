from __future__ import annotations

import json

from chem_workflow.modules.entity_registry import EntityRegistry
from chem_workflow.io import sha256_value


def test_seed_registry_is_valid_but_name_only_entries_do_not_release_smiles():
    root = __import__("pathlib").Path(__file__).resolve().parents[2]
    registry = EntityRegistry([
        root / "knowledge_base" / "ligand_entity_registry.jsonl",
        root / "knowledge_base" / "catalyst_entity_registry.jsonl",
        root / "knowledge_base" / "condition_entity_registry.jsonl",
    ], root / "knowledge_base" / "doi_entity_bindings.jsonl")
    report = registry.validate()
    assert report.valid is True
    result = registry.resolve("BINAP", "10.1002/chem.201200907", entity_type="LIGAND")
    assert result["status"] == "DOI_ENTITY_BINDING_NOT_FOUND"
    assert result["canonical_smiles"] is None


def test_controlled_condition_structures_require_an_exact_doi_binding():
    root = __import__("pathlib").Path(__file__).resolve().parents[2]
    registry = EntityRegistry([
        root / "knowledge_base" / "ligand_entity_registry.jsonl",
        root / "knowledge_base" / "catalyst_entity_registry.jsonl",
        root / "knowledge_base" / "condition_entity_registry.jsonl",
    ], root / "knowledge_base" / "doi_entity_bindings.jsonl")
    solvent = registry.resolve("tBuOH", "10.1002/anie.202416313", entity_type="SOLVENT")
    additive = registry.resolve("tBuONa", "10.1002/anie.202416313", entity_type="ADDITIVE")
    ligand = registry.resolve("DTBM-GarPhos", "10.1002/anie.202416313", entity_type="LIGAND")
    assert solvent["canonical_smiles"] == "CC(C)(C)O"
    assert additive["canonical_smiles"] == "CC(C)(C)O.[Na]"
    assert ligand["binding_observed_name"] == "(R)-DTBM-GarPhos"
    assert set(solvent["binding_evidence_refs"]) == {
        "document-layout:blk-2ac7db95ef090e6e:table-1-footnote-e",
        "text-evidence-fb6ef71f5d0d03d1",
    }
    assert registry.resolve("tBuOH", "10.1002/example.12345", entity_type="SOLVENT")["canonical_smiles"] is None


def test_verified_doi_binding_requires_entity_structure_and_reviewed_signature(tmp_path):
    entities = tmp_path / "entities.jsonl"
    bindings = tmp_path / "bindings.jsonl"
    entity = {"entity_id": "ligand:test", "entity_type": "LIGAND", "canonical_name": "Test", "aliases": ["Test"], "canonical_smiles": "CC", "inchikey": "TEST-KEY", "structure_status": "EXTERNAL_STRUCTURE_REFERENCE", "evidence_refs": ["external:record"], "registry_version": "1"}
    entities.write_text(json.dumps(entity) + "\n", encoding="utf-8")
    signature = sha256_value({"entity_id": entity["entity_id"], "canonical_smiles": entity["canonical_smiles"], "inchikey": entity["inchikey"]})
    bindings.write_text(json.dumps({"binding_id": "doi-binding:test", "entity_id": "ligand:test", "doi": "10.1000/test", "source_label": "L1", "observed_name": "Test", "page": 1, "figure_id": "Scheme 1", "block_id": "caption_1", "evidence_refs": ["paper:caption"], "binding_status": "DOI_ENTITY_VERIFIED", "structure_signature_sha256": signature, "reviewed_by": "reviewer-1", "binding_version": "1"}) + "\n", encoding="utf-8")
    registry = EntityRegistry(entities, bindings)
    assert registry.validate().valid is True
    assert registry.resolve("Test", "DOI: 10.1000/test", entity_type="LIGAND")["canonical_smiles"] == "CC"
