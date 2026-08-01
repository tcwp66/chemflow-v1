from __future__ import annotations

import csv
import json
from pathlib import Path

from PIL import Image

from chem_workflow.modules.structure_identity import StructureIdentityResolver, StructureIdentitySettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def _image(path: Path, color: str = "white") -> None:
    Image.new("RGB", (160, 120), color).save(path)


def _write(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _inputs(tmp_path: Path, *, visual_pass: bool = True, stereo: str = "STEREO_NOT_APPLICABLE") -> dict[str, Path]:
    crop = tmp_path / "structure_crop.png"
    figure = tmp_path / "figure.png"
    render = tmp_path / "render.png"
    _image(crop); _image(figure); _image(render)
    structure_id = "structure:seg-1"
    visual_checks = {
        "scaffold_match": visual_pass, "atom_elements_match": visual_pass,
        "substituent_identity_match": visual_pass, "substituent_position_match": visual_pass,
        "bond_order_match": visual_pass, "aromaticity_match": visual_pass,
        "charge_match": visual_pass, "component_count_match": visual_pass,
        "abbreviation_match": visual_pass,
    }
    return {
        "crop": _write(tmp_path / "crop_qc.json", {"document_id": "paper", "crops": [{"segment_id": "seg-1", "status": "CROP_PASS", "release_to_ocsr": True, "selected_crop_path": str(crop)}]}),
        "segments": _write(tmp_path / "segments.json", {"document_id": "paper", "segments": [{"segment_id": "seg-1", "figure_id": "fig-1", "figure_object_id": "obj-1", "source_figure_path": str(figure), "page_number": 1, "bbox_figure": [1, 2, 100, 90], "structure_crop_path": str(crop)}]}),
        "ocsr": _write(tmp_path / "ocsr.json", {"document_id": "paper", "targets": [{"segment_id": "seg-1", "candidates": [{"candidate_id": "cand-1", "model": "MolScribe", "raw_smiles": "CCO", "raw_output": "CCO", "checkpoint_sha256": "weight-sha"}]}]}),
        "resolved": _write(tmp_path / "resolved.json", {"document_id": "paper", "structures": [{"structure_id": structure_id, "segment_id": "seg-1", "selected_candidate_id": "cand-1", "selected_smiles": "CCO", "comparison_status": "SINGLE_PRIMARY_RDKIT_PARSE_PASS", "evidence_refs": ["resolved-1"]}]}),
        "validated": _write(tmp_path / "validated.json", {"document_id": "paper", "validated_structures": [{"structure_id": structure_id, "segment_id": "seg-1", "parse_pass": True, "sanitize_pass": True, "release_connectivity": True, "release_stereo": stereo == "STEREO_NOT_APPLICABLE", "canonical_smiles_connectivity": "CCO", "canonical_smiles_isomeric": "CCO", "stereo_status": stereo, "rdkit_version": "2025.01", "evidence_refs": ["validated-1"]}]}),
        "visual": _write(tmp_path / "visual.json", {"document_id": "paper", "reviews": [{"structure_id": structure_id, "review_status": "VISUAL_REVIEW_PASS" if visual_pass else "VISUAL_REVIEW_FAIL", "visual_outcome": "VISUAL_EXACT_MATCH" if visual_pass else "VISUAL_MISMATCH", "stereo_match": None, "rendered_structure_path": str(render), "evidence_refs": ["visual-1"], **visual_checks}]}),
    }


def _run(tmp_path: Path, default_config, paths: dict[str, Path], **kwargs):
    return StructureIdentityResolver(
        StructureIdentitySettings(
            crop_qc_path=paths["crop"], structure_segments_path=paths["segments"],
            ocsr_candidates_path=paths["ocsr"], resolved_structures_path=paths["resolved"],
            validated_structures_path=paths["validated"], visual_structure_review_path=paths["visual"],
            **kwargs,
        )
    ).run(context=RunContext("identity", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_confirmed_structure_does_not_require_label_arrow_or_topology(tmp_path, default_config):
    paths = _inputs(tmp_path)
    result = _run(tmp_path, default_config, paths)
    assert result.status is ModuleStatus.SUCCESS
    record = result.artifact["data"]["structures"][0]
    assert record["structure_identity_status"] == "STRUCTURE_IDENTITY_CONFIRMED"
    assert record["label_binding_status"] == "LABEL_NOT_APPLICABLE"
    assert record["identity_binding_type"] == "FIGURE_OBJECT_COORDINATE"
    assert record["release_connectivity"] is True
    assert record["release_to_structure_output"] is True
    assert record["structure_output_status"] == "STRUCTURE_OUTPUT_CONFIRMED"
    assert record["release_to_mapping"] is True
    assert record["release_to_graph"] is False
    assert result.artifact["data"]["confirmed_without_label_count"] == 1
    assert result.artifact["data"]["structure_output_confirmed_count"] == 1
    pool_path = Path(result.artifact["data"]["outputs"]["confirmed_structure_pool"])
    assert pool_path.is_file()
    assert json.loads(pool_path.read_text(encoding="utf-8"))["data"]["structures"][0]["structure_object_id"] == "structure:seg-1"
    csv_path = Path(result.artifact["data"]["outputs"]["confirmed_structures_csv"])
    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["compound_label"] == ""
    assert rows[0]["canonical_smiles"] == "CCO"
    assert rows[0]["isomeric_smiles"] == "CCO"
    assert rows[0]["model_name"] == "MolScribe"
    assert rows[0]["release_to_structure_output"] == "True"
    assert rows[0]["release_to_graph"] == "False"
    assert rows[0]["release_to_formal_csv"] == "False"


def test_unnumbered_structure_can_bind_to_mapping_by_event_role_and_coordinates(
    tmp_path,
    default_config,
):
    paths = _inputs(tmp_path)
    payload = json.loads(paths["segments"].read_text(encoding="utf-8"))
    payload["segments"][0].update({
        "reaction_id": "scheme-2:event-II",
        "reaction_role": "PRODUCT",
        "alignment_status": "OBJECT_ALIGNMENT_CONFIRMED",
    })
    paths["segments"].write_text(json.dumps(payload), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)
    record = result.artifact["data"]["structures"][0]

    assert record["label_binding_status"] == "LABEL_NOT_APPLICABLE"
    assert record["compound_label"] is None
    assert record["identity_binding_type"] == "EVENT_ROLE_COORDINATE"
    assert record["event_role_identity"]["reaction_event_id"] == "scheme-2:event-II"
    assert record["reaction_role_status"] == "PRODUCT_ROLE_CONFIRMED"
    assert record["release_to_mapping"] is True
    assert record["release_to_graph"] is False
    assert record["release_to_formal_csv"] is False


def test_visual_mismatch_uses_recovery_without_releasing(tmp_path, default_config):
    result = _run(tmp_path, default_config, _inputs(tmp_path, visual_pass=False))
    record = result.artifact["data"]["structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["structure_identity_status"] == "STRUCTURE_IDENTITY_REVIEW_REQUIRED"
    assert "VISUAL_STRUCTURE_MISMATCH" in record["identity_issues"]
    assert record["release_to_structure_output"] is False
    assert record["release_to_graph"] is False
    queue_path = Path(result.artifact["data"]["outputs"]["structure_identity_recovery_queue"])
    queue = json.loads(queue_path.read_text(encoding="utf-8"))["data"]["queue"]
    assert any(item["required_next_action"] == "TARGETED_VISUAL_REVIEW" for item in queue)


def test_connectivity_only_identity_keeps_stereo_as_independent_gate(tmp_path, default_config):
    result = _run(tmp_path, default_config, _inputs(tmp_path, stereo="STEREO_UNRESOLVED"))
    record = result.artifact["data"]["structures"][0]
    assert record["structure_identity_status"] == "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"
    assert record["release_connectivity"] is True
    assert record["release_stereo"] is False
    assert record["release_to_structure_output"] is True
    assert record["structure_output_status"] == "STRUCTURE_OUTPUT_CONNECTIVITY_ONLY"
    assert record["release_to_graph"] is False
    csv_path = Path(result.artifact["data"]["outputs"]["confirmed_structures_csv"])
    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["canonical_smiles"] == "CCO"
    assert rows[0]["isomeric_smiles"] == ""
    assert rows[0]["release_to_graph"] == "False"
    assert rows[0]["release_to_formal_csv"] == "False"


def test_confirmed_image_stereo_record_is_consumed_from_current_records_contract(tmp_path, default_config):
    paths = _inputs(tmp_path, stereo="STEREO_VALID")
    visual = json.loads(paths["visual"].read_text(encoding="utf-8"))
    visual["reviews"][0]["stereo_match"] = True
    paths["visual"].write_text(json.dumps(visual), encoding="utf-8")
    paths["stereo"] = _write(
        tmp_path / "stereo_evidence.json",
        {
            "document_id": "paper",
            "records": [
                {
                    "structure_id": "structure:seg-1",
                    "stereo_status": "STEREO_IMAGE_CONFIRMED",
                    "evidence_status": "EVIDENCE_CONFIRMED",
                    "binding_status": "STEREO_LABEL_BOUND",
                    "release_stereo": True,
                    "release_to_graph": True,
                    "release_to_csv": True,
                    "evidence_refs": ["stereo-image-1"],
                }
            ],
        },
    )
    result = _run(tmp_path, default_config, paths, stereo_evidence_path=paths["stereo"])
    record = result.artifact["data"]["structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["structure_identity_status"] == "STRUCTURE_IDENTITY_CONFIRMED"
    assert record["stereo_status"] == "STEREO_CONFIRMED"
    assert record["stereo_evidence_status"] == "EVIDENCE_CONFIRMED"
    assert record["release_stereo"] is True
    assert "stereo-image-1" in record["evidence_refs"]


def test_mock_ocsr_candidate_cannot_enter_independent_structure_output(tmp_path, default_config):
    paths = _inputs(tmp_path)
    payload = json.loads(paths["ocsr"].read_text(encoding="utf-8"))
    payload["targets"][0]["candidates"][0]["model"] = "MockMolScribe"
    paths["ocsr"].write_text(json.dumps(payload), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)
    record = result.artifact["data"]["structures"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert record["release_to_structure_output"] is False
    assert "GENUINE_OCSR_OUTPUT_MISSING" in record["identity_issues"]
    csv_path = Path(result.artifact["data"]["outputs"]["confirmed_structures_csv"])
    with csv_path.open(encoding="utf-8", newline="") as handle:
        assert list(csv.DictReader(handle)) == []


def test_hash_bound_generator_candidate_store_joins_identity_without_release_shortcut(
    tmp_path, default_config
):
    paths = _inputs(tmp_path)
    # Keep the genuine OCSR artifact present for the frozen identity contract,
    # but make it non-admissible so the selected Generator candidate is the
    # only current candidate source.
    ocsr = json.loads(paths["ocsr"].read_text(encoding="utf-8"))
    ocsr["targets"][0]["candidates"][0]["model"] = "MockMolScribe"
    paths["ocsr"].write_text(json.dumps(ocsr), encoding="utf-8")

    candidate_id = "structure:seg-1:AI_STRUCTURE_GENERATOR:1:abc"
    resolved = json.loads(paths["resolved"].read_text(encoding="utf-8"))
    resolved["structures"][0].update({
        "selected_candidate_id": candidate_id,
        "selected_smiles": "CCO",
        "selection_source": "AI_STRUCTURE_GENERATOR",
        "comparison_status": "SINGLE_VALID_CANDIDATE",
    })
    paths["resolved"].write_text(json.dumps(resolved), encoding="utf-8")
    digest = "a" * 64
    paths["generator"] = _write(
        tmp_path / "generator_candidate_store.json",
        {
            "document_id": "paper",
            "candidate_store": [{
                "structure_id": "structure:seg-1",
                "segment_id": "seg-1",
                "request_sha256": digest,
                "receipt_sha256": "b" * 64,
                "source_crop": str(tmp_path / "structure_crop.png"),
                "source_crop_sha256": "c" * 64,
                "resolution_status": "SINGLE_VALID_CANDIDATE",
                "selected_candidate_id": candidate_id,
                "candidates": [{
                    "candidate_id": candidate_id,
                    "candidate_origin": "AI_STRUCTURE_GENERATOR",
                    "raw_smiles": "CCO",
                    "candidate_status": "RDKIT_VALID",
                    "release_authority": "NONE",
                }],
            }],
            "release_authority": "NONE",
        },
    )

    result = _run(
        tmp_path,
        default_config,
        paths,
        generator_candidate_store_path=paths["generator"],
    )
    record = result.artifact["data"]["structures"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["structure_identity_status"] == "STRUCTURE_IDENTITY_CONFIRMED"
    assert record["selected_candidate_id"] == candidate_id
    assert record["model_name"] == "AI_STRUCTURE_GENERATOR"
    assert record["model_checkpoint_sha256"] == "b" * 64
    assert record["release_to_structure_output"] is True
    assert record["release_to_graph"] is False
    assert record["release_to_formal_csv"] is False


def test_crop_change_stales_previous_confirmation_but_mapping_never_does(tmp_path, default_config):
    paths = _inputs(tmp_path)
    first = _run(tmp_path, default_config, paths)
    fingerprint_path = Path(first.artifact["data"]["outputs"]["structure_confirmation_fingerprints"])
    crop = Path(json.loads(paths["crop"].read_text(encoding="utf-8"))["crops"][0]["selected_crop_path"])
    _image(crop, "black")
    second = _run(tmp_path, default_config, paths, prior_confirmation_fingerprints_path=fingerprint_path)
    record = second.artifact["data"]["structures"][0]
    assert record["confirmation_status"] == "STRUCTURE_CONFIRMATION_STALE"
    assert record["structure_identity_status"] == "STRUCTURE_IDENTITY_REVIEW_REQUIRED"
    assert record["release_to_graph"] is False


def test_label_change_recomputes_mapping_without_invalidating_identity(tmp_path, default_config):
    paths = _inputs(tmp_path)
    mapping = tmp_path / "mapping.json"
    _write(mapping, {"document_id": "paper", "mappings": [{"figure_object_id": "obj-1", "compound_label": "A1", "reaction_role": "REACTANT", "evidence_refs": ["label-a"]}]})
    first = _run(tmp_path, default_config, paths, multimodal_mapping_path=mapping)
    first_record = first.artifact["data"]["structures"][0]
    _write(mapping, {"document_id": "paper", "mappings": [{"figure_object_id": "obj-1", "compound_label": "B7", "reaction_role": "REACTANT", "evidence_refs": ["label-b"]}]})
    second = _run(tmp_path, default_config, paths, multimodal_mapping_path=mapping)
    second_record = second.artifact["data"]["structures"][0]
    assert first_record["structure_identity_status"] == second_record["structure_identity_status"] == "STRUCTURE_IDENTITY_CONFIRMED"
    assert first_record["confirmation_fingerprint"] == second_record["confirmation_fingerprint"]
    assert second_record["compound_label"] == "B7"
    assert second_record["release_to_mapping"] is True
    assert second_record["release_to_graph"] is False
