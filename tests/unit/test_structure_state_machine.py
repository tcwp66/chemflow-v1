from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.modules.structure_state_machine import (
    StructureStateMachine,
    StructureStateMachineSettings,
    preflight_reviewer_requests,
)
from chem_workflow.modules.quality_control.provider import JsonCommandQualityProvider
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def _write(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _inputs(tmp_path: Path, *, valid: bool) -> dict[str, Path]:
    crop_image = tmp_path / "crop.png"
    render_image = tmp_path / "render.png"
    crop_image.write_bytes(b"source-crop")
    render_image.write_bytes(b"rdkit-render")
    evidence_bundle = tmp_path / "evidence-bundle.json"
    evidence_bundle.write_text(json.dumps({"segment_id": "seg-1", "status": "BUNDLE_READY"}), encoding="utf-8")
    crop_sha256 = sha256_file(crop_image)
    render_sha256 = sha256_file(render_image)
    structure = {
        "structure_id": "s-1", "segment_id": "seg-1", "parse_pass": valid,
        "sanitize_pass": valid, "validation_status": "STRUCTURE_VALID" if valid else "STRUCTURE_INVALID",
        "validation_messages": [], "release_connectivity": valid,
        "formula_hrms_status": "PASS", "name_structure_status": "PASS",
        "protecting_group_lifecycle_status": "PASS", "canonical_smiles_isomeric": "CC",
        "compound_label": "1a",
        "evidence_refs": ["validated-s-1"],
    }
    return {
        "crop": _write(tmp_path / "crop.json", {"document_id": "paper", "crops": [{"segment_id": "seg-1", "status": "CROP_PASS", "release_to_ocsr": True, "selected_crop_path": str(crop_image), "selected_crop_sha256": crop_sha256, "compound_label": "1a"}]}),
        "ocsr": _write(tmp_path / "ocsr.json", {"document_id": "paper", "targets": [{"segment_id": "seg-1", "selected_crop_path": str(crop_image), "input_image_hash": crop_sha256, "compound_label": "1a", "candidates": [{"candidate_id": "molscribe-s-1", "model_name": "MolScribe", "preprocess_variant": "RGB", "raw_smiles": "CC", "status": "SUCCESS", "error_code": None, "error_message": None}]}]}),
        "resolved": _write(tmp_path / "resolved.json", {"document_id": "paper", "structures": [{"structure_id": "s-1", "segment_id": "seg-1", "selected_smiles": "CC", "selected_candidate_id": "molscribe-s-1", "selection_source": "MOLSCRIBE", "compound_label": "1a", "evidence_refs": ["resolved-s-1"]}]}),
        "validated": _write(tmp_path / "validated.json", {"document_id": "paper", "validated_structures": [structure]}),
        "visual": _write(tmp_path / "visual.json", {"document_id": "paper", "reviews": [{"structure_id": "s-1", "segment_id": "seg-1", "release_to_graph": True, "rendered_structure_path": str(render_image), "rendered_structure_sha256": render_sha256, "evidence_refs": ["visual-s-1"]}]}),
        "stereo": _write(tmp_path / "stereo.json", {"document_id": "paper", "records": [{"structure_id": "s-1", "stereo_status": "STEREO_CONFIRMED", "evidence_refs": ["stereo-s-1"]}]}),
        "identity": _write(tmp_path / "identity.json", {"document_id": "paper", "structures": [{"structure_object_id": "s-1", "structure_identity_status": "STRUCTURE_IDENTITY_CONFIRMED", "evidence_refs": ["identity-s-1"]}]}),
        "evidence": _write(tmp_path / "evidence.json", {"document_id": "paper", "bundles": [{"compound_entity_id": "cmp-1", "target_crop": {"segment_id": "seg-1"}, "ocr_labels": ["1a"], "symbol_definitions": [], "reaction_context": {}, "stereo_evidence": [], "evidence_refs": ["bundle-s-1"], "evidence_bundle_path": str(evidence_bundle)}]}),
    }


def _run(
    tmp_path: Path,
    default_config: dict,
    paths: dict[str, Path],
    *,
    stereo_repair_provider=None,
    **optional: Path,
) -> object:
    return StructureStateMachine(
        StructureStateMachineSettings(
            crop_qc_path=paths["crop"], ocsr_candidates_path=paths["ocsr"],
            resolved_structures_path=paths["resolved"], validated_structures_path=paths["validated"],
            visual_review_path=paths["visual"], stereo_evidence_path=paths["stereo"],
            candidate_evidence_path=paths["evidence"], structure_identity_path=paths["identity"], **optional,
        ),
        stereo_repair_provider=stereo_repair_provider,
    ).run(context=RunContext("state-machine", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def _quality_provider() -> JsonCommandQualityProvider:
    root = Path(__file__).resolve().parents[2]
    return JsonCommandQualityProvider((
        sys.executable,
        "-X",
        "utf8",
        str(root / "tools" / "local_rdkit_quality_runner.py"),
    ))


def _replace_printed_label_with_event_identity(paths: dict[str, Path]) -> None:
    for path_key, rows_key in (
        ("crop", "crops"),
        ("ocsr", "targets"),
        ("resolved", "structures"),
        ("validated", "validated_structures"),
    ):
        payload = json.loads(paths[path_key].read_text(encoding="utf-8"))
        payload[rows_key][0].pop("compound_label", None)
        if path_key == "ocsr":
            payload[rows_key][0].update({
                "reaction_id": "scheme-2:event-II",
                "reaction_role": "product",
                "figure_object_id": "scheme-2:product-II",
                "input_plan": {"content_bbox_pdf": [10, 20, 130, 100]},
            })
        paths[path_key].write_text(json.dumps(payload), encoding="utf-8")
    evidence = json.loads(paths["evidence"].read_text(encoding="utf-8"))
    evidence["bundles"][0]["ocr_labels"] = ["Me"]
    paths["evidence"].write_text(json.dumps(evidence), encoding="utf-8")


def _reviewer_receipt(
    request: dict,
    *,
    decision: str = "PASS",
    semantic_statuses: dict[str, str] | None = None,
    repaired_smiles: str | None = None,
) -> dict:
    audit = {"status": "PASS", "observations": ["source and render agree"], "evidence_refs": ["source_crop"]}
    semantic_statuses = semantic_statuses or {}
    semantic_checks = {
        name: {
            "status": semantic_statuses.get(name, "PASS"),
            "observations": ["Codex adjudication"],
            "evidence_refs": ["source_crop"],
        }
        for name in request["required_semantic_checks"]
    }
    return {
        "structure_id": "s-1",
        "response_contract": "chem_workflow.ai_universal_structure_reviewer_response/v2",
        "request_sha256": sha256_value(request),
        "decision": decision,
        "audits": {name: dict(audit) for name in request["required_audit_dimensions"]},
        "semantic_checks": semantic_checks,
        "repair_instructions": "Move the visible substituent to the source position." if decision == "REPAIR" else None,
        "repaired_smiles": repaired_smiles if decision == "REPAIR" else None,
        "review_isolation": "FRESH_CONTEXT",
        "release_authority": "NONE",
    }


def test_multicenter_reviewer_cip_targets_are_materialized_by_rdkit(
    tmp_path,
    default_config,
) -> None:
    from rdkit import Chem

    paths = _inputs(tmp_path, valid=True)
    wrong = "O[C@H]1C[C@@H](Nc2ccccc2I)C[C@H](c2ccccc2C)C1"
    for path_key, container_key in (
        ("resolved", "structures"),
        ("validated", "validated_structures"),
    ):
        payload = json.loads(paths[path_key].read_text(encoding="utf-8"))
        row = payload[container_key][0]
        if path_key == "resolved":
            row["selected_smiles"] = wrong
        else:
            row["canonical_smiles_isomeric"] = wrong
        paths[path_key].write_text(json.dumps(payload), encoding="utf-8")
    stereo = json.loads(paths["stereo"].read_text(encoding="utf-8"))
    stereo["records"][0].update({
        "stereo_status": "STEREO_LOCANT_MAPPING_REQUIRED",
        "evidence_classification": "STEREOGENIC_UNASSIGNED",
        "release_stereo": False,
        "document_stereo_assignments": [
            {"source_locant": locant, "descriptor": "R", "evidence_ref": "si-page-62"}
            for locant in ("1", "3", "5")
        ],
    })
    paths["stereo"].write_text(json.dumps(stereo), encoding="utf-8")
    first = _run(tmp_path, default_config, paths)
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    audit = {
        "status": "PASS",
        "observations": ["SI explicitly gives (1R,3R,5R)."],
        "evidence_refs": ["si-page-62"],
    }
    receipt = {
        "structure_id": "s-1",
        "response_contract": "chem_workflow.ai_universal_structure_reviewer_response/v3",
        "request_sha256": sha256_value(request),
        "decision": "REPAIR",
        "audits": {
            name: dict(audit) for name in request["required_audit_dimensions"]
        },
        "semantic_checks": {
            name: dict(audit) for name in request["required_semantic_checks"]
        },
        "repair_instructions": (
            "Bind source locants 1, 3, and 5 to the numbered RDKit atoms "
            "and assign the source-declared R descriptor at each center."
        ),
        "repaired_smiles": None,
        "repair_mode": "STEREO_CIP_TARGETS",
        "stereo_cip_targets": [
            {
                "source_locant": locant,
                "atom_index": atom_index,
                "descriptor": "R",
                "evidence_refs": ["si-page-62"],
            }
            for locant, atom_index in (("1", 1), ("3", 3), ("5", 13))
        ],
        "review_isolation": "FRESH_CONTEXT",
        "release_authority": "NONE",
    }
    receipt_path = _write(
        tmp_path / "reviewer-cip-repair.json",
        {"receipts": [receipt]},
    )
    second = _run(
        tmp_path,
        default_config,
        paths,
        reviewer_receipts_path=receipt_path,
        stereo_repair_provider=_quality_provider(),
    )
    record = second.artifact["data"]["records"][0]
    assert record["state"] == "LOCAL_REPAIR_REQUIRED"
    history = record["history"][-1]
    assert history["repair_mode"] == "STEREO_CIP_TARGETS"
    repaired = Chem.MolFromSmiles(history["repaired_smiles_candidate"])
    assert repaired is not None
    Chem.AssignStereochemistry(repaired, cleanIt=True, force=True)
    assert sorted(
        atom.GetProp("_CIPCode")
        for atom in repaired.GetAtoms()
        if atom.HasProp("_CIPCode")
    ) == ["R", "R", "R"]
def test_failed_molscribe_candidate_is_the_only_initial_generator_route(tmp_path, default_config) -> None:
    result = _run(tmp_path, default_config, _inputs(tmp_path, valid=False))
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    record = result.artifact["data"]["records"][0]
    assert record["state"] == "AI_GENERATION_REQUIRED"
    assert result.artifact["data"]["generator_requests"][0]["trigger"] == "MOLSCRIBE_PROGRAM_VALIDATION_FAILED"
    assert not result.artifact["data"]["universal_reviewer_requests"]


def test_unnumbered_failed_candidate_uses_event_role_identity_for_generator(
    tmp_path,
    default_config,
) -> None:
    paths = _inputs(tmp_path, valid=False)
    _replace_printed_label_with_event_identity(paths)
    result = _run(tmp_path, default_config, paths)
    record = result.artifact["data"]["records"][0]
    assert record["state"] == "AI_GENERATION_REQUIRED"
    request = result.artifact["data"]["generator_requests"][0]
    assert request["required_context"]["compound_label"] is None
    identity = request["required_context"]["identity_binding"]
    assert identity["reaction_event_id"] == "scheme-2:event-II"
    assert identity["reaction_role"] == "PRODUCT"
    assert "GENERATOR_REQUEST_COMPOUND_LABEL_MISSING" not in record["blocking_reasons"]


def test_unnumbered_valid_candidate_enters_blind_review_by_event_role_identity(
    tmp_path,
    default_config,
) -> None:
    paths = _inputs(tmp_path, valid=True)
    _replace_printed_label_with_event_identity(paths)
    result = _run(tmp_path, default_config, paths)
    record = result.artifact["data"]["records"][0]
    assert record["state"] == "UNIVERSAL_REVIEW_REQUIRED"
    request = result.artifact["data"]["universal_reviewer_requests"][0]
    assert request["compound_label"] is None
    identity = request["reaction_context"]["event_role_identity"]
    assert identity["reaction_event_id"] == "scheme-2:event-II"
    assert identity["reaction_role"] == "PRODUCT"
    assert "REVIEWER_REQUEST_COMPOUND_LABEL_MISSING" not in record["blocking_reasons"]
    assert request["compound_label"] != "Me"


def test_shared_unnumbered_intermediate_uses_figure_object_identity(
    tmp_path,
    default_config,
) -> None:
    paths = _inputs(tmp_path, valid=True)
    _replace_printed_label_with_event_identity(paths)
    payload = json.loads(paths["ocsr"].read_text(encoding="utf-8"))
    payload["targets"][0].pop("reaction_id")
    payload["targets"][0]["reaction_role"] = "unknown"
    paths["ocsr"].write_text(json.dumps(payload), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)
    record = result.artifact["data"]["records"][0]
    assert record["state"] == "UNIVERSAL_REVIEW_REQUIRED"
    request = result.artifact["data"]["universal_reviewer_requests"][0]
    identity = request["reaction_context"]["event_role_identity"]
    assert identity["identity_type"] == "FIGURE_OBJECT_COORDINATE"
    assert identity["structure_object_id"] == "scheme-2:product-II"
    assert "reaction_event_id" not in identity
    assert "REVIEWER_REQUEST_COMPOUND_LABEL_MISSING" not in record["blocking_reasons"]


def test_program_valid_candidate_needs_hash_bound_blind_review_before_release(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    first = _run(tmp_path, default_config, paths)
    assert first.status is ModuleStatus.REVIEW_REQUIRED
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    request_path = tmp_path / "run" / "artifacts" / "structure_state_machine" / "universal_reviewer_requests" / "s-1.json"
    assert json.loads(request_path.read_text(encoding="utf-8")) == request
    assert request["source_crop_sha256"] == sha256_file(Path(request["source_crop"]))
    assert request["rdkit_render_sha256"] == sha256_file(Path(request["rdkit_render"]))
    receipt = _reviewer_receipt(request)
    receipt_path = _write(tmp_path / "reviewer-receipts.json", {"receipts": [receipt]})
    second = _run(tmp_path, default_config, paths, reviewer_receipts_path=receipt_path)
    assert second.status is ModuleStatus.SUCCESS
    assert second.artifact["data"]["records"][0]["state"] == "FORMAL_RELEASE_ELIGIBLE"
    assert second.artifact["data"]["formal_release"] is True


def test_crop_pass_cannot_override_recrop_required_preflight(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    crop = json.loads(paths["crop"].read_text(encoding="utf-8"))
    crop["crops"][0].update({
        "margin_status": "INSUFFICIENT_MARGIN",
        "native_resolution_status": "LOW_RESOLUTION",
        "ocsr_input_preflight": {
            "status": "RECROP_REQUIRED",
            "flags": ["INSUFFICIENT_MARGIN", "LOW_RESOLUTION"],
        },
    })
    paths["crop"].write_text(json.dumps(crop), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)

    record = result.artifact["data"]["records"][0]
    assert record["field_statuses"]["crop_status"] == "FAIL"
    assert record["formal_release_eligible"] is False


def test_state_machine_accepts_only_current_hash_bound_dispatch_receipt(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    first = _run(tmp_path, default_config, paths)
    request_dir = tmp_path / "run" / "artifacts" / "structure_state_machine" / "universal_reviewer_requests"
    staging_root = Path(tempfile.mkdtemp(prefix="chemflow-dispatch-state-machine-")).resolve()
    if not str(staging_root).isascii():
        shutil.rmtree(staging_root)
        pytest.skip("No ASCII-safe system temporary directory is available.")
    try:
        manifest_path = tmp_path / "dispatch-manifest.json"
        manifest = preflight_reviewer_requests(
            request_dir=request_dir,
            staging_root=staging_root,
            output_manifest=manifest_path,
        )
        dispatch_request = json.loads(
            Path(manifest["entries"][0]["dispatch_request_path"]).read_text(encoding="utf-8")
        )
        receipt = _reviewer_receipt(dispatch_request)
        receipt_path = _write(tmp_path / "dispatch-reviewer-receipts.json", {"receipts": [receipt]})

        second = _run(
            tmp_path,
            default_config,
            paths,
            reviewer_dispatch_manifest_path=manifest_path,
            reviewer_receipts_path=receipt_path,
        )

        record = second.artifact["data"]["records"][0]
        assert record["state"] == "FORMAL_RELEASE_ELIGIBLE"
        assert record["formal_release_eligible"] is True
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def test_reviewer_request_recursively_withholds_origin_review_and_release_state(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    stereo = json.loads(paths["stereo"].read_text(encoding="utf-8"))
    stereo["records"][0].update({
        "model_name": "MolScribe",
        "confidence": 0.99,
        "review_status": "PREVIOUS_REVIEW",
        "release_to_graph": True,
        "rdkit_descriptor": "S",
    })
    paths["stereo"].write_text(json.dumps(stereo), encoding="utf-8")
    identity = json.loads(paths["identity"].read_text(encoding="utf-8"))
    identity["structures"][0].update({
        "selected_candidate_id": "molscribe-s-1",
        "model_outputs": [{"model": "MolScribe", "raw_smiles": "CC"}],
        "visual_review_result": {"review_status": "PASS", "scaffold_match": True},
        "release_to_csv": True,
        "page_number": 4,
    })
    paths["identity"].write_text(json.dumps(identity), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)

    request = result.artifact["data"]["universal_reviewer_requests"][0]
    serialized = json.dumps(request, sort_keys=True).lower()
    assert "molscribe" not in serialized
    assert "selected_candidate_id" not in serialized
    assert "model_outputs" not in serialized
    assert "ocsr-candidate" not in serialized
    assert "review_status" not in serialized
    assert "release_to_" not in serialized
    assert "visual_review" not in serialized
    assert '"confidence"' not in serialized
    assert "context_bundle_path" not in request
    assert "context_bundle_sha256" not in request
    assert request["stereo_evidence"]["rdkit_descriptor"] == "S"
    assert request["cross_page_evidence"]["page_number"] == 4
    assert request["source_crop"] == str(tmp_path / "crop.png")


def test_not_evaluated_program_checks_route_to_reviewer_without_generator(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    validated = json.loads(paths["validated"].read_text(encoding="utf-8"))
    validated["validated_structures"][0]["formula_hrms_status"] = None
    paths["validated"].write_text(json.dumps(validated), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)

    record = result.artifact["data"]["records"][0]
    assert record["state"] == "UNIVERSAL_REVIEW_REQUIRED"
    assert result.artifact["data"]["generator_requests"] == []
    assert len(result.artifact["data"]["universal_reviewer_requests"]) == 1
    request = result.artifact["data"]["universal_reviewer_requests"][0]
    assert request["program_preflight_checks"]["formula_hrms"] == "NOT_EVALUATED"
    assert "objective_checks" not in request


def test_reviewer_can_adjudicate_not_evaluated_semantic_evidence(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    validated = json.loads(paths["validated"].read_text(encoding="utf-8"))
    validated["validated_structures"][0]["formula_hrms_status"] = None
    paths["validated"].write_text(json.dumps(validated), encoding="utf-8")
    first = _run(tmp_path, default_config, paths)
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    receipt = _reviewer_receipt(
        request,
        semantic_statuses={"formula_hrms": "NOT_APPLICABLE"},
    )
    receipt_path = _write(tmp_path / "reviewer-receipts-ne.json", {"receipts": [receipt]})

    second = _run(tmp_path, default_config, paths, reviewer_receipts_path=receipt_path)

    record = second.artifact["data"]["records"][0]
    assert record["state"] == "FORMAL_RELEASE_ELIGIBLE"
    assert record["program_checks"]["formula_hrms"] == "NOT_APPLICABLE"
    assert record["check_authorities"]["formula_hrms"] == "CODEX_REVIEWER"
    assert record["formal_release_eligible"] is True
    assert second.artifact["data"]["formal_release"] is True


def test_objective_structure_delta_failure_cannot_be_overridden_by_reviewer_pass(
    tmp_path, default_config
) -> None:
    paths = _inputs(tmp_path, valid=True)
    delta_path = _write(
        tmp_path / "structure-delta.json",
        {
            "document_id": "paper",
            "records": [
                {
                    "structure_id": "s-1",
                    "computed_features": {"molecular_formula": "C2H6"},
                    "text_constraints": [
                        {
                            "constraint_type": "MOLECULAR_FORMULA",
                            "expected_value": "C2H6O",
                        }
                    ],
                    "comparisons": {
                        "formula_status": {
                            "status": "FAIL",
                            "expected": ["C2H6O"],
                            "actual": "C2H6",
                        },
                        "substitution_status": {
                            "status": "NOT_APPLICABLE",
                            "expected": [],
                            "actual": [],
                        },
                        "attachment_status": {
                            "status": "NOT_APPLICABLE",
                            "expected": [],
                            "actual": [],
                        },
                    },
                    "issue_codes": ["FORMULA_MISMATCH"],
                    "overall_status": "FAIL",
                }
            ],
        },
    )
    first = _run(
        tmp_path,
        default_config,
        paths,
        structure_delta_path=delta_path,
    )
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    objective_json = json.dumps(request["objective_facts"], sort_keys=True)
    assert '"status"' not in objective_json
    assert "FORMULA_MISMATCH" not in objective_json
    receipt_path = _write(
        tmp_path / "reviewer-pass-despite-formula.json",
        {"receipts": [_reviewer_receipt(request)]},
    )

    second = _run(
        tmp_path,
        default_config,
        paths,
        structure_delta_path=delta_path,
        reviewer_receipts_path=receipt_path,
    )

    record = second.artifact["data"]["records"][0]
    assert record["universal_review_decision"] == "PASS"
    assert record["field_statuses"]["formula_status"] == "FAIL"
    assert record["state"] == "INSUFFICIENT_EVIDENCE"
    assert record["formal_release_eligible"] is False


def test_reviewer_repair_may_supply_smiles_but_requires_complete_revalidation(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    first = _run(tmp_path, default_config, paths)
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    receipt = _reviewer_receipt(request, decision="REPAIR", repaired_smiles="CCC")
    receipt_path = _write(tmp_path / "reviewer-repair.json", {"receipts": [receipt]})

    second = _run(tmp_path, default_config, paths, reviewer_receipts_path=receipt_path)

    record = second.artifact["data"]["records"][0]
    assert record["state"] == "LOCAL_REPAIR_REQUIRED"
    assert record["selected_smiles"] == "CC"
    assert record["formal_release_eligible"] is False
    assert record["history"][-1]["repaired_smiles_candidate"] == "CCC"
    assert record["history"][-1]["reason"].endswith("a fresh Universal Review.")


def test_reviewer_repair_receipt_is_consumed_idempotently(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    first = _run(tmp_path, default_config, paths)
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    receipt = _reviewer_receipt(request, decision="REPAIR", repaired_smiles="CCC")
    receipt_path = _write(tmp_path / "reviewer-repair-idempotent.json", {"receipts": [receipt]})

    second = _run(tmp_path, default_config, paths, reviewer_receipts_path=receipt_path)
    prior_path = _write(tmp_path / "prior-state-machine.json", second.artifact)
    third = _run(
        tmp_path,
        default_config,
        paths,
        reviewer_receipts_path=receipt_path,
        prior_state_machine_path=prior_path,
    )

    second_record = second.artifact["data"]["records"][0]
    third_record = third.artifact["data"]["records"][0]
    assert third_record["state"] == "LOCAL_REPAIR_REQUIRED"
    assert third_record["repair_attempts"] == 1
    assert third_record["history"] == second_record["history"]


def test_reviewer_pass_with_unresolved_audit_is_not_accepted(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    first = _run(tmp_path, default_config, paths)
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    receipt = _reviewer_receipt(request)
    receipt["audits"]["scaffold"]["status"] = "INSUFFICIENT_EVIDENCE"
    receipt_path = _write(tmp_path / "reviewer-invalid-pass.json", {"receipts": [receipt]})

    second = _run(tmp_path, default_config, paths, reviewer_receipts_path=receipt_path)

    record = second.artifact["data"]["records"][0]
    assert record["state"] == "UNIVERSAL_REVIEW_REQUIRED"
    assert record["formal_release_eligible"] is False


def test_reviewer_receipt_cannot_claim_release_authority(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    first = _run(tmp_path, default_config, paths)
    request = first.artifact["data"]["universal_reviewer_requests"][0]
    receipt = _reviewer_receipt(request)
    receipt["release_authority"] = "FORMAL_RELEASE"
    receipt_path = _write(tmp_path / "reviewer-release-claim.json", {"receipts": [receipt]})

    second = _run(tmp_path, default_config, paths, reviewer_receipts_path=receipt_path)

    record = second.artifact["data"]["records"][0]
    assert record["state"] == "UNIVERSAL_REVIEW_REQUIRED"
    assert record["formal_release_eligible"] is False


def test_incomplete_generator_context_is_blocked_before_request_emission(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=False)
    for key, collection in (("validated", "validated_structures"), ("resolved", "structures")):
        value = json.loads(paths[key].read_text(encoding="utf-8"))
        value[collection][0]["compound_label"] = None
        paths[key].write_text(json.dumps(value), encoding="utf-8")
    ocsr = json.loads(paths["ocsr"].read_text(encoding="utf-8"))
    ocsr["targets"][0]["compound_label"] = None
    paths["ocsr"].write_text(json.dumps(ocsr), encoding="utf-8")
    crop = json.loads(paths["crop"].read_text(encoding="utf-8"))
    crop["crops"][0]["compound_label"] = None
    paths["crop"].write_text(json.dumps(crop), encoding="utf-8")
    evidence = json.loads(paths["evidence"].read_text(encoding="utf-8"))
    evidence["bundles"][0]["ocr_labels"] = []
    paths["evidence"].write_text(json.dumps(evidence), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)

    record = result.artifact["data"]["records"][0]
    assert record["state"] == "INSUFFICIENT_EVIDENCE"
    assert "GENERATOR_REQUEST_COMPOUND_LABEL_MISSING" in record["blocking_reasons"]
    assert result.artifact["data"]["generator_requests"] == []


def test_bounded_ocsr_artifact_is_rejected_for_missing_crop_qc_target(tmp_path, default_config) -> None:
    paths = _inputs(tmp_path, valid=True)
    ocsr = json.loads(paths["ocsr"].read_text(encoding="utf-8"))
    ocsr["targets"] = []
    paths["ocsr"].write_text(json.dumps(ocsr), encoding="utf-8")

    result = _run(tmp_path, default_config, paths)

    record = result.artifact["data"]["records"][0]
    assert record["state"] == "INSUFFICIENT_EVIDENCE"
    assert record["blocking_reasons"] == ["OCSR_TARGET_MISSING_FROM_UNIFIED_ARTIFACT"]
    assert result.artifact["data"]["universal_reviewer_requests"] == []
    assert any(issue["code"] == "UNIFIED_OCSR_COVERAGE_MISMATCH" for issue in result.artifact["issues"])
