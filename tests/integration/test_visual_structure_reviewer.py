from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from chem_workflow.modules.visual_reviewer import (
    FileVisualReviewExporter,
    FileVisualReviewImporter,
    ImportedFileVisualReviewer,
    JsonCommandRdkitStructureRenderer,
    VisualStructureReviewer,
    VisualStructureReviewSettings,
)
from chem_workflow.modules.visual_reviewer.adapters import VisualReviewerResult
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class _StaticReviewer:
    def __init__(self, review: dict | None = None, *, status: str = "SUCCESS") -> None:
        self.review_payload = review
        self.status = status
        self.bundles: list[dict] = []

    def provenance_config(self) -> dict[str, object]:
        return {"kind": "test-static-reviewer", "status": self.status}

    def review(self, bundle: dict) -> VisualReviewerResult:
        self.bundles.append(bundle)
        if self.status != "SUCCESS":
            return VisualReviewerResult(self.status, None, "TEST_REVIEWER_STATUS", "Test reviewer intentionally withheld a decision.")
        return VisualReviewerResult("SUCCESS", self.review_payload, None, None)


def _pass_review(*, stereo: bool | None = None) -> dict:
    return {
        "outcome": "PASS",
        "scaffold_match": True,
        "atom_elements_match": True,
        "substituent_identity_match": True,
        "substituent_position_match": True,
        "bond_order_match": True,
        "charge_match": True,
        "component_count_match": True,
        "abbreviation_match": True,
        "stereo_match": stereo,
        "missing_in_render": [],
        "extra_in_render": [],
        "unexplained_differences": [],
        "confidence": 0.94,
        "reviewer_model": "independent-test-vlm",
        "prompt_version": "visual-review-v1-blinded",
    }


def _make_image(path: Path, text: str) -> None:
    image = Image.new("RGB", (420, 260), "white")
    draw = ImageDraw.Draw(image)
    draw.line((60, 130, 360, 130), fill="black", width=3)
    draw.text((20, 20), text, fill="black")
    image.save(path)


def _write_inputs(tmp_path: Path, *, canonical: str = "CCO", role: str = "reactant", stereo_status: str = "STEREO_NOT_APPLICABLE", release_stereo: bool = True, definitions: list[dict] | None = None) -> dict[str, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    figure = tmp_path / "figure.png"
    structure = tmp_path / "structure.png"
    context = tmp_path / "context.png"
    _make_image(figure, "Figure source")
    _make_image(structure, "Structure crop")
    _make_image(context, "Context crop")
    validated = {
        "document_id": "paper",
        "validated_structures": [
            {
                "structure_id": "structure-1",
                "segment_id": "segment-1",
                "compound_label": "2a",
                "canonical_smiles_isomeric": canonical,
                "release_connectivity": True,
                "release_stereo": release_stereo,
                "release_to_graph": True,
                "stereo_status": stereo_status,
                "component_type": "SINGLE_COMPONENT",
                "formal_charge": 0,
                "fragment_count": 1,
                "evidence_refs": ["validated-evidence"],
            }
        ],
    }
    resolved = {
        "document_id": "paper",
        "structures": [
            {
                "structure_id": "structure-1",
                "segment_id": "segment-1",
                "reaction_role": role,
                "selection_source": "DUAL_OCSR",
                "decision_reasons": ["This must not enter blind bundle"],
                "candidate_a_id": "molscribe-secret",
            }
        ],
    }
    segments = {
        "document_id": "paper",
        "figures": [{"figure_id": "figure-1", "image_path": str(figure)}],
        "segments": [
            {
                "segment_id": "segment-1",
                "figure_id": "figure-1",
                "page_number": 2,
                "reaction_role": role,
                "context_crop_path": str(context),
                "structure_crop_path": str(structure),
                "bbox_figure": [10, 10, 100, 100],
                "classifier_hints": [],
            }
        ],
    }
    crop_qc = {"document_id": "paper", "crops": [{"segment_id": "segment-1", "selected_crop_path": str(structure)}]}
    symbols = {"document_id": "paper", "definitions": definitions or []}
    paths = {
        "validated": tmp_path / "validated_structures.json",
        "resolved": tmp_path / "resolved_structures.json",
        "segments": tmp_path / "structure_segments.json",
        "crop_qc": tmp_path / "crop_qc.json",
        "symbols": tmp_path / "symbol_definitions.json",
    }
    for name, value in (("validated", validated), ("resolved", resolved), ("segments", segments), ("crop_qc", crop_qc), ("symbols", symbols)):
        paths[name].write_text(json.dumps(value), encoding="utf-8")
    return paths


def _renderer() -> JsonCommandRdkitStructureRenderer:
    root = Path(__file__).resolve().parents[2]
    return JsonCommandRdkitStructureRenderer((r"D:\ai4s\rdkit-demo-env\python.exe", str(root / "tools" / "local_rdkit_visual_render_runner.py")), timeout_seconds=60)


def _run(tmp_path: Path, default_config, paths: dict[str, Path], reviewer) -> object:
    return VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=paths["validated"],
            resolved_structures_path=paths["resolved"],
            structure_segments_path=paths["segments"],
            crop_qc_path=paths["crop_qc"],
            symbol_definitions_path=paths["symbols"],
        ),
        renderer=_renderer(),
        reviewer=reviewer,
    ).run(context=RunContext("visual-review", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_blinded_visual_pass_renders_and_releases_nonstereo_structure(tmp_path, default_config) -> None:
    reviewer = _StaticReviewer(_pass_review())
    result = _run(tmp_path, default_config, _write_inputs(tmp_path), reviewer)
    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["release_to_graph"] is True
    assert Path(row["rendered_structure_path"]).is_file()
    bundle = reviewer.bundles[0]
    bundle_text = json.dumps(bundle)
    assert "selection_source" not in bundle_text
    assert "decision_reasons" not in bundle_text
    assert "candidate_a_id" not in bundle_text
    assert "OCSR" not in bundle_text
    assert "canonical_smiles" not in bundle_text


def test_chiral_structure_requires_rdkit_and_visual_stereo_pass(tmp_path, default_config) -> None:
    reviewer = _StaticReviewer(_pass_review(stereo=True))
    paths = _write_inputs(tmp_path, canonical="F[C@H](Cl)Br", stereo_status="STEREO_VALID", release_stereo=False)
    result = _run(tmp_path, default_config, paths, reviewer)
    row = result.artifact["data"]["reviews"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert row["review_status"] == "HUMAN_REVIEW_REQUIRED"
    assert row["visual_stereo_pass"] is True
    assert row["release_to_graph"] is False


def test_symbol_conflict_and_reviewer_scope_violation_cannot_release(tmp_path, default_config) -> None:
    blocked_definition = [{"segment_id": "segment-1", "symbol": "Ar", "role": "R_GROUP_PLACEHOLDER", "status": "DEFINITION_NOT_FOUND"}]
    reviewer = _StaticReviewer(_pass_review())
    result = _run(tmp_path, default_config, _write_inputs(tmp_path, definitions=blocked_definition), reviewer)
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "HUMAN_REVIEW_REQUIRED"
    assert row["release_to_graph"] is False
    assert reviewer.bundles == []

    scope_reviewer = _StaticReviewer(status="SCOPE_VIOLATION")
    result = _run(tmp_path, default_config, _write_inputs(tmp_path / "scope"), scope_reviewer)
    row = result.artifact["data"]["reviews"][0]
    assert row["review_status"] == "REVIEWER_SCOPE_VIOLATION"
    assert row["release_to_graph"] is False


def test_unconfigured_independent_reviewer_is_an_explicit_nonrelease(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    result = VisualStructureReviewer(
        VisualStructureReviewSettings(
            validated_structures_path=paths["validated"],
            resolved_structures_path=paths["resolved"],
            structure_segments_path=paths["segments"],
            crop_qc_path=paths["crop_qc"],
            symbol_definitions_path=paths["symbols"],
        ),
        renderer=_renderer(),
    ).run(context=RunContext("no-reviewer", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    row = result.artifact["data"]["reviews"][0]
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert row["review_status"] == "REVIEWER_NOT_CONFIGURED"
    assert row["release_to_graph"] is False


def test_accepted_file_review_replays_only_visual_checks_before_deterministic_release(tmp_path, default_config) -> None:
    paths = _write_inputs(tmp_path)
    first_reviewer = _StaticReviewer(_pass_review())
    first = _run(tmp_path, default_config, paths, first_reviewer)
    bundle_path = Path(first.artifact["data"]["reviews"][0]["review_bundle_path"])
    exported = FileVisualReviewExporter().export(bundle_path=bundle_path, package_root=tmp_path / "exchange")
    request = json.loads(Path(exported["request_path"]).read_text(encoding="utf-8"))
    response = {
        "protocol": "chem_workflow.file_visual_review",
        "protocol_version": "1.0.0",
        "request_id": request["request_id"],
        "bundle_sha256": request["bundle_sha256"],
        "image_hashes": request["image_hashes"],
        "reviewer_id": "external-codex-reviewer",
        "reviewed_at": "2026-07-18T08:00:00+00:00",
        "review": _pass_review(),
    }
    response_path = tmp_path / "response.json"
    response_path.write_text(json.dumps(response), encoding="utf-8")
    receipt_path = tmp_path / "receipt.json"
    FileVisualReviewImporter().import_response(
        package_dir=Path(exported["package_dir"]),
        response_path=response_path,
        receipt_path=receipt_path,
        registry_path=tmp_path / "registry.json",
    )

    replay = _run(tmp_path, default_config, paths, ImportedFileVisualReviewer(receipt_path))
    row = replay.artifact["data"]["reviews"][0]
    assert replay.status is ModuleStatus.SUCCESS
    assert row["review_status"] == "VISUAL_REVIEW_PASS"
    assert row["release_to_graph"] is True
    assert replay.artifact["data"]["reviewer_backend"]["kind"] == "file_visual_review_receipt"
