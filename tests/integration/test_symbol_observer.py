from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from chem_workflow.modules.semantic_parser.symbol_definitions import SymbolDefinitionResolver, SymbolDefinitionSettings
from chem_workflow.modules.symbol_observer.observer import SymbolObservationSettings, SymbolVisualObserver
from chem_workflow.modules.symbol_observer.ocr_adapter import PersistentJsonlSymbolOcrAdapter, SymbolOcrResult
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class FixtureOcr:
    """Pinned OCR fixture: returns tokens/bboxes and never performs recognition."""

    def __init__(self, words: list[dict]) -> None:
        self.words = words

    def detect(self, request: dict[str, object]) -> SymbolOcrResult:
        del request
        return SymbolOcrResult(
            status="CANDIDATES_AVAILABLE",
            backend={"name": "fixture-ocr", "status": "CANDIDATES_AVAILABLE"},
            words=self.words,
            issues=[],
        )


def test_persistent_symbol_ocr_correlates_two_utf8_jsonl_requests() -> None:
    worker = (
        "import json,sys\n"
        "for line in sys.stdin.buffer:\n"
        "    payload=json.loads(line.decode('utf-8'))\n"
        "    if payload.get('command') == 'shutdown': break\n"
        "    print(json.dumps({'request_id': payload.get('request_id'), 'status': 'NO_TEXT', 'engine': 'fixture'}), flush=True)\n"
    )
    adapter = PersistentJsonlSymbolOcrAdapter((sys.executable, "-c", worker, "--serve"), timeout_seconds=2)
    try:
        first = adapter.detect({"request_id": "first"})
        second = adapter.detect({"request_id": "second"})
    finally:
        adapter.close()
    assert first.status == "NO_TEXT"
    assert second.status == "NO_TEXT"
    assert first.backend["worker_mode"] == "JSONL_PERSISTENT"


def _segment(
    tmp_path: Path,
    *,
    segment_id: str = "segment-1",
    figure_object_id: str = "object-1",
    bbox: list[float] | None = None,
    image: Image.Image | None = None,
    figure_id: str = "figure-1",
) -> dict:
    image = image or Image.new("RGB", (160, 100), "white")
    crop_path = tmp_path / f"{segment_id}_context.png"
    image.save(crop_path)
    metadata_path = tmp_path / f"{segment_id}_metadata.json"
    metadata_path.write_text(json.dumps({"context_crop_bounds": [0, 0, 160, 100]}), encoding="utf-8")
    return {
        "segment_id": segment_id,
        "figure_id": figure_id,
        "figure_object_id": figure_object_id,
        "page_number": 2,
        "bbox_figure": bbox or [10, 20, 120, 80],
        "context_crop_path": str(crop_path),
        "metadata_path": str(metadata_path),
        "context_regions": [],
    }


def _run(
    tmp_path: Path,
    default_config: dict,
    *,
    segments: list[dict],
    words: list[dict],
    evidence_images: bool = True,
    figures: list[dict] | None = None,
):
    source = tmp_path / "structure_segments.json"
    source.write_text(json.dumps({"document_id": "paper", "figures": figures or [], "segments": segments}), encoding="utf-8")
    return SymbolVisualObserver(
        SymbolObservationSettings(source, render_evidence_images=evidence_images),
        ocr_provider=FixtureOcr(words),
    ).run(
        context=RunContext("symbol-observer-fixture", tmp_path / "run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )


def test_open_connection_symbol_requires_a_unique_bond_endpoint(tmp_path, default_config) -> None:
    image = Image.new("RGB", (160, 100), "white")
    ImageDraw.Draw(image).line((20, 50, 100, 50), fill="black", width=3)
    result = _run(
        tmp_path,
        default_config,
        segments=[_segment(tmp_path, bbox=[10, 20, 120, 80], image=image)],
        words=[{"text": "R1", "bbox": [101, 42, 117, 58], "confidence": 0.98}],
    )
    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["observations"][0]
    assert row["normalized_symbol"] == "R1"
    assert row["geometry_status"] == "OPEN_CONNECTION_SYMBOL"
    assert row["is_connected_to_bond"] is True
    assert row["is_at_bond_endpoint"] is True
    assert row["has_open_valence_evidence"] is True
    assert row["nearest_structure_id"] == "object-1"
    assert Path(row["evidence_images"][1]).is_file()


@pytest.mark.parametrize(("symbol", "normalized"), [("Ar", "Ar"), ("R", "R"), ("R1", "R1"), ("R′", "R'")])
def test_markush_labels_are_not_expanded_even_when_endpoint_bound(tmp_path, default_config, symbol: str, normalized: str) -> None:
    image = Image.new("RGB", (160, 100), "white")
    ImageDraw.Draw(image).line((20, 50, 100, 50), fill="black", width=3)
    result = _run(
        tmp_path,
        default_config,
        segments=[_segment(tmp_path, bbox=[10, 20, 120, 80], image=image)],
        words=[{"text": symbol, "bbox": [101, 42, 117, 58], "confidence": 0.98}],
    )
    row = result.artifact["data"]["observations"][0]
    assert row["geometry_status"] == "OPEN_CONNECTION_SYMBOL"
    assert row["normalized_symbol"] == normalized
    assert "resolved_smiles" not in row
    assert "resolved_value" not in row


def test_asterisk_near_filled_wedge_is_stereo_marker_not_dummy_atom(tmp_path, default_config) -> None:
    image = Image.new("RGB", (160, 100), "white")
    draw = ImageDraw.Draw(image)
    draw.polygon([(68, 72), (86, 72), (76, 26)], fill="black")
    result = _run(
        tmp_path,
        default_config,
        segments=[_segment(tmp_path, bbox=[10, 10, 130, 90], image=image)],
        words=[{"text": "*", "bbox": [96, 35, 104, 45], "confidence": 0.97}],
    )
    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["observations"][0]
    assert row["geometry_status"] == "STEREOCENTER_MARKER"
    assert row["near_wedge_or_hash_bond"] is True
    assert row["near_stereocenter"] is True
    assert row["is_at_bond_endpoint"] is False
    assert row["has_open_valence_evidence"] is False


def test_asterisk_near_hashed_bond_is_stereo_marker_not_dummy_atom(tmp_path, default_config) -> None:
    image = Image.new("RGB", (160, 100), "white")
    draw = ImageDraw.Draw(image)
    for offset in range(0, 25, 5):
        draw.line((55 + offset, 26, 65 + offset, 72), fill="black", width=2)
    result = _run(
        tmp_path,
        default_config,
        segments=[_segment(tmp_path, bbox=[10, 10, 140, 90], image=image)],
        words=[{"text": "*", "bbox": [86, 45, 94, 55], "confidence": 0.97}],
    )
    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["observations"][0]
    assert row["geometry_status"] == "STEREOCENTER_MARKER"
    assert row["near_wedge_or_hash_bond"] is True
    assert row["is_at_bond_endpoint"] is False


@pytest.mark.parametrize("neighbor", ["95% yield", "Scheme 2 legend"])
def test_external_asterisk_near_yield_or_legend_is_annotation(tmp_path, default_config, neighbor: str) -> None:
    result = _run(
        tmp_path,
        default_config,
        segments=[_segment(tmp_path, bbox=[20, 20, 100, 80])],
        words=[
            {"text": "*", "bbox": [132, 40, 140, 48], "confidence": 0.99},
            {"text": neighbor, "bbox": [106, 38, 130, 52], "confidence": 0.99},
        ],
    )
    row = result.artifact["data"]["observations"][0]
    assert row["geometry_status"] == "ANNOTATION_SYMBOL"
    assert row["possible_annotation"] is True
    assert row["possible_footnote_marker"] is True
    assert row["has_open_valence_evidence"] is False


def test_symbol_between_two_structure_boxes_stays_geometry_required(tmp_path, default_config) -> None:
    image = Image.new("RGB", (160, 100), "white")
    result = _run(
        tmp_path,
        default_config,
        segments=[
            _segment(tmp_path, segment_id="left", figure_object_id="object-left", bbox=[10, 20, 70, 80], image=image),
            _segment(tmp_path, segment_id="right", figure_object_id="object-right", bbox=[98, 20, 158, 80], image=image),
        ],
        words=[{"text": "*", "bbox": [80, 40, 88, 48], "confidence": 0.99}],
    )
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert len(result.artifact["data"]["observations"]) == 1
    row = result.artifact["data"]["observations"][0]
    assert row["geometry_status"] == "GEOMETRY_REQUIRED"
    assert row["nearest_structure_id"] is None
    assert row["has_open_valence_evidence"] is False


def test_unconfigured_ocr_is_explicit_failure_not_a_fabricated_observation(tmp_path, default_config) -> None:
    segment = _segment(tmp_path)
    source = tmp_path / "structure_segments.json"
    source.write_text(json.dumps({"document_id": "paper", "segments": [segment]}), encoding="utf-8")
    result = SymbolVisualObserver(SymbolObservationSettings(source)).run(
        context=RunContext("symbol-observer-no-ocr", tmp_path / "run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["document_status"] == "OCR_UNAVAILABLE"
    assert result.artifact["data"]["observations"] == []
    assert result.artifact["issues"][0]["code"] == "SYMBOL_OCR_NOT_CONFIGURED"


def test_figure_asset_is_a_bounded_fallback_when_a_context_crop_is_unavailable(tmp_path, default_config) -> None:
    image = Image.new("RGB", (160, 100), "white")
    ImageDraw.Draw(image).line((20, 50, 100, 50), fill="black", width=3)
    figure_path = tmp_path / "figure.png"
    image.save(figure_path)
    segment = _segment(tmp_path, bbox=[10, 20, 120, 80], image=image)
    segment["context_crop_path"] = str(tmp_path / "missing-context.png")
    result = _run(
        tmp_path,
        default_config,
        segments=[segment],
        figures=[{"figure_id": "figure-1", "image_path": str(figure_path)}],
        words=[{"text": "R", "bbox": [101, 42, 117, 58], "confidence": 0.98}],
    )
    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["observations"][0]
    assert Path(row["source_image_path"]) == figure_path.resolve()
    assert row["geometry_status"] == "OPEN_CONNECTION_SYMBOL"


def test_visual_artifact_is_consumed_by_symbol_definition_resolver_without_smiles_rewrite(tmp_path, default_config) -> None:
    image = Image.new("RGB", (160, 100), "white")
    ImageDraw.Draw(image).line((20, 50, 100, 50), fill="black", width=3)
    segment = _segment(tmp_path, bbox=[10, 20, 120, 80], image=image)
    observer = _run(
        tmp_path,
        default_config,
        segments=[segment],
        words=[{"text": "Ar", "bbox": [101, 42, 117, 58], "confidence": 0.98}],
        evidence_images=False,
    )
    observation_path = tmp_path / "run" / "artifacts" / "symbol_observer" / "symbol_observations.json"
    semantic_path = tmp_path / "chemical_semantics.json"
    ocsr_path = tmp_path / "ocsr_candidates.json"
    segments_path = tmp_path / "structure_segments.json"
    semantic_path.write_text(json.dumps({"document_id": "paper", "symbol_definitions": []}), encoding="utf-8")
    ocsr_path.write_text(json.dumps({"document_id": "paper", "targets": [{"segment_id": "segment-1", "candidates": []}]}), encoding="utf-8")
    segments_path.write_text(json.dumps({"document_id": "paper", "segments": [segment]}), encoding="utf-8")
    resolved = SymbolDefinitionResolver(
        SymbolDefinitionSettings(semantic_path, segments_path, ocsr_path, observation_path)
    ).run(
        context=RunContext("symbol-observer-resolver", tmp_path / "resolver-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert observer.status is ModuleStatus.SUCCESS
    assert resolved.status is ModuleStatus.REVIEW_REQUIRED
    row = resolved.artifact["data"]["definitions"][0]
    assert row["symbol"] == "Ar"
    assert row["status"] == "DEFINITION_NOT_FOUND"
    assert row["resolved_smiles"] is None
