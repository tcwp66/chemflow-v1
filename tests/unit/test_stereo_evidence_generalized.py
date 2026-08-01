"""Generic regression matrix for the formal stereochemistry evidence gate.

Every example is synthetic: no DOI, paper title, page number, Scheme label, or
compound identifier from a real paper is embedded in the production resolver.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from chem_workflow.modules.stereo_evidence import StereoEvidenceResolver, StereoEvidenceSettings
from chem_workflow.orchestration.run_context import RunContext


class Audit:
    def __init__(self, kind: str = "TETRAHEDRAL", descriptor: str | None = "R") -> None:
        self.kind = kind
        self.descriptor = descriptor

    def provenance_config(self) -> dict[str, object]:
        return {"name": "generic-audit"}

    def audit(self, smiles: str) -> dict[str, object]:
        del smiles
        if isinstance(self.descriptor, list):
            assigned = [
                {"atom_index": index, "descriptor": descriptor}
                for index, descriptor in enumerate(self.descriptor, start=1)
            ]
            return {
                "status": "SUCCESS",
                "stereo_type": "TETRAHEDRAL",
                "potential_stereocenters": assigned,
                "assigned_stereocenters": assigned,
                "unassigned_stereocenters": [],
                "double_bonds": [],
                "potential_double_bonds": [],
                "png_base64": None,
            }
        if self.kind == "NONE":
            return {"status": "SUCCESS", "stereo_type": "NONE", "potential_stereocenters": [], "assigned_stereocenters": [], "unassigned_stereocenters": [], "double_bonds": [], "potential_double_bonds": [], "png_base64": None}
        if self.kind == "DOUBLE_BOND":
            bonds = [] if self.descriptor is None else [{"bond_index": 1, "begin_atom_index": 1, "end_atom_index": 2, "descriptor": self.descriptor}]
            return {"status": "SUCCESS", "stereo_type": "DOUBLE_BOND", "potential_stereocenters": [], "assigned_stereocenters": [], "unassigned_stereocenters": [], "double_bonds": bonds, "potential_double_bonds": bonds or [{"bond_index": 1}], "png_base64": None}
        assigned = [] if self.descriptor is None else [{"atom_index": 1, "descriptor": self.descriptor}]
        return {"status": "SUCCESS", "stereo_type": "TETRAHEDRAL", "potential_stereocenters": assigned or [{"atom_index": 1, "descriptor": "?"}], "assigned_stereocenters": assigned, "unassigned_stereocenters": [] if assigned else [{"atom_index": 1, "descriptor": "?"}], "double_bonds": [], "potential_double_bonds": [], "png_base64": None}


def _write(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _run(tmp_path: Path, default_config: dict, *, text: str, kind: str = "TETRAHEDRAL", descriptor: str | None = "R", label: str | None = "Q7", component_type: str = "SINGLE_COMPONENT", geometry: bool = False, si_layout_text: str | None = None, upstream_stereo_status: str | None = None):
    document_id = "generic-paper"
    crop = tmp_path / "crop.png"
    Image.new("RGB", (12, 12), "white").save(crop)
    layout = _write(tmp_path / "layout.json", {"document_id": document_id, "pages": [{"page_number": 1, "text_blocks": [{"block_id": "main-1", "bbox": [0, 0, 5, 5], "source_type": "NATIVE_TEXT", "content": text}], "captions": [], "table_blocks": []}]})
    semantics = _write(tmp_path / "semantics.json", {"document_id": document_id, "evidence_records": []})
    mapping = _write(tmp_path / "mapping.json", {"document_id": document_id, "mappings": []})
    topology = _write(tmp_path / "topology.json", {"document_id": document_id, "figure_reactions": []})
    resolved = _write(tmp_path / "resolved.json", {"document_id": document_id, "structures": [{"structure_id": "s-generic", "segment_id": "seg-generic", "compound_label": label, "aliases": ["generic target"]}]})
    validated = _write(tmp_path / "validated.json", {"document_id": document_id, "structures": [{"structure_id": "s-generic", "segment_id": "seg-generic", "compound_label": label, "canonical_smiles_isomeric": "C[C@H](F)Cl", "release_connectivity": True, "release_stereo": False, "component_type": component_type, "stereo_status": upstream_stereo_status, "evidence_refs": ["validated"]}]})
    observation = ([{"anchor_id": "anchor:stereo:1", "status": "CONFIRMED", "geometry_type": "WEDGE_HASH", "source_region": [1, 1, 10, 10], "render_region": [1, 1, 10, 10], "source_mark": "SOLID_WEDGE", "render_mark": "HASHED_WEDGE", "configuration_relation": "SAME_CONFIGURATION", "local_relationship_description": "the marked bond preserves the same local stereochemical relationship at the shared attachment environment", "confidence": 0.9}] if geometry else [])
    visual = _write(tmp_path / "visual.json", {"document_id": document_id, "reviews": [{"structure_id": "s-generic", "structure_crop_path": str(crop), "visual_stereo_status": "PASS" if geometry else "UNRESOLVED", "stereo_review_status": "STEREO_VISUAL_PASS" if geometry else "STEREO_UNRESOLVED", "stereo_geometry_observations": observation, "evidence_refs": ["visual"]}]})
    si_paths: tuple[Path, ...] = ()
    if si_layout_text is not None:
        si = _write(tmp_path / "si_layout.json", {"document_id": "generic-si", "pages": [{"page_number": 1, "text_blocks": [{"block_id": "si-1", "bbox": [0, 0, 5, 5], "content": si_layout_text}], "captions": [], "table_blocks": []}]})
        si_paths = (si,)
    module = StereoEvidenceResolver(
        StereoEvidenceSettings(layout, semantics, mapping, resolved, validated, visual, reaction_topology_path=topology, si_document_layout_paths=si_paths),
        auditor=Audit(kind, descriptor),
    )
    result = module.run(context=RunContext("generic-stereo", tmp_path / "run", default_config), dependencies={}, input_fingerprint="generic")
    return result.artifact["data"]["records"][0]


@pytest.mark.parametrize(
    ("text", "kind", "descriptor", "expected_status", "expected_type"),
    [
        ("Target Q7 was assigned as the R enantiomer.", "TETRAHEDRAL", "R", "STEREO_TEXT_CONFIRMED", "EXPLICIT_TEXT_R"),
        ("Target Q7 was assigned as the S enantiomer.", "TETRAHEDRAL", "S", "STEREO_TEXT_CONFIRMED", "EXPLICIT_TEXT_S"),
        ("Target Q7 was assigned as the R enantiomer.", "TETRAHEDRAL", "S", "STEREO_DESCRIPTOR_CONFLICT", "EXPLICIT_TEXT_R"),
        ("Target Q7 was obtained in 97% ee.", "TETRAHEDRAL", "R", "EE_ONLY_INSUFFICIENT", "EE_ONLY"),
        ("Target Q7 gave dr 8:1.", "TETRAHEDRAL", "R", "STEREO_UNRESOLVED", "DR_ONLY"),
        ("Target Q7 had optical rotation [α]D +12.", "TETRAHEDRAL", "R", "OPTICAL_ROTATION_INSUFFICIENT", "OPTICAL_ROTATION_ONLY"),
        ("Target Q7 was compared with a known compound.", "TETRAHEDRAL", "R", "STEREO_UNRESOLVED", "KNOWN_COMPOUND_COMPARISON"),
        ("The structure of Q7 was assigned as R by X-ray crystallography.", "TETRAHEDRAL", "R", "STEREO_XRAY_CONFIRMED", "XRAY_CONFIRMED"),
        ("Target Q7 was obtained as the (E) isomer.", "DOUBLE_BOND", "E", "STEREO_TEXT_CONFIRMED", "EXPLICIT_TEXT_E"),
        ("Target Q7 was obtained as the (Z) isomer.", "DOUBLE_BOND", "Z", "STEREO_TEXT_CONFIRMED", "EXPLICIT_TEXT_Z"),
        ("Target Q7 was obtained as the (E) isomer.", "DOUBLE_BOND", "Z", "STEREO_DESCRIPTOR_CONFLICT", "EXPLICIT_TEXT_E"),
        ("No stereochemical declaration.", "NONE", None, "STEREO_NOT_APPLICABLE", None),
        ("No stereochemical declaration.", "TETRAHEDRAL", "R", "STEREO_UNRESOLVED", None),
        ("Target Q7 was assigned as the Ra atropisomer.", "TETRAHEDRAL", "R", "AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED", "EXPLICIT_TEXT_RA"),
        ("Target Q7 was assigned as the Sa atropisomer.", "TETRAHEDRAL", "R", "AXIAL_STEREO_EXTERNAL_REPRESENTATION_REQUIRED", "EXPLICIT_TEXT_SA"),
        ("Target Q7 and Q8 were obtained as the (R) products.", "TETRAHEDRAL", "R", "STEREO_UNRESOLVED", None),
        ("(R)-Ligand was used to prepare target Q7.", "TETRAHEDRAL", "R", "STEREO_UNRESOLVED", None),
        ("The product was assigned as R.", "TETRAHEDRAL", "R", "STEREO_UNRESOLVED", None),
        ("Target Q7 was assigned as the R enantiomer.", "TETRAHEDRAL", None, "STEREO_MISSING_IN_SMILES", "EXPLICIT_TEXT_R"),
        ("Target Q7 was assigned as the R enantiomer.", "TETRAHEDRAL", "R", "STEREO_TEXT_CONFIRMED", "EXPLICIT_TEXT_R"),
    ],
)
def test_generic_stereo_evidence_matrix(tmp_path, default_config, text, kind, descriptor, expected_status, expected_type) -> None:
    record = _run(tmp_path, default_config, text=text, kind=kind, descriptor=descriptor)
    assert record["stereo_status"] == expected_status
    if expected_type:
        assert expected_type in {item["evidence_type"] for item in [*record["text_evidence"], *record["si_evidence"], *record["xray_evidence"]]}


def test_si_layout_is_a_provenance_preserving_evidence_source(tmp_path, default_config) -> None:
    record = _run(tmp_path, default_config, text="No stereo text in main article.", descriptor="S", si_layout_text="Q7: (S)-generic systematic name")
    assert record["stereo_status"] == "STEREO_TEXT_CONFIRMED"
    evidence = record["si_evidence"][0]
    assert evidence["evidence_type"] == "SI_SYSTEMATIC_NAME"
    assert evidence["page"] == 1 and evidence["bbox"] == [0, 0, 5, 5]


def test_si_systematic_name_with_numeric_compound_label_is_bound_without_type_error(tmp_path, default_config) -> None:
    record = _run(
        tmp_path,
        default_config,
        text="No stereo text in main article.",
        descriptor="S",
        label="2a",
        si_layout_text="2a: (S)-generic systematic name",
    )
    assert record["stereo_status"] == "STEREO_TEXT_CONFIRMED"
    assert record["si_evidence"][0]["evidence_type"] == "SI_SYSTEMATIC_NAME"


def test_confirmed_geometry_is_consumed_but_not_converted_to_absolute_rs(tmp_path, default_config) -> None:
    record = _run(tmp_path, default_config, text="No stereo text.", descriptor="R", geometry=True)
    assert record["stereo_status"] == "STEREO_IMAGE_CONFIRMED"
    assert record["document_descriptor"] is None
    assert record["image_evidence"][0]["descriptor"] is None


def test_coordination_stereo_requires_external_representation(tmp_path, default_config) -> None:
    record = _run(tmp_path, default_config, text="Target Q7 was assigned as R.", component_type="METAL_COMPLEX")
    assert record["stereo_type"] == "COORDINATION"
    assert record["stereo_status"] == "COORDINATION_STEREO_UNRESOLVED"
    assert record["release_to_csv"] is False


def test_upstream_ocsr_stereo_conflict_cannot_be_downgraded_to_not_applicable(tmp_path, default_config) -> None:
    record = _run(tmp_path, default_config, text="No stereo text.", kind="NONE", descriptor=None, upstream_stereo_status="OCSR_STEREO_CONFLICT")
    assert record["stereo_status"] == "STEREO_UNRESOLVED"
    assert record["release_to_csv"] is False


def test_multicenter_systematic_name_requires_locant_to_atom_mapping(
    tmp_path,
    default_config,
) -> None:
    record = _run(
        tmp_path,
        default_config,
        text="Q7: (1R, 3R, 5R)-generic cyclic product",
        descriptor=["R", "S", "S"],
    )
    assert record["document_stereo_assignments"] == [
        {
            "source_locant": locant,
            "descriptor": "R",
            "evidence_ref": "document_layout:main-1",
        }
        for locant in ("1", "3", "5")
    ]
    assert record["assignment_mapping_status"] == "LOCANT_ATOM_MAP_REQUIRED"
    assert record["stereo_status"] == "STEREO_LOCANT_MAPPING_REQUIRED"
    assert record["descriptor_match"] is None
    assert record["release_stereo"] is False
