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


def _bundle(tmp_path: Path) -> tuple[Path, dict]:
    images: list[dict] = []
    for index, role in enumerate(("original_figure", "context_crop", "structure_crop", "rdkit_render")):
        path = tmp_path / f"{role}.png"
        Image.new("RGB", (40, 30), (index * 30, 100, 150)).save(path)
        images.append({"role": role, "path": str(path.resolve()), "sha256": sha256_file(path)})
    bundle = {
        "bundle_schema": "chem_workflow.visual_review_bundle",
        "bundle_version": "visual-review-v1-blinded",
        "review_id": "visual:structure-1",
        "structure_id": "structure-1",
        "structure_context": {"compound_label": "2a", "reaction_role": "reactant", "figure_id": "figure-1"},
        "images": images,
        "symbol_definitions": [],
        "validation_summary": {
            "formal_charge": 0,
            "fragment_count": 1,
            "component_type": "COMPLETE_SINGLE_STRUCTURE",
            "stereo_present": False,
            "render_source": "RDKit canonical 2D rendering",
        },
        "arbitration_summary": {
            "selection_eligible": True,
            "selection_reasoning_visible": False,
            "ocrs_model_origin_visible": False,
        },
        "required_checks": [
            "scaffold_match",
            "atom_elements_match",
            "substituent_identity_match",
            "substituent_position_match",
            "bond_order_match",
            "charge_match",
            "component_count_match",
            "abbreviation_match",
            "stereo_match",
        ],
        "review_output_contract": {
            "allowed_outcomes": ["PASS", "FAIL", "INSUFFICIENT_EVIDENCE"],
            "forbidden": ["SMILES", "candidate selection", "release decision", "structure modification"],
        },
    }
    path = tmp_path / "blind_bundle.json"
    atomic_write_json(path, bundle)
    return path, bundle


def _completed_response(request: dict) -> dict:
    return {
        "protocol": FILE_REVIEW_PROTOCOL,
        "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        "request_id": request["request_id"],
        "bundle_sha256": request["bundle_sha256"],
        "image_hashes": request["image_hashes"],
        "reviewer_id": "codex-reviewer-session-7",
        "reviewed_at": "2026-07-18T08:00:00+00:00",
        "review": {
            "outcome": "PASS",
            "scaffold_match": True,
            "atom_elements_match": True,
            "substituent_identity_match": True,
            "substituent_position_match": True,
            "bond_order_match": True,
            "charge_match": True,
            "component_count_match": True,
            "abbreviation_match": True,
            "stereo_match": None,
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
    assert replay.review and replay.review["outcome"] == "PASS"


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
