from __future__ import annotations

import json
from pathlib import Path

from chem_workflow.modules.multimodal_mapper import MultimodalMappingSettings, ReactionMultimodalMapper
from chem_workflow.modules.validator import JsonCommandRdkitValidationProvider, RdkitChemicalValidator, RdkitValidationSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def _event() -> dict[str, object]:
    return {
        "event_id": "event-standalone-hydrogenation",
        "reactant_labels": ["1"],
        "product_labels": ["2"],
        "reaction_type": "hydrogenation",
        "metal": [],
        "catalysts": [],
        "ligand": [],
        "solvents": [],
        "additives": [],
        "gases": [],
        "conditions": {},
        "figure_refs": ["Scheme 9"],
        "table_refs": [],
        "entry_refs": [],
        "field_confidences": {},
        "evidence_refs": ["text-event-standalone"],
        "coreference_status": "NOT_APPLICABLE",
        "status": "TEXT_CONFIRMED",
    }


def _semantic_scene() -> dict[str, object]:
    event = _event()
    return {
        "provisional_reaction_id": "semantic-scene-test",
        "text_event_id": event["event_id"],
        "topology_reaction_id": None,
        "figure_id": "scheme-9",
        "reactant_bindings": [
            {
                "figure_object_id": "object-1",
                "compound_label": "1",
                "reaction_role": "REACTANT",
                "text_event_id": event["event_id"],
                "mapping_evidence": ["text-event-standalone", "label-1"],
                "confidence": 0.98,
                "status": "MULTIMODAL_CONFIRMED",
                "label_status": "LABEL_PRESENT",
                "binding_basis": ["EXPLICIT_TEXT_REACTION_EVENT_ROLE", "UNIQUE_CONFIRMED_VISUAL_LABEL_BINDING"],
            }
        ],
        "product_bindings": [
            {
                "figure_object_id": "object-2",
                "compound_label": "2",
                "reaction_role": "PRODUCT",
                "text_event_id": event["event_id"],
                "mapping_evidence": ["text-event-standalone", "label-2"],
                "confidence": 0.98,
                "status": "MULTIMODAL_CONFIRMED",
                "label_status": "LABEL_PRESENT",
                "binding_basis": ["EXPLICIT_TEXT_REACTION_EVENT_ROLE", "UNIQUE_CONFIRMED_VISUAL_LABEL_BINDING"],
            }
        ],
        "conditions": {},
        "confidence": 0.98,
        "provenance_ids": ["text-event-standalone", "label-1", "label-2"],
        "status": "MULTIMODAL_CONFIRMED",
        "scene_kind": "SEMANTIC_SCENE",
        "semantic_scene_id": "semantic-scene-test",
        "semantic_role_evidence": {
            "status": "TEXT_REACTION_ROLE_CONFIRMED",
            "source_event_id": event["event_id"],
            "evidence_refs": ["text-event-standalone"],
        },
        "visual_topology_evidence": {
            "status": "NOT_AVAILABLE",
            "diagnostic_topology_reaction_ids": [],
            "evidence_refs": [],
            "reason": "NO_PHYSICAL_ARROW_REQUIRED",
        },
    }


def test_mapper_builds_template_free_scene_from_text_roles_and_visual_labels(tmp_path: Path, default_config) -> None:
    semantics_path = tmp_path / "semantics.json"
    topology_path = tmp_path / "topology.json"
    labels_path = tmp_path / "labels.json"
    semantics_path.write_text(json.dumps({"document_id": "scene-paper", "reaction_events": [_event()]}), encoding="utf-8")
    topology_path.write_text(
        json.dumps(
            {
                "document_id": "scene-paper",
                "figures": [{"figure_id": "scheme-9", "figure_refs": ["Scheme 9"], "page_number": 1, "page_bbox": [0, 0, 100, 100]}],
                "structure_objects": [
                    {"structure_object_id": "object-1", "figure_id": "scheme-9", "label_status": "LABEL_UNRESOLVED", "label_candidates": []},
                    {"structure_object_id": "object-2", "figure_id": "scheme-9", "label_status": "LABEL_UNRESOLVED", "label_candidates": []},
                ],
                "figure_reactions": [],
            }
        ),
        encoding="utf-8",
    )
    labels_path.write_text(
        json.dumps(
            {
                "document_id": "scene-paper",
                "bindings": [
                    {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "object-1", "figure_id": "scheme-9", "label_normalized": "1", "evidence_refs": ["label-1"]},
                    {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "object-2", "figure_id": "scheme-9", "label_normalized": "2", "evidence_refs": ["label-2"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    result = ReactionMultimodalMapper(
        MultimodalMappingSettings(
            chemical_semantics_path=semantics_path,
            reaction_topology_path=topology_path,
            figure_labels_path=labels_path,
        )
    ).run(
        context=RunContext("semantic-scene-mapping", tmp_path / "mapping-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.status is ModuleStatus.SUCCESS
    scene = result.artifact["data"]["provisional_reactions"][0]
    assert scene["scene_kind"] == "SEMANTIC_SCENE"
    assert scene["topology_reaction_id"] is None
    assert scene["semantic_role_evidence"]["status"] == "TEXT_REACTION_ROLE_CONFIRMED"
    assert scene["visual_topology_evidence"]["status"] == "NOT_AVAILABLE"
    assert [row["reaction_role"] for row in scene["reactant_bindings"] + scene["product_bindings"]] == ["REACTANT", "PRODUCT"]


def test_mapper_selects_one_member_of_an_explicit_scheme_group_by_observed_labels(tmp_path: Path, default_config) -> None:
    """Scheme 1 can have several image blocks; only 2a/3a coverage selects 1b."""

    semantics_path = tmp_path / "semantics.json"
    topology_path = tmp_path / "topology.json"
    labels_path = tmp_path / "labels.json"
    event = _event() | {"event_id": "event-2a-3a", "reactant_labels": ["2a"], "product_labels": ["3a"], "figure_refs": ["Scheme 1"], "evidence_refs": ["text-2a-3a", "caption-scheme-group"]}
    semantics_path.write_text(json.dumps({"document_id": "group-paper", "reaction_events": [event]}), encoding="utf-8")
    topology_path.write_text(
        json.dumps(
            {
                "document_id": "group-paper",
                "figures": [
                    {"figure_id": "scheme-1a", "figure_refs": ["Scheme 1"], "page_number": 1, "page_bbox": [0, 0, 100, 80]},
                    {"figure_id": "scheme-1b", "figure_refs": ["Scheme 1"], "page_number": 1, "page_bbox": [0, 80, 100, 160]},
                ],
                "structure_objects": [
                    {"structure_object_id": "object-2a", "figure_id": "scheme-1b", "label_status": "LABEL_UNRESOLVED", "label_candidates": []},
                    {"structure_object_id": "object-3a", "figure_id": "scheme-1b", "label_status": "LABEL_UNRESOLVED", "label_candidates": []},
                ],
                "figure_reactions": [],
            }
        ),
        encoding="utf-8",
    )
    labels_path.write_text(
        json.dumps(
            {
                "document_id": "group-paper",
                "bindings": [
                    {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "object-2a", "figure_id": "scheme-1b", "label_normalized": "2a", "evidence_refs": ["label-2a"]},
                    {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "object-3a", "figure_id": "scheme-1b", "label_normalized": "3a", "evidence_refs": ["label-3a"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    result = ReactionMultimodalMapper(
        MultimodalMappingSettings(
            chemical_semantics_path=semantics_path,
            reaction_topology_path=topology_path,
            figure_labels_path=labels_path,
        )
    ).run(
        context=RunContext("semantic-group-member", tmp_path / "mapping-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.SUCCESS
    scene = result.artifact["data"]["provisional_reactions"][0]
    assert scene["scene_kind"] == "SEMANTIC_SCENE"
    assert scene["figure_id"] == "scheme-1b"
    assert {row["compound_label"] for row in scene["reactant_bindings"] + scene["product_bindings"]} == {"2a", "3a"}


def test_rdkit_validator_accepts_semantic_scene_without_topology_direction(tmp_path: Path, default_config) -> None:
    root = Path(__file__).resolve().parents[2]
    paths = {
        "resolved": tmp_path / "resolved.json",
        "topology": tmp_path / "topology.json",
        "mapping": tmp_path / "mapping.json",
        "semantics": tmp_path / "semantics.json",
    }
    paths["resolved"].write_text(
        json.dumps(
            {
                "document_id": "scene-paper",
                "structures": [
                    {"structure_id": "structure-1", "segment_id": "segment-1", "compound_label": "1", "selected_candidate_id": "candidate-1", "selected_smiles": "C=CC", "selection_source": "DUAL_OCSR", "comparison_status": "DUAL_OCSR_EXACT_PASS", "stereo_status": "MATCH", "backrender_review_status": "NOT_REQUESTED", "human_review_status": "NOT_REVIEWED", "release_to_final": True, "evidence_refs": ["structure-1"]},
                    {"structure_id": "structure-2", "segment_id": "segment-2", "compound_label": "2", "selected_candidate_id": "candidate-2", "selected_smiles": "CCC", "selection_source": "DUAL_OCSR", "comparison_status": "DUAL_OCSR_EXACT_PASS", "stereo_status": "MATCH", "backrender_review_status": "NOT_REQUESTED", "human_review_status": "NOT_REVIEWED", "release_to_final": True, "evidence_refs": ["structure-2"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    paths["topology"].write_text(json.dumps({"document_id": "scene-paper", "figure_reactions": []}), encoding="utf-8")
    scene = _semantic_scene()
    paths["mapping"].write_text(
        json.dumps({"document_id": "scene-paper", "mappings": scene["reactant_bindings"] + scene["product_bindings"], "provisional_reactions": [scene]}),
        encoding="utf-8",
    )
    paths["semantics"].write_text(json.dumps({"document_id": "scene-paper", "entities": [], "reaction_events": [_event()]}), encoding="utf-8")
    provider = JsonCommandRdkitValidationProvider(
        (r"D:\ai4s\rdkit-demo-env\python.exe", str(root / "tools" / "local_rdkit_validation_runner.py")),
        timeout_seconds=60,
    )
    result = RdkitChemicalValidator(
        RdkitValidationSettings(
            resolved_structures_path=paths["resolved"],
            reaction_topology_path=paths["topology"],
            multimodal_mapping_path=paths["mapping"],
            chemical_semantics_path=paths["semantics"],
        ),
        provider=provider,
    ).run(
        context=RunContext("semantic-scene-rdkit", tmp_path / "rdkit-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.status is ModuleStatus.SUCCESS
    reaction = result.artifact["data"]["validated_reactions"][0]
    assert reaction["reaction_id"] == "semantic-scene-test"
    assert reaction["structure_consistency_status"] == "REACTION_STRUCTURE_VALID"
    assert reaction["release_to_graph"] is True
    assert reaction["provenance"]["topology_reaction_id"] is None
    assert reaction["provenance"]["participant_role_source"] == "TEXT_SEMANTIC_SCENE"
