from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from chem_workflow.modules.figure_label_resolver import FigureLabelResolver, FigureLabelSettings
from chem_workflow.modules.scope_semantic_resolver import ScopeSemanticResolver, ScopeSemanticSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def _suffixes() -> list[str]:
    return [chr(ord("a") + index) for index in range(26)] + ["aa"]


class PersistentFixtureOcr:
    """A JSONL-worker-shaped fake: one call means one model load."""

    def __init__(self, labels: dict[str, tuple[str, list[float]]], *, timeout_structure: str | None = None) -> None:
        self.labels = labels
        self.timeout_structure = timeout_structure
        self.calls = 0
        self.completed: list[str] = []

    def detect_many(self, requests, *, on_result=None):
        self.calls += 1
        rows = []
        for index, request in enumerate(requests):
            structure_id = str(request["structure_id"])
            self.completed.append(structure_id)
            # FigureLabelResolver now asks the persistent worker for one
            # Figure-wide text-detection pass.  The fixture must model that
            # public interface rather than silently falling back to one OCR
            # call per structure.
            if structure_id == "__FIGURE_TEXT_DETECTION__":
                if self.timeout_structure is not None:
                    result = (
                        "OCR_TIMEOUT",
                        [],
                        {"name": "fixture-persistent-ocr", "status": "OCR_TIMEOUT", "runtime": {"model_load_count": 1}},
                        [{"code": "LABEL_OCR_TIMEOUT", "message": "fixture timeout", "severity": "WARNING", "details": {}}],
                    )
                else:
                    words = [
                        {"text": text, "bbox": bbox, "confidence": 0.98, "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT"}
                        for text, bbox in self.labels.values()
                    ]
                    result = (
                        "CANDIDATES_AVAILABLE",
                        words,
                        {"name": "fixture-persistent-ocr", "status": "CANDIDATES_AVAILABLE", "runtime": {"model_load_count": 1}},
                        [],
                    )
            elif request.get("preprocess_variant") == "STRUCTURE_ADJACENT_LABEL_ROI_RGB":
                # This batch fixture exercises global Scope matching.  It has
                # no labels hidden by the molecular mask, so directional crop
                # requests are a successful no-text second pass.
                result = (
                    "NO_TEXT",
                    [],
                    {"name": "fixture-persistent-ocr", "status": "NO_TEXT", "runtime": {"model_load_count": 1}},
                    [],
                )
            elif structure_id == self.timeout_structure:
                result = (
                    "OCR_TIMEOUT",
                    [],
                    {"name": "fixture-persistent-ocr", "status": "OCR_TIMEOUT", "runtime": {"model_load_count": 1}},
                    [{"code": "LABEL_OCR_TIMEOUT", "message": "fixture timeout", "severity": "WARNING", "details": {}}],
                )
            else:
                text, bbox = self.labels[structure_id]
                result = (
                    "CANDIDATES_AVAILABLE",
                    [{"text": text, "bbox": bbox, "confidence": 0.98, "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT"}],
                    {"name": "fixture-persistent-ocr", "status": "CANDIDATES_AVAILABLE", "runtime": {"model_load_count": 1}},
                    [],
                )
            rows.append(result)
            if on_result is not None:
                on_result(index, request, result)
        return rows


def _scope_fixture(tmp_path: Path) -> tuple[dict[str, tuple[str, list[float]]], tuple[Path, Path, Path, Path]]:
    image = tmp_path / "scope.png"
    Image.new("RGB", (640, 650), "white").save(image)
    digest = __import__("hashlib").sha256(image.read_bytes()).hexdigest()
    segments = [
        {"segment_id": "template-1", "figure_id": "scheme-1", "figure_object_id": "obj-1", "bbox_figure": [40, 20, 180, 70]},
        {"segment_id": "template-2", "figure_id": "scheme-1", "figure_object_id": "obj-2", "bbox_figure": [390, 20, 530, 70]},
    ]
    labels: dict[str, tuple[str, list[float]]] = {
        "template-1": ("1", [104, 77, 113, 91]),
        "template-2": ("2", [454, 77, 463, 91]),
    }
    for index, suffix in enumerate(_suffixes()):
        row, column = divmod(index, 3)
        x0, y0 = 35 + column * 205, 120 + row * 52
        segment_id = f"product-{suffix}"
        segments.append({"segment_id": segment_id, "figure_id": "scheme-1", "figure_object_id": None, "bbox_figure": [x0, y0, x0 + 130, y0 + 30]})
        # The two deliberately ambiguous OCR strings may only become labels
        # through neighbouring sequence evidence (2k/2m and 2n/2p).
        raw = "21" if suffix == "l" else "20" if suffix == "o" else f"2{suffix}"
        labels[segment_id] = (raw, [x0 + 48, y0 + 37, x0 + 75, y0 + 52])
    layout = {"document_id": "paper", "source_file": "missing.pdf", "source_sha256": "source", "pages": []}
    topology = {
        "document_id": "paper",
        "figures": [{"figure_id": "scheme-1", "page_number": 1, "page_bbox": [0, 0, 640, 650], "image_path": str(image), "image_sha256": digest, "image_width": 640, "image_height": 650, "caption_text": ["Scheme 1. Substrate scope of ketones 1a. Conditions are retained as caption evidence."], "evidence_refs": ["caption-s1"]}],
        "structure_objects": [{"structure_object_id": "obj-1", "figure_id": "scheme-1", "bbox": [40, 20, 180, 70]}, {"structure_object_id": "obj-2", "figure_id": "scheme-1", "bbox": [390, 20, 530, 70]}],
        "arrow_objects": [{"arrow_id": "arrow-1", "figure_id": "scheme-1", "bbox": [190, 35, 360, 45], "direction": "LEFT_TO_RIGHT", "status": "ARROW_DETECTED"}],
        "figure_reactions": [{"reaction_id": "top-1", "figure_id": "scheme-1", "reactant_object_ids": ["obj-1"], "product_object_ids": ["obj-2"], "arrow_ids": ["arrow-1"], "direction": "LEFT_TO_RIGHT", "evidence_refs": ["arrow-s1"]}],
    }
    semantics = {"document_id": "paper", "evidence_records": []}
    paths = (tmp_path / "layout.json", tmp_path / "topology.json", tmp_path / "segments.json", tmp_path / "semantics.json")
    for path, payload in zip(paths, (layout, topology, {"document_id": "paper", "segments": segments}, semantics), strict=True):
        path.write_text(json.dumps(payload), encoding="utf-8")
    return labels, paths


def test_scope_batch_uses_one_ocr_worker_and_blocks_unresolved_sequence_glyphs(tmp_path: Path, default_config) -> None:
    labels, (layout, topology, segments, semantics) = _scope_fixture(tmp_path)
    run_dir = tmp_path / "run"
    first_ocr = PersistentFixtureOcr(labels)
    first = FigureLabelResolver(FigureLabelSettings(layout, topology, segments, ocr_checkpoint_every=5), ocr_provider=first_ocr).run(
        context=RunContext("scope-batch", run_dir, default_config), dependencies={}, input_fingerprint="scope-fixture"
    )
    assert first.status is ModuleStatus.REVIEW_REQUIRED
    # One persistent OCR worker is reused for the global scan and the
    # conditional directional rescue batch.
    assert first_ocr.calls == 2
    assert first.artifact["metrics"]["ocr_worker_load_count"] == 1
    assert len(first.artifact["data"]["bindings"]) < 29
    resolved = {row["label_normalized"] for row in first.artifact["data"]["bindings"]}
    assert {"2l", "2o"}.isdisjoint(resolved)
    assert not any(row["status"] == "SEQUENCE_INFERRED_CANDIDATE" for row in first.artifact["data"]["bindings"])
    partial = run_dir / "artifacts" / "figure_label_resolver" / "figure_label_ocr.partial.json"
    assert json.loads(partial.read_text(encoding="utf-8"))["completed_roi_count"] > 1

    second_ocr = PersistentFixtureOcr(labels)
    resumed = FigureLabelResolver(FigureLabelSettings(layout, topology, segments, ocr_checkpoint_every=5), ocr_provider=second_ocr).run(
        context=RunContext("scope-batch", run_dir, default_config), dependencies={}, input_fingerprint="scope-fixture"
    )
    assert resumed.status is ModuleStatus.REVIEW_REQUIRED
    assert second_ocr.calls == 0

    labels_path = tmp_path / "figure_labels.envelope.json"
    labels_path.write_text(json.dumps(first.artifact), encoding="utf-8")
    scoped = ScopeSemanticResolver(ScopeSemanticSettings(layout, semantics, topology, labels_path)).run(
        context=RunContext("scope-semantics", tmp_path / "scope", default_config), dependencies={}, input_fingerprint="scope-fixture"
    )
    assert scoped.status is ModuleStatus.REVIEW_REQUIRED
    # The global matcher deliberately preserves an insufficient template
    # margin as review-required.  Scope must not manufacture a template
    # relation or series assignments from the visible sequence.
    assert scoped.artifact["data"]["template_relations"] == []
    assignments = scoped.artifact["data"]["instance_assignments"]
    assert assignments == []


def test_global_text_detection_timeout_blocks_the_figure_without_per_structure_fallback(tmp_path: Path, default_config) -> None:
    labels, (layout, topology, segments, _) = _scope_fixture(tmp_path)
    provider = PersistentFixtureOcr(labels, timeout_structure="GLOBAL_TEXT_DETECTION")
    result = FigureLabelResolver(FigureLabelSettings(layout, topology, segments), ocr_provider=provider).run(
        context=RunContext("scope-timeout", tmp_path / "timeout", default_config), dependencies={}, input_fingerprint="scope-fixture"
    )
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert provider.calls == 1
    assert result.artifact["data"]["labels"] == []
    assert any(row.get("segment_id") == "__FIGURE_TEXT_DETECTION__" and row["reason"] == "OCR_TIMEOUT" for row in result.artifact["data"]["unresolved_objects"])
    assert provider.completed == ["__FIGURE_TEXT_DETECTION__"]
