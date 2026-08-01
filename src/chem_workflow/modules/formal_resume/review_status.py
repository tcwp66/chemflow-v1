"""Fail-closed readiness report for imported external review receipts.

This is deliberately an orchestration report, not a chemistry module.  It
never invokes a reviewer, changes a release flag, runs Graph, or writes CSV.
Its only job is to give a monitor a deterministic answer about whether every
exported request now has one immutable accepted import receipt.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, load_json, sha256_file


@dataclass(frozen=True)
class ReviewChannel:
    name: str
    package_root: Path
    registry_path: Path | None
    request_filename: str


def _request_rows(channel: ReviewChannel) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    root = channel.package_root.resolve()
    if not root.is_dir():
        raise ValueError(f"{channel.name} package root does not exist: {root}")
    rows: dict[str, dict[str, Any]] = {}
    rejected: list[dict[str, str]] = []
    for path in sorted(root.rglob(channel.request_filename)):
        try:
            value = load_json(path)
        except Exception:
            rejected.append({"request_path": str(path), "reason": "REQUEST_JSON_INVALID"})
            continue
        request_id = value.get("request_id") if isinstance(value, dict) else None
        if not isinstance(request_id, str) or not request_id:
            rejected.append({"request_path": str(path), "reason": "REQUEST_ID_MISSING"})
            continue
        if request_id in rows:
            rejected.append({"request_path": str(path), "reason": "DUPLICATE_REQUEST_ID"})
            continue
        rows[request_id] = {
            "request_path": str(path.resolve()),
            "request_sha256": sha256_file(path),
            "bundle_sha256": value.get("bundle_sha256") if isinstance(value.get("bundle_sha256"), str) else None,
        }
    return rows, rejected


def _registry_imports(path: Path | None) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]], str | None]:
    if path is None:
        return {}, [], None
    path = path.resolve()
    if not path.is_file():
        return {}, [], str(path)
    value = load_json(path)
    imports = value.get("imports") if isinstance(value, dict) else None
    if not isinstance(imports, dict):
        return {}, [{"registry_path": str(path), "reason": "IMPORT_REGISTRY_INVALID"}], str(path)
    return {str(key): item for key, item in imports.items() if isinstance(key, str) and isinstance(item, dict)}, [], str(path)


def _channel_status(channel: ReviewChannel) -> dict[str, Any]:
    expected, rejected = _request_rows(channel)
    imports, registry_rejected, registry_path = _registry_imports(channel.registry_path)
    rejected.extend(registry_rejected)
    accepted: list[str] = []
    pending: list[str] = []
    for request_id, request in expected.items():
        imported = imports.get(request_id)
        receipt_path = imported.get("receipt_path") if isinstance(imported, dict) else None
        if not isinstance(receipt_path, str) or not Path(receipt_path).is_file():
            pending.append(request_id)
            continue
        try:
            receipt = load_json(Path(receipt_path))
        except Exception:
            rejected.append({"request_id": request_id, "reason": "RECEIPT_JSON_INVALID"})
            continue
        if not isinstance(receipt, dict) or receipt.get("status") != "ACCEPTED" or receipt.get("request_id") != request_id:
            rejected.append({"request_id": request_id, "reason": "RECEIPT_BINDING_INVALID"})
            continue
        bundle_sha256 = request.get("bundle_sha256")
        if isinstance(bundle_sha256, str) and (
            receipt.get("bundle_sha256") != bundle_sha256
            or imported.get("bundle_sha256") != bundle_sha256
        ):
            rejected.append({"request_id": request_id, "reason": "RECEIPT_BUNDLE_HASH_MISMATCH"})
            continue
        accepted.append(request_id)
    for request_id in sorted(set(imports) - set(expected)):
        rejected.append({"request_id": request_id, "reason": "IMPORT_NOT_IN_CURRENT_REQUEST_SET"})
    return {
        "channel": channel.name,
        "package_root": str(channel.package_root.resolve()),
        "registry_path": registry_path,
        "expected_request_ids": sorted(expected),
        "accepted_request_ids": sorted(accepted),
        "pending_request_ids": sorted(pending),
        "rejected": rejected,
    }


class ReviewResumeStatus:
    version = "review-resume-status-1.0.0"

    def build(self, *, channels: tuple[ReviewChannel, ...], output_path: Path) -> dict[str, Any]:
        if not channels:
            raise ValueError("At least one review channel is required.")
        rows = [_channel_status(channel) for channel in channels]
        rejected_count = sum(len(row["rejected"]) for row in rows)
        pending_count = sum(len(row["pending_request_ids"]) for row in rows)
        expected_count = sum(len(row["expected_request_ids"]) for row in rows)
        accepted_count = sum(len(row["accepted_request_ids"]) for row in rows)
        status = (
            "REVIEW_IMPORT_CONFLICT"
            if rejected_count
            else "READY_FOR_FORMAL_DOWNSTREAM_RESUME"
            if expected_count and pending_count == 0
            else "PENDING_EXTERNAL_REVIEW"
        )
        report = {
            "report_schema": "chem_workflow.review_resume_status",
            "report_version": self.version,
            "status": status,
            "channels": rows,
            "counts": {"expected": expected_count, "accepted": accepted_count, "pending": pending_count, "rejected": rejected_count},
            "next_stage": "visual_structure_reviewer -> structure_identity -> stereo_evidence -> reaction_graph" if status == "READY_FOR_FORMAL_DOWNSTREAM_RESUME" else None,
            "release_to_graph": False,
            "release_to_csv": False,
        }
        atomic_write_json(output_path.resolve(), report)
        return report
