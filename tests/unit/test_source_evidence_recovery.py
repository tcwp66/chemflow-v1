from __future__ import annotations

import json
from pathlib import Path

import pytest

from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.modules.source_evidence_recovery import (
    SourceEvidenceRecoveryPlanner,
    SourceEvidenceRecoveryPlannerSettings,
    bundle_source_evidence_recovery_receipts,
)
from chem_workflow.modules.structure_state_machine import (
    StructureStateMachine,
    StructureStateMachineSettings,
)
from chem_workflow.orchestration.run_context import RunContext


def _write(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _state_inputs(tmp_path: Path) -> dict[str, Path]:
    crop_image = tmp_path / "crop.png"
    render_image = tmp_path / "render.png"
    crop_image.write_bytes(b"source")
    render_image.write_bytes(b"render")
    crop_hash = sha256_file(crop_image)
    render_hash = sha256_file(render_image)
    bundle = _write(tmp_path / "context.json", {"segment_id": "seg-1"})
    return {
        "crop": _write(tmp_path / "crop.json", {
            "document_id": "paper",
            "crops": [{
                "segment_id": "seg-1", "status": "CROP_PASS",
                "release_to_ocsr": True, "selected_crop_path": str(crop_image),
                "selected_crop_sha256": crop_hash,
            }],
        }),
        "ocsr": _write(tmp_path / "ocsr.json", {
            "document_id": "paper",
            "targets": [{
                "segment_id": "seg-1", "selected_crop_path": str(crop_image),
                "input_image_hash": crop_hash,
                "candidates": [{
                    "candidate_id": "m-1", "model_name": "MolScribe",
                    "preprocess_variant": "RGB", "raw_smiles": "CC",
                    "status": "SUCCESS", "error_code": None, "error_message": None,
                }],
            }],
        }),
        "resolved": _write(tmp_path / "resolved.json", {
            "document_id": "paper",
            "structures": [{
                "structure_id": "s-1", "segment_id": "seg-1",
                "selected_smiles": "CC", "selected_candidate_id": "m-1",
                "selection_source": "MOLSCRIBE", "evidence_refs": ["resolved"],
            }],
        }),
        "validated": _write(tmp_path / "validated.json", {
            "document_id": "paper",
            "validated_structures": [{
                "structure_id": "s-1", "segment_id": "seg-1",
                "parse_pass": True, "sanitize_pass": True,
                "validation_status": "STRUCTURE_VALID",
                "validation_messages": [], "release_connectivity": True,
                "formula_hrms_status": "PASS", "name_structure_status": "PASS",
                "protecting_group_lifecycle_status": "PASS",
                "canonical_smiles_isomeric": "CC", "evidence_refs": ["validated"],
            }],
        }),
        "visual": _write(tmp_path / "visual.json", {
            "document_id": "paper",
            "reviews": [{
                "structure_id": "s-1", "segment_id": "seg-1",
                "release_to_graph": True,
                "rendered_structure_path": str(render_image),
                "rendered_structure_sha256": render_hash,
                "evidence_refs": ["visual"],
            }],
        }),
        "stereo": _write(tmp_path / "stereo.json", {
            "document_id": "paper",
            "records": [{
                "structure_id": "s-1", "stereo_status": "STEREO_CONFIRMED",
                "evidence_refs": ["stereo"],
            }],
        }),
        "identity": _write(tmp_path / "identity.json", {
            "document_id": "paper",
            "structures": [{
                "structure_object_id": "s-1",
                "structure_identity_status": "STRUCTURE_IDENTITY_CONFIRMED",
                "evidence_refs": ["identity"],
            }],
        }),
        "evidence": _write(tmp_path / "evidence.json", {
            "document_id": "paper",
            "bundles": [{
                "target_crop": {"segment_id": "seg-1"},
                "ocr_labels": [], "reaction_context": {},
                "stereo_evidence": [], "evidence_refs": ["context"],
                "evidence_bundle_path": str(bundle),
            }],
        }),
    }


def _run_state(
    tmp_path: Path,
    default_config: dict,
    paths: dict[str, Path],
    recovery: Path | None = None,
    reviewer_receipts: Path | None = None,
):
    return StructureStateMachine(StructureStateMachineSettings(
        crop_qc_path=paths["crop"],
        ocsr_candidates_path=paths["ocsr"],
        resolved_structures_path=paths["resolved"],
        validated_structures_path=paths["validated"],
        visual_review_path=paths["visual"],
        stereo_evidence_path=paths["stereo"],
        candidate_evidence_path=paths["evidence"],
        structure_identity_path=paths["identity"],
        source_evidence_recovery_path=recovery,
        reviewer_receipts_path=reviewer_receipts,
    )).run(
        context=RunContext("state", tmp_path / ("state-recovered" if recovery else "state-first"), default_config),
        dependencies={},
        input_fingerprint="fixture",
    )


def _receipt(request: dict, *, facts: dict | None = None) -> dict:
    results = {
        category: {
            "status": "FOUND",
            "facts": facts if category == "compound_label" and facts is not None else {category: "source fact"},
            "evidence": [{
                "source_path": request["source_files"][0]["path"],
                "source_sha256": request["source_files"][0]["sha256"],
                "page": 1,
                "bbox": None,
                "excerpt": "exact source evidence",
            }],
        }
        for category in request["missing_evidence_categories"]
    }
    return {
        "response_contract": "chem_workflow.ai_source_evidence_recovery_response/v1",
        "structure_id": request["structure_id"],
        "request_sha256": sha256_value(request),
        "results": results,
        "review_isolation": "SOURCE_ONLY_NO_CANDIDATE",
        "contains_candidate_smiles": False,
        "release_authority": "NONE",
    }


def test_missing_label_routes_to_source_only_recovery_then_universal_review(tmp_path, default_config) -> None:
    paths = _state_inputs(tmp_path)
    first = _run_state(tmp_path, default_config, paths)
    record = first.artifact["data"]["records"][0]
    assert record["state"] == "INSUFFICIENT_EVIDENCE"
    assert "REVIEWER_REQUEST_COMPOUND_LABEL_MISSING" in record["blocking_reasons"]
    assert first.artifact["data"]["universal_reviewer_requests"] == []

    article = tmp_path / "article.pdf"
    article.write_bytes(b"%PDF source")
    planner = SourceEvidenceRecoveryPlanner(SourceEvidenceRecoveryPlannerSettings(
        structure_state_machine_path=Path(first.artifact["data"]["outputs"]["state_machine"]),
        source_documents=(("MAIN_ARTICLE", article),),
    ))
    planned = planner.run(
        context=RunContext("recovery-plan", tmp_path / "plan", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    request = planned.artifact["data"]["requests"][0]
    serialized = json.dumps(request).casefold()
    assert "candidate_smiles" not in serialized
    assert "molscribe" not in serialized
    assert request["missing_evidence_categories"] == ["compound_label"]

    receipt_dir = tmp_path / "receipts"
    _write(receipt_dir / "s-1.json", {
        "receipts": [_receipt(request, facts={"compound_label": "1a"})],
    })
    recovery_path = tmp_path / "recovery.json"
    bundle_source_evidence_recovery_receipts(
        requests_path=Path(planned.artifact["data"]["outputs"]["request_dir"]),
        receipt_dir=receipt_dir,
        output_path=recovery_path,
    )
    recovered = _run_state(tmp_path, default_config, paths, recovery_path)
    recovered_record = recovered.artifact["data"]["records"][0]
    assert recovered_record["source_evidence_recovery_status"] == "COMPLETE"
    assert recovered_record["state"] == "UNIVERSAL_REVIEW_REQUIRED"
    reviewer_request = recovered.artifact["data"]["universal_reviewer_requests"][0]
    assert reviewer_request["compound_label"] == "1a"


def test_recovery_receipt_cannot_return_smiles_or_release_claims(tmp_path, default_config) -> None:
    paths = _state_inputs(tmp_path)
    first = _run_state(tmp_path, default_config, paths)
    article = tmp_path / "article.pdf"
    article.write_bytes(b"%PDF source")
    planned = SourceEvidenceRecoveryPlanner(SourceEvidenceRecoveryPlannerSettings(
        structure_state_machine_path=Path(first.artifact["data"]["outputs"]["state_machine"]),
        source_documents=(("MAIN_ARTICLE", article),),
    )).run(
        context=RunContext("plan", tmp_path / "plan", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    request = planned.artifact["data"]["requests"][0]
    bad = _receipt(request, facts={"compound_label": "1a", "candidate_smiles": "CC"})
    receipt_dir = tmp_path / "bad-receipts"
    _write(receipt_dir / "s-1.json", {"receipts": [bad]})
    with pytest.raises(ValueError, match="candidate or release"):
        bundle_source_evidence_recovery_receipts(
            requests_path=Path(planned.artifact["data"]["outputs"]["request_dir"]),
            receipt_dir=receipt_dir,
            output_path=tmp_path / "bad.json",
        )


def test_recovery_receipt_is_bound_to_current_request_hash(tmp_path, default_config) -> None:
    paths = _state_inputs(tmp_path)
    first = _run_state(tmp_path, default_config, paths)
    article = tmp_path / "article.pdf"
    article.write_bytes(b"%PDF source")
    planned = SourceEvidenceRecoveryPlanner(SourceEvidenceRecoveryPlannerSettings(
        structure_state_machine_path=Path(first.artifact["data"]["outputs"]["state_machine"]),
        source_documents=(("MAIN_ARTICLE", article),),
    )).run(
        context=RunContext("plan", tmp_path / "plan", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    request = planned.artifact["data"]["requests"][0]
    stale = _receipt(request, facts={"compound_label": "1a"})
    stale["request_sha256"] = "0" * 64
    receipt_dir = tmp_path / "stale"
    _write(receipt_dir / "s-1.json", {"receipts": [stale]})
    with pytest.raises(ValueError, match="request hash mismatch"):
        bundle_source_evidence_recovery_receipts(
            requests_path=Path(planned.artifact["data"]["outputs"]["request_dir"]),
            receipt_dir=receipt_dir,
            output_path=tmp_path / "stale.json",
        )


def test_source_conflict_remains_blocking_after_reviewer_pass(tmp_path, default_config) -> None:
    paths = _state_inputs(tmp_path)
    validated = json.loads(paths["validated"].read_text(encoding="utf-8"))
    validated["validated_structures"][0].pop("name_structure_status")
    _write(paths["validated"], validated)
    first = _run_state(tmp_path, default_config, paths)
    article = tmp_path / "article.pdf"
    article.write_bytes(b"%PDF source")
    planned = SourceEvidenceRecoveryPlanner(SourceEvidenceRecoveryPlannerSettings(
        structure_state_machine_path=Path(first.artifact["data"]["outputs"]["state_machine"]),
        source_documents=(("MAIN_ARTICLE", article),),
    )).run(
        context=RunContext("plan", tmp_path / "plan", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    request = planned.artifact["data"]["requests"][0]
    receipt = _receipt(request, facts={"compound_label": "1a"})
    receipt["results"]["name_scaffold_substitution"] = {
        "status": "SOURCE_CONFLICT",
        "facts": {"systematic_names": ["source name A", "source name B"]},
        "evidence": [{
            "source_path": request["source_files"][0]["path"],
            "source_sha256": request["source_files"][0]["sha256"],
            "page": 1,
            "bbox": None,
            "excerpt": "conflicting names",
        }],
    }
    receipt_dir = tmp_path / "recovery-receipts"
    _write(receipt_dir / "s-1.json", {"receipts": [receipt]})
    recovery_path = tmp_path / "recovery.json"
    bundle_source_evidence_recovery_receipts(
        requests_path=Path(planned.artifact["data"]["outputs"]["request_dir"]),
        receipt_dir=receipt_dir,
        output_path=recovery_path,
    )
    pending = _run_state(tmp_path, default_config, paths, recovery_path)
    pending_record = pending.artifact["data"]["records"][0]
    assert pending_record["field_statuses"]["substitution_status"] == "FAIL"
    review_request = pending.artifact["data"]["universal_reviewer_requests"][0]
    audit = {"status": "PASS", "observations": ["reviewed"], "evidence_refs": ["source_crop"]}
    reviewer_receipt = {
        "response_contract": "chem_workflow.ai_universal_structure_reviewer_response/v2",
        "structure_id": "s-1",
        "request_sha256": sha256_value(review_request),
        "decision": "PASS",
        "audits": {name: dict(audit) for name in review_request["required_audit_dimensions"]},
        "semantic_checks": {name: dict(audit) for name in review_request["required_semantic_checks"]},
        "repair_instructions": None,
        "repaired_smiles": None,
        "review_isolation": "FRESH_CONTEXT",
        "release_authority": "NONE",
    }
    reviewer_path = _write(tmp_path / "reviewer.json", {"receipts": [reviewer_receipt]})
    final = _run_state(
        tmp_path,
        default_config,
        paths,
        recovery_path,
        reviewer_receipts=reviewer_path,
    )
    final_record = final.artifact["data"]["records"][0]
    assert final_record["state"] == "INSUFFICIENT_EVIDENCE"
    assert final_record["field_statuses"]["substitution_status"] == "FAIL"
    assert final_record["formal_release_eligible"] is False
