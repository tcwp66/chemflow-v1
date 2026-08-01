"""Deterministic preflight and ASCII-safe staging for Reviewer requests."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.event_role_identity import valid_event_role_identity

PREFLIGHT_CONTRACT = "chem_workflow.ai_universal_structure_reviewer_dispatch_manifest/v1"
PREFLIGHT_VERSION = "reviewer-request-preflight-1.3.0"
REQUEST_CONTRACT = "chem_workflow.ai_universal_structure_reviewer_request/v3"
LEGACY_REQUEST_CONTRACT = "chem_workflow.ai_universal_structure_reviewer_request/v2"

_PROGRAM_ONLY_CHECKS = ("rdkit_chemistry", "abbreviations", "reaction_continuity")
_SEMANTIC_CHECKS = (
    "formula_hrms",
    "name_scaffold_substitution",
    "protecting_group_lifecycle",
    "stereochemistry",
    "cross_page_identity",
)
_AUDIT_DIMENSIONS = (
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
)
_COMMON_REQUEST_KEYS = {
    "request_contract",
    "structure_id",
    "segment_id",
    "source_crop",
    "source_crop_sha256",
    "candidate_smiles",
    "rdkit_render",
    "rdkit_render_sha256",
    "compound_label",
    "systematic_name",
    "formula_hrms",
    "reaction_context",
    "stereo_evidence",
    "cross_page_evidence",
    "context_evidence_refs",
    "required_semantic_checks",
    "required_audit_dimensions",
    "blindness",
    "allowed_decisions",
    "repair_policy",
    "release_authority",
}
_CANONICAL_REQUEST_KEYS = _COMMON_REQUEST_KEYS | {"objective_facts", "program_preflight_checks"}
_DISPATCH_REQUEST_KEYS = _COMMON_REQUEST_KEYS | {"objective_facts"}
_LEGACY_REQUEST_KEYS = _COMMON_REQUEST_KEYS | {"objective_checks"}
_FORBIDDEN_KEY_PARTS = (
    "candidate_id",
    "checkpoint",
    "confidence",
    "fingerprint",
    "generator",
    "history",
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
_FORBIDDEN_KEYS = {
    "canonical_smiles",
    "isomeric_smiles",
    "candidate_smiles",
    "evidence_recovery_required",
    "reasons",
    "source_ref",
    "status",
}
_FORBIDDEN_VALUE_TOKENS = (
    "candidate",
    "molscribe",
    "model",
    "ocsr",
    "release_to",
    "review",
    "selected",
)


def preflight_reviewer_requests(
    *,
    request_dir: Path,
    staging_root: Path,
    output_manifest: Path,
) -> dict[str, Any]:
    """Validate every request and stage dispatch packages under an ASCII path."""
    request_dir = request_dir.resolve()
    staging_root = staging_root.resolve()
    output_manifest = output_manifest.resolve()
    if not request_dir.is_dir():
        raise ValueError(f"Reviewer request directory does not exist: {request_dir}")
    if not str(staging_root).isascii():
        raise ValueError(f"Reviewer staging root must be an ASCII-only absolute path: {staging_root}")

    request_paths = sorted(request_dir.glob("*.json"))
    entries: list[dict[str, Any]] = []
    structure_ids: set[str] = set()
    for request_path in request_paths:
        canonical_request = load_json(request_path)
        blockers = reviewer_request_blockers(canonical_request, dispatch=False)
        structure_id = canonical_request.get("structure_id") if isinstance(canonical_request, dict) else None
        if not isinstance(structure_id, str) or not structure_id:
            structure_id = f"invalid-{sha256_file(request_path)[:16]}"
        elif structure_id in structure_ids:
            blockers.append("DUPLICATE_STRUCTURE_ID")
        structure_ids.add(structure_id)

        canonical_hash = sha256_value(canonical_request)
        entry: dict[str, Any] = {
            "structure_id": structure_id,
            "status": "BLOCKED",
            "blockers": sorted(set(blockers)),
            "canonical_request_path": str(request_path.resolve()),
            "canonical_request_sha256": canonical_hash,
            "dispatch_request_path": None,
            "dispatch_request_sha256": None,
            "staged_source_crop": None,
            "staged_rdkit_render": None,
        }
        if blockers or not isinstance(canonical_request, dict):
            entries.append(entry)
            continue

        source_path = Path(canonical_request["source_crop"]).resolve()
        render_path = Path(canonical_request["rdkit_render"]).resolve()
        staged_source = _stage_evidence(
            source_path,
            staging_root / "evidence",
            role="source",
            expected_sha256=canonical_request["source_crop_sha256"],
        )
        staged_render = _stage_evidence(
            render_path,
            staging_root / "evidence",
            role="render",
            expected_sha256=canonical_request["rdkit_render_sha256"],
        )
        dispatch_request = dict(canonical_request)
        dispatch_request.pop("program_preflight_checks", None)
        dispatch_request["source_crop"] = str(staged_source)
        dispatch_request["rdkit_render"] = str(staged_render)
        dispatch_blockers = reviewer_request_blockers(dispatch_request, dispatch=True)
        if dispatch_blockers:
            entry["blockers"] = sorted(set(f"DISPATCH_{value}" for value in dispatch_blockers))
            entries.append(entry)
            continue

        dispatch_hash = sha256_value(dispatch_request)
        dispatch_path = staging_root / "requests" / f"{dispatch_hash}.json"
        atomic_write_json(dispatch_path, dispatch_request)
        entry.update(
            status="DISPATCH_READY",
            blockers=[],
            dispatch_request_path=str(dispatch_path.resolve()),
            dispatch_request_sha256=dispatch_hash,
            staged_source_crop=str(staged_source),
            staged_rdkit_render=str(staged_render),
        )
        entries.append(entry)

    ready_count = sum(entry["status"] == "DISPATCH_READY" for entry in entries)
    manifest = {
        "contract": PREFLIGHT_CONTRACT,
        "preflight_version": PREFLIGHT_VERSION,
        "source_request_dir": str(request_dir),
        "staging_root": str(staging_root),
        "request_count": len(entries),
        "dispatch_ready_count": ready_count,
        "blocked_count": len(entries) - ready_count,
        "entries": entries,
        "release_authority": "NONE",
    }
    atomic_write_json(output_manifest, manifest)
    return manifest


def reviewer_request_blockers(request: Any, *, dispatch: bool | None = None) -> list[str]:
    """Return deterministic request-contract blockers without changing state."""
    if not isinstance(request, dict):
        return ["REQUEST_NOT_OBJECT"]
    blockers: list[str] = []
    contract = request.get("request_contract")
    if contract == LEGACY_REQUEST_CONTRACT:
        expected_keys = _LEGACY_REQUEST_KEYS
    else:
        if dispatch is None:
            dispatch = "program_preflight_checks" not in request
        expected_keys = _DISPATCH_REQUEST_KEYS if dispatch else _CANONICAL_REQUEST_KEYS
    if set(request) != expected_keys:
        blockers.append("REQUEST_FIELDS_MISMATCH")
    if contract not in {REQUEST_CONTRACT, LEGACY_REQUEST_CONTRACT}:
        blockers.append("REQUEST_CONTRACT_MISMATCH")
    for field in ("structure_id", "segment_id", "candidate_smiles"):
        if not isinstance(request.get(field), str) or not request[field].strip():
            blockers.append(f"{field.upper()}_MISSING")
    has_label = isinstance(request.get("compound_label"), str) and bool(
        request["compound_label"].strip()
    )
    reaction_context = request.get("reaction_context")
    has_event_identity = (
        isinstance(reaction_context, dict)
        and valid_event_role_identity(
            reaction_context.get("event_role_identity"),
            source_crop_sha256=(
                request.get("source_crop_sha256")
                if isinstance(request.get("source_crop_sha256"), str)
                else None
            ),
        )
    )
    if not has_label and not has_event_identity:
        blockers.append("COMPOUND_LABEL_MISSING")
    _check_bound_file(request, "source_crop", "source_crop_sha256", blockers)
    _check_bound_file(request, "rdkit_render", "rdkit_render_sha256", blockers)

    if contract == LEGACY_REQUEST_CONTRACT:
        objective_checks = request.get("objective_checks")
        if not isinstance(objective_checks, dict):
            blockers.append("OBJECTIVE_CHECKS_MISSING")
        elif any(objective_checks.get(name) in {"FAIL", "CONFLICT"} for name in _PROGRAM_ONLY_CHECKS):
            blockers.append("PROGRAM_OWNED_FAILURE_PRESENT")
    else:
        preflight_checks = request.get("program_preflight_checks")
        if dispatch is False:
            if not isinstance(preflight_checks, dict):
                blockers.append("PROGRAM_PREFLIGHT_CHECKS_MISSING")
            elif any(preflight_checks.get(name) in {"FAIL", "CONFLICT"} for name in _PROGRAM_ONLY_CHECKS):
                blockers.append("PROGRAM_OWNED_FAILURE_PRESENT")
        elif "program_preflight_checks" in request:
            blockers.append("PROGRAM_CONCLUSIONS_EXPOSED_TO_REVIEWER")
        objective_facts = request.get("objective_facts")
        if not isinstance(objective_facts, dict):
            blockers.append("OBJECTIVE_FACTS_MISSING")
        elif _contains_fact_conclusion(objective_facts):
            blockers.append("OBJECTIVE_FACTS_CONTAIN_CONCLUSIONS")
    if request.get("required_semantic_checks") != list(_SEMANTIC_CHECKS):
        blockers.append("SEMANTIC_CHECK_CONTRACT_MISMATCH")
    if request.get("required_audit_dimensions") != list(_AUDIT_DIMENSIONS):
        blockers.append("AUDIT_DIMENSION_CONTRACT_MISMATCH")
    if request.get("allowed_decisions") != ["PASS", "REPAIR", "REJECT", "INSUFFICIENT_EVIDENCE"]:
        blockers.append("DECISION_VOCABULARY_MISMATCH")
    if request.get("release_authority") != "NONE":
        blockers.append("RELEASE_AUTHORITY_CLAIMED")
    blindness = request.get("blindness")
    if not isinstance(blindness, dict) or not blindness or any(value is not True for value in blindness.values()):
        blockers.append("BLINDNESS_DECLARATION_INVALID")
    repair_policy = request.get("repair_policy")
    legacy_repair_policy = {
        "repaired_smiles_allowed": True,
        "repaired_smiles_requires_full_revalidation": True,
        "max_local_repairs": 2,
    }
    stereo_safe_repair_policy = {
        "repaired_smiles_allowed": True,
        "repaired_smiles_requires_full_revalidation": True,
        "stereo_cip_targets_allowed": True,
        "literal_at_atat_for_stereo_repair_disallowed": True,
        "stereo_cip_targets_require_rdkit_assignment": True,
        "max_local_repairs": 2,
    }
    if not isinstance(repair_policy, dict) or frozenset(repair_policy.items()) not in {
        frozenset(legacy_repair_policy.items()),
        frozenset(stereo_safe_repair_policy.items()),
    }:
        blockers.append("REPAIR_POLICY_MISMATCH")

    for field in ("reaction_context", "stereo_evidence", "cross_page_evidence"):
        if _contains_contamination(request.get(field)):
            blockers.append(f"{field.upper()}_CONTAMINATED")
    refs = request.get("context_evidence_refs")
    if not isinstance(refs, list) or not all(isinstance(value, str) for value in refs):
        blockers.append("CONTEXT_EVIDENCE_REFS_INVALID")
    elif any(token in value.lower() for value in refs for token in _FORBIDDEN_VALUE_TOKENS):
        blockers.append("CONTEXT_EVIDENCE_REFS_CONTAMINATED")
    return sorted(set(blockers))


def validate_dispatch_manifest_entry(
    *,
    entry: Any,
    canonical_request: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[str]]:
    """Resolve one staged dispatch request and verify both request hashes."""
    blockers: list[str] = []
    if not isinstance(entry, dict):
        return None, ["REVIEWER_DISPATCH_ENTRY_MISSING"]
    if entry.get("status") != "DISPATCH_READY":
        blockers.append("REVIEWER_DISPATCH_NOT_READY")
    canonical_hash = sha256_value(canonical_request)
    if entry.get("canonical_request_sha256") != canonical_hash:
        blockers.append("REVIEWER_DISPATCH_CANONICAL_HASH_MISMATCH")
    dispatch_path_value = entry.get("dispatch_request_path")
    if not isinstance(dispatch_path_value, str) or not dispatch_path_value:
        blockers.append("REVIEWER_DISPATCH_REQUEST_PATH_MISSING")
        return None, blockers
    dispatch_path = Path(dispatch_path_value).resolve()
    if not dispatch_path.is_file():
        blockers.append("REVIEWER_DISPATCH_REQUEST_MISSING")
        return None, blockers
    try:
        dispatch_request = load_json(dispatch_path)
    except (OSError, UnicodeError, ValueError):
        blockers.append("REVIEWER_DISPATCH_REQUEST_NOT_UTF8_JSON")
        return None, blockers
    if not isinstance(dispatch_request, dict):
        blockers.append("REVIEWER_DISPATCH_REQUEST_NOT_OBJECT")
        return None, blockers
    dispatch_hash = sha256_value(dispatch_request)
    if entry.get("dispatch_request_sha256") != dispatch_hash:
        blockers.append("REVIEWER_DISPATCH_REQUEST_HASH_MISMATCH")
    if dispatch_request.get("structure_id") != canonical_request.get("structure_id"):
        blockers.append("REVIEWER_DISPATCH_STRUCTURE_ID_MISMATCH")
    blockers.extend(reviewer_request_blockers(dispatch_request, dispatch=True))
    return dispatch_request, sorted(set(blockers))


def _check_bound_file(request: dict[str, Any], path_field: str, hash_field: str, blockers: list[str]) -> None:
    path_value = request.get(path_field)
    hash_value = request.get(hash_field)
    if not isinstance(path_value, str) or not path_value:
        blockers.append(f"{path_field.upper()}_MISSING")
        return
    path = Path(path_value).resolve()
    if not path.is_file():
        blockers.append(f"{path_field.upper()}_MISSING")
        return
    if not isinstance(hash_value, str) or len(hash_value) != 64 or sha256_file(path) != hash_value:
        blockers.append(f"{path_field.upper()}_HASH_INVALID")


def _contains_contamination(value: Any) -> bool:
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = str(key).lower()
            if (
                normalized in _FORBIDDEN_KEYS
                or normalized.endswith("_ref")
                or normalized.endswith("_status")
                or any(part in normalized for part in _FORBIDDEN_KEY_PARTS)
            ):
                return True
            if _contains_contamination(nested):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_contamination(item) for item in value)
    if isinstance(value, str):
        return any(token in value.lower() for token in _FORBIDDEN_VALUE_TOKENS)
    return False


def _contains_fact_conclusion(value: Any) -> bool:
    """Reject verdict-like fields while allowing objective chemistry features."""
    forbidden = {
        "status", "overall_status", "mapping_status", "role_assignment_status",
        "atom_source_status", "issue_codes", "reason", "reasons", "decision",
        "confidence", "candidate_origin", "selection_source",
    }
    if isinstance(value, dict):
        return any(
            str(key).casefold() in forbidden or _contains_fact_conclusion(nested)
            for key, nested in value.items()
        )
    if isinstance(value, list):
        return any(_contains_fact_conclusion(item) for item in value)
    return False


def _stage_evidence(source: Path, destination_dir: Path, *, role: str, expected_sha256: str) -> Path:
    suffix = source.suffix.lower()
    if not suffix.isascii() or len(suffix) > 10 or not suffix.startswith("."):
        suffix = ".bin"
    destination = (destination_dir / f"{role}-{expected_sha256}{suffix}").resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file():
        if sha256_file(destination) != expected_sha256:
            raise ValueError(f"Existing staged evidence hash mismatch: {destination}")
        return destination
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    shutil.copyfile(source, temporary)
    if sha256_file(temporary) != expected_sha256:
        temporary.unlink(missing_ok=True)
        raise ValueError(f"Staged evidence hash mismatch: {source}")
    os.replace(temporary, destination)
    return destination
