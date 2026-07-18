from __future__ import annotations

import json

from chem_workflow.modules.entity_registry import EntityRegistry


def test_seed_registry_is_valid_but_name_only_entries_do_not_release_smiles():
    root = __import__("pathlib").Path(__file__).resolve().parents[2]
    registry = EntityRegistry([root / "knowledge_base" / "ligand_entity_registry.jsonl", root / "knowledge_base" / "catalyst_entity_registry.jsonl"], root / "knowledge_base" / "doi_entity_bindings.jsonl")
    report = registry.validate()
    assert report.valid is True
    result = registry.resolve("BINAP", "10.1002/chem.201200907", entity_type="LIGAND")
    assert result["status"] == "DOI_ENTITY_BINDING_NOT_FOUND"
    assert result["canonical_smiles"] is None


def test_verified_doi_binding_requires_entity_structure_and_reviewed_signature(tmp_path):
    entities = tmp_path / "entities.jsonl"
    bindings = tmp_path / "bindings.jsonl"
    entities.write_text(json.dumps({"entity_id": "ligand:test", "entity_type": "LIGAND", "canonical_name": "Test", "aliases": ["Test"], "canonical_smiles": "CC", "inchikey": "TEST-KEY", "structure_status": "EXTERNAL_STRUCTURE_REFERENCE", "evidence_refs": ["external:record"], "registry_version": "1"}) + "\n", encoding="utf-8")
    bindings.write_text(json.dumps({"binding_id": "doi-binding:test", "entity_id": "ligand:test", "doi": "10.1000/test", "source_label": "L1", "observed_name": "Test", "page": 1, "figure_id": "Scheme 1", "block_id": "caption_1", "evidence_refs": ["paper:caption"], "binding_status": "DOI_ENTITY_VERIFIED", "structure_signature_sha256": "a" * 64, "reviewed_by": "reviewer-1", "binding_version": "1"}) + "\n", encoding="utf-8")
    registry = EntityRegistry(entities, bindings)
    assert registry.validate().valid is True
    assert registry.resolve("Test", "DOI: 10.1000/test", entity_type="LIGAND")["canonical_smiles"] == "CC"
