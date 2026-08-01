from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from chem_workflow.io import sha256_file
from chem_workflow.modules.structure_resolver.ai_proposal_exchange import (
    AiVisionProposalExporter,
    AiVisionProposalImporter,
    REQUEST_FILENAME,
    RESPONSE_TEMPLATE_FILENAME,
)
from chem_workflow.modules.structure_resolver.review import ImportedAiVisionProposalReviewer


def _package(tmp_path: Path) -> dict:
    crop = tmp_path / "crop.png"
    context = tmp_path / "context.png"
    Image.new("RGB", (80, 50), "white").save(crop)
    Image.new("RGB", (100, 60), "white").save(context)
    return {
        "proposal_contract": "chem_workflow.ai_vision_structure_proposal",
        "proposal_version": "1.0.0",
        "structure_id": "structure:2a",
        "segment_id": "segment:2a",
        "structure_context": {"compound_label": "2a", "reaction_role": "reactant", "crop_qc": {"status": "CROP_PASS"}},
        "recovery_trigger": "OCSR_INVALID_OR_OPEN_FRAGMENT",
        "images": [
            {"role": "structure_crop", "path": str(crop), "sha256": sha256_file(crop)},
            {"role": "context_crop", "path": str(context), "sha256": sha256_file(context)},
        ],
        "allowed_abbreviation_registry": {
            "registry_id": "fixed-abbreviations",
            "registry_version": "1.0.0",
            "source_path": str(tmp_path / "registry.json"),
            "source_sha256": "a" * 64,
            "allowed_abbreviation_expansions": [{"canonical_abbreviation": "Ph", "expansion_smiles": "[*:1]c1ccccc1"}],
        },
        "instructions": ["Inspect source crop."],
        "response_contract": {"allowed_actions": ["AI_PROPOSED_CANDIDATE", "EVIDENCE_INSUFFICIENT"]},
    }


def test_proposal_exchange_binds_receipt_to_exact_crop_and_replays_decision(tmp_path: Path) -> None:
    package = _package(tmp_path)
    exported = AiVisionProposalExporter().export(proposal_package=package, package_root=tmp_path / "queue")
    package_dir = Path(exported["package_dir"])
    assert (package_dir / REQUEST_FILENAME).is_file()
    assert (package_dir / RESPONSE_TEMPLATE_FILENAME).is_file()

    response = json.loads((package_dir / RESPONSE_TEMPLATE_FILENAME).read_text(encoding="utf-8"))
    response["reviewed_at"] = "2026-07-24T12:00:00+00:00"
    response["proposal"].update(
        {
            "proposed_smiles": "[B-](F)(F)(F)F.[I+](c1ccccc1)c1ccccc1",
            "confidence": 0.95,
            "visible_evidence": ["two visible phenyl rings", "visible iodine cation", "visible BF4 counterion"],
        }
    )
    response_path = package_dir / "ai_vision_proposal_response.json"
    response_path.write_text(json.dumps(response), encoding="utf-8")
    receipt_path = tmp_path / "receipts" / "2a.json"
    receipt = AiVisionProposalImporter().import_response(
        package_dir=package_dir,
        response_path=response_path,
        receipt_path=receipt_path,
        registry_path=tmp_path / "receipts" / "registry.json",
    )
    assert receipt["status"] == "ACCEPTED"
    decision = ImportedAiVisionProposalReviewer(receipt_path).review(package)
    assert decision is not None
    assert decision.action == "AI_PROPOSED_CANDIDATE"
    assert decision.proposed_smiles == "[B-](F)(F)(F)F.[I+](c1ccccc1)c1ccccc1"


def test_proposal_import_rejects_crop_hash_substitution(tmp_path: Path) -> None:
    package = _package(tmp_path)
    exported = AiVisionProposalExporter().export(proposal_package=package, package_root=tmp_path / "queue")
    package_dir = Path(exported["package_dir"])
    response = json.loads((package_dir / RESPONSE_TEMPLATE_FILENAME).read_text(encoding="utf-8"))
    response["reviewed_at"] = "2026-07-24T12:00:00+00:00"
    response["proposal"].update({"proposed_smiles": "CCO", "source_image_sha256": "0" * 64, "visible_evidence": ["closed chain"]})
    response_path = package_dir / "bad.json"
    response_path.write_text(json.dumps(response), encoding="utf-8")
    try:
        AiVisionProposalImporter().import_response(
            package_dir=package_dir,
            response_path=response_path,
            receipt_path=tmp_path / "receipts" / "bad.json",
            registry_path=tmp_path / "receipts" / "registry.json",
        )
    except Exception as exc:
        assert getattr(exc, "code", None) == "PROPOSAL_SOURCE_BINDING_INVALID"
    else:
        raise AssertionError("Source-hash substitution must be rejected.")
