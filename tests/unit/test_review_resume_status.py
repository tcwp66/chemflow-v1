from __future__ import annotations

import json

from chem_workflow.modules.formal_resume import ReviewChannel, ReviewResumeStatus


def _request(root, request_id: str) -> None:
    package = root / request_id
    package.mkdir(parents=True)
    (package / "visual_review_request.json").write_text(json.dumps({"request_id": request_id, "bundle_sha256": f"bundle-{request_id}"}), encoding="utf-8")


def test_resume_status_requires_one_valid_receipt_per_exported_request(tmp_path) -> None:
    root = tmp_path / "visual"
    _request(root, "vfr-a")
    _request(root, "vfr-b")
    receipt = tmp_path / "receipt-a.json"
    receipt.write_text(json.dumps({"status": "ACCEPTED", "request_id": "vfr-a", "bundle_sha256": "bundle-vfr-a"}), encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"imports": {"vfr-a": {"receipt_path": str(receipt), "bundle_sha256": "bundle-vfr-a"}}}), encoding="utf-8")
    report = ReviewResumeStatus().build(
        channels=(ReviewChannel("visual", root, registry, "visual_review_request.json"),),
        output_path=tmp_path / "report.json",
    )
    assert report["status"] == "PENDING_EXTERNAL_REVIEW"
    assert report["counts"] == {"expected": 2, "accepted": 1, "pending": 1, "rejected": 0}
    assert report["channels"][0]["pending_request_ids"] == ["vfr-b"]


def test_resume_status_ready_only_after_all_receipts_are_hash_bound(tmp_path) -> None:
    root = tmp_path / "visual"
    _request(root, "vfr-a")
    receipt = tmp_path / "receipt-a.json"
    receipt.write_text(json.dumps({"status": "ACCEPTED", "request_id": "vfr-a", "bundle_sha256": "bundle-vfr-a"}), encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"imports": {"vfr-a": {"receipt_path": str(receipt), "bundle_sha256": "bundle-vfr-a"}}}), encoding="utf-8")
    report = ReviewResumeStatus().build(
        channels=(ReviewChannel("visual", root, registry, "visual_review_request.json"),),
        output_path=tmp_path / "report.json",
    )
    assert report["status"] == "READY_FOR_FORMAL_DOWNSTREAM_RESUME"
    assert report["next_stage"] == "visual_structure_reviewer -> structure_identity -> stereo_evidence -> reaction_graph"
    assert report["release_to_graph"] is False
    assert report["release_to_csv"] is False
