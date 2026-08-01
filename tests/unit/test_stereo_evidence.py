from __future__ import annotations

import json
from pathlib import Path

import sys

from PIL import Image

from chem_workflow.modules.stereo_evidence import JsonCommandStereoAuditor, StereoEvidenceResolver, StereoEvidenceSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class ControlledStereoAuditor:
    def __init__(self, descriptor: str | None = "R", *, double_descriptor: str | None = None) -> None:
        self.descriptor = descriptor
        self.double_descriptor = double_descriptor

    def provenance_config(self) -> dict[str, object]:
        return {"name": "controlled-rdkit-stereo", "checkpoint_hash": None}

    def audit(self, smiles: str) -> dict[str, object]:
        del smiles
        assigned = [] if self.descriptor is None else [{"atom_index": 1, "descriptor": self.descriptor}]
        double_bonds = [] if self.double_descriptor is None else [{"bond_index": 1, "begin_atom_index": 1, "end_atom_index": 2, "descriptor": self.double_descriptor}]
        return {
            "status": "SUCCESS", "rdkit_version": "controlled", "potential_stereocenters": assigned or [{"atom_index": 1, "descriptor": "?"}],
            "assigned_stereocenters": assigned, "unassigned_stereocenters": [] if assigned else [{"atom_index": 1, "descriptor": "?"}],
            "double_bonds": double_bonds, "stereo_type": "DOUBLE_BOND" if double_bonds else "TETRAHEDRAL", "png_base64": None,
        }


def _write_json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _inputs(tmp_path: Path, text: str, *, visual_status: str = "UNRESOLVED", visual_match: bool | None = None, geometry_confirmed: bool = False, si_text: str | None = None) -> tuple[dict[str, Path], tuple[Path, ...]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    document_id = "paper"
    layout = _write_json(tmp_path / "layout.json", {"document_id": document_id, "pages": [{"page_number": 1, "text_blocks": [{"block_id": "text-1", "bbox": [1, 2, 3, 4], "source_type": "NATIVE_TEXT", "content": text}], "captions": [], "table_blocks": []}]})
    semantics = _write_json(tmp_path / "semantics.json", {"document_id": document_id, "evidence_records": []})
    mapping = _write_json(tmp_path / "mapping.json", {"document_id": document_id, "mappings": []})
    resolved = _write_json(tmp_path / "resolved.json", {"document_id": document_id, "structures": [{"structure_id": "s1", "segment_id": "seg-1", "compound_label": "2a"}]})
    validated = _write_json(tmp_path / "validated.json", {"document_id": document_id, "structures": [{"structure_id": "s1", "segment_id": "seg-1", "compound_label": "2a", "canonical_smiles_isomeric": "C[C@H](F)Cl", "release_connectivity": True, "release_stereo": False, "evidence_refs": ["validation-s1"]}]})
    crop = tmp_path / "structure.png"
    Image.new("RGB", (16, 16), "white").save(crop)
    geometry = (
        [
            {
                "anchor_id": "anchor:stereo:1",
                "status": "CONFIRMED",
                "geometry_type": "WEDGE_HASH",
                "source_region": [1, 1, 12, 12],
                "render_region": [2, 2, 14, 14],
                "source_mark": "SOLID_WEDGE",
                "render_mark": "HASHED_WEDGE",
                "configuration_relation": "SAME_CONFIGURATION",
                "local_relationship_description": "the marked bond preserves the same local stereochemical relationship at the shared attachment environment",
                "confidence": 0.9,
            }
        ]
        if geometry_confirmed
        else []
    )
    visual = _write_json(tmp_path / "visual.json", {"document_id": document_id, "reviews": [{"structure_id": "s1", "visual_stereo_status": visual_status, "visual_stereo_pass": visual_status == "PASS", "stereo_match": visual_match, "stereo_review_status": "STEREO_VISUAL_PASS" if geometry_confirmed else "STEREO_UNRESOLVED", "stereo_geometry_observations": geometry, "evidence_refs": ["visual-s1"], "review_bundle_path": None, "original_crop_path": None, "structure_crop_path": str(crop), "context_crop_path": None, "visual_outcome": "NOT_REVIEWED", "review_status": "NOT_REVIEWED"}]})
    si_paths: tuple[Path, ...] = ()
    if si_text is not None:
        si = tmp_path / "si.txt"
        si.write_text(si_text, encoding="utf-8")
        si_paths = (si,)
    return {"layout": layout, "semantics": semantics, "mapping": mapping, "resolved": resolved, "validated": validated, "visual": visual}, si_paths


def _run(tmp_path: Path, default_config, text: str, *, descriptor: str | None = "R", double_descriptor: str | None = None, visual_status: str = "UNRESOLVED", visual_match: bool | None = None, geometry_confirmed: bool = False, si_text: str | None = None, require_complete: bool = True):
    paths, si_paths = _inputs(tmp_path, text, visual_status=visual_status, visual_match=visual_match, geometry_confirmed=geometry_confirmed, si_text=si_text)
    module = StereoEvidenceResolver(
        StereoEvidenceSettings(paths["layout"], paths["semantics"], paths["mapping"], paths["resolved"], paths["validated"], paths["visual"], si_text_paths=si_paths, require_complete_stereo_for_graph=require_complete),
        auditor=ControlledStereoAuditor(descriptor, double_descriptor=double_descriptor),
    )
    return module.run(context=RunContext("stereo", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_explicit_text_r_is_bound_compared_to_cip_and_released(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "Product 2a was assigned as the R enantiomer.")
    record = result.artifact["data"]["records"][0]
    assert result.status is ModuleStatus.SUCCESS
    assert record["document_descriptor"] == record["rdkit_descriptor"] == "R"
    assert record["stereo_status"] == "STEREO_TEXT_CONFIRMED"
    assert record["release_stereo"] is True


def test_si_systematic_name_can_bind_s_without_using_model_guess(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "No stereochemical information in main text.", descriptor="S", si_text="2a: (S)-2-bromo-1-phenylethanol")
    record = result.artifact["data"]["records"][0]
    assert record["stereo_status"] == "STEREO_TEXT_CONFIRMED"
    assert record["si_evidence"][0]["evidence_type"] == "SI_SYSTEMATIC_NAME"


def test_ee_and_optical_rotation_are_nonreleasing(tmp_path, default_config) -> None:
    ee = _run(tmp_path / "ee", default_config, "Product 2a was obtained in 98% ee.")
    rotation = _run(tmp_path / "rotation", default_config, "Product 2a had optical rotation [α]D = +10.")
    assert ee.artifact["data"]["records"][0]["stereo_status"] == "EE_ONLY_INSUFFICIENT"
    assert rotation.artifact["data"]["records"][0]["stereo_status"] == "OPTICAL_ROTATION_INSUFFICIENT"
    assert not ee.artifact["data"]["records"][0]["release_stereo"]
    assert not rotation.artifact["data"]["records"][0]["release_stereo"]


def test_text_cip_conflict_and_missing_smiles_stereo_are_blocked(tmp_path, default_config) -> None:
    conflict = _run(tmp_path / "conflict", default_config, "Product 2a was assigned as the R enantiomer.", descriptor="S")
    missing = _run(tmp_path / "missing", default_config, "Product 2a was assigned as the R enantiomer.", descriptor=None)
    assert conflict.artifact["data"]["records"][0]["stereo_status"] == "STEREO_DESCRIPTOR_CONFLICT"
    assert missing.artifact["data"]["records"][0]["stereo_status"] == "STEREO_MISSING_IN_SMILES"


def test_ligand_r_and_ambiguous_multi_label_never_bind_target(tmp_path, default_config) -> None:
    ligand = _run(tmp_path / "ligand", default_config, "With (R)-DTBM-GarPhos, product 2a was isolated.")
    ambiguous = _run(tmp_path / "ambiguous", default_config, "Compounds 2a and 2b were obtained as the (R) products.")
    assert ligand.artifact["data"]["records"][0]["document_descriptor"] is None
    assert ligand.artifact["data"]["records"][0]["stereo_status"] == "STEREO_UNRESOLVED"
    assert ambiguous.artifact["data"]["records"][0]["binding_status"] == "STEREO_LABEL_BINDING_AMBIGUOUS"


def test_image_confirmation_and_cut_wedge_have_distinct_safe_states(tmp_path, default_config) -> None:
    image = _run(tmp_path / "image", default_config, "No stereochemical information.", visual_status="PASS", visual_match=True, geometry_confirmed=True)
    cut = _run(tmp_path / "cut", default_config, "No stereochemical information.", visual_status="UNRESOLVED")
    assert image.artifact["data"]["records"][0]["stereo_status"] == "STEREO_IMAGE_CONFIRMED"
    assert image.artifact["data"]["records"][0]["release_stereo"] is True
    assert image.artifact["data"]["records"][0]["binding_status"] == "STEREO_LABEL_BOUND"
    assert image.artifact["data"]["records"][0]["image_evidence"][0]["bbox"] == [1, 1, 12, 12]
    assert cut.artifact["data"]["records"][0]["stereo_status"] == "STEREO_UNRESOLVED"
    assert "IMAGE_STEREO_UNRESOLVED" in cut.artifact["data"]["records"][0]["reasons"]


def test_accepted_source_graph_wedge_is_retained_as_image_evidence(tmp_path, default_config) -> None:
    paths, _ = _inputs(tmp_path, "No stereochemical information.")
    visual = json.loads(paths["visual"].read_text(encoding="utf-8"))
    review = visual["reviews"][0]
    review.update(
        {
            "review_status": "VISUAL_REVIEW_PASS",
            "programmatic_connectivity_audit": {
                "status": "PROGRAMMATIC_SOURCE_GRAPH_PASS",
                "stereo_model_pass": True,
                "source_stereo_observations": [
                    {
                        "source_region": [1, 1, 12, 12],
                        "source_mark": "SOLID_WEDGE",
                        "source_atom_indices": [3, 4],
                        "source_atom_symbols": ["[C@H]", "O"],
                        "bond_index": 4,
                        "confidence": 0.91,
                    }
                ],
            },
        }
    )
    paths["visual"].write_text(json.dumps(visual), encoding="utf-8")
    module = StereoEvidenceResolver(
        StereoEvidenceSettings(paths["layout"], paths["semantics"], paths["mapping"], paths["resolved"], paths["validated"], paths["visual"]),
        auditor=ControlledStereoAuditor("R"),
    )
    result = module.run(context=RunContext("stereo-source-graph", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    record = result.artifact["data"]["records"][0]
    assert record["stereo_status"] == "STEREO_IMAGE_CONFIRMED"
    assert record["release_stereo"] is True
    assert record["image_evidence"][0]["source_type"] == "PROGRAMMATIC_SOURCE_GRAPH_AUDIT"


def test_axial_descriptor_requires_external_representation(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "Product 2a was assigned as the Ra atropisomer.")
    record = result.artifact["data"]["records"][0]
    assert record["stereo_type"] == "AXIAL"
    assert record["stereo_status"] == "AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED"
    assert not record["release_stereo"]


def test_explicit_ez_is_compared_as_double_bond_stereo(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "Compound 2a was obtained as the (E) isomer.", descriptor=None, double_descriptor="E", visual_status="PASS", visual_match=True)
    record = result.artifact["data"]["records"][0]
    assert record["stereo_type"] == "DOUBLE_BOND"
    assert record["document_descriptor"] == record["rdkit_descriptor"] == "E"
    assert record["release_stereo"] is True


def test_xray_without_a_comparable_descriptor_never_releases(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "The structure of compound 2a was determined by X-ray crystallography.")
    record = result.artifact["data"]["records"][0]
    assert record["xray_evidence"][0]["evidence_type"] == "XRAY_CONFIRMED"
    assert record["document_descriptor"] is None
    assert record["release_stereo"] is False


def test_xray_with_direct_r_descriptor_is_high_confidence_evidence(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "Compound 2a was assigned as the R enantiomer by X-ray crystallography.")
    record = result.artifact["data"]["records"][0]
    assert record["xray_evidence"][0]["descriptor"] == "R"
    assert record["xray_evidence"][0]["confidence"] == 0.99
    assert record["release_stereo"] is True


def test_connectivity_only_mode_does_not_claim_isomeric_release(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "No stereochemical information.", require_complete=False)
    record = result.artifact["data"]["records"][0]
    assert record["release_connectivity"] is True
    assert record["release_stereo"] is False
    assert record["release_to_graph"] is True


def test_each_record_contains_page_bbox_and_source_provenance(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, "Product 2a was assigned as the R enantiomer.")
    evidence = result.artifact["data"]["records"][0]["text_evidence"][0]
    assert evidence["page"] == 1
    assert evidence["bbox"] == [1, 2, 3, 4]
    assert evidence["source_type"] == "NATIVE_TEXT"
    assert evidence["evidence_text"]


def test_real_rdkit_runner_assigns_cip_and_writes_stereo_render() -> None:
    root = Path(__file__).resolve().parents[2]
    result = JsonCommandStereoAuditor((sys.executable, str(root / "tools" / "local_rdkit_stereo_audit_runner.py"))).audit("C[C@H](F)Cl")
    assert result["status"] == "SUCCESS"
    assert result["assigned_stereocenters"]
    assert result["assigned_stereocenters"][0]["descriptor"] in {"R", "S"}
    assert isinstance(result["png_base64"], str) and result["png_base64"]
