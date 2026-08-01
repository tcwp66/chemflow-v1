"""Hash-bound file exchange for an AI Vision structure *proposal*.

This protocol is intentionally separate from the downstream blinded visual
review.  It is used only when a gated crop has no closed RDKit-valid OCSR
candidate.  A returned SMILES is still only a candidate: arbitration runs
RDKit and the ordinary independent visual/stereo gates afterwards.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, sha256_file, sha256_value


PROTOCOL = "chem_workflow.ai_vision_proposal_file_exchange"
PROTOCOL_VERSION = "1.0.0"
REQUEST_FILENAME = "ai_vision_proposal_request.json"
RESPONSE_TEMPLATE_FILENAME = "ai_vision_proposal_response.template.json"
RECEIPT_SCHEMA = "chem_workflow.ai_vision_proposal_receipt"
REGISTRY_SCHEMA = "chem_workflow.ai_vision_proposal_import_registry"
_IMAGE_ROLES = ("structure_crop", "context_crop", "original_figure")
_ACTIONS = {"AI_PROPOSED_CANDIDATE", "EVIDENCE_INSUFFICIENT"}


class AiProposalExchangeError(ValueError):
    """A proposal request, response, or receipt fails the closed protocol."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _load_object(path: Path, *, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise AiProposalExchangeError("FILE_NOT_FOUND", f"{label} does not exist: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise AiProposalExchangeError("JSON_INVALID", f"Could not read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise AiProposalExchangeError("JSON_ROOT_INVALID", f"{label} must be a JSON object: {path}")
    return value


def _exact_keys(value: dict[str, Any], expected: set[str], *, code: str, label: str) -> None:
    if set(value) != expected:
        raise AiProposalExchangeError(
            code,
            f"{label} has unknown={sorted(set(value) - expected)} missing={sorted(expected - set(value))} fields.",
        )


def _timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise AiProposalExchangeError("REVIEWED_AT_INVALID", "reviewed_at must be a nonempty ISO-8601 timestamp.")
    try:
        datetime.fromisoformat(value.replace("Z", "+00"))
    except ValueError as exc:
        raise AiProposalExchangeError("REVIEWED_AT_INVALID", "reviewed_at must be ISO-8601.") from exc
    return value


def _image_rows(package: dict[str, Any], *, require_files: bool) -> tuple[list[dict[str, str]], dict[str, Path]]:
    rows = package.get("images")
    if not isinstance(rows, list):
        raise AiProposalExchangeError("REQUEST_IMAGES_INVALID", "AI proposal package must contain an image list.")
    hashes: dict[str, str] = {}
    paths: dict[str, Path] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise AiProposalExchangeError("REQUEST_IMAGES_INVALID", "AI proposal image entry must be an object.")
        role, digest, value = row.get("role"), row.get("sha256"), row.get("path")
        if role not in _IMAGE_ROLES or not isinstance(digest, str) or len(digest) != 64 or role in hashes:
            raise AiProposalExchangeError("REQUEST_IMAGES_INVALID", "AI proposal image roles and hashes are invalid.")
        if not isinstance(value, str) or not value:
            raise AiProposalExchangeError("REQUEST_IMAGES_INVALID", "AI proposal image path is missing.")
        path = Path(value).resolve()
        if require_files and (not path.is_file() or sha256_file(path) != digest):
            raise AiProposalExchangeError("REQUEST_IMAGE_HASH_INVALID", f"AI proposal image does not match its source hash: {role}.")
        hashes[str(role)] = digest
        paths[str(role)] = path
    if "structure_crop" not in hashes:
        raise AiProposalExchangeError("REQUEST_IMAGES_INVALID", "AI proposal request requires a structure_crop image.")
    return ([{"role": role, "sha256": hashes[role]} for role in sorted(hashes)], paths)


def _registry_for_portable_request(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise AiProposalExchangeError("ABBREVIATION_REGISTRY_INVALID", "Allowed abbreviation registry must be an object or null.")
    expected = {"registry_id", "registry_version", "source_sha256", "allowed_abbreviation_expansions"}
    if not expected <= set(value):
        raise AiProposalExchangeError("ABBREVIATION_REGISTRY_INVALID", "Allowed abbreviation registry is incomplete.")
    registry = {key: value[key] for key in expected}
    if not isinstance(registry["registry_id"], str) or not isinstance(registry["registry_version"], str):
        raise AiProposalExchangeError("ABBREVIATION_REGISTRY_INVALID", "Allowed abbreviation registry identity is invalid.")
    if not isinstance(registry["source_sha256"], str) or len(registry["source_sha256"]) != 64:
        raise AiProposalExchangeError("ABBREVIATION_REGISTRY_INVALID", "Allowed abbreviation registry hash is invalid.")
    if not isinstance(registry["allowed_abbreviation_expansions"], list):
        raise AiProposalExchangeError("ABBREVIATION_REGISTRY_INVALID", "Allowed abbreviation registry entries must be a list.")
    return registry


def portable_proposal_request(package: dict[str, Any], *, require_files: bool = False) -> dict[str, Any]:
    """Make the stable, source-hash-bound portion of an arbitration request."""

    expected = {
        "proposal_contract", "proposal_version", "structure_id", "segment_id", "structure_context", "recovery_trigger",
        "images", "allowed_abbreviation_registry", "instructions", "response_contract",
    }
    _exact_keys(package, expected, code="PROPOSAL_PACKAGE_SCHEMA_INVALID", label="AI proposal package")
    if package.get("proposal_contract") != "chem_workflow.ai_vision_structure_proposal" or package.get("proposal_version") != "1.0.0":
        raise AiProposalExchangeError("PROPOSAL_PACKAGE_PROTOCOL_INVALID", "AI proposal package has an unsupported contract version.")
    if not isinstance(package.get("structure_id"), str) or not isinstance(package.get("segment_id"), str):
        raise AiProposalExchangeError("PROPOSAL_PACKAGE_SCHEMA_INVALID", "AI proposal package requires structure and segment IDs.")
    if not isinstance(package.get("structure_context"), dict) or not isinstance(package.get("recovery_trigger"), str):
        raise AiProposalExchangeError("PROPOSAL_PACKAGE_SCHEMA_INVALID", "AI proposal package has invalid source context.")
    if not isinstance(package.get("instructions"), list) or not all(isinstance(value, str) for value in package["instructions"]):
        raise AiProposalExchangeError("PROPOSAL_PACKAGE_SCHEMA_INVALID", "AI proposal instructions must be a string list.")
    if not isinstance(package.get("response_contract"), dict):
        raise AiProposalExchangeError("PROPOSAL_PACKAGE_SCHEMA_INVALID", "AI proposal response contract is missing.")
    image_hashes, _ = _image_rows(package, require_files=require_files)
    portable = {
        "proposal_contract": package["proposal_contract"],
        "proposal_version": package["proposal_version"],
        "structure_id": package["structure_id"],
        "segment_id": package["segment_id"],
        "structure_context": package["structure_context"],
        "recovery_trigger": package["recovery_trigger"],
        "image_hashes": image_hashes,
        "allowed_abbreviation_registry": _registry_for_portable_request(package["allowed_abbreviation_registry"]),
        "instructions": package["instructions"],
        "response_contract": package["response_contract"],
    }
    bundle_sha256 = sha256_value(portable)
    return {
        "protocol": PROTOCOL,
        "protocol_version": PROTOCOL_VERSION,
        "request_id": f"apr_{bundle_sha256[:24]}",
        "bundle_sha256": bundle_sha256,
        **portable,
    }


def _response_template(request: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocol": request["protocol"],
        "protocol_version": request["protocol_version"],
        "request_id": request["request_id"],
        "bundle_sha256": request["bundle_sha256"],
        "image_hashes": request["image_hashes"],
        "reviewer_id": "codex-cv",
        "reviewed_at": "YYYY-MM-DDTHH:MM:SS+00:00",
        "proposal": {
            "action": "AI_PROPOSED_CANDIDATE",
            "proposed_smiles": None,
            "source_image_sha256": next(row["sha256"] for row in request["image_hashes"] if row["role"] == "structure_crop"),
            "structure_completeness": "CLOSED_STRUCTURE_CONFIRMED",
            "confidence": None,
            "visible_evidence": [],
            "mismatch_locations": [],
            "needs_second_review": True,
            "needs_human_review": False,
            "notes": None,
        },
    }


def _validate_proposal(value: object, request: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AiProposalExchangeError("PROPOSAL_SCHEMA_INVALID", "proposal must be an object.")
    expected = {
        "action", "proposed_smiles", "source_image_sha256", "structure_completeness", "confidence", "visible_evidence",
        "mismatch_locations", "needs_second_review", "needs_human_review", "notes",
    }
    _exact_keys(value, expected, code="PROPOSAL_SCHEMA_INVALID", label="AI proposal")
    action = value.get("action")
    if action not in _ACTIONS:
        raise AiProposalExchangeError("PROPOSAL_ACTION_INVALID", "AI proposal action is invalid.")
    if not isinstance(value["visible_evidence"], list) or not all(isinstance(item, str) and item for item in value["visible_evidence"]):
        raise AiProposalExchangeError("PROPOSAL_EVIDENCE_INVALID", "visible_evidence must be a nonempty-string list.")
    if not isinstance(value["mismatch_locations"], list) or not all(isinstance(item, str) for item in value["mismatch_locations"]):
        raise AiProposalExchangeError("PROPOSAL_EVIDENCE_INVALID", "mismatch_locations must be a string list.")
    confidence = value["confidence"]
    if confidence is not None and (not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= float(confidence) <= 1):
        raise AiProposalExchangeError("PROPOSAL_CONFIDENCE_INVALID", "confidence must be null or a number in [0,1].")
    if not isinstance(value["needs_second_review"], bool) or not isinstance(value["needs_human_review"], bool):
        raise AiProposalExchangeError("PROPOSAL_SCHEMA_INVALID", "review requirement flags must be booleans.")
    if value["notes"] is not None and (not isinstance(value["notes"], str) or len(value["notes"]) > 1000):
        raise AiProposalExchangeError("PROPOSAL_NOTES_INVALID", "notes must be null or a bounded string.")
    structure_hash = next(row["sha256"] for row in request["image_hashes"] if row["role"] == "structure_crop")
    if action == "AI_PROPOSED_CANDIDATE":
        smiles = value["proposed_smiles"]
        if not isinstance(smiles, str) or not smiles.strip() or len(smiles) > 4096:
            raise AiProposalExchangeError("PROPOSAL_SMILES_INVALID", "A proposed candidate needs one bounded raw SMILES string.")
        if value["source_image_sha256"] != structure_hash or value["structure_completeness"] != "CLOSED_STRUCTURE_CONFIRMED":
            raise AiProposalExchangeError("PROPOSAL_SOURCE_BINDING_INVALID", "A proposed candidate must bind to the exact closed structure crop.")
        if value["needs_second_review"] is not True:
            raise AiProposalExchangeError("PROPOSAL_SECOND_REVIEW_REQUIRED", "An AI proposal must require the independent second review.")
    elif any(value[field] is not None for field in ("proposed_smiles", "source_image_sha256", "structure_completeness")):
        raise AiProposalExchangeError("PROPOSAL_SCOPE_VIOLATION", "Evidence-insufficient response may not contain a molecular graph.")
    return {key: value[key] for key in expected}


class AiVisionProposalExporter:
    """Copy exact source images into a portable CV proposal package."""

    def export(self, *, proposal_package: dict[str, Any], package_root: Path) -> dict[str, Any]:
        request = portable_proposal_request(proposal_package, require_files=True)
        image_hashes, image_paths = _image_rows(proposal_package, require_files=True)
        package_dir = (package_root.resolve() / request["request_id"]).resolve()
        if package_dir.exists():
            existing = package_dir / REQUEST_FILENAME
            if existing.is_file() and _load_object(existing, label="existing AI proposal request") == request:
                return {"status": "ALREADY_EXPORTED", "package_dir": str(package_dir), "request_id": request["request_id"], "bundle_sha256": request["bundle_sha256"]}
            raise AiProposalExchangeError("PACKAGE_ALREADY_EXISTS", f"Proposal package directory already exists: {package_dir}")
        package_dir.mkdir(parents=True, exist_ok=False)
        image_manifest: list[dict[str, str]] = []
        for row in image_hashes:
            role = row["role"]
            source = image_paths[role]
            suffix = source.suffix if source.suffix else ".png"
            relative = Path("images") / f"{role}{suffix.lower()}"
            target = package_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            if sha256_file(target) != row["sha256"]:
                raise AiProposalExchangeError("PACKAGE_COPY_HASH_INVALID", f"Copied AI proposal image hash mismatch: {role}.")
            image_manifest.append({"role": role, "file": str(relative).replace("\\", "/"), "sha256": row["sha256"]})
        file_request = {**request, "images": image_manifest}
        atomic_write_json(package_dir / REQUEST_FILENAME, file_request)
        atomic_write_json(package_dir / RESPONSE_TEMPLATE_FILENAME, _response_template(request))
        return {
            "status": "EXPORTED",
            "package_dir": str(package_dir),
            "request_path": str((package_dir / REQUEST_FILENAME).resolve()),
            "response_template_path": str((package_dir / RESPONSE_TEMPLATE_FILENAME).resolve()),
            "request_id": request["request_id"],
            "bundle_sha256": request["bundle_sha256"],
        }

    def export_from_review_queue(self, *, review_queue_path: Path, package_root: Path) -> list[dict[str, Any]]:
        queue = _load_object(review_queue_path.resolve(), label="structure arbitration review queue")
        rows = queue.get("queue")
        if not isinstance(rows, list):
            raise AiProposalExchangeError("REVIEW_QUEUE_INVALID", "structure arbitration review queue lacks a queue list.")
        requests = [row.get("review_package") for row in rows if isinstance(row, dict) and isinstance(row.get("review_package"), dict) and row["review_package"].get("proposal_contract") == "chem_workflow.ai_vision_structure_proposal"]
        if not requests:
            raise AiProposalExchangeError("NO_AI_PROPOSAL_REQUEST", "Review queue contains no AI Vision proposal request.")
        return [self.export(proposal_package=request, package_root=package_root) for request in requests]


def _load_registry(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"registry_schema": REGISTRY_SCHEMA, "protocol": PROTOCOL, "protocol_version": PROTOCOL_VERSION, "imports": {}}
    value = _load_object(path, label="AI proposal import registry")
    expected = {"registry_schema", "protocol", "protocol_version", "imports"}
    _exact_keys(value, expected, code="IMPORT_REGISTRY_INVALID", label="AI proposal import registry")
    if value.get("registry_schema") != REGISTRY_SCHEMA or value.get("protocol") != PROTOCOL or value.get("protocol_version") != PROTOCOL_VERSION or not isinstance(value.get("imports"), dict):
        raise AiProposalExchangeError("IMPORT_REGISTRY_INVALID", "AI proposal import registry has an unsupported protocol.")
    return value


class AiVisionProposalImporter:
    """Accept one source-bound external proposal and create an immutable receipt."""

    def import_response(self, *, package_dir: Path, response_path: Path, receipt_path: Path, registry_path: Path) -> dict[str, Any]:
        package_dir = package_dir.resolve()
        request = _load_object(package_dir / REQUEST_FILENAME, label="AI proposal request")
        expected_request = {
            "protocol", "protocol_version", "request_id", "bundle_sha256", "proposal_contract", "proposal_version", "structure_id",
            "segment_id", "structure_context", "recovery_trigger", "image_hashes", "allowed_abbreviation_registry", "instructions",
            "response_contract", "images",
        }
        _exact_keys(request, expected_request, code="REQUEST_SCHEMA_INVALID", label="AI proposal request")
        portable = {key: request[key] for key in request if key != "images"}
        derived = portable_proposal_request(
            {
                "proposal_contract": portable["proposal_contract"], "proposal_version": portable["proposal_version"],
                "structure_id": portable["structure_id"], "segment_id": portable["segment_id"],
                "structure_context": portable["structure_context"], "recovery_trigger": portable["recovery_trigger"],
                "images": [{"role": row["role"], "sha256": row["sha256"], "path": str(package_dir / next(item["file"] for item in request["images"] if item["role"] == row["role"]))} for row in portable["image_hashes"]],
                "allowed_abbreviation_registry": portable["allowed_abbreviation_registry"], "instructions": portable["instructions"], "response_contract": portable["response_contract"],
            },
            require_files=True,
        )
        for field in ("protocol", "protocol_version", "request_id", "bundle_sha256", "image_hashes"):
            if request.get(field) != derived.get(field):
                raise AiProposalExchangeError("REQUEST_HASH_INVALID", f"AI proposal request {field} does not match its portable bundle.")
        for row in request["images"]:
            if not isinstance(row, dict) or set(row) != {"role", "file", "sha256"}:
                raise AiProposalExchangeError("REQUEST_IMAGES_INVALID", "AI proposal package image manifest is invalid.")
            image = (package_dir / row["file"]).resolve()
            if package_dir not in image.parents or not image.is_file() or sha256_file(image) != row["sha256"]:
                raise AiProposalExchangeError("REQUEST_IMAGE_HASH_INVALID", "AI proposal package image does not match its manifest.")
        response = _load_object(response_path.resolve(), label="AI proposal response")
        _exact_keys(response, {"protocol", "protocol_version", "request_id", "bundle_sha256", "image_hashes", "reviewer_id", "reviewed_at", "proposal"}, code="RESPONSE_SCHEMA_INVALID", label="AI proposal response")
        for field in ("protocol", "protocol_version", "request_id", "bundle_sha256", "image_hashes"):
            if response.get(field) != request.get(field):
                raise AiProposalExchangeError("RESPONSE_BINDING_MISMATCH", f"AI proposal response {field} does not match its request.")
        if not isinstance(response.get("reviewer_id"), str) or not response["reviewer_id"]:
            raise AiProposalExchangeError("REVIEWER_ID_INVALID", "AI proposal response requires reviewer_id.")
        proposal = _validate_proposal(response.get("proposal"), request)
        registry = _load_registry(registry_path.resolve())
        request_id = request["request_id"]
        if request_id in registry["imports"]:
            raise AiProposalExchangeError("REQUEST_ALREADY_IMPORTED", f"AI proposal request {request_id} already has an accepted receipt.")
        if receipt_path.exists():
            raise AiProposalExchangeError("RECEIPT_ALREADY_EXISTS", f"Receipt path already exists: {receipt_path}")
        receipt = {
            "receipt_schema": RECEIPT_SCHEMA, "protocol": PROTOCOL, "protocol_version": PROTOCOL_VERSION, "status": "ACCEPTED",
            "request_id": request_id, "bundle_sha256": request["bundle_sha256"], "structure_id": request["structure_id"],
            "segment_id": request["segment_id"], "image_hashes": request["image_hashes"], "reviewer_id": response["reviewer_id"],
            "reviewed_at": _timestamp(response["reviewed_at"]), "imported_at": _now(), "response_sha256": sha256_file(response_path.resolve()), "proposal": proposal,
        }
        atomic_write_json(receipt_path.resolve(), receipt)
        registry["imports"][request_id] = {"bundle_sha256": request["bundle_sha256"], "response_sha256": receipt["response_sha256"], "receipt_path": str(receipt_path.resolve()), "imported_at": receipt["imported_at"]}
        atomic_write_json(registry_path.resolve(), registry)
        return receipt
