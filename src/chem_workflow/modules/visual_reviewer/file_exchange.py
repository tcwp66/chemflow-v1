"""File-based, blinded handoff for an independent visual reviewer.

The workflow never invokes a conversational model from this module.  It makes
an immutable, portable review package, validates a returned observation-only
response, and supplies that response to :class:`VisualStructureReviewer` on a
later deterministic run.  The response has no authority to alter a SMILES or
the graph-release flag; those remain controlled by the visual gate.
"""

from __future__ import annotations

import copy
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.visual_reviewer.adapters import VisualReviewerResult, contains_forbidden_review_key


FILE_REVIEW_PROTOCOL = "chem_workflow.file_visual_review"
FILE_REVIEW_PROTOCOL_VERSION = "1.0.0"
REQUEST_FILENAME = "visual_review_request.json"
RESPONSE_TEMPLATE_FILENAME = "visual_review_response.template.json"
RECEIPT_SCHEMA = "chem_workflow.file_visual_review_receipt"
REGISTRY_SCHEMA = "chem_workflow.file_visual_review_import_registry"

_IMAGE_ROLES = ("original_figure", "context_crop", "structure_crop", "rdkit_render")
_MATCH_FIELDS = (
    "scaffold_match",
    "atom_elements_match",
    "substituent_identity_match",
    "substituent_position_match",
    "bond_order_match",
    "charge_match",
    "component_count_match",
    "abbreviation_match",
    "stereo_match",
)
_REVIEW_KEYS = {
    "outcome",
    *_MATCH_FIELDS,
    "missing_in_render",
    "extra_in_render",
    "unexplained_differences",
    "confidence",
    "reviewer_model",
    "prompt_version",
}
_RESPONSE_KEYS = {
    "protocol",
    "protocol_version",
    "request_id",
    "bundle_sha256",
    "image_hashes",
    "reviewer_id",
    "reviewed_at",
    "review",
}
_BUNDLE_KEYS = {
    "bundle_schema",
    "bundle_version",
    "review_id",
    "structure_id",
    "structure_context",
    "images",
    "symbol_definitions",
    "validation_summary",
    "arbitration_summary",
    "required_checks",
    "review_output_contract",
}
_DISALLOWED_BUNDLE_KEYS = {
    "smiles",
    "raw_smiles",
    "canonical_smiles",
    "canonical_smiles_isomeric",
    "candidate_id",
    "candidate_ids",
    "selection_source",
    "decision_reasons",
    "release_to_graph",
}


class FileReviewProtocolError(ValueError):
    """A file-review exchange did not satisfy its fail-closed contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _contains_disallowed_bundle_key(value: object) -> bool:
    """Bundle-specific scan that permits neutral symbol metadata.

    ``allow_dummy_atom_in_smiles`` and ``arbitration_summary`` are intentional
    evidence/context keys, not structure or decision payloads.  Response
    validation is stricter because a reviewer may not send either kind of key.
    """
    if isinstance(value, dict):
        return any(
            str(key).casefold() in _DISALLOWED_BUNDLE_KEYS or _contains_disallowed_bundle_key(nested)
            for key, nested in value.items()
        )
    if isinstance(value, list):
        return any(_contains_disallowed_bundle_key(item) for item in value)
    return False


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _load_object(path: Path, *, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileReviewProtocolError("FILE_NOT_FOUND", f"{label} does not exist: {path}")
    try:
        value = load_json(path)
    except Exception as exc:
        raise FileReviewProtocolError("JSON_INVALID", f"Could not read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise FileReviewProtocolError("JSON_ROOT_INVALID", f"{label} must be a JSON object: {path}")
    return value


def _image_hash_map(bundle: dict[str, Any]) -> dict[str, str]:
    images = bundle.get("images")
    if not isinstance(images, list):
        raise FileReviewProtocolError("BUNDLE_IMAGES_INVALID", "Blind review bundle images must be a list.")
    result: dict[str, str] = {}
    for image in images:
        if not isinstance(image, dict):
            raise FileReviewProtocolError("BUNDLE_IMAGE_INVALID", "Blind review bundle contains a non-object image entry.")
        role = image.get("role")
        digest = image.get("sha256")
        if not isinstance(role, str) or role not in _IMAGE_ROLES or not isinstance(digest, str) or len(digest) != 64:
            raise FileReviewProtocolError("BUNDLE_IMAGE_INVALID", "Every review image must have a known role and SHA-256.")
        if role in result:
            raise FileReviewProtocolError("BUNDLE_IMAGE_DUPLICATE", f"Blind review bundle duplicates image role {role!r}.")
        result[role] = digest
    if set(result) != set(_IMAGE_ROLES):
        raise FileReviewProtocolError("BUNDLE_IMAGE_SET_INVALID", "Blind review bundle must contain exactly the four required review images.")
    return result


def _validate_blind_bundle(bundle: dict[str, Any]) -> None:
    if set(bundle) != _BUNDLE_KEYS:
        unknown = sorted(set(bundle) - _BUNDLE_KEYS)
        missing = sorted(_BUNDLE_KEYS - set(bundle))
        raise FileReviewProtocolError("BUNDLE_SCHEMA_INVALID", f"Blind review bundle has unknown={unknown} missing={missing} fields.")
    if bundle.get("bundle_schema") != "chem_workflow.visual_review_bundle":
        raise FileReviewProtocolError("BUNDLE_SCHEMA_INVALID", "Blind review bundle schema name is invalid.")
    if not isinstance(bundle.get("bundle_version"), str) or not bundle["bundle_version"]:
        raise FileReviewProtocolError("BUNDLE_VERSION_INVALID", "Blind review bundle version is missing.")
    if not isinstance(bundle.get("structure_id"), str) or not bundle["structure_id"]:
        raise FileReviewProtocolError("BUNDLE_STRUCTURE_INVALID", "Blind review bundle structure_id is missing.")
    if _contains_disallowed_bundle_key(bundle):
        raise FileReviewProtocolError("BUNDLE_SCOPE_VIOLATION", "Blind review bundle contains a structure/candidate/release field.")
    _image_hash_map(bundle)


def portable_review_request(bundle: dict[str, Any]) -> dict[str, Any]:
    """Build a path-free, hash-bound request from a current blind bundle."""

    _validate_blind_bundle(bundle)
    portable = copy.deepcopy(bundle)
    portable_images: list[dict[str, str]] = []
    for image in bundle["images"]:
        portable_images.append({"role": str(image["role"]), "sha256": str(image["sha256"])})
    portable["images"] = portable_images
    bundle_sha256 = sha256_value(portable)
    image_hashes = _image_hash_map(bundle)
    request_id = "vfr_" + sha256_value(
        {
            "protocol": FILE_REVIEW_PROTOCOL,
            "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
            "bundle_sha256": bundle_sha256,
            "image_hashes": image_hashes,
        }
    )[:24]
    return {
        "protocol": FILE_REVIEW_PROTOCOL,
        "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        "request_id": request_id,
        "bundle_sha256": bundle_sha256,
        "structure_id": str(bundle["structure_id"]),
        "prompt_version": str(bundle["bundle_version"]),
        "blind_bundle": portable,
        "image_hashes": image_hashes,
        "reviewer_instructions": [
            "Compare only the supplied images and neutral symbol/validation evidence.",
            "Do not generate, alter, select, or return a SMILES string or molecular graph.",
            "Do not return a release decision; report only the required visual checks.",
            "If evidence is insufficient, choose INSUFFICIENT_EVIDENCE.",
        ],
        "response_contract": {
            "outcomes": ["PASS", "FAIL", "INSUFFICIENT_EVIDENCE"],
            "required_review_fields": sorted(_REVIEW_KEYS),
            "forbidden": ["SMILES", "candidate selection", "arbitration decision", "release decision", "structure modification"],
        },
    }


def _safe_image_filename(role: str, source: Path) -> str:
    suffix = source.suffix.casefold()
    if suffix not in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}:
        suffix = ".png"
    return f"{role}{suffix}"


def _response_template(request: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocol": FILE_REVIEW_PROTOCOL,
        "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        "request_id": request["request_id"],
        "bundle_sha256": request["bundle_sha256"],
        "image_hashes": request["image_hashes"],
        "reviewer_id": "",
        "reviewed_at": "",
        "review": {
            "outcome": "INSUFFICIENT_EVIDENCE",
            **{field: None for field in _MATCH_FIELDS},
            "missing_in_render": [],
            "extra_in_render": [],
            "unexplained_differences": [],
            "confidence": None,
            "reviewer_model": "",
            "prompt_version": request["prompt_version"],
        },
    }


class FileVisualReviewExporter:
    """Create a portable, blinded file package from an existing review bundle."""

    def export(self, *, bundle_path: Path, package_root: Path) -> dict[str, Any]:
        bundle_path = bundle_path.resolve()
        bundle = _load_object(bundle_path, label="review bundle")
        _validate_blind_bundle(bundle)
        request = portable_review_request(bundle)
        package_dir = (package_root.resolve() / request["request_id"]).resolve()
        if package_dir.exists():
            raise FileReviewProtocolError("PACKAGE_ALREADY_EXISTS", f"Review package already exists: {package_dir}")
        package_dir.mkdir(parents=True, exist_ok=False)
        images_dir = package_dir / "images"
        images_dir.mkdir()
        image_files: list[dict[str, Any]] = []
        try:
            for image in bundle["images"]:
                source_value = image.get("path")
                source = Path(source_value) if isinstance(source_value, str) else None
                if source is None or not source.is_file():
                    raise FileReviewProtocolError("SOURCE_IMAGE_MISSING", f"Review image for {image.get('role')!r} is unavailable.")
                actual_hash = sha256_file(source)
                if actual_hash != image["sha256"]:
                    raise FileReviewProtocolError("SOURCE_IMAGE_HASH_MISMATCH", f"Review image hash changed for {image['role']!r}.")
                destination = images_dir / _safe_image_filename(str(image["role"]), source)
                shutil.copy2(source, destination)
                image_files.append({"role": image["role"], "file": str(destination.relative_to(package_dir)).replace("\\", "/"), "sha256": actual_hash})
            request["images"] = sorted(image_files, key=lambda item: str(item["role"]))
            atomic_write_json(package_dir / REQUEST_FILENAME, request)
            atomic_write_json(package_dir / RESPONSE_TEMPLATE_FILENAME, _response_template(request))
        except Exception:
            # Keep an incomplete package visible rather than silently deleting
            # evidence.  Its missing request file prevents it from being used.
            raise
        return {
            "status": "EXPORTED",
            "package_dir": str(package_dir),
            "request_path": str((package_dir / REQUEST_FILENAME).resolve()),
            "response_template_path": str((package_dir / RESPONSE_TEMPLATE_FILENAME).resolve()),
            "request_id": request["request_id"],
            "bundle_sha256": request["bundle_sha256"],
            "image_hashes": request["image_hashes"],
        }


def _require_exact_keys(value: dict[str, Any], expected: set[str], *, code: str, label: str) -> None:
    if set(value) != expected:
        raise FileReviewProtocolError(code, f"{label} has unknown={sorted(set(value) - expected)} missing={sorted(expected - set(value))} fields.")


def _validate_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise FileReviewProtocolError("REVIEWED_AT_INVALID", "Review response needs a nonempty reviewed_at timestamp.")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise FileReviewProtocolError("REVIEWED_AT_INVALID", "reviewed_at must be ISO-8601.") from exc
    return value


def _validate_review(review: object, *, prompt_version: str) -> dict[str, Any]:
    if not isinstance(review, dict):
        raise FileReviewProtocolError("REVIEW_INVALID", "Review response review must be an object.")
    _require_exact_keys(review, _REVIEW_KEYS, code="REVIEW_SCHEMA_INVALID", label="Review object")
    if contains_forbidden_review_key(review):
        raise FileReviewProtocolError("REVIEW_SCOPE_VIOLATION", "Review response attempted to return structure, candidate, arbitration, or release data.")
    if review.get("outcome") not in {"PASS", "FAIL", "INSUFFICIENT_EVIDENCE"}:
        raise FileReviewProtocolError("REVIEW_OUTCOME_INVALID", "Review outcome is invalid.")
    for field in _MATCH_FIELDS:
        if review[field] is not None and not isinstance(review[field], bool):
            raise FileReviewProtocolError("REVIEW_MATCH_INVALID", f"{field} must be boolean or null.")
    for field in ("missing_in_render", "extra_in_render", "unexplained_differences"):
        if not isinstance(review[field], list) or not all(isinstance(item, str) for item in review[field]):
            raise FileReviewProtocolError("REVIEW_LIST_INVALID", f"{field} must be a list of strings.")
    confidence = review["confidence"]
    if confidence is not None and (not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1):
        raise FileReviewProtocolError("REVIEW_CONFIDENCE_INVALID", "confidence must be a number from 0 to 1 or null.")
    if not isinstance(review["reviewer_model"], str) or not review["reviewer_model"]:
        raise FileReviewProtocolError("REVIEWER_MODEL_INVALID", "reviewer_model must be declared.")
    if review["prompt_version"] != prompt_version:
        raise FileReviewProtocolError("PROMPT_VERSION_MISMATCH", "Review response prompt_version does not match the blinded request.")
    return copy.deepcopy(review)


def _load_registry(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"registry_schema": REGISTRY_SCHEMA, "protocol_version": FILE_REVIEW_PROTOCOL_VERSION, "imports": {}}
    value = _load_object(path, label="file-review import registry")
    if value.get("registry_schema") != REGISTRY_SCHEMA or value.get("protocol_version") != FILE_REVIEW_PROTOCOL_VERSION or not isinstance(value.get("imports"), dict):
        raise FileReviewProtocolError("IMPORT_REGISTRY_INVALID", "Import registry does not match the file-review protocol.")
    return value


class FileVisualReviewImporter:
    """Validate a review response and record one immutable import receipt."""

    def import_response(
        self,
        *,
        package_dir: Path,
        response_path: Path,
        receipt_path: Path,
        registry_path: Path,
    ) -> dict[str, Any]:
        package_dir = package_dir.resolve()
        request = _load_object(package_dir / REQUEST_FILENAME, label="file-review request")
        _require_exact_keys(
            request,
            {
                "protocol", "protocol_version", "request_id", "bundle_sha256", "structure_id", "prompt_version", "blind_bundle",
                "image_hashes", "reviewer_instructions", "response_contract", "images",
            },
            code="REQUEST_SCHEMA_INVALID",
            label="File-review request",
        )
        if request.get("protocol") != FILE_REVIEW_PROTOCOL or request.get("protocol_version") != FILE_REVIEW_PROTOCOL_VERSION:
            raise FileReviewProtocolError("REQUEST_PROTOCOL_INVALID", "File-review request protocol does not match this importer.")
        if not isinstance(request.get("blind_bundle"), dict):
            raise FileReviewProtocolError("REQUEST_BUNDLE_INVALID", "File-review request lacks a portable blind bundle.")
        _validate_blind_bundle(request["blind_bundle"])
        derived = portable_review_request(request["blind_bundle"])
        for field in ("request_id", "bundle_sha256", "structure_id", "prompt_version", "image_hashes"):
            if request.get(field) != derived.get(field):
                raise FileReviewProtocolError("REQUEST_HASH_INVALID", f"File-review request {field} does not match its blind bundle.")
        image_files = request.get("images")
        if not isinstance(image_files, list) or {item.get("role") for item in image_files if isinstance(item, dict)} != set(_IMAGE_ROLES):
            raise FileReviewProtocolError("REQUEST_IMAGES_INVALID", "File-review request image manifest is incomplete.")
        for item in image_files:
            if not isinstance(item, dict) or not isinstance(item.get("file"), str) or not isinstance(item.get("sha256"), str):
                raise FileReviewProtocolError("REQUEST_IMAGES_INVALID", "File-review request has an invalid image manifest item.")
            image_path = (package_dir / item["file"]).resolve()
            if package_dir not in image_path.parents or not image_path.is_file() or sha256_file(image_path) != item["sha256"]:
                raise FileReviewProtocolError("REQUEST_IMAGE_HASH_INVALID", f"Portable review image does not match its manifest: {item.get('role')!r}.")

        response = _load_object(response_path.resolve(), label="file-review response")
        _require_exact_keys(response, _RESPONSE_KEYS, code="RESPONSE_SCHEMA_INVALID", label="File-review response")
        if contains_forbidden_review_key(response):
            raise FileReviewProtocolError("RESPONSE_SCOPE_VIOLATION", "File-review response attempted to alter structure/candidate/arbitration/release data.")
        for field in ("protocol", "protocol_version", "request_id", "bundle_sha256", "image_hashes"):
            if response.get(field) != request.get(field):
                raise FileReviewProtocolError("RESPONSE_BINDING_MISMATCH", f"File-review response {field} does not match its request.")
        if not isinstance(response.get("reviewer_id"), str) or not response["reviewer_id"]:
            raise FileReviewProtocolError("REVIEWER_ID_INVALID", "Review response needs a declared reviewer_id.")
        reviewed_at = _validate_timestamp(response.get("reviewed_at"))
        review = _validate_review(response.get("review"), prompt_version=str(request["prompt_version"]))
        response_sha256 = sha256_file(response_path.resolve())
        registry_path = registry_path.resolve()
        registry = _load_registry(registry_path)
        imports = registry["imports"]
        request_id = str(request["request_id"])
        if request_id in imports:
            prior = imports[request_id]
            prior_hash = prior.get("response_sha256") if isinstance(prior, dict) else None
            code = "RESPONSE_ALREADY_IMPORTED" if prior_hash == response_sha256 else "REQUEST_ALREADY_HAS_RESPONSE"
            raise FileReviewProtocolError(code, f"Review request {request_id} already has an accepted import.")
        receipt = {
            "receipt_schema": RECEIPT_SCHEMA,
            "protocol": FILE_REVIEW_PROTOCOL,
            "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
            "status": "ACCEPTED",
            "request_id": request_id,
            "bundle_sha256": request["bundle_sha256"],
            "structure_id": request["structure_id"],
            "prompt_version": request["prompt_version"],
            "image_hashes": request["image_hashes"],
            "reviewer_id": response["reviewer_id"],
            "reviewed_at": reviewed_at,
            "imported_at": _now(),
            "response_sha256": response_sha256,
            "review": review,
        }
        if receipt_path.exists():
            raise FileReviewProtocolError("RECEIPT_ALREADY_EXISTS", f"Receipt destination already exists: {receipt_path}")
        atomic_write_json(receipt_path.resolve(), receipt)
        imports[request_id] = {
            "bundle_sha256": request["bundle_sha256"],
            "response_sha256": response_sha256,
            "receipt_path": str(receipt_path.resolve()),
            "imported_at": receipt["imported_at"],
        }
        atomic_write_json(registry_path, registry)
        return receipt


class ImportedFileVisualReviewer:
    """Replay one validated file-review receipt against its exact blind bundle."""

    def __init__(self, receipt_path: Path) -> None:
        self.receipt_path = receipt_path.resolve()

    def provenance_config(self) -> dict[str, object]:
        return {
            "kind": "file_visual_review_receipt",
            "receipt_path": str(self.receipt_path),
            "protocol": FILE_REVIEW_PROTOCOL,
            "protocol_version": FILE_REVIEW_PROTOCOL_VERSION,
        }

    def review(self, bundle: dict[str, Any]) -> VisualReviewerResult:
        try:
            receipt = _load_object(self.receipt_path, label="accepted file-review receipt")
            expected = portable_review_request(bundle)
            expected_keys = {
                "receipt_schema", "protocol", "protocol_version", "status", "request_id", "bundle_sha256", "structure_id",
                "prompt_version", "image_hashes", "reviewer_id", "reviewed_at", "imported_at", "response_sha256", "review",
            }
            _require_exact_keys(receipt, expected_keys, code="RECEIPT_SCHEMA_INVALID", label="Accepted file-review receipt")
            if receipt.get("receipt_schema") != RECEIPT_SCHEMA or receipt.get("protocol") != FILE_REVIEW_PROTOCOL or receipt.get("protocol_version") != FILE_REVIEW_PROTOCOL_VERSION or receipt.get("status") != "ACCEPTED":
                raise FileReviewProtocolError("RECEIPT_PROTOCOL_INVALID", "Accepted file-review receipt is not valid for this protocol.")
            for field in ("request_id", "bundle_sha256", "structure_id", "prompt_version", "image_hashes"):
                if receipt.get(field) != expected.get(field):
                    raise FileReviewProtocolError("RECEIPT_BINDING_MISMATCH", f"Accepted receipt {field} does not bind to the current blind bundle.")
            review = _validate_review(receipt.get("review"), prompt_version=str(expected["prompt_version"]))
            return VisualReviewerResult("SUCCESS", review, None, None)
        except FileReviewProtocolError as exc:
            return VisualReviewerResult("INVALID", None, exc.code, str(exc))
        except Exception as exc:
            return VisualReviewerResult("INVALID", None, "RECEIPT_INVALID", f"{type(exc).__name__}: {exc}")
