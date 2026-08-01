from __future__ import annotations

import json
from pathlib import Path

from chem_workflow.modules.codex_direct_delivery import direct_ocsr
from chem_workflow.modules.ocsr.adapters import OcsrModelResult
from chem_workflow.modules.ocsr.input_quality import OcsrInputPolicy

from test_adaptive_ocsr_input import _vector_pdf_and_segment


class _ControlledWorker:
    calls: list[Path] = []

    def __init__(self, **_kwargs: object) -> None:
        self.calls = []
        type(self).calls = self.calls

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None

    def run(self, image_path: Path, _variant: str, _context: dict[str, object]) -> OcsrModelResult:
        self.calls.append(image_path)
        return OcsrModelResult("SUCCESS", "CCO", 0.9, 0.01, None, None, "controlled")

    def provenance_config(self) -> dict[str, object]:
        return {"worker_mode": "JSONL_PERSISTENT", "checkpoint_hash": "controlled"}


def _policy_file(path: Path) -> Path:
    path.write_text(
        "codex_direct_delivery_global_authorization:\n"
        "  authorized_by_user: true\n"
        "  delivery_mode: CODEX_DIRECT_DELIVERY\n"
        "  scope: ALL_DOCUMENTS\n"
        "  override_id: test\n",
        encoding="utf-8",
    )
    return path


def test_direct_ocsr_rerenders_low_resolution_crop_before_molscribe(tmp_path: Path, monkeypatch) -> None:
    pdf, figure, segment, low_crop = _vector_pdf_and_segment(tmp_path)
    segments = tmp_path / "segments.json"
    segments.write_text(json.dumps({"document_id": "paper", "figures": [figure], "segments": [segment]}), encoding="utf-8")
    checkpoint = tmp_path / "model.pth"
    checkpoint.write_bytes(b"model")
    monkeypatch.setattr(direct_ocsr, "PersistentMolScribeWorkerAdapter", _ControlledWorker)

    result = direct_ocsr.collect_raw_molscribe_candidates(
        document_id="paper",
        source_pdf=pdf,
        release_policy=_policy_file(tmp_path / "policy.yaml"),
        structure_segments=segments,
        figure_ids={"figure-1"},
        segment_ids={"figure-1:segment:001"},
        worker_command=("controlled",),
        checkpoint=checkpoint,
        output_dir=tmp_path / "output",
        inference_timeout_seconds=10,
        startup_timeout_seconds=10,
        input_policy=OcsrInputPolicy(target_long_edge_px=1600),
    )

    rows = [json.loads(line) for line in Path(result["candidates_path"]).read_text(encoding="utf-8").splitlines()]
    assert result["adaptive_rerender_count"] == 1
    assert result["input_blocked_count"] == 0
    manifest = json.loads(Path(result["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["completion_status"] == "RAW_CANDIDATES_REVIEW_REQUIRED"
    assert manifest["is_complete"] is False
    assert manifest["next_required_stage"] == "CODEX_CHEMICAL_REVIEW_AND_DIRECT_DELIVERY"
    assert manifest["review_coverage"] == {
        "status": "NOT_STARTED", "reviewed_structure_count": 0, "total_structure_count": 1,
    }
    assert rows[0]["crop_kind"] == "adaptive_pdf_render"
    assert rows[0]["source_crop_path"] != str(low_crop)
    assert rows[0]["input_plan"]["status"] == "OCSR_INPUT_READY"
    assert _ControlledWorker.calls == [Path(rows[0]["source_crop_path"])]


def test_direct_ocsr_records_blocked_input_without_invoking_molscribe(tmp_path: Path, monkeypatch) -> None:
    pdf, figure, segment, _low_crop = _vector_pdf_and_segment(tmp_path)
    segment["expanded_mask_path"] = str(tmp_path / "missing-mask.png")
    segments = tmp_path / "segments.json"
    segments.write_text(json.dumps({"document_id": "paper", "figures": [figure], "segments": [segment]}), encoding="utf-8")
    checkpoint = tmp_path / "model.pth"
    checkpoint.write_bytes(b"model")
    monkeypatch.setattr(direct_ocsr, "PersistentMolScribeWorkerAdapter", _ControlledWorker)

    result = direct_ocsr.collect_raw_molscribe_candidates(
        document_id="paper",
        source_pdf=pdf,
        release_policy=_policy_file(tmp_path / "policy.yaml"),
        structure_segments=segments,
        figure_ids={"figure-1"},
        segment_ids={"figure-1:segment:001"},
        worker_command=("controlled",),
        checkpoint=checkpoint,
        output_dir=tmp_path / "output",
        inference_timeout_seconds=10,
        startup_timeout_seconds=10,
    )

    row = json.loads(Path(result["candidates_path"]).read_text(encoding="utf-8").strip())
    assert result["input_blocked_count"] == 1
    assert result["success_count"] == 0
    assert row["status"] == "INPUT_BLOCKED"
    assert row["molscribe_raw_candidate"] is None
    assert _ControlledWorker.calls == []
