from __future__ import annotations

import json
from pathlib import Path

import pytest

from chem_workflow.io import sha256_value
from chem_workflow.modules.structure_state_machine import bundle_reviewer_receipts


def _write(path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _request() -> dict:
    return {
        "structure_id": "s-1",
        "required_audit_dimensions": ["scaffold", "stereochemistry"],
        "required_semantic_checks": ["formula_hrms", "stereochemistry"],
    }


def _receipt(request: dict) -> dict:
    audit = {"status": "PASS", "observations": ["matches"], "evidence_refs": ["source_crop"]}
    return {
        "response_contract": "chem_workflow.ai_universal_structure_reviewer_response/v2",
        "structure_id": "s-1",
        "request_sha256": sha256_value(request),
        "decision": "PASS",
        "audits": {"scaffold": audit, "stereochemistry": audit},
        "semantic_checks": {"formula_hrms": audit, "stereochemistry": audit},
        "repair_instructions": None,
        "repaired_smiles": None,
        "review_isolation": "FRESH_CONTEXT",
        "release_authority": "NONE",
    }


def test_bundles_only_current_hash_bound_contract_valid_receipts(tmp_path: Path) -> None:
    request = _request()
    request_dir = tmp_path / "requests"
    receipt_dir = tmp_path / "receipts"
    _write(request_dir / "s-1.json", request)
    receipt = _receipt(request)
    _write(receipt_dir / "s-1.json", {"receipts": [receipt]})

    report = bundle_reviewer_receipts(
        request_dir=request_dir,
        receipt_dir=receipt_dir,
        output_path=tmp_path / "reviewer-receipts.json",
    )

    assert report["receipt_count"] == 1
    assert report["missing_receipt_count"] == 0
    assert json.loads((tmp_path / "reviewer-receipts.json").read_text(encoding="utf-8")) == {"receipts": [receipt]}


def test_rejects_receipt_bound_to_stale_request_hash(tmp_path: Path) -> None:
    request = _request()
    request_dir = tmp_path / "requests"
    receipt_dir = tmp_path / "receipts"
    _write(request_dir / "s-1.json", request)
    receipt = _receipt(request)
    receipt["request_sha256"] = "0" * 64
    _write(receipt_dir / "s-1.json", {"receipts": [receipt]})

    with pytest.raises(ValueError, match="hash mismatch"):
        bundle_reviewer_receipts(
            request_dir=request_dir,
            receipt_dir=receipt_dir,
            output_path=tmp_path / "reviewer-receipts.json",
        )


def test_repair_receipt_requires_repaired_smiles(tmp_path: Path) -> None:
    request = _request()
    request_dir = tmp_path / "requests"
    receipt_dir = tmp_path / "receipts"
    _write(request_dir / "s-1.json", request)
    receipt = _receipt(request)
    receipt["decision"] = "REPAIR"
    receipt["repair_instructions"] = "Move the substituent."
    _write(receipt_dir / "s-1.json", {"receipts": [receipt]})

    with pytest.raises(ValueError, match="repaired_smiles"):
        bundle_reviewer_receipts(
            request_dir=request_dir,
            receipt_dir=receipt_dir,
            output_path=tmp_path / "reviewer-receipts.json",
        )


def test_v3_stereo_cip_repair_receipt_is_accepted(tmp_path: Path) -> None:
    request = _request()
    request_dir = tmp_path / "requests"
    receipt_dir = tmp_path / "receipts"
    _write(request_dir / "s-1.json", request)
    receipt = _receipt(request)
    receipt.update({
        "response_contract": "chem_workflow.ai_universal_structure_reviewer_response/v3",
        "decision": "REPAIR",
        "repair_instructions": "Assign source locant 1 as R at RDKit atom 2.",
        "repaired_smiles": None,
        "repair_mode": "STEREO_CIP_TARGETS",
        "stereo_cip_targets": [{
            "source_locant": "1",
            "atom_index": 2,
            "descriptor": "R",
            "evidence_refs": ["SI page 5"],
        }],
    })
    _write(receipt_dir / "s-1.json", {"receipts": [receipt]})

    report = bundle_reviewer_receipts(
        request_dir=request_dir,
        receipt_dir=receipt_dir,
        output_path=tmp_path / "reviewer-receipts.json",
    )

    assert report["receipt_count"] == 1


def test_pass_receipt_requires_all_audit_dimensions_resolved(tmp_path: Path) -> None:
    request = _request()
    request_dir = tmp_path / "requests"
    receipt_dir = tmp_path / "receipts"
    _write(request_dir / "s-1.json", request)
    receipt = _receipt(request)
    receipt["audits"]["scaffold"]["status"] = "INSUFFICIENT_EVIDENCE"
    _write(receipt_dir / "s-1.json", {"receipts": [receipt]})

    with pytest.raises(ValueError, match="audit dimension unresolved"):
        bundle_reviewer_receipts(
            request_dir=request_dir,
            receipt_dir=receipt_dir,
            output_path=tmp_path / "reviewer-receipts.json",
        )
