"""Program-controlled strict state machine for visual chemical structures.

The module deliberately does not call an LLM.  It emits hash-bound request
packages and consumes only receipt files.  A Reviewer may propose a repaired
SMILES and adjudicate explicitly delegated semantic checks, but the program
still owns candidate revalidation, state transitions, and release flags.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.event_role_identity import (
    build_event_role_identity,
    valid_event_role_identity,
)
from chem_workflow.modules.structure_state_machine.preflight import (
    PREFLIGHT_CONTRACT,
    validate_dispatch_manifest_entry,
)
from chem_workflow.modules.source_evidence_recovery import validate_source_evidence_recovery_bundle
from chem_workflow.schemas.structure_state_machine import SCHEMA_NAME, STATE_MACHINE_VERSION, STRUCTURE_STATE_MACHINE_SCHEMA
from chem_workflow.statuses.common import ModuleStatus

_CHECKS = ("rdkit_chemistry", "formula_hrms", "name_scaffold_substitution", "abbreviations", "reaction_continuity", "protecting_group_lifecycle", "stereochemistry", "cross_page_identity")
_PROGRAM_ONLY_CHECKS = ("rdkit_chemistry", "abbreviations", "reaction_continuity")
_REVIEWER_SEMANTIC_CHECKS = ("formula_hrms", "name_scaffold_substitution", "protecting_group_lifecycle", "stereochemistry", "cross_page_identity")
_REVIEWER_CHECK_STATUSES = {"PASS", "FAIL", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE"}
_REVIEWER_RECEIPT_KEYS_V2 = {
    "response_contract",
    "structure_id",
    "request_sha256",
    "decision",
    "audits",
    "semantic_checks",
    "repair_instructions",
    "repaired_smiles",
    "review_isolation",
    "release_authority",
}
_REVIEWER_RECEIPT_KEYS_V3 = {
    *_REVIEWER_RECEIPT_KEYS_V2,
    "repair_mode",
    "stereo_cip_targets",
}
_GENERATOR_FIELDS = ("smiles_candidates", "core_scaffold", "functional_groups", "substituents_and_positions", "stereo_claim", "expected_reaction_change", "uncertainties")
_REVIEWER_FORBIDDEN_KEY_PARTS = (
    "candidate_id",
    "checkpoint",
    "confirm",
    "confidence",
    "fingerprint",
    "generator",
    "history",
    "issue",
    "mismatch",
    "model",
    "outcome",
    "ranking",
    "raw_output",
    "raw_smiles",
    "reasoning",
    "release",
    "repair",
    "review",
    "selected",
    "selection",
    "validation",
    "visual",
)
_REVIEWER_FORBIDDEN_KEYS = {
    "canonical_smiles",
    "isomeric_smiles",
    "candidate_smiles",
    "evidence_recovery_required",
    "reasons",
    "source_ref",
    "status",
}


@dataclass(frozen=True)
class StructureStateMachineSettings:
    crop_qc_path: Path
    ocsr_candidates_path: Path
    resolved_structures_path: Path
    validated_structures_path: Path
    visual_review_path: Path
    stereo_evidence_path: Path
    candidate_evidence_path: Path | None = None
    structure_identity_path: Path | None = None
    generator_receipts_path: Path | None = None
    reviewer_receipts_path: Path | None = None
    reviewer_dispatch_manifest_path: Path | None = None
    prior_state_machine_path: Path | None = None
    structure_delta_path: Path | None = None
    reaction_mapping_path: Path | None = None
    source_evidence_recovery_path: Path | None = None


class StereoRepairProvider(Protocol):
    def run(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def provenance_config(self) -> dict[str, object]: ...


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    result = value.get("data", value)
    if not isinstance(result, dict):
        raise ValueError(f"Expected public data object: {path}")
    return result


def _rows(value: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("receipts", "responses", "records", "reviews"):
        rows = value.get(key)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


class StructureStateMachine(BaseModule):
    """Enforce ordered transitions around hash-bound AI evidence."""
    stage_id = "structure_state_machine"
    schema_name = SCHEMA_NAME
    output_schema = STRUCTURE_STATE_MACHINE_SCHEMA
    producer_version = STATE_MACHINE_VERSION

    def __init__(
        self,
        settings: StructureStateMachineSettings,
        *,
        stereo_repair_provider: StereoRepairProvider | None = None,
    ) -> None:
        self.settings = settings
        self.stereo_repair_provider = stereo_repair_provider

    def empty_data(self) -> dict[str, Any]:
        return {"document_id": "unavailable", "state_machine_version": STATE_MACHINE_VERSION, "source_paths": {}, "retry_policy": {"max_local_repairs": 2, "max_regenerations": 1}, "records": [], "generator_requests": [], "universal_reviewer_requests": [], "review_queue": [], "formal_release_eligible_count": 0, "formal_release": False, "status_summary": {"NO_STRUCTURES": 1}, "document_status": "NO_STRUCTURES", "outputs": {"state_machine": "unavailable", "generator_requests": "unavailable", "universal_reviewer_requests": "unavailable", "review_queue": "unavailable"}}

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths: dict[str, Path] = {
            "crop_qc": self.settings.crop_qc_path.resolve(), "ocsr_candidates": self.settings.ocsr_candidates_path.resolve(),
            "resolved_structures": self.settings.resolved_structures_path.resolve(), "validated_structures": self.settings.validated_structures_path.resolve(),
            "visual_review": self.settings.visual_review_path.resolve(), "stereo_evidence": self.settings.stereo_evidence_path.resolve(),
        }
        optional = {
            "candidate_evidence": self.settings.candidate_evidence_path,
            "structure_identity": self.settings.structure_identity_path,
            "generator_receipts": self.settings.generator_receipts_path,
            "reviewer_receipts": self.settings.reviewer_receipts_path,
            "reviewer_dispatch_manifest": self.settings.reviewer_dispatch_manifest_path,
            "prior_state_machine": self.settings.prior_state_machine_path,
            "structure_delta": self.settings.structure_delta_path,
            "reaction_mapping": self.settings.reaction_mapping_path,
            "source_evidence_recovery": self.settings.source_evidence_recovery_path,
        }
        paths.update({name: path.resolve() for name, path in optional.items() if path is not None})
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        source = {name: _data(path) for name, path in paths.items()}
        if "source_evidence_recovery" in source:
            validate_source_evidence_recovery_bundle(source["source_evidence_recovery"])
        core = ("crop_qc", "ocsr_candidates", "resolved_structures", "validated_structures", "visual_review", "stereo_evidence")
        document_ids = {str(source[name].get("document_id")) for name in core if isinstance(source[name].get("document_id"), str) and source[name].get("document_id")}
        if len(document_ids) != 1:
            raise ValueError("State-machine core inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        recovery_document_id = source.get("source_evidence_recovery", {}).get("document_id")
        if recovery_document_id is not None and recovery_document_id != document_id:
            raise ValueError("Source-evidence recovery and core inputs must share document_id.")
        if source.get("source_evidence_recovery", {}).get("release_authority") not in {None, "NONE"}:
            raise ValueError("Source-evidence recovery cannot claim release authority.")
        resolved = {str(row.get("structure_id")): row for row in source["resolved_structures"].get("structures", source["resolved_structures"].get("resolutions", [])) if isinstance(row, dict) and isinstance(row.get("structure_id"), str)}
        visual = {str(row.get("structure_id")): row for row in source["visual_review"].get("reviews", []) if isinstance(row, dict) and isinstance(row.get("structure_id"), str)}
        stereo = {str(row.get("structure_id")): row for row in source["stereo_evidence"].get("records", source["stereo_evidence"].get("structures", [])) if isinstance(row, dict) and isinstance(row.get("structure_id"), str)}
        identity = {str(row.get("structure_object_id", row.get("structure_id"))): row for row in source.get("structure_identity", {}).get("structures", []) if isinstance(row, dict) and isinstance(row.get("structure_object_id", row.get("structure_id")), str)}
        ocsr_targets = {str(row.get("segment_id")): row for row in source["ocsr_candidates"].get("targets", []) if isinstance(row, dict) and isinstance(row.get("segment_id"), str)}
        crop_rows = {str(row.get("segment_id")): row for row in source["crop_qc"].get("crops", []) if isinstance(row, dict) and isinstance(row.get("segment_id"), str)}
        expected_ocsr_segments = {
            segment_id
            for segment_id, crop in crop_rows.items()
            if crop.get("release_to_ocsr") is True
            and crop.get("status") == "CROP_PASS"
            and crop.get("special_type") not in {"GENERIC_SCAFFOLD", "OPEN_FRAGMENT"}
        }
        missing_ocsr_segments = expected_ocsr_segments - set(ocsr_targets)
        evidence_by_segment: dict[str, dict[str, Any]] = {}
        for bundle in source.get("candidate_evidence", {}).get("bundles", []):
            if not isinstance(bundle, dict):
                continue
            target_crop = bundle.get("target_crop")
            segment = target_crop.get("segment_id") if isinstance(target_crop, dict) else None
            if isinstance(segment, str):
                evidence_by_segment[segment] = bundle
        prior = {str(row.get("structure_id")): row for row in source.get("prior_state_machine", {}).get("records", []) if isinstance(row, dict) and isinstance(row.get("structure_id"), str)}
        generator_receipts = {str(row.get("structure_id")): row for row in _rows(source.get("generator_receipts", {})) if isinstance(row.get("structure_id"), str)}
        reviewer_receipts = {str(row.get("structure_id")): row for row in _rows(source.get("reviewer_receipts", {})) if isinstance(row.get("structure_id"), str)}
        recovery_by_structure = {
            str(row.get("structure_id")): row
            for row in source.get("source_evidence_recovery", {}).get("records", [])
            if isinstance(row, dict) and isinstance(row.get("structure_id"), str)
        }
        dispatch_manifest = source.get("reviewer_dispatch_manifest")
        delta_by_structure = {
            str(item.get("structure_id")): item
            for item in source.get("structure_delta", {}).get("records", [])
            if isinstance(item, dict) and isinstance(item.get("structure_id"), str)
        }
        mapping_by_structure: dict[str, dict[str, Any]] = {}
        for item in source.get("reaction_mapping", {}).get("records", []):
            if not isinstance(item, dict):
                continue
            identifiers = [
                item.get("structure_id"),
                item.get("reaction_id"),
                *(item.get("structure_ids", []) if isinstance(item.get("structure_ids"), list) else []),
            ]
            for identifier in identifiers:
                if isinstance(identifier, str) and identifier:
                    mapping_by_structure[identifier] = item
        dispatch_entries = {
            str(entry.get("structure_id")): entry
            for entry in (dispatch_manifest or {}).get("entries", [])
            if isinstance(entry, dict) and isinstance(entry.get("structure_id"), str)
        }
        dispatch_manifest_blockers: list[str] = []
        if dispatch_manifest is not None:
            if dispatch_manifest.get("contract") != PREFLIGHT_CONTRACT:
                dispatch_manifest_blockers.append("REVIEWER_DISPATCH_MANIFEST_CONTRACT_MISMATCH")
            if dispatch_manifest.get("release_authority") != "NONE":
                dispatch_manifest_blockers.append("REVIEWER_DISPATCH_MANIFEST_RELEASE_AUTHORITY_CLAIMED")
        validated = [row for row in source["validated_structures"].get("validated_structures", source["validated_structures"].get("structures", [])) if isinstance(row, dict) and isinstance(row.get("structure_id"), str)]

        records: list[dict[str, Any]] = []
        generator_requests: list[dict[str, Any]] = []
        reviewer_requests: list[dict[str, Any]] = []
        for row in sorted(validated, key=lambda item: str(item["structure_id"])):
            structure_id = str(row["structure_id"])
            selected = resolved.get(structure_id, {})
            visual_row = visual.get(structure_id)
            stereo_row = stereo.get(structure_id)
            identity_row = identity.get(structure_id)
            delta_row = delta_by_structure.get(structure_id)
            mapping_row = mapping_by_structure.get(structure_id)
            recovery_row = recovery_by_structure.get(structure_id)
            checks = self._program_checks(row, selected, visual_row, stereo_row, identity_row)
            checks = self._apply_source_recovery_conflicts(checks, recovery_row)
            smiles = selected.get("selected_smiles") if isinstance(selected.get("selected_smiles"), str) else row.get("canonical_smiles_isomeric") if isinstance(row.get("canonical_smiles_isomeric"), str) else None
            segment_id = str(selected.get("segment_id") or row.get("segment_id") or structure_id)
            ocsr_target = ocsr_targets.get(segment_id, {})
            crop_row = crop_rows.get(segment_id, {})
            evidence_bundle = evidence_by_segment.get(segment_id, {})
            request_evidence = self._request_evidence(
                structure_id=structure_id,
                segment_id=segment_id,
                row=row,
                selected=selected,
                visual=visual_row,
                stereo=stereo_row,
                identity=identity_row,
                ocsr_target=ocsr_target,
                crop=crop_row,
                evidence_bundle=evidence_bundle,
                source_recovery=recovery_row,
            )
            previous = prior.get(structure_id, {})
            repair_attempts = int(previous.get("repair_attempts", 0)) if isinstance(previous.get("repair_attempts", 0), int) else 0
            regeneration_attempts = int(previous.get("regeneration_attempts", 0)) if isinstance(previous.get("regeneration_attempts", 0), int) else 0
            history = list(previous.get("history", [])) if isinstance(previous.get("history"), list) else []
            if not history:
                history = [{"state": "MOLSCRIBE_PENDING", "reason": "MolScribe is the only permitted first-pass generator."}, {"state": "PROGRAM_VALIDATION_PENDING", "reason": "Candidate enters all eight deterministic checks."}]
            refs = self._refs(row, selected, visual_row, stereo_row, identity_row, ocsr_target, crop_row, evidence_bundle, recovery_row)
            program_only_failures = [name for name in _PROGRAM_ONLY_CHECKS if checks[name] in {"FAIL", "CONFLICT"}]
            candidate_origin = self._origin(selected, previous, ocsr_target)
            check_authorities = {
                name: "NOT_EVALUATED" if status == "NOT_EVALUATED" else "PROGRAM"
                for name, status in checks.items()
            }
            field_statuses = self._field_statuses(
                checks=checks,
                crop=crop_row,
                evidence=request_evidence,
                evidence_refs=refs,
                structure_delta=delta_row,
                reaction_mapping=mapping_row,
                structure_delta_supplied="structure_delta" in source,
                reaction_mapping_supplied="reaction_mapping" in source,
                source_recovery=recovery_row,
            )
            recovery_status = (
                str(recovery_row.get("recovery_status"))
                if isinstance(recovery_row, dict)
                and recovery_row.get("recovery_status") in {
                    "COMPLETE", "PARTIAL", "CONFLICT", "NOT_FOUND", "SOURCE_UNREADABLE",
                }
                else "NOT_REQUESTED"
            )
            record: dict[str, Any] = {"structure_id": structure_id, "segment_id": segment_id, "state": "PROGRAM_VALIDATION_PENDING", "candidate_origin": candidate_origin, "selected_smiles": smiles, "program_checks": checks, "check_authorities": check_authorities, "field_statuses": field_statuses, "universal_review_decision": "NOT_RECEIVED", "repair_attempts": repair_attempts, "regeneration_attempts": regeneration_attempts, "source_evidence_recovery_status": recovery_status, "formal_release_eligible": False, "blocking_reasons": [], "evidence_refs": refs, "history": history}
            if segment_id in missing_ocsr_segments:
                record.update(
                    state="INSUFFICIENT_EVIDENCE",
                    blocking_reasons=["OCSR_TARGET_MISSING_FROM_UNIFIED_ARTIFACT"],
                    history=history + [{
                        "state": "INSUFFICIENT_EVIDENCE",
                        "reason": "The current OCSR artifact does not cover this Crop-QC-approved segment; bounded artifacts cannot enter whole-paper review.",
                    }],
                )
            elif program_only_failures:
                trigger = "MOLSCRIBE_PROGRAM_VALIDATION_FAILED" if candidate_origin == "MOLSCRIBE" else "CANDIDATE_REVALIDATION_FAILED"
                request = self._generator_request(structure_id, segment_id, row, checks, trigger, request_evidence)
                request_blockers = self._request_blockers(request, request_type="GENERATOR")
                receipt = generator_receipts.get(structure_id)
                if request_blockers:
                    record.update(
                        state="INSUFFICIENT_EVIDENCE",
                        blocking_reasons=request_blockers,
                        history=history + [{
                            "state": "INSUFFICIENT_EVIDENCE",
                            "reason": "The Generator request contract is incomplete; no AI request was emitted.",
                            "request_blockers": request_blockers,
                        }],
                    )
                elif candidate_origin == "MOLSCRIBE" and self._valid_generator_receipt(receipt, request):
                    record.update(state="AI_GENERATION_VALIDATION_PENDING", blocking_reasons=["AI_CANDIDATES_MUST_BE_INSERTED_AS_RAW_CANDIDATES_AND_REVALIDATED"], history=history + [{"state": "AI_GENERATION_VALIDATION_PENDING", "reason": "Hash-bound AI candidates received; resolver and validator must re-run before review.", "generator_receipt_sha256": sha256_value(receipt), "raw_smiles_candidates": receipt["smiles_candidates"]}])
                elif candidate_origin != "MOLSCRIBE":
                    # A Generator receipt may contain up to three raw
                    # candidates, but it is not a license to keep calling the
                    # Generator.  A non-MolScribe candidate that still fails
                    # validation must be replaced from that archived set or
                    # escalated.  A new full generation is legal only after
                    # a Universal Reviewer REJECT transition below.
                    record.update(state="MANUAL_REVIEW_REQUIRED", blocking_reasons=["AI_CANDIDATE_REVALIDATION_FAILED"], history=history + [{"state": "MANUAL_REVIEW_REQUIRED", "reason": "A non-MolScribe candidate failed complete validation; no additional generation is permitted without a reviewer REJECT."}])
                else:
                    record.update(state="AI_GENERATION_REQUIRED", blocking_reasons=[f"PROGRAM_CHECK_{name.upper()}_{checks[name]}" for name in program_only_failures], history=history + [{"state": "AI_GENERATION_REQUIRED", "reason": "Only a failed program-owned structure check may enter AI generation."}])
                    generator_requests.append(request)
            else:
                canonical_request = self._reviewer_request(
                    structure_id, segment_id, smiles, checks, request_evidence,
                    structure_delta=delta_row, reaction_mapping=mapping_row,
                )
                request = canonical_request
                dispatch_blockers = list(dispatch_manifest_blockers)
                if dispatch_manifest is not None and not dispatch_blockers:
                    dispatch_request, entry_blockers = validate_dispatch_manifest_entry(
                        entry=dispatch_entries.get(structure_id),
                        canonical_request=canonical_request,
                    )
                    dispatch_blockers.extend(entry_blockers)
                    if dispatch_request is not None:
                        request = dispatch_request
                request_blockers = sorted(set(
                    dispatch_blockers + self._request_blockers(request, request_type="REVIEWER")
                ))
                receipt = reviewer_receipts.get(structure_id)
                decision = "NOT_RECEIVED" if request_blockers else self._reviewer_decision(receipt, request)
                record["universal_review_decision"] = decision
                record["field_statuses"]["ai_universal_review_status"] = (
                    "PASS" if decision == "PASS"
                    else "FAIL" if decision in {"REPAIR", "REJECT"}
                    else "INSUFFICIENT_EVIDENCE"
                )
                if decision != "NOT_RECEIVED":
                    checks = self._apply_reviewer_semantic_checks(checks, receipt)
                    check_authorities = {
                        **check_authorities,
                        **{name: "CODEX_REVIEWER" for name in _REVIEWER_SEMANTIC_CHECKS},
                    }
                    record["program_checks"] = checks
                    record["check_authorities"] = check_authorities
                    record["field_statuses"] = self._apply_reviewer_field_statuses(
                        record["field_statuses"], checks
                    )
                if request_blockers:
                    record.update(
                        state="INSUFFICIENT_EVIDENCE",
                        blocking_reasons=request_blockers,
                        history=history + [{
                            "state": "INSUFFICIENT_EVIDENCE",
                            "reason": "The blinded Universal Reviewer request contract is incomplete; no AI request was emitted.",
                            "request_blockers": request_blockers,
                        }],
                    )
                elif decision == "PASS":
                    unresolved = [name for name, status in checks.items() if status not in {"PASS", "NOT_APPLICABLE"}]
                    unresolved_fields = [
                        name for name, status in record["field_statuses"].items()
                        if status not in {"PASS", "NOT_APPLICABLE"}
                    ]
                    if unresolved or unresolved_fields:
                        record.update(
                            state="INSUFFICIENT_EVIDENCE",
                            blocking_reasons=[
                                *[f"CHECK_{name.upper()}_{checks[name]}" for name in unresolved],
                                *[f"FIELD_{name.upper()}_{record['field_statuses'][name]}" for name in unresolved_fields],
                            ],
                            history=history + [{
                                "state": "INSUFFICIENT_EVIDENCE",
                                "reason": "The independent Reviewer passed the candidate, but one or more required checks or field gates remain unresolved.",
                                "unresolved_checks": unresolved,
                                "unresolved_field_statuses": unresolved_fields,
                                "reviewer_receipt_sha256": sha256_value(receipt),
                                "reviewer_audits": receipt["audits"],
                                "reviewer_semantic_checks": receipt["semantic_checks"],
                            }],
                        )
                    else:
                        record.update(state="FORMAL_RELEASE_ELIGIBLE", formal_release_eligible=True, history=history + [{"state": "FORMAL_RELEASE_ELIGIBLE", "reason": "All program-owned checks and Codex-adjudicated semantic checks passed or were explicitly not applicable.", "reviewer_receipt_sha256": sha256_value(receipt), "reviewer_audits": receipt["audits"], "reviewer_semantic_checks": receipt["semantic_checks"]}])
                elif decision == "REPAIR":
                    receipt_sha256 = sha256_value(receipt)
                    receipt_already_consumed = any(
                        isinstance(entry, dict)
                        and entry.get("reviewer_receipt_sha256") == receipt_sha256
                        for entry in history
                    )
                    if receipt_already_consumed:
                        record.update(
                            state="LOCAL_REPAIR_REQUIRED",
                            blocking_reasons=["UNIVERSAL_REVIEW_REPAIR_REVALIDATION_REQUIRED"],
                            history=history,
                        )
                    elif repair_attempts >= 2:
                        record.update(state="MANUAL_REVIEW_REQUIRED", blocking_reasons=["LOCAL_REPAIR_LIMIT_REACHED"], history=history + [{"state": "MANUAL_REVIEW_REQUIRED", "reason": "Two local repairs were already consumed."}])
                    else:
                        repaired_smiles, repair_receipt, repair_error = self._materialize_repair_candidate(
                            receipt,
                            smiles,
                        )
                        if repair_error:
                            record.update(
                                state="MANUAL_REVIEW_REQUIRED",
                                blocking_reasons=[repair_error],
                                history=history + [{
                                    "state": "MANUAL_REVIEW_REQUIRED",
                                    "reason": "The Reviewer requested a deterministic CIP repair, but the program could not produce a verified raw candidate.",
                                    "reviewer_receipt_sha256": receipt_sha256,
                                    "repair_instructions": receipt["repair_instructions"],
                                    "stereo_cip_targets": receipt.get("stereo_cip_targets"),
                                    "repair_error": repair_error,
                                }],
                            )
                        else:
                            record.update(
                                state="LOCAL_REPAIR_REQUIRED",
                                repair_attempts=repair_attempts + 1,
                                blocking_reasons=["UNIVERSAL_REVIEW_REPAIR_REVALIDATION_REQUIRED"],
                                history=history + [{
                                    "state": "LOCAL_REPAIR_REQUIRED",
                                    "reason": "A Reviewer repair was materialized as a raw candidate; it must re-enter resolver, RDKit, back-render, stereo/CIP, identity, and a fresh Universal Review.",
                                    "reviewer_receipt_sha256": receipt_sha256,
                                    "reviewer_audits": receipt["audits"],
                                    "reviewer_semantic_checks": receipt["semantic_checks"],
                                    "repair_instructions": receipt["repair_instructions"],
                                    "repair_mode": receipt.get("repair_mode") or "SMILES_CANDIDATE",
                                    "stereo_cip_targets": receipt.get("stereo_cip_targets"),
                                    "rdkit_cip_assignment_receipt": repair_receipt,
                                    "repaired_smiles_candidate": repaired_smiles,
                                }],
                            )
                elif decision == "REJECT":
                    if regeneration_attempts >= 1:
                        record.update(state="MANUAL_REVIEW_REQUIRED", blocking_reasons=["FULL_REGENERATION_LIMIT_REACHED"], history=history + [{"state": "MANUAL_REVIEW_REQUIRED", "reason": "One complete regeneration was already consumed."}])
                    else:
                        regeneration_attempts += 1
                        regen = self._generator_request(structure_id, segment_id, row, checks, "UNIVERSAL_REVIEW_REJECTED", request_evidence)
                        record.update(state="REGENERATION_REQUIRED", regeneration_attempts=regeneration_attempts, blocking_reasons=["UNIVERSAL_REVIEW_REJECT"], history=history + [{"state": "REGENERATION_REQUIRED", "reason": "Reviewer rejected the candidate; one full regeneration is permitted."}])
                        generator_requests.append(regen)
                elif decision == "INSUFFICIENT_EVIDENCE":
                    record.update(state="INSUFFICIENT_EVIDENCE", blocking_reasons=["UNIVERSAL_REVIEW_INSUFFICIENT_EVIDENCE"], history=history + [{"state": "INSUFFICIENT_EVIDENCE", "reason": "The Reviewer could not resolve the structure or one of the delegated semantic checks.", "reviewer_audits": receipt["audits"], "reviewer_semantic_checks": receipt["semantic_checks"]}])
                else:
                    record.update(state="UNIVERSAL_REVIEW_REQUIRED", blocking_reasons=["UNIVERSAL_REVIEW_RECEIPT_MISSING_OR_INVALID"], history=history + [{"state": "UNIVERSAL_REVIEW_REQUIRED", "reason": "Every program-valid candidate requires a blind universal review."}])
                    reviewer_requests.append(request)
            records.append(record)

        context.prepare()
        output_dir = context.artifact_dir / self.stage_id
        files = {"state_machine": output_dir / "structure_state_machine.json", "generator_requests": output_dir / "ai_structure_generator_requests.json", "universal_reviewer_requests": output_dir / "ai_universal_reviewer_requests.json", "review_queue": output_dir / "structure_state_machine_queue.json"}
        atomic_write_json(files["generator_requests"], {"document_id": document_id, "state_machine_version": STATE_MACHINE_VERSION, "requests": generator_requests})
        atomic_write_json(files["universal_reviewer_requests"], {"document_id": document_id, "state_machine_version": STATE_MACHINE_VERSION, "requests": reviewer_requests})
        generator_request_dir = output_dir / "generator_requests"
        reviewer_request_dir = output_dir / "universal_reviewer_requests"
        for request in generator_requests:
            atomic_write_json(generator_request_dir / f"{_safe_file_name(str(request['structure_id']))}.json", request)
        for request in reviewer_requests:
            atomic_write_json(reviewer_request_dir / f"{_safe_file_name(str(request['structure_id']))}.json", request)
        queue = [{"structure_id": item["structure_id"], "state": item["state"], "blocking_reasons": item["blocking_reasons"], "release_blocked": not item["formal_release_eligible"]} for item in records if not item["formal_release_eligible"]]
        atomic_write_json(files["review_queue"], {"document_id": document_id, "state_machine_version": STATE_MACHINE_VERSION, "records": queue})
        summary = Counter(record["state"] for record in records)
        formal_count = sum(record["formal_release_eligible"] for record in records)
        data = {"document_id": document_id, "state_machine_version": STATE_MACHINE_VERSION, "source_paths": {name: str(path) for name, path in paths.items()}, "retry_policy": {"max_local_repairs": 2, "max_regenerations": 1}, "records": records, "generator_requests": generator_requests, "universal_reviewer_requests": reviewer_requests, "review_queue": queue, "formal_release_eligible_count": formal_count, "formal_release": bool(records) and formal_count == len(records), "status_summary": dict(sorted(summary.items())), "document_status": "NO_STRUCTURES" if not records else "STATE_MACHINE_COMPLETE" if formal_count == len(records) else "REVIEW_REQUIRED", "outputs": {key: str(path.resolve()) for key, path in files.items()}}
        atomic_write_json(files["state_machine"], data)
        provenance = [{"evidence_id": f"structure-state-input-{name}-{sha256_file(path)[:16]}", "producer": self.stage_id, "source_type": "PUBLIC_JSON_INPUT", "source_ref": str(path), "source_hash": sha256_file(path), "page": None, "bbox": None, "field_paths": ["data.records"], "notes": "Hash-bound state-machine input."} for name, path in paths.items()]
        status = ModuleStatus.NO_DATA if not records else ModuleStatus.SUCCESS if data["formal_release"] else ModuleStatus.REVIEW_REQUIRED
        issues = [] if data["formal_release"] or not records else [{"code": "STRUCTURE_STATE_MACHINE_RELEASE_BLOCKED", "message": "One or more structures have not completed program validation and independent universal review.", "severity": "WARNING", "details": {"status_summary": data["status_summary"]}}]
        if missing_ocsr_segments:
            issues.append({"code": "UNIFIED_OCSR_COVERAGE_MISMATCH", "message": "The OCSR artifact omits one or more Crop-QC-approved segments.", "severity": "ERROR", "details": {"missing_segment_ids": sorted(missing_ocsr_segments)}})
        return ModuleExecution(status=status, data=data, provenance=provenance, issues=issues, metrics={"structure_count": len(records), "generator_request_count": len(generator_requests), "universal_reviewer_request_count": len(reviewer_requests), "formal_release_eligible_count": formal_count, "request_context_blocked_count": sum(record["state"] == "INSUFFICIENT_EVIDENCE" for record in records), "expected_ocsr_segment_count": len(expected_ocsr_segments), "actual_ocsr_target_count": len(ocsr_targets), "missing_ocsr_segment_count": len(missing_ocsr_segments)})

    @staticmethod
    def _origin(selected: dict[str, Any], previous: dict[str, Any], ocsr_target: dict[str, Any]) -> str:
        source = str(selected.get("selection_source") or selected.get("candidate_origin") or "")
        if source in {"AI_STRUCTURE_GENERATOR", "LOCAL_REPAIR"}:
            return source
        if isinstance(previous.get("candidate_origin"), str) and previous["candidate_origin"] in {"AI_STRUCTURE_GENERATOR", "LOCAL_REPAIR"}:
            return previous["candidate_origin"]
        if any(
            isinstance(candidate, dict) and candidate.get("model_name") == "MolScribe"
            for candidate in ocsr_target.get("candidates", [])
        ):
            return "MOLSCRIBE"
        return "MOLSCRIBE" if selected else "UNKNOWN"

    @staticmethod
    def _refs(*rows: dict[str, Any] | None) -> list[str]:
        result: list[str] = []
        for row in rows:
            if isinstance(row, dict):
                for key in ("evidence_refs", "provenance_ids"):
                    result.extend(str(value) for value in row.get(key, []) if isinstance(value, str))
        return list(dict.fromkeys(result))

    @staticmethod
    def _program_checks(row: dict[str, Any], selected: dict[str, Any], visual: dict[str, Any] | None, stereo: dict[str, Any] | None, identity: dict[str, Any] | None) -> dict[str, str]:
        rdkit = "PASS" if row.get("parse_pass") is True and row.get("sanitize_pass") is True and row.get("validation_status") in {"STRUCTURE_VALID", "STRUCTURE_PARTIAL"} else "FAIL"
        abbreviation = "PASS" if not any(message.get("code") in {"UNRESOLVED_SYMBOL", "MARKUSH_OR_DUMMY", "UNRESOLVED_SYMBOL_DEFINITION", "WILDCARD_ATOM_PRESENT"} for message in row.get("validation_messages", []) if isinstance(message, dict)) else "FAIL"
        reaction = "PASS" if row.get("release_connectivity") is True else "FAIL"
        stereo_status = str((stereo or {}).get("release_status") or (stereo or {}).get("stereo_status") or row.get("stereo_status") or "")
        stereo_classification = str((stereo or {}).get("evidence_classification") or "")
        if (stereo or {}).get("release_stereo") is True or stereo_status in {"STEREO_RELEASED", "STEREO_CONFIRMED", "STEREO_VALID"}:
            stereo_check = "PASS"
        elif stereo_classification in {"INVALID_STEREO_TAG", "STEREO_CONFLICT"}:
            stereo_check = "FAIL"
        else:
            stereo_check = "NOT_EVALUATED"
        identity_ok = isinstance(identity, dict) and identity.get("structure_identity_status") == "STRUCTURE_IDENTITY_CONFIRMED"
        # These four checks must be populated by their dedicated program
        # evidence checkers.  Missing evidence is deliberately not guessed.
        def explicit(key: str) -> str:
            value = row.get(key) or selected.get(key)
            return "PASS" if value in {True, "PASS", "VALIDATED"} else "FAIL" if value in {False, "FAIL", "CONFLICT"} else "NOT_EVALUATED"
        return {"rdkit_chemistry": rdkit, "formula_hrms": explicit("formula_hrms_status"), "name_scaffold_substitution": explicit("name_structure_status"), "abbreviations": abbreviation, "reaction_continuity": reaction, "protecting_group_lifecycle": explicit("protecting_group_lifecycle_status"), "stereochemistry": stereo_check, "cross_page_identity": "PASS" if identity_ok else "NOT_EVALUATED"}

    @staticmethod
    def _gate_status(value: Any, *, default: str = "INSUFFICIENT_EVIDENCE") -> str:
        normalized = str(value or "").upper()
        if normalized in {"PASS", "FAIL", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE"}:
            return normalized
        if normalized in {"CONFLICT"}:
            return "FAIL"
        if normalized in {"NOT_EVALUATED", "NOT_RECEIVED", ""}:
            return default
        return default

    @staticmethod
    def _field_statuses(
        *,
        checks: dict[str, str],
        crop: dict[str, Any],
        evidence: dict[str, Any],
        evidence_refs: list[str],
        structure_delta: dict[str, Any] | None,
        reaction_mapping: dict[str, Any] | None,
        structure_delta_supplied: bool,
        reaction_mapping_supplied: bool,
        source_recovery: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        comparisons = structure_delta.get("comparisons", {}) if isinstance(structure_delta, dict) else {}
        preflight = crop.get("ocsr_input_preflight")
        preflight_status = str(preflight.get("status") or "") if isinstance(preflight, dict) else ""
        unresolved_crop_flags = {
            str(crop.get("margin_status") or ""),
            str(crop.get("native_resolution_status") or ""),
            preflight_status,
        }
        crop_has_unresolved_failure = bool(
            unresolved_crop_flags
            & {"INSUFFICIENT_MARGIN", "LOW_RESOLUTION", "RECROP_REQUIRED", "REVIEW_REQUIRED"}
        )
        crop_status = (
            "PASS"
            if crop.get("status") == "CROP_PASS"
            and crop.get("release_to_ocsr") is True
            and not crop_has_unresolved_failure
            else "FAIL"
        )
        if not crop:
            crop_status = "INSUFFICIENT_EVIDENCE"

        def comparison(name: str, fallback: str) -> str:
            item = comparisons.get(name)
            if isinstance(item, dict):
                return StructureStateMachine._gate_status(item.get("status"))
            if structure_delta_supplied:
                return "INSUFFICIENT_EVIDENCE"
            return StructureStateMachine._gate_status(fallback)

        if isinstance(reaction_mapping, dict):
            reaction_mapping_status = StructureStateMachine._gate_status(reaction_mapping.get("mapping_status"))
            role_assignment_status = StructureStateMachine._gate_status(reaction_mapping.get("role_assignment_status"))
        elif reaction_mapping_supplied:
            reaction_mapping_status = role_assignment_status = "INSUFFICIENT_EVIDENCE"
        else:
            reaction_mapping_status = StructureStateMachine._gate_status(checks["reaction_continuity"])
            role_assignment_status = StructureStateMachine._gate_status(checks["reaction_continuity"])

        recovery_results = (
            source_recovery.get("results", {})
            if isinstance(source_recovery, dict)
            and isinstance(source_recovery.get("results"), dict)
            else {}
        )

        def recovered_conflict(category: str) -> bool:
            result = recovery_results.get(category)
            return isinstance(result, dict) and result.get("status") == "SOURCE_CONFLICT"

        source_conflict = StructureStateMachine._gate_status(checks["cross_page_identity"])
        if any(
            isinstance(result, dict) and result.get("status") == "SOURCE_CONFLICT"
            for result in recovery_results.values()
        ):
            source_conflict = "FAIL"
        if source_conflict == "PASS":
            source_conflict = "PASS"
        provenance_ok = bool(evidence_refs)
        for path_key, hash_key in (
            ("source_crop", "source_crop_sha256"),
            ("rdkit_render", "rdkit_render_sha256"),
        ):
            path_value, hash_value = evidence.get(path_key), evidence.get(hash_key)
            if not isinstance(path_value, str) or not Path(path_value).is_file():
                provenance_ok = False
            elif not isinstance(hash_value, str) or sha256_file(Path(path_value)) != hash_value:
                provenance_ok = False
        statuses = {
            "crop_status": crop_status,
            "rdkit_status": StructureStateMachine._gate_status(checks["rdkit_chemistry"]),
            "connectivity_status": StructureStateMachine._gate_status(checks["reaction_continuity"]),
            "substitution_status": comparison("substitution_status", checks["name_scaffold_substitution"]),
            "attachment_status": comparison("attachment_status", "NOT_APPLICABLE"),
            "formula_status": comparison("formula_status", checks["formula_hrms"]),
            "reaction_mapping_status": reaction_mapping_status,
            "role_assignment_status": role_assignment_status,
            "stereo_status": StructureStateMachine._gate_status(checks["stereochemistry"]),
            "source_conflict_status": source_conflict,
            "ai_universal_review_status": "INSUFFICIENT_EVIDENCE",
            "provenance_status": "PASS" if provenance_ok else "INSUFFICIENT_EVIDENCE",
        }
        if recovered_conflict("formula_hrms"):
            statuses["formula_status"] = "FAIL"
        if recovered_conflict("name_scaffold_substitution"):
            statuses["substitution_status"] = "FAIL"
            statuses["attachment_status"] = "FAIL"
        if recovered_conflict("stereochemistry"):
            statuses["stereo_status"] = "FAIL"
        return statuses

    @staticmethod
    def _apply_source_recovery_conflicts(
        checks: dict[str, str],
        source_recovery: dict[str, Any] | None,
    ) -> dict[str, str]:
        """Preserve source conflicts as blocking facts before Reviewer routing."""
        merged = dict(checks)
        results = (
            source_recovery.get("results", {})
            if isinstance(source_recovery, dict)
            and isinstance(source_recovery.get("results"), dict)
            else {}
        )
        for name in _REVIEWER_SEMANTIC_CHECKS:
            result = results.get(name)
            if isinstance(result, dict) and result.get("status") == "SOURCE_CONFLICT":
                merged[name] = "CONFLICT"
        return merged

    @staticmethod
    def _apply_reviewer_field_statuses(field_statuses: dict[str, str], checks: dict[str, str]) -> dict[str, str]:
        updated = dict(field_statuses)
        semantic_field_map = {
            "formula_hrms": "formula_status",
            "name_scaffold_substitution": "substitution_status",
            "stereochemistry": "stereo_status",
            "cross_page_identity": "source_conflict_status",
        }
        for check_name, field_name in semantic_field_map.items():
            # A fact-specific deterministic failure is never overwritten by
            # AI. Reviewer adjudication fills only missing semantic evidence.
            if updated[field_name] == "INSUFFICIENT_EVIDENCE":
                updated[field_name] = StructureStateMachine._gate_status(checks[check_name])
        return updated

    @staticmethod
    def _generator_request(structure_id: str, segment_id: str, row: dict[str, Any], checks: dict[str, str], trigger: str, evidence: dict[str, Any]) -> dict[str, Any]:
        return {"request_contract": "chem_workflow.ai_structure_generator_request/v1", "structure_id": structure_id, "segment_id": segment_id, "allowed_candidate_count": [1, 3], "trigger": trigger, "source_crop": evidence["source_crop"], "source_crop_sha256": evidence["source_crop_sha256"], "molscribe_candidates": evidence["molscribe_candidates"], "program_failures": [name for name, status in checks.items() if status in {"FAIL", "CONFLICT"}], "required_context": {"compound_label": evidence["compound_label"], "identity_binding": evidence["identity_binding"], "systematic_name": evidence["systematic_name"], "formula_hrms": evidence["formula_hrms"], "abbreviation_definitions": evidence["abbreviation_definitions"], "reaction_context": evidence["reaction_context"], "stereo_evidence": evidence["stereo_evidence"], "cross_page_evidence": evidence["cross_page_evidence"], "context_evidence_refs": evidence["context_evidence_refs"], "context_bundle_path": evidence["context_bundle_path"], "context_bundle_sha256": evidence["context_bundle_sha256"]}, "required_response_fields": list(_GENERATOR_FIELDS), "release_authority": "NONE"}

    @staticmethod
    def _reviewer_request(
        structure_id: str,
        segment_id: str,
        smiles: str | None,
        checks: dict[str, str],
        evidence: dict[str, Any],
        *,
        structure_delta: dict[str, Any] | None = None,
        reaction_mapping: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        objective_facts = {
            "structure_delta": StructureStateMachine._objective_facts(
                structure_delta,
                allowed=("computed_features", "text_constraints", "comparisons"),
            ),
            "reaction_mapping": StructureStateMachine._objective_facts(
                reaction_mapping,
                allowed=(
                    "reactant_smiles", "product_smiles", "reactant_roles",
                    "mapped_atom_ratio", "formed_bonds", "broken_bonds",
                    "bond_order_changes", "added_fragments", "removed_fragments",
                    "unmapped_product_atoms", "created_stereo_centers",
                    "destroyed_stereo_centers", "changed_stereo_centers",
                    "mapping_facts",
                ),
            ),
        }
        return {
            "request_contract": "chem_workflow.ai_universal_structure_reviewer_request/v3",
            "structure_id": structure_id,
            "segment_id": segment_id,
            "source_crop": evidence["source_crop"],
            "source_crop_sha256": evidence["source_crop_sha256"],
            "candidate_smiles": smiles,
            "rdkit_render": evidence["rdkit_render"],
            "rdkit_render_sha256": evidence["rdkit_render_sha256"],
            "compound_label": evidence["compound_label"],
            "systematic_name": evidence["systematic_name"],
            "formula_hrms": evidence["formula_hrms"],
            "reaction_context": StructureStateMachine._blind_reviewer_evidence(evidence["reaction_context"]),
            "stereo_evidence": StructureStateMachine._blind_reviewer_evidence(evidence["stereo_evidence"]),
            "cross_page_evidence": StructureStateMachine._blind_reviewer_evidence(evidence["cross_page_evidence"]),
            "context_evidence_refs": StructureStateMachine._blind_reviewer_refs(evidence["context_evidence_refs"]),
            "objective_facts": objective_facts,
            "program_preflight_checks": checks,
            "required_semantic_checks": list(_REVIEWER_SEMANTIC_CHECKS),
            "required_audit_dimensions": [
                "scaffold",
                "ring_connectivity",
                "functional_groups_and_bond_orders",
                "substituents_and_positions",
                "elements_abbreviations_protecting_groups",
                "reaction_pairing",
                "bond_changes_atom_sources_reaction_type",
                "condition_roles",
                "stereochemistry",
                "stereo_lifecycle",
            ],
            "blindness": {
                "candidate_origin_withheld": True,
                "generator_reasoning_withheld": True,
                "confidence_withheld": True,
                "candidate_ranking_withheld": True,
                "repair_history_withheld": True,
                "release_state_withheld": True,
            },
            "allowed_decisions": ["PASS", "REPAIR", "REJECT", "INSUFFICIENT_EVIDENCE"],
            "repair_policy": {
                "repaired_smiles_allowed": True,
                "repaired_smiles_requires_full_revalidation": True,
                "stereo_cip_targets_allowed": True,
                "literal_at_atat_for_stereo_repair_disallowed": True,
                "stereo_cip_targets_require_rdkit_assignment": True,
                "max_local_repairs": 2,
            },
            "release_authority": "NONE",
        }

    @staticmethod
    def _objective_facts(value: dict[str, Any] | None, *, allowed: tuple[str, ...]) -> dict[str, Any]:
        if not isinstance(value, dict):
            return {}
        return {
            key: StructureStateMachine._strip_conclusions(value[key])
            for key in allowed
            if key in value
        }

    @staticmethod
    def _strip_conclusions(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                str(key): StructureStateMachine._strip_conclusions(nested)
                for key, nested in value.items()
                if str(key).casefold() not in {
                    "status", "overall_status", "mapping_status",
                    "role_assignment_status", "atom_source_status",
                    "issue_codes", "reason", "reasons",
                }
            }
        if isinstance(value, list):
            return [StructureStateMachine._strip_conclusions(item) for item in value]
        return value

    @staticmethod
    def _blind_reviewer_evidence(value: Any) -> Any:
        """Copy only origin-neutral semantic evidence into a Reviewer request."""
        if isinstance(value, dict):
            clean: dict[str, Any] = {}
            for key, nested in value.items():
                normalized = str(key).lower()
                if normalized == "evidence_refs":
                    clean[str(key)] = StructureStateMachine._blind_reviewer_refs(nested)
                    continue
                if (
                    normalized in _REVIEWER_FORBIDDEN_KEYS
                    or normalized.endswith("_ref")
                    or normalized.endswith("_status")
                    or normalized.endswith("_path")
                    or any(part in normalized for part in _REVIEWER_FORBIDDEN_KEY_PARTS)
                ):
                    continue
                sanitized = StructureStateMachine._blind_reviewer_evidence(nested)
                if isinstance(sanitized, str) and any(
                    token in sanitized.lower()
                    for token in ("candidate", "molscribe", "model", "ocsr", "release_to", "review", "selected")
                ):
                    continue
                clean[str(key)] = sanitized
            return clean
        if isinstance(value, list):
            return [StructureStateMachine._blind_reviewer_evidence(item) for item in value]
        return value

    @staticmethod
    def _blind_reviewer_refs(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        forbidden = ("candidate", "molscribe", "model", "ocsr", "policy", "review", "selected")
        return [
            ref
            for ref in value
            if isinstance(ref, str) and not any(token in ref.lower() for token in forbidden)
        ]

    @staticmethod
    def _request_evidence(
        *,
        structure_id: str,
        segment_id: str,
        row: dict[str, Any],
        selected: dict[str, Any],
        visual: dict[str, Any] | None,
        stereo: dict[str, Any] | None,
        identity: dict[str, Any] | None,
        ocsr_target: dict[str, Any],
        crop: dict[str, Any],
        evidence_bundle: dict[str, Any],
        source_recovery: dict[str, Any] | None,
    ) -> dict[str, Any]:
        visual = visual or {}
        stereo = stereo or {}
        identity = identity or {}
        recovery_results = (
            source_recovery.get("results", {})
            if isinstance(source_recovery, dict)
            and isinstance(source_recovery.get("results"), dict)
            else {}
        )

        def recovered_facts(category: str, *, found_only: bool = False) -> dict[str, Any]:
            result = recovery_results.get(category)
            if not isinstance(result, dict):
                return {}
            allowed = {"FOUND"} if found_only else {"FOUND", "SOURCE_CONFLICT"}
            facts = result.get("facts")
            return facts if result.get("status") in allowed and isinstance(facts, dict) else {}

        def first_value(*values: Any, default: Any = None) -> Any:
            for value in values:
                if value is not None and value != "" and value != [] and value != {}:
                    return value
            return default

        def bound_file(*pairs: tuple[Any, Any]) -> tuple[str | None, str | None]:
            for path_value, declared_hash in pairs:
                if not isinstance(path_value, str) or not path_value.strip():
                    continue
                path = Path(path_value).resolve()
                if not path.is_file():
                    continue
                actual_hash = sha256_file(path)
                if isinstance(declared_hash, str) and declared_hash and declared_hash != actual_hash:
                    continue
                return str(path), actual_hash
            return None, None

        source_crop, source_crop_sha256 = bound_file(
            (crop.get("selected_crop_path"), crop.get("selected_crop_sha256")),
            (selected.get("source_crop_path"), selected.get("source_crop_sha256")),
            (visual.get("source_crop_path"), visual.get("source_crop_sha256")),
            (ocsr_target.get("selected_crop_path"), ocsr_target.get("input_image_hash")),
        )
        rdkit_render, rdkit_render_sha256 = bound_file(
            (stereo.get("rdkit_atom_index_render_path"), None),
            (selected.get("rendered_structure_path"), selected.get("rendered_structure_sha256")),
            (visual.get("rendered_structure_path"), visual.get("rendered_structure_sha256")),
        )
        context_bundle_path = evidence_bundle.get("evidence_bundle_path")
        context_bundle = Path(context_bundle_path).resolve() if isinstance(context_bundle_path, str) and context_bundle_path.strip() else None
        context_bundle_sha256 = sha256_file(context_bundle) if context_bundle is not None and context_bundle.is_file() else None
        molscribe_candidates = [
            {
                "candidate_id": candidate.get("candidate_id"),
                "raw_smiles": candidate.get("raw_smiles"),
                "status": candidate.get("status"),
                "error_code": candidate.get("error_code"),
                "error_message": candidate.get("error_message"),
                "preprocess_variant": candidate.get("preprocess_variant"),
            }
            for candidate in ocsr_target.get("candidates", [])
            if isinstance(candidate, dict) and candidate.get("model_name") == "MolScribe"
        ]
        recovered_label_facts = recovered_facts("compound_label", found_only=True)
        recovered_label = recovered_label_facts.get("compound_label") or recovered_label_facts.get("value")
        recovered_name_facts = recovered_facts("name_scaffold_substitution", found_only=True)
        recovered_name = recovered_name_facts.get("systematic_name") or recovered_name_facts.get("name")
        recovered_formula = recovered_facts("formula_hrms")
        recovered_reaction = recovered_facts("reaction_context")
        recovered_lifecycle = recovered_facts("protecting_group_lifecycle")
        recovered_stereo = recovered_facts("stereochemistry")
        recovered_identity = recovered_facts("cross_page_identity")
        recovered_abbreviations = recovered_facts("abbreviation_definitions")
        recovery_refs = (
            source_recovery.get("evidence_refs", [])
            if isinstance(source_recovery, dict)
            and isinstance(source_recovery.get("evidence_refs"), list)
            else []
        )
        base_reaction = first_value(
            row.get("reaction_context"),
            selected.get("reaction_context"),
            evidence_bundle.get("reaction_context"),
            default={},
        )
        if not isinstance(base_reaction, dict):
            base_reaction = {"source_items": base_reaction}
        base_stereo = first_value(
            row.get("stereo_evidence"),
            selected.get("stereo_evidence"),
            evidence_bundle.get("stereo_evidence"),
            stereo,
            default={},
        )
        if not isinstance(base_stereo, dict):
            base_stereo = {"source_items": base_stereo}
        base_identity = first_value(
            row.get("cross_page_evidence"),
            selected.get("cross_page_evidence"),
            identity,
            default={},
        )
        if not isinstance(base_identity, dict):
            base_identity = {"source_items": base_identity}
        compound_label = first_value(
            recovered_label,
            row.get("compound_label"),
            selected.get("compound_label"),
            ocsr_target.get("compound_label"),
            crop.get("compound_label"),
            identity.get("compound_label"),
        )
        # Raw OCR tokens are deliberately not accepted as printed compound
        # labels here.  An internal abbreviation such as Me/OMe/Ph can be the
        # only OCR token in a crop and must not be promoted to object identity.
        event_role_identity = build_event_role_identity(
            structure_id=structure_id,
            segment_id=segment_id,
            source_crop_sha256=source_crop_sha256,
            sources=(
                base_reaction,
                row,
                selected,
                ocsr_target,
                crop,
                identity,
            ),
        )
        reaction_participations = first_value(
            row.get("reaction_participations"),
            selected.get("reaction_participations"),
            ocsr_target.get("reaction_participations"),
            default=[],
        )
        if not isinstance(reaction_participations, list):
            reaction_participations = []
        reaction_context = {
            **base_reaction,
            **recovered_reaction,
            **({"protecting_group_lifecycle": recovered_lifecycle} if recovered_lifecycle else {}),
            **({"event_role_identity": event_role_identity} if event_role_identity else {}),
            **({"reaction_participations": reaction_participations} if reaction_participations else {}),
        }
        return {
            "source_crop": source_crop,
            "source_crop_sha256": source_crop_sha256,
            "rdkit_render": rdkit_render,
            "rdkit_render_sha256": rdkit_render_sha256,
            "molscribe_candidates": molscribe_candidates,
            "compound_label": compound_label,
            "identity_binding": event_role_identity,
            "systematic_name": first_value(recovered_name, row.get("systematic_name"), selected.get("systematic_name")),
            "formula_hrms": first_value(recovered_formula, row.get("formula_hrms"), selected.get("formula_hrms")),
            "abbreviation_definitions": first_value(recovered_abbreviations.get("definitions"), recovered_abbreviations, row.get("abbreviation_definitions"), selected.get("abbreviation_definitions"), evidence_bundle.get("symbol_definitions"), default=[]),
            "reaction_context": reaction_context,
            "stereo_evidence": {
                **base_stereo,
                **recovered_stereo,
            },
            "cross_page_evidence": {
                **base_identity,
                **recovered_identity,
            },
            "context_evidence_refs": list(dict.fromkeys([
                *StructureStateMachine._refs(row, selected, visual, stereo, identity, ocsr_target, crop, evidence_bundle),
                *(str(value) for value in recovery_refs if isinstance(value, str)),
            ])),
            "context_bundle_path": str(context_bundle) if context_bundle is not None else None,
            "context_bundle_sha256": context_bundle_sha256,
        }

    @staticmethod
    def _request_blockers(request: dict[str, Any], *, request_type: str) -> list[str]:
        blockers: list[str] = []
        prefix = f"{request_type}_REQUEST"
        source_crop = request.get("source_crop")
        source_hash = request.get("source_crop_sha256")
        if not isinstance(source_crop, str) or not Path(source_crop).is_file():
            blockers.append(f"{prefix}_SOURCE_CROP_MISSING")
        elif not isinstance(source_hash, str) or len(source_hash) != 64 or sha256_file(Path(source_crop)) != source_hash:
            blockers.append(f"{prefix}_SOURCE_CROP_HASH_INVALID")
        if request_type == "GENERATOR":
            context = request.get("required_context")
            if not isinstance(request.get("molscribe_candidates"), list) or not request["molscribe_candidates"]:
                blockers.append(f"{prefix}_MOLSCRIBE_EVIDENCE_MISSING")
            if not isinstance(context, dict):
                blockers.append(f"{prefix}_SEMANTIC_CONTEXT_MISSING")
            else:
                has_label = isinstance(context.get("compound_label"), str) and bool(context["compound_label"].strip())
                has_event_identity = valid_event_role_identity(
                    context.get("identity_binding"),
                    source_crop_sha256=source_hash if isinstance(source_hash, str) else None,
                )
                if not has_label and not has_event_identity:
                    blockers.append(f"{prefix}_COMPOUND_LABEL_MISSING")
                required_context = {"identity_binding", "systematic_name", "formula_hrms", "abbreviation_definitions", "reaction_context", "stereo_evidence", "cross_page_evidence", "context_evidence_refs", "context_bundle_path", "context_bundle_sha256"}
                if not required_context <= set(context):
                    blockers.append(f"{prefix}_SEMANTIC_CONTEXT_INCOMPLETE")
                if not isinstance(context.get("reaction_context"), dict) or not isinstance(context.get("abbreviation_definitions"), (list, dict)) or not isinstance(context.get("stereo_evidence"), (list, dict)) or not isinstance(context.get("cross_page_evidence"), (list, dict)):
                    blockers.append(f"{prefix}_SEMANTIC_CONTEXT_INVALID")
                bundle = context.get("context_bundle_path")
                bundle_hash = context.get("context_bundle_sha256")
                if not isinstance(bundle, str) or not Path(bundle).is_file() or not isinstance(bundle_hash, str) or len(bundle_hash) != 64 or sha256_file(Path(bundle)) != bundle_hash:
                    blockers.append(f"{prefix}_CONTEXT_BUNDLE_MISSING_OR_INVALID")
        else:
            has_label = isinstance(request.get("compound_label"), str) and bool(request["compound_label"].strip())
            reaction_context = request.get("reaction_context")
            has_event_identity = (
                isinstance(reaction_context, dict)
                and valid_event_role_identity(
                    reaction_context.get("event_role_identity"),
                    source_crop_sha256=source_hash if isinstance(source_hash, str) else None,
                )
            )
            if not has_label and not has_event_identity:
                blockers.append(f"{prefix}_COMPOUND_LABEL_MISSING")
            preflight_checks = request.get("program_preflight_checks")
            if preflight_checks is not None:
                if not isinstance(preflight_checks, dict):
                    blockers.append(f"{prefix}_PROGRAM_PREFLIGHT_CHECKS_INVALID")
                elif any(preflight_checks.get(name) in {"FAIL", "CONFLICT"} for name in _PROGRAM_ONLY_CHECKS):
                    blockers.append(f"{prefix}_PROGRAM_OWNED_FAILURE_PRESENT")
            if not isinstance(request.get("objective_facts"), dict):
                blockers.append(f"{prefix}_OBJECTIVE_FACTS_MISSING")
            required_semantic_checks = request.get("required_semantic_checks")
            if required_semantic_checks != list(_REVIEWER_SEMANTIC_CHECKS):
                blockers.append(f"{prefix}_SEMANTIC_CHECK_CONTRACT_MISSING")
            if not isinstance(request.get("candidate_smiles"), str) or not request["candidate_smiles"].strip():
                blockers.append(f"{prefix}_CANDIDATE_SMILES_MISSING")
            render = request.get("rdkit_render")
            render_hash = request.get("rdkit_render_sha256")
            if not isinstance(render, str) or not Path(render).is_file():
                blockers.append(f"{prefix}_RDKIT_RENDER_MISSING")
            elif not isinstance(render_hash, str) or len(render_hash) != 64 or sha256_file(Path(render)) != render_hash:
                blockers.append(f"{prefix}_RDKIT_RENDER_HASH_INVALID")
        return blockers

    @staticmethod
    def _valid_generator_receipt(receipt: dict[str, Any] | None, request: dict[str, Any]) -> bool:
        if not isinstance(receipt, dict) or receipt.get("response_contract") != "chem_workflow.ai_structure_generator_response/v1" or receipt.get("request_sha256") != sha256_value(request):
            return False
        candidates = receipt.get("smiles_candidates")
        return isinstance(candidates, list) and 1 <= len(candidates) <= 3 and all(isinstance(value, str) and value for value in candidates) and all(field in receipt for field in _GENERATOR_FIELDS)

    @staticmethod
    def _reviewer_decision(receipt: dict[str, Any] | None, request: dict[str, Any]) -> str:
        response_contract = receipt.get("response_contract") if isinstance(receipt, dict) else None
        required_keys = (
            _REVIEWER_RECEIPT_KEYS_V3
            if response_contract == "chem_workflow.ai_universal_structure_reviewer_response/v3"
            else _REVIEWER_RECEIPT_KEYS_V2
        )
        if (
            not isinstance(receipt, dict)
            or set(receipt) != required_keys
            or response_contract not in {
                "chem_workflow.ai_universal_structure_reviewer_response/v2",
                "chem_workflow.ai_universal_structure_reviewer_response/v3",
            }
            or receipt.get("structure_id") != request.get("structure_id")
            or receipt.get("request_sha256") != sha256_value(request)
            or receipt.get("review_isolation") != "FRESH_CONTEXT"
            or receipt.get("release_authority") != "NONE"
        ):
            return "NOT_RECEIVED"
        decision = receipt.get("decision")
        if decision not in {"PASS", "REPAIR", "REJECT", "INSUFFICIENT_EVIDENCE"}:
            return "NOT_RECEIVED"
        audits = receipt.get("audits")
        if not StructureStateMachine._valid_reviewer_audit_map(
            audits,
            request.get("required_audit_dimensions"),
        ):
            return "NOT_RECEIVED"
        semantic_checks = receipt.get("semantic_checks")
        if not StructureStateMachine._valid_reviewer_audit_map(
            semantic_checks,
            list(_REVIEWER_SEMANTIC_CHECKS),
        ):
            return "NOT_RECEIVED"
        repaired_smiles = receipt.get("repaired_smiles")
        if decision == "REPAIR":
            if not receipt.get("repair_instructions"):
                return "NOT_RECEIVED"
            if response_contract.endswith("/v3"):
                repair_mode = receipt.get("repair_mode")
                targets = receipt.get("stereo_cip_targets")
                if repair_mode == "SMILES_CANDIDATE":
                    if not isinstance(repaired_smiles, str) or not repaired_smiles.strip() or targets is not None:
                        return "NOT_RECEIVED"
                elif repair_mode == "STEREO_CIP_TARGETS":
                    if repaired_smiles is not None or not StructureStateMachine._valid_stereo_cip_targets(targets):
                        return "NOT_RECEIVED"
                else:
                    return "NOT_RECEIVED"
            elif not isinstance(repaired_smiles, str) or not repaired_smiles.strip():
                return "NOT_RECEIVED"
        elif (
            receipt.get("repair_instructions") is not None
            or repaired_smiles is not None
            or (
                response_contract.endswith("/v3")
                and (
                    receipt.get("repair_mode") is not None
                    or receipt.get("stereo_cip_targets") is not None
                )
            )
        ):
            return "NOT_RECEIVED"
        if decision == "PASS":
            if any(entry["status"] not in {"PASS", "NOT_APPLICABLE"} for entry in audits.values()):
                return "NOT_RECEIVED"
            if any(entry["status"] not in {"PASS", "NOT_APPLICABLE"} for entry in semantic_checks.values()):
                return "NOT_RECEIVED"
        return str(decision)

    @staticmethod
    def _valid_stereo_cip_targets(value: Any) -> bool:
        if not isinstance(value, list) or not value:
            return False
        atom_indices: set[int] = set()
        source_locants: set[str] = set()
        for target in value:
            if not isinstance(target, dict) or set(target) != {
                "source_locant", "atom_index", "descriptor", "evidence_refs",
            }:
                return False
            atom_index = target.get("atom_index")
            source_locant = target.get("source_locant")
            if (
                not isinstance(atom_index, int)
                or isinstance(atom_index, bool)
                or atom_index < 0
                or atom_index in atom_indices
                or not isinstance(source_locant, str)
                or not source_locant.strip()
                or source_locant in source_locants
                or target.get("descriptor") not in {"R", "S"}
                or not isinstance(target.get("evidence_refs"), list)
                or not target["evidence_refs"]
                or not all(
                    isinstance(ref, str) and ref.strip()
                    for ref in target["evidence_refs"]
                )
            ):
                return False
            atom_indices.add(atom_index)
            source_locants.add(source_locant)
        return True

    def _materialize_repair_candidate(
        self,
        receipt: dict[str, Any],
        selected_smiles: str | None,
    ) -> tuple[str | None, dict[str, Any] | None, str | None]:
        if receipt.get("repair_mode") != "STEREO_CIP_TARGETS":
            repaired = receipt.get("repaired_smiles")
            return (
                repaired.strip()
                if isinstance(repaired, str) and repaired.strip()
                else None,
                None,
                None,
            )
        if not isinstance(selected_smiles, str) or not selected_smiles.strip():
            return None, None, "STEREO_CIP_REPAIR_SOURCE_SMILES_MISSING"
        if self.stereo_repair_provider is None:
            return None, None, "RDKIT_CIP_ASSIGNMENT_UNAVAILABLE"
        targets = [
            {
                "atom_index": int(target["atom_index"]),
                "descriptor": str(target["descriptor"]),
            }
            for target in receipt["stereo_cip_targets"]
        ]
        result = self.stereo_repair_provider.run({
            "operation": "set_stereo_from_cip",
            "smiles": selected_smiles,
            "cip_targets": targets,
        })
        if not isinstance(result, dict) or result.get("status") != "SUCCESS":
            return None, result if isinstance(result, dict) else None, "RDKIT_CIP_ASSIGNMENT_FAILED"
        candidate = result.get("isomeric_smiles")
        if (
            not isinstance(candidate, str)
            or not candidate.strip()
            or result.get("assignment_authority")
            != "RDKIT_FROM_DOCUMENT_CIP_TARGET"
        ):
            return None, result, "RDKIT_CIP_ASSIGNMENT_INVALID_OUTPUT"
        return candidate.strip(), result, None

    @staticmethod
    def _valid_reviewer_audit_map(value: Any, required: Any) -> bool:
        if not isinstance(required, list) or not isinstance(value, dict) or set(value) != set(required):
            return False
        for entry in value.values():
            if not isinstance(entry, dict) or set(entry) != {"status", "observations", "evidence_refs"}:
                return False
            if entry.get("status") not in _REVIEWER_CHECK_STATUSES:
                return False
            if any(
                not isinstance(entry.get(field), list)
                or not all(isinstance(item, str) for item in entry[field])
                for field in ("observations", "evidence_refs")
            ):
                return False
        return True

    @staticmethod
    def _apply_reviewer_semantic_checks(checks: dict[str, str], receipt: dict[str, Any] | None) -> dict[str, str]:
        merged = dict(checks)
        if not isinstance(receipt, dict):
            return merged
        semantic_checks = receipt.get("semantic_checks")
        if not isinstance(semantic_checks, dict):
            return merged
        for name in _REVIEWER_SEMANTIC_CHECKS:
            entry = semantic_checks.get(name)
            if isinstance(entry, dict) and entry.get("status") in _REVIEWER_CHECK_STATUSES:
                merged[name] = str(entry["status"])
        return merged


def _safe_file_name(value: str) -> str:
    return "".join(character if character.isalnum() or character in {"-", "_"} else "_" for character in value)
