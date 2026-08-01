"""Validate and bundle current, source-bound Codex recovery receipts."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value


_RESPONSE_CONTRACT = "chem_workflow.ai_source_evidence_recovery_response/v1"
_STATUSES = {"FOUND", "SOURCE_CONFLICT", "NOT_FOUND", "SOURCE_UNREADABLE"}
_RECEIPT_KEYS = {
    "response_contract", "structure_id", "request_sha256", "results",
    "review_isolation", "contains_candidate_smiles", "release_authority",
}
_RESULT_KEYS = {"status", "facts", "evidence"}
_EVIDENCE_KEYS = {"source_path", "source_sha256", "page", "bbox", "excerpt"}
_FORBIDDEN_KEY_PARTS = (
    "smiles", "candidate", "molscribe", "ocsr", "model", "ranking",
    "confidence", "prior_review", "release", "repair", "generator",
)


def _load_requests(path: Path) -> tuple[str, dict[str, dict[str, Any]]]:
    if path.is_dir():
        rows = [load_json(item) for item in sorted(path.glob("*.json"))]
        document_ids = {row.get("document_id") for row in rows if isinstance(row, dict)}
    else:
        payload = load_json(path)
        if not isinstance(payload, dict):
            raise ValueError(f"Recovery requests must be a JSON object: {path}")
        data = payload.get("data", payload)
        rows = data.get("requests") if isinstance(data, dict) else None
        document_ids = {data.get("document_id")} if isinstance(data, dict) else set()
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"Recovery request input has no request list: {path}")
    if len(document_ids) != 1 or not isinstance(next(iter(document_ids)), str):
        raise ValueError("Recovery requests must share exactly one document_id.")
    requests: dict[str, dict[str, Any]] = {}
    for row in rows:
        structure_id = row.get("structure_id")
        if not isinstance(structure_id, str) or not structure_id:
            raise ValueError("Recovery request has no structure_id.")
        if structure_id in requests:
            raise ValueError(f"Duplicate recovery request structure_id: {structure_id}")
        _validate_request(row)
        requests[structure_id] = row
    return str(next(iter(document_ids))), requests


def bundle_source_evidence_recovery_receipts(
    *,
    requests_path: Path,
    receipt_dir: Path,
    output_path: Path,
) -> dict[str, Any]:
    requests_path = requests_path.resolve()
    receipt_dir = receipt_dir.resolve()
    output_path = output_path.resolve()
    if not requests_path.exists():
        raise ValueError(f"Recovery request input does not exist: {requests_path}")
    if not receipt_dir.is_dir():
        raise ValueError(f"Recovery receipt directory does not exist: {receipt_dir}")
    document_id, requests = _load_requests(requests_path)
    receipts: dict[str, dict[str, Any]] = {}
    for path in sorted(receipt_dir.glob("*.json")):
        payload = load_json(path)
        rows = payload.get("receipts") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError(f"Recovery receipt file must contain exactly one receipt: {path}")
        receipt = rows[0]
        structure_id = receipt.get("structure_id")
        if not isinstance(structure_id, str) or structure_id not in requests:
            raise ValueError(f"Recovery receipt is not bound to a current request: {path}")
        if structure_id in receipts:
            raise ValueError(f"Duplicate recovery receipt structure_id: {structure_id}")
        _validate_receipt(receipt, requests[structure_id], path)
        receipts[structure_id] = receipt

    records: list[dict[str, Any]] = []
    for structure_id in sorted(receipts):
        receipt = receipts[structure_id]
        request = requests[structure_id]
        statuses = {result["status"] for result in receipt["results"].values()}
        if "SOURCE_CONFLICT" in statuses:
            recovery_status = "CONFLICT"
        elif statuses == {"FOUND"}:
            recovery_status = "COMPLETE"
        elif "FOUND" in statuses:
            recovery_status = "PARTIAL"
        elif statuses == {"SOURCE_UNREADABLE"}:
            recovery_status = "SOURCE_UNREADABLE"
        else:
            recovery_status = "NOT_FOUND"
        evidence_refs = [
            f"{entry['source_path']}#page={entry['page'] if entry['page'] is not None else 'NA'}"
            for result in receipt["results"].values()
            for entry in result["evidence"]
        ]
        records.append({
            "structure_id": structure_id,
            "segment_id": request["segment_id"],
            "request_sha256": sha256_value(request),
            "receipt_sha256": sha256_value(receipt),
            "recovery_status": recovery_status,
            "request": request,
            "results": receipt["results"],
            "evidence_refs": list(dict.fromkeys(evidence_refs)),
            "release_authority": "NONE",
        })
    bundled = {
        "contract": "chem_workflow.source_evidence_recovery/v1",
        "document_id": document_id,
        "recovery_version": "source-evidence-recovery-importer-1.0.0",
        "records": records,
        "release_authority": "NONE",
    }
    validate_source_evidence_recovery_bundle(bundled)
    atomic_write_json(output_path, bundled)
    return {
        "request_count": len(requests),
        "receipt_count": len(receipts),
        "missing_receipt_count": len(set(requests) - set(receipts)),
        "output_path": str(output_path),
        "output_sha256": sha256_value(bundled),
    }


def validate_source_evidence_recovery_bundle(bundle: Any) -> None:
    """Reject forged, stale, unbound, or release-claiming recovery bundles."""
    if not isinstance(bundle, dict) or set(bundle) != {
        "contract", "document_id", "recovery_version", "records", "release_authority",
    }:
        raise ValueError("Source-evidence recovery bundle fields violate the frozen contract.")
    if bundle.get("contract") != "chem_workflow.source_evidence_recovery/v1":
        raise ValueError("Source-evidence recovery bundle contract mismatch.")
    if bundle.get("release_authority") != "NONE":
        raise ValueError("Source-evidence recovery bundle claims release authority.")
    records = bundle.get("records")
    if not isinstance(records, list):
        raise ValueError("Source-evidence recovery bundle records are invalid.")
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or set(record) != {
            "structure_id", "segment_id", "request_sha256", "receipt_sha256",
            "recovery_status", "request", "results", "evidence_refs",
            "release_authority",
        }:
            raise ValueError("Source-evidence recovery record is malformed.")
        structure_id = record.get("structure_id")
        if not isinstance(structure_id, str) or not structure_id or structure_id in seen:
            raise ValueError("Source-evidence recovery structure_id is missing or duplicated.")
        seen.add(structure_id)
        request = record.get("request")
        _validate_request(request)
        if request.get("document_id") != bundle.get("document_id"):
            raise ValueError("Source-evidence recovery request document_id mismatch.")
        if request.get("structure_id") != structure_id or request.get("segment_id") != record.get("segment_id"):
            raise ValueError("Source-evidence recovery request identity mismatch.")
        if record.get("request_sha256") != sha256_value(request):
            raise ValueError("Source-evidence recovery request hash mismatch.")
        if (
            not isinstance(record.get("receipt_sha256"), str)
            or len(record["receipt_sha256"]) != 64
        ):
            raise ValueError("Source-evidence recovery receipt hash is invalid.")
        if record.get("release_authority") != "NONE":
            raise ValueError("Source-evidence recovery record claims release authority.")
        results = record.get("results")
        if not isinstance(results, dict) or set(results) != set(request["missing_evidence_categories"]):
            raise ValueError("Source-evidence recovery result categories are stale or incomplete.")


def _validate_request(request: dict[str, Any]) -> None:
    expected = {
        "request_contract", "document_id", "structure_id", "segment_id",
        "missing_evidence_categories", "source_files",
        "required_response_contract", "source_only_rules", "release_authority",
    }
    if set(request) != expected:
        raise ValueError("Recovery request fields violate the source-only contract.")
    if request.get("request_contract") != "chem_workflow.ai_source_evidence_recovery_request/v1":
        raise ValueError("Recovery request contract mismatch.")
    if request.get("release_authority") != "NONE":
        raise ValueError("Recovery request claims release authority.")
    for source in request.get("source_files", []):
        if not isinstance(source, dict) or set(source) != {"role", "path", "sha256"}:
            raise ValueError("Recovery request source binding is malformed.")
        path = Path(str(source.get("path"))).resolve()
        if not path.is_file() or source.get("sha256") != sha256_file(path):
            raise ValueError(f"Recovery request source hash mismatch: {path}")
    if _contains_forbidden(request, ignore_contract_fields=True):
        raise ValueError("Recovery request contains candidate, model, review, repair, or release content.")


def _validate_receipt(receipt: dict[str, Any], request: dict[str, Any], path: Path) -> None:
    if set(receipt) != _RECEIPT_KEYS:
        raise ValueError(f"Recovery receipt fields violate the frozen contract: {path}")
    if receipt.get("response_contract") != _RESPONSE_CONTRACT:
        raise ValueError(f"Recovery response contract mismatch: {path}")
    if receipt.get("structure_id") != request.get("structure_id"):
        raise ValueError(f"Recovery structure_id mismatch: {path}")
    if receipt.get("request_sha256") != sha256_value(request):
        raise ValueError(f"Recovery request hash mismatch: {path}")
    if receipt.get("review_isolation") != "SOURCE_ONLY_NO_CANDIDATE":
        raise ValueError(f"Recovery isolation declaration is invalid: {path}")
    if receipt.get("contains_candidate_smiles") is not False:
        raise ValueError(f"Recovery receipt contains or claims candidate SMILES: {path}")
    if receipt.get("release_authority") != "NONE":
        raise ValueError(f"Recovery receipt claims release authority: {path}")
    results = receipt.get("results")
    required = request.get("missing_evidence_categories")
    if not isinstance(results, dict) or not isinstance(required, list) or set(results) != set(required):
        raise ValueError(f"Recovery result categories do not match the request: {path}")
    allowed_sources = {
        (source["path"], source["sha256"])
        for source in request["source_files"]
    }
    for category, result in results.items():
        if not isinstance(result, dict) or set(result) != _RESULT_KEYS:
            raise ValueError(f"Recovery result is malformed for {category}: {path}")
        status = result.get("status")
        facts = result.get("facts")
        evidence = result.get("evidence")
        if status not in _STATUSES or not isinstance(facts, dict) or not isinstance(evidence, list):
            raise ValueError(f"Recovery result values are invalid for {category}: {path}")
        if status in {"FOUND", "SOURCE_CONFLICT"} and (not facts or not evidence):
            raise ValueError(f"Recovered or conflicting evidence must include facts and source locations: {path}")
        if status in {"NOT_FOUND", "SOURCE_UNREADABLE"} and facts:
            raise ValueError(f"Unresolved recovery result must not invent facts: {path}")
        if _contains_forbidden(facts):
            raise ValueError(f"Recovery facts contain candidate or release content for {category}: {path}")
        for entry in evidence:
            if not isinstance(entry, dict) or set(entry) != _EVIDENCE_KEYS:
                raise ValueError(f"Recovery evidence entry is malformed for {category}: {path}")
            if (entry.get("source_path"), entry.get("source_sha256")) not in allowed_sources:
                raise ValueError(f"Recovery evidence is not bound to a requested source: {path}")
            source_path = Path(str(entry["source_path"])).resolve()
            if not source_path.is_file() or sha256_file(source_path) != entry["source_sha256"]:
                raise ValueError(f"Recovery evidence source hash mismatch: {path}")
            page = entry.get("page")
            bbox = entry.get("bbox")
            excerpt = entry.get("excerpt")
            if page is not None and (not isinstance(page, int) or page < 1):
                raise ValueError(f"Recovery evidence page is invalid: {path}")
            if bbox is not None and (
                not isinstance(bbox, list) or len(bbox) != 4
                or not all(isinstance(value, (int, float)) for value in bbox)
            ):
                raise ValueError(f"Recovery evidence bbox is invalid: {path}")
            if not isinstance(excerpt, str):
                raise ValueError(f"Recovery evidence excerpt is invalid: {path}")


def _contains_forbidden(value: Any, *, ignore_contract_fields: bool = False) -> bool:
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = str(key).casefold()
            if ignore_contract_fields and normalized in {
                "required_response_contract", "source_only_rules", "release_authority",
            }:
                continue
            if any(part in normalized for part in _FORBIDDEN_KEY_PARTS):
                return True
            if _contains_forbidden(nested):
                return True
        return False
    if isinstance(value, list):
        return any(_contains_forbidden(item) for item in value)
    return False
