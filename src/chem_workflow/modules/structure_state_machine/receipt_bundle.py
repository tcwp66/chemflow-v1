"""Deterministically validate and bundle isolated Reviewer receipts."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, load_json, sha256_value

_RESPONSE_CONTRACT_V2 = "chem_workflow.ai_universal_structure_reviewer_response/v2"
_RESPONSE_CONTRACT_V3 = "chem_workflow.ai_universal_structure_reviewer_response/v3"
_DECISIONS = {"PASS", "REPAIR", "REJECT", "INSUFFICIENT_EVIDENCE"}
_AUDIT_STATUSES = {"PASS", "FAIL", "NOT_APPLICABLE", "INSUFFICIENT_EVIDENCE"}
_RECEIPT_KEYS_V2 = {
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
_RECEIPT_KEYS_V3 = {
    *_RECEIPT_KEYS_V2,
    "repair_mode",
    "stereo_cip_targets",
}


def bundle_reviewer_receipts(*, request_dir: Path, receipt_dir: Path, output_path: Path) -> dict[str, Any]:
    request_dir = request_dir.resolve()
    receipt_dir = receipt_dir.resolve()
    output_path = output_path.resolve()
    if not request_dir.is_dir():
        raise ValueError(f"Reviewer request directory does not exist: {request_dir}")
    if not receipt_dir.is_dir():
        raise ValueError(f"Reviewer receipt directory does not exist: {receipt_dir}")

    requests: dict[str, dict[str, Any]] = {}
    for path in sorted(request_dir.glob("*.json")):
        request = load_json(path)
        if not isinstance(request, dict):
            raise ValueError(f"Reviewer request must be one JSON object: {path}")
        structure_id = request.get("structure_id")
        if not isinstance(structure_id, str) or not structure_id:
            raise ValueError(f"Reviewer request has no structure_id: {path}")
        if structure_id in requests:
            raise ValueError(f"Duplicate Reviewer request structure_id: {structure_id}")
        requests[structure_id] = request

    receipts: dict[str, dict[str, Any]] = {}
    for path in sorted(receipt_dir.glob("*.json")):
        payload = load_json(path)
        rows = payload.get("receipts") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError(f"Reviewer receipt file must contain exactly one receipt: {path}")
        receipt = rows[0]
        structure_id = receipt.get("structure_id")
        if not isinstance(structure_id, str) or structure_id not in requests:
            raise ValueError(f"Reviewer receipt is not bound to a current request: {path}")
        if structure_id in receipts:
            raise ValueError(f"Duplicate Reviewer receipt structure_id: {structure_id}")
        _validate_receipt(receipt, requests[structure_id], path)
        receipts[structure_id] = receipt

    bundled = {"receipts": [receipts[key] for key in sorted(receipts)]}
    atomic_write_json(output_path, bundled)
    return {
        "request_count": len(requests),
        "receipt_count": len(receipts),
        "missing_receipt_count": len(set(requests) - set(receipts)),
        "output_path": str(output_path),
        "output_sha256": sha256_value(bundled),
    }


def _validate_receipt(receipt: dict[str, Any], request: dict[str, Any], path: Path) -> None:
    response_contract = receipt.get("response_contract")
    required_keys = (
        _RECEIPT_KEYS_V3
        if response_contract == _RESPONSE_CONTRACT_V3
        else _RECEIPT_KEYS_V2
    )
    if set(receipt) != required_keys:
        raise ValueError(f"Reviewer receipt fields violate the frozen response contract: {path}")
    if response_contract not in {_RESPONSE_CONTRACT_V2, _RESPONSE_CONTRACT_V3}:
        raise ValueError(f"Reviewer response_contract mismatch: {path}")
    if receipt.get("request_sha256") != sha256_value(request):
        raise ValueError(f"Reviewer request hash mismatch: {path}")
    decision = receipt.get("decision")
    if decision not in _DECISIONS:
        raise ValueError(f"Reviewer decision is invalid: {path}")
    if receipt.get("review_isolation") != "FRESH_CONTEXT":
        raise ValueError(f"Reviewer isolation declaration is invalid: {path}")
    if receipt.get("release_authority") != "NONE":
        raise ValueError(f"Reviewer receipt claims release authority: {path}")
    instructions = receipt.get("repair_instructions")
    repaired_smiles = receipt.get("repaired_smiles")
    if decision == "REPAIR":
        if not isinstance(instructions, str) or not instructions.strip():
            raise ValueError(f"REPAIR receipt lacks bounded instructions: {path}")
        if response_contract == _RESPONSE_CONTRACT_V3:
            repair_mode = receipt.get("repair_mode")
            targets = receipt.get("stereo_cip_targets")
            if repair_mode == "SMILES_CANDIDATE":
                if not isinstance(repaired_smiles, str) or not repaired_smiles.strip() or targets is not None:
                    raise ValueError(f"SMILES_CANDIDATE repair is malformed: {path}")
            elif repair_mode == "STEREO_CIP_TARGETS":
                if repaired_smiles is not None or not _valid_stereo_cip_targets(targets):
                    raise ValueError(f"STEREO_CIP_TARGETS repair is malformed: {path}")
            else:
                raise ValueError(f"REPAIR receipt has an invalid repair_mode: {path}")
        elif not isinstance(repaired_smiles, str) or not repaired_smiles.strip():
            raise ValueError(f"REPAIR receipt lacks repaired_smiles: {path}")
    elif instructions is not None:
        raise ValueError(f"Non-REPAIR receipt must use null repair_instructions: {path}")
    elif repaired_smiles is not None:
        raise ValueError(f"Non-REPAIR receipt must use null repaired_smiles: {path}")
    elif response_contract == _RESPONSE_CONTRACT_V3 and (
        receipt.get("repair_mode") is not None
        or receipt.get("stereo_cip_targets") is not None
    ):
        raise ValueError(f"Non-REPAIR v3 receipt must clear repair fields: {path}")

    required = request.get("required_audit_dimensions")
    audits = receipt.get("audits")
    if not isinstance(required, list) or not isinstance(audits, dict) or set(audits) != set(required):
        raise ValueError(f"Reviewer audit dimensions do not match the request: {path}")
    for dimension, audit in audits.items():
        if not isinstance(audit, dict) or set(audit) != {"status", "observations", "evidence_refs"}:
            raise ValueError(f"Reviewer audit entry is malformed for {dimension}: {path}")
        if audit.get("status") not in _AUDIT_STATUSES:
            raise ValueError(f"Reviewer audit status is invalid for {dimension}: {path}")
        for field in ("observations", "evidence_refs"):
            values = audit.get(field)
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                raise ValueError(f"Reviewer audit {field} is invalid for {dimension}: {path}")
    if decision == "PASS" and any(
        audit["status"] not in {"PASS", "NOT_APPLICABLE"}
        for audit in audits.values()
    ):
        raise ValueError(f"PASS receipt leaves a Reviewer audit dimension unresolved: {path}")

    required_semantic = request.get("required_semantic_checks")
    semantic_checks = receipt.get("semantic_checks")
    if not isinstance(required_semantic, list) or not isinstance(semantic_checks, dict) or set(semantic_checks) != set(required_semantic):
        raise ValueError(f"Reviewer semantic checks do not match the request: {path}")
    for check, audit in semantic_checks.items():
        if not isinstance(audit, dict) or set(audit) != {"status", "observations", "evidence_refs"}:
            raise ValueError(f"Reviewer semantic check is malformed for {check}: {path}")
        if audit.get("status") not in _AUDIT_STATUSES:
            raise ValueError(f"Reviewer semantic status is invalid for {check}: {path}")
        for field in ("observations", "evidence_refs"):
            values = audit.get(field)
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                raise ValueError(f"Reviewer semantic {field} is invalid for {check}: {path}")
    if decision == "PASS" and any(
        audit["status"] not in {"PASS", "NOT_APPLICABLE"}
        for audit in semantic_checks.values()
    ):
        raise ValueError(f"PASS receipt leaves a delegated semantic check unresolved: {path}")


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
        locant = target.get("source_locant")
        refs = target.get("evidence_refs")
        if (
            not isinstance(atom_index, int)
            or isinstance(atom_index, bool)
            or atom_index < 0
            or atom_index in atom_indices
            or not isinstance(locant, str)
            or not locant.strip()
            or locant in source_locants
            or target.get("descriptor") not in {"R", "S"}
            or not isinstance(refs, list)
            or not refs
            or not all(isinstance(ref, str) and ref.strip() for ref in refs)
        ):
            return False
        atom_indices.add(atom_index)
        source_locants.add(locant)
    return True
