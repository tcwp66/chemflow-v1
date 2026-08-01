from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from chem_workflow.io import atomic_write_json, load_json, sha256_file
from chem_workflow.cli import main
from chem_workflow.modules.visual_reviewer.file_exchange import (
    FILE_REVIEW_PROTOCOL,
    FILE_REVIEW_PROTOCOL_VERSION,
    FileReviewProtocolError,
    FileVisualReviewExporter,
    FileVisualReviewImporter,
    ImportedFileVisualReviewer,
)


def _bundle(tmp_path: Path, *, stereo: bool = False, structure_id: str = "structure-1") -> tuple[Path, dict]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    images: list[dict] = []
    for index, role in enumerate(("original_figure", "context_crop", "structure_crop", "rdkit_render")):
        path = tmp_path / f"{role}.png"
        Image.new("RGB", (40, 30), (index * 30, 100, 150)).save(path)
        images.append({"role": role, "path": str(path.resolve()), "sha256": sha256_file(path)})
    bundle = {
        "bundle_schema": "chem_workflow.visual_review_bundle",
        "bundle_version": "visual-review-v6-semantic-structural-audit",
        "review_id": f"visual:{structure_id}",
        "structure_id": structure_id,
        "structure_context": {"compound_label": "2a", "reaction_role": "reactant", "figure_id": "figure-1"},
        "images": images,
        "symbol_definitions": [],
        "validation_summary": {
            "formal_charge": 0,
            "fragment_count": 1,
            "component_type": "COMPLETE_SINGLE_STRUCTURE",
            "stereo_present": stereo,
            "render_source": "RDKit canonical 2D rendering",
        },
        "arbitration_summary": {
            "selection_eligible": True,
            "selection_reasoning_visible": False,
            "ocrs_model_origin_visible": False,
        },
        "required_checks": ["connectivity_review_status", "stereo_review_status", "depiction_equivalence_status", "anchor_comparisons", "subgraph_equivalence"],
        "review_output_contract": {
            "allowed_connectivity_statuses": ["CONNECTIVITY_VISUAL_PASS"],
            "forbidden": ["SMILES", "candidate selection", "release decision", "structure modification"],
        },
        "source_observation_task": {
            "image_roles": ["original_figure", "context_crop", "structure_crop"],
            "instructions": ["Read source first."],
            "output_contract": {"source_read_first": True, "ring_observation_fields": ["ring_id"], "source_anchor_observation_fields": ["anchor_id"]},
        },
        "candidate_comparison_task": {"image_roles": ["original_figure", "context_crop", "structure_crop", "rdkit_render"], "instructions": ["Compare after source observation."]},
        "topology_reference": {"comparison_principle": "compare graph relationships", "anchors": [{"anchor_id": "anchor:component:1", "anchor_type": "MOLECULAR_COMPONENT", "element_or_group": "component", "local_environment_signature": "whole_component", "evidence_bbox": None, "confidence": 1.0}, *([{ "anchor_id": "anchor:stereo:1", "anchor_type": "STEREO_CENTER_OR_BOND", "element_or_group": "stereo", "local_environment_signature": "rdkit_stereo_marking_present", "evidence_bbox": None, "confidence": 1.0}] if stereo else [])], "allowed_depiction_variants": ["DEPICTION_EQUIVALENT"], "subgraph_equivalence_policy": "only equivalent subgraphs may exchange"},
    }
    path = tmp_path / "blind_bundle.json"
    atomic_write_json(path, bundle)
    return path, bundle


def _completed_response(request: dict, *, stereo: bool = False) -> dict:
    return {
        "protocol": FILE_REVIEW_PROTOCOL,
        "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        "request_id": request["request_id"],
        "bundle_sha256": request["bundle_sha256"],
        "image_hashes": request["image_hashes"],
        "reviewer_id": "codex-reviewer-session-7",
        "reviewed_at": "2026-07-18T08:00:00+00:00",
        "review": {
            "source_aromaticity_observations": [],
            "source_anchor_observations": [{"anchor_id": "anchor:component:1", "source_region": [1, 1, 10, 10], "observed_feature": "whole component topology", "confidence": 0.93}],
            "stereo_geometry_observations": ([{"anchor_id": "anchor:stereo:1", "status": "CONFIRMED", "geometry_type": "WEDGE_HASH", "source_region": [1, 1, 10, 10], "render_region": [1, 1, 10, 10], "source_mark": "SOLID_WEDGE", "render_mark": "HASHED_WEDGE", "configuration_relation": "SAME_CONFIGURATION", "local_relationship_description": "the marked bond preserves the same local stereochemical relationship at the shared attachment environment", "confidence": 0.93}] if stereo else []),
            "semantic_evidence_assessments": [],
            "connectivity_review_status": "CONNECTIVITY_VISUAL_PASS",
            "stereo_review_status": "STEREO_VISUAL_PASS" if stereo else "STEREO_NOT_APPLICABLE",
            "depiction_equivalence_status": "DEPICTION_EQUIVALENT",
            "mismatch_categories": [],
            "anchor_comparisons": [{"anchor_id": "anchor:component:1", "source_region": [1, 1, 10, 10], "render_region": [1, 1, 10, 10], "local_relationship_description": "whole component retains atom and bond connectivity", "comparison_status": "MATCH", "confidence": 0.93}],
            "subgraph_equivalence": {"subgraph_equivalence_status": "NOT_APPLICABLE", "exchangeable_subgraph_pairs": [], "non_equivalent_subgraph_conflicts": []},
            "mismatch_evidence": [],
            "missing_in_render": [],
            "extra_in_render": [],
            "unexplained_differences": [],
            "confidence": 0.93,
            "reviewer_model": "independent-codex-multimodal",
            "prompt_version": request["prompt_version"],
        },
    }


def test_file_review_package_is_portable_blinded_and_hash_bound(tmp_path) -> None:
    bundle_path, bundle = _bundle(tmp_path)
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
    request = load_json(Path(exported["request_path"]))

    assert request["request_id"].startswith("vfr_")
    assert set(request["image_hashes"]) == {"original_figure", "context_crop", "structure_crop", "rdkit_render"}
    assert all("path" not in image for image in request["blind_bundle"]["images"])
    assert all((Path(exported["package_dir"]) / image["file"]).is_file() for image in request["images"])
    request_text = json.dumps(request)
    assert str(bundle_path.parent.resolve()) not in request_text
    assert "canonical_smiles" not in request_text
    assert "selection_source" not in request_text

    response_path = tmp_path / "review_response.json"
    atomic_write_json(response_path, _completed_response(request))
    receipt_path = tmp_path / "accepted_receipt.json"
    registry_path = tmp_path / "review_imports.json"
    receipt = FileVisualReviewImporter().import_response(
        package_dir=Path(exported["package_dir"]),
        response_path=response_path,
        receipt_path=receipt_path,
        registry_path=registry_path,
    )

    assert receipt["status"] == "ACCEPTED"
    assert receipt["bundle_sha256"] == exported["bundle_sha256"]
    assert "release_to_graph" not in json.dumps(receipt)
    replay = ImportedFileVisualReviewer(receipt_path).review(bundle)
    assert replay.status == "SUCCESS"
    assert replay.review and replay.review["connectivity_review_status"] == "CONNECTIVITY_VISUAL_PASS"


def test_file_review_package_preserves_validated_label_bound_semantic_evidence(tmp_path) -> None:
    bundle_path, bundle = _bundle(tmp_path)
    bundle["semantic_evidence"] = [
        {
            "evidence_id": "si:2a",
            "evidence_type": "SI_SYNTHESIS_RECORD",
            "document_role": "SI",
            "page": 9,
            "bbox": [1, 2, 30, 40],
            "text": "Compound 2a: a source-only name used for topology cross-checking.",
            "text_sha256": "a" * 64,
            "compound_labels": ["2a"],
            "reaction_labels": ["reaction-1"],
            "confidence": 1.0,
        }
    ]
    atomic_write_json(bundle_path, bundle)

    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
    request = load_json(Path(exported["request_path"]))

    assert request["blind_bundle"]["semantic_evidence"] == bundle["semantic_evidence"]
    assert "label-bound paper/SI" in request["reviewer_instructions"][1]


def test_file_review_rejects_a_stale_pre_semantic_structural_audit_bundle(tmp_path) -> None:
    bundle_path, bundle = _bundle(tmp_path)
    bundle["bundle_version"] = "visual-review-v5-structural-audit"
    atomic_write_json(bundle_path, bundle)

    with pytest.raises(FileReviewProtocolError) as error:
        FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")

    assert error.value.code == "BUNDLE_VERSION_INVALID"


def test_file_review_import_accepts_utf8_bom_response(tmp_path) -> None:
    bundle_path, _ = _bundle(tmp_path)
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
    request = load_json(Path(exported["request_path"]))
    response_path = tmp_path / "review_response_bom.json"
    response_path.write_text(json.dumps(_completed_response(request)), encoding="utf-8-sig")

    receipt = FileVisualReviewImporter().import_response(
        package_dir=Path(exported["package_dir"]),
        response_path=response_path,
        receipt_path=tmp_path / "accepted_receipt.json",
        registry_path=tmp_path / "review_imports.json",
    )

    assert receipt["status"] == "ACCEPTED"


def test_file_review_template_prepopulates_conservative_fixed_anchor_entries(tmp_path) -> None:
    bundle_path, _ = _bundle(tmp_path, stereo=True)
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
    template = load_json(Path(exported["response_template_path"]))
    review = template["review"]

    assert review["stereo_review_status"] == "STEREO_UNRESOLVED"
    assert {entry["anchor_id"] for entry in review["anchor_comparisons"]} == {"anchor:component:1", "anchor:stereo:1"}
    assert review["stereo_geometry_observations"] == [
        {
            "anchor_id": "anchor:stereo:1",
            "status": "UNRESOLVED",
            "geometry_type": "WEDGE_HASH",
            "source_region": [1, 1, 2, 2],
            "render_region": [1, 1, 2, 2],
            "source_mark": "SOLID_WEDGE",
            "render_mark": "SOLID_WEDGE",
            "configuration_relation": "UNRESOLVED",
            "local_relationship_description": "No valid source-to-render stereo geometry comparison was recorded.",
            "confidence": 0.0,
        }
    ]

def test_file_review_receipt_batch_routes_only_to_its_bound_structure(tmp_path) -> None:
    importer = FileVisualReviewImporter()
    registry_path = tmp_path / "registry.json"
    receipt_paths: list[Path] = []
    bundles: list[dict] = []
    for index in ("one", "two"):
        bundle_path, bundle = _bundle(tmp_path / index, structure_id=f"structure-{index}")
        exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
        request = load_json(Path(exported["request_path"]))
        response_path = tmp_path / f"response-{index}.json"
        receipt_path = tmp_path / f"receipt-{index}.json"
        atomic_write_json(response_path, _completed_response(request))
        importer.import_response(
            package_dir=Path(exported["package_dir"]),
            response_path=response_path,
            receipt_path=receipt_path,
            registry_path=registry_path,
        )
        bundles.append(bundle)
        receipt_paths.append(receipt_path)

    reviewer = ImportedFileVisualReviewer(tuple(receipt_paths))
    assert reviewer.provenance_config()["kind"] == "file_visual_review_receipts"
    assert all(reviewer.review(bundle).status == "SUCCESS" for bundle in bundles)

    _, unreviewed_bundle = _bundle(tmp_path / "three", structure_id="structure-three")
    missing = reviewer.review(unreviewed_bundle)
    assert missing.status == "INVALID"
    assert missing.error_code == "RECEIPT_NOT_AVAILABLE_FOR_STRUCTURE"


def test_file_review_rejects_scope_violation_and_duplicate_import(tmp_path) -> None:
    bundle_path, _ = _bundle(tmp_path)
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
    request = load_json(Path(exported["request_path"]))
    response = _completed_response(request)
    response["review"]["new_smiles"] = "CCO"
    bad_response = tmp_path / "bad_response.json"
    atomic_write_json(bad_response, response)
    importer = FileVisualReviewImporter()
    with pytest.raises(FileReviewProtocolError, match="structure/candidate/arbitration/release") as error:
        importer.import_response(
            package_dir=Path(exported["package_dir"]),
            response_path=bad_response,
            receipt_path=tmp_path / "bad_receipt.json",
            registry_path=tmp_path / "registry.json",
        )
    assert error.value.code == "RESPONSE_SCOPE_VIOLATION"

    response_path = tmp_path / "good_response.json"
    atomic_write_json(response_path, _completed_response(request))
    receipt_path = tmp_path / "receipt.json"
    registry_path = tmp_path / "registry.json"
    importer.import_response(
        package_dir=Path(exported["package_dir"]),
        response_path=response_path,
        receipt_path=receipt_path,
        registry_path=registry_path,
    )
    with pytest.raises(FileReviewProtocolError) as duplicate:
        importer.import_response(
            package_dir=Path(exported["package_dir"]),
            response_path=response_path,
            receipt_path=tmp_path / "another_receipt.json",
            registry_path=registry_path,
        )
    assert duplicate.value.code == "RESPONSE_ALREADY_IMPORTED"


def test_file_review_rejects_a_direction_only_mismatch_reason(tmp_path) -> None:
    bundle_path, _ = _bundle(tmp_path)
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
    request = load_json(Path(exported["request_path"]))
    response = _completed_response(request)
    response["review"].update(
        {
            "connectivity_review_status": "SUBSTITUENT_ATTACHMENT_MISMATCH",
            "mismatch_categories": ["SUBSTITUENT_ATTACHMENT_MISMATCH"],
            "anchor_comparisons": [
                {
                    "anchor_id": "anchor:component:1",
                    "source_region": [1, 1, 10, 10],
                    "render_region": [1, 1, 10, 10],
                    "local_relationship_description": "the substituent appears on the left",
                    "comparison_status": "MISMATCH",
                    "confidence": 0.9,
                }
            ],
            "mismatch_evidence": [
                {
                    "mismatch_type": "SUBSTITUENT_ATTACHMENT_MISMATCH",
                    "source_region": [1, 1, 10, 10],
                    "render_region": [1, 1, 10, 10],
                    "compared_anchor_ids": ["anchor:component:1"],
                    "local_relationship_description": "the substituent is on the left in the source image",
                    "confidence": 0.9,
                }
            ],
        }
    )
    response_path = tmp_path / "direction_only_response.json"
    atomic_write_json(response_path, response)
    with pytest.raises(FileReviewProtocolError) as error:
        FileVisualReviewImporter().import_response(
            package_dir=Path(exported["package_dir"]),
            response_path=response_path,
            receipt_path=tmp_path / "rejected_receipt.json",
            registry_path=tmp_path / "registry.json",
        )
    assert error.value.code == "DEPICTION_ORIENTATION_REASON_REJECTED"


def test_file_review_requires_bound_wedge_hash_evidence_for_stereo_pass(tmp_path) -> None:
    bundle_path, _ = _bundle(tmp_path, stereo=True)
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "packages")
    request = load_json(Path(exported["request_path"]))
    response_path = tmp_path / "stereo_response.json"
    atomic_write_json(response_path, _completed_response(request, stereo=True))
    receipt = FileVisualReviewImporter().import_response(
        package_dir=Path(exported["package_dir"]),
        response_path=response_path,
        receipt_path=tmp_path / "stereo_receipt.json",
        registry_path=tmp_path / "stereo_registry.json",
    )
    assert receipt["review"]["stereo_geometry_observations"][0]["configuration_relation"] == "SAME_CONFIGURATION"

    missing_bundle_path, _ = _bundle(tmp_path / "missing", stereo=True)
    missing_exported = FileVisualReviewExporter().export(bundle_path=missing_bundle_path, package_root=tmp_path / "missing_packages")
    missing_request = load_json(Path(missing_exported["request_path"]))
    missing_response = _completed_response(missing_request, stereo=True)
    missing_response["review"]["stereo_geometry_observations"] = []
    missing_response_path = tmp_path / "missing_response.json"
    atomic_write_json(missing_response_path, missing_response)
    with pytest.raises(FileReviewProtocolError) as error:
        FileVisualReviewImporter().import_response(
            package_dir=Path(missing_exported["package_dir"]),
            response_path=missing_response_path,
            receipt_path=tmp_path / "missing_receipt.json",
            registry_path=tmp_path / "missing_registry.json",
        )
    assert error.value.code == "TOPOLOGY_REVIEW_VALIDATION_FAILED"


def test_cli_exports_then_imports_a_file_review_receipt(tmp_path) -> None:
    bundle_path, _ = _bundle(tmp_path)
    package_root = tmp_path / "cli_packages"
    assert main(["visual-review-export", "--review-bundle", str(bundle_path), "--package-root", str(package_root)]) == 0
    package_dir = next(package_root.iterdir())
    request = load_json(package_dir / "visual_review_request.json")
    response_path = tmp_path / "cli_response.json"
    atomic_write_json(response_path, _completed_response(request))
    receipt_path = tmp_path / "cli_receipt.json"
    assert (
        main(
            [
                "visual-review-import",
                "--package-dir",
                str(package_dir),
                "--response",
                str(response_path),
                "--receipt",
                str(receipt_path),
                "--registry",
                str(tmp_path / "cli_registry.json"),
            ]
        )
        == 0
    )
    assert load_json(receipt_path)["status"] == "ACCEPTED"
