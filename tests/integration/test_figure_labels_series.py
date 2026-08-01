from __future__ import annotations

import json
from pathlib import Path

from PIL import Image

from chem_workflow.modules.figure_label_resolver import FigureLabelResolver, FigureLabelSettings
from chem_workflow.modules.scope_semantic_resolver import ScopeSemanticResolver, ScopeSemanticSettings
from chem_workflow.modules.series_reaction_resolver import SeriesReactionResolver, SeriesReactionSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class FixtureLabelOcr:
    def __init__(self, labels: dict[str, tuple[str, list[float]]]) -> None:
        self.labels = labels
        self.requests: list[dict[str, object]] = []

    def detect(self, request: dict[str, object]):
        self.requests.append(dict(request))
        structure_id = str(request["structure_id"])
        if structure_id == "__FIGURE_TEXT_DETECTION__":
            words = [
                {"text": text, "bbox": bbox, "confidence": 0.96, "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT"}
                for text, bbox in self.labels.values()
                if text
            ]
            return ("CANDIDATES_AVAILABLE" if words else "NO_TEXT", words, {"name": "fixture-ocr", "status": "CANDIDATES_AVAILABLE" if words else "NO_TEXT"}, [])
        if structure_id == "__GLOBAL_TEXT_LABEL_REFINEMENT__":
            text = str(request.get("observed_prefix") or "")
            words = [{"text": text, "bbox": [2, 2, max(3, 2 + len(text) * 8), 14], "confidence": 0.96, "coordinate_system": "CROP_IMAGE_PX_TOP_LEFT"}] if text else []
            return ("CANDIDATES_AVAILABLE" if words else "NO_TEXT", words, {"name": "fixture-ocr", "status": "CANDIDATES_AVAILABLE" if words else "NO_TEXT"}, [])
        text, bbox = self.labels.get(structure_id, ("", [1, 1, 2, 2]))
        words = [{"text": text, "bbox": bbox, "confidence": 0.96, "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT"}] if text else []
        return ("CANDIDATES_AVAILABLE" if words else "NO_TEXT", words, {"name": "fixture-ocr", "status": "CANDIDATES_AVAILABLE" if words else "NO_TEXT"}, [])


class DirectionalOnlyLabelOcr:
    """Fixture for labels recovered only from an unmasked adjacent crop."""

    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self.labels = {"s1": "1", "s2": "2", "s2a": "2a"}

    def detect(self, request: dict[str, object]):
        self.requests.append(dict(request))
        structure_id = str(request["structure_id"])
        if structure_id in self.labels and request.get("direction") == "BOTTOM":
            text = self.labels[structure_id]
            return (
                "CANDIDATES_AVAILABLE",
                [{"text": text, "bbox": [2, 28, 4 + len(text) * 8, 42], "confidence": 0.96, "coordinate_system": "CROP_IMAGE_PX_TOP_LEFT"}],
                {"name": "directional-fixture-ocr", "status": "CANDIDATES_AVAILABLE"},
                [],
            )
        return ("NO_TEXT", [], {"name": "directional-fixture-ocr", "status": "NO_TEXT"}, [])


class FixtureSeriesRdkit:
    def run(self, request: dict[str, object]) -> dict[str, object]:
        if request["operation"] == "derive_delta":
            return {"status": "DELTA_CONFIRMED", "reaction_delta": {"kind": "C_O_DOUBLE_TO_SINGLE", "inverse_kind": "C_O_SINGLE_TO_DOUBLE", "heavy_atom_count_preserved": True, "connectivity_preserved": True}}
        return {"status": "INVERSE_CONFIRMED", "reactant_smiles": "CC(=O)c1ccccc1", "heavy_atom_count_preserved": True, "connectivity_preserved": True, "sanitize_pass": True}


def _inputs(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    image_path = tmp_path / "scope.png"
    Image.new("RGB", (300, 220), "white").save(image_path)
    image_hash = __import__("hashlib").sha256(image_path.read_bytes()).hexdigest()
    segments = [
        {"segment_id": "s1", "figure_id": "f1", "figure_object_id": "o1", "bbox_figure": [10, 10, 80, 60]},
        {"segment_id": "s2", "figure_id": "f1", "figure_object_id": "o2", "bbox_figure": [200, 10, 280, 60]},
        {"segment_id": "s2a", "figure_id": "f1", "figure_object_id": None, "bbox_figure": [10, 100, 90, 150]},
    ]
    layout = {"document_id": "paper", "source_file": "missing.pdf", "source_sha256": "source", "pages": []}
    topology = {
        "document_id": "paper",
        "figures": [{"figure_id": "f1", "page_number": 1, "page_bbox": [0, 0, 300, 220], "image_path": str(image_path), "image_sha256": image_hash, "image_width": 300, "image_height": 220, "caption_text": ["Scheme 1. Substrate scope of ketones 1. Conditions: 1 a (0.15 mmol)."], "evidence_refs": ["caption"]}],
        "structure_objects": [{"structure_object_id": "o1", "figure_id": "f1", "bbox": [10, 10, 80, 60]}, {"structure_object_id": "o2", "figure_id": "f1", "bbox": [200, 10, 280, 60]}],
        "arrow_objects": [{"arrow_id": "arrow-1", "figure_id": "f1", "bbox": [100, 20, 190, 30], "direction": "LEFT_TO_RIGHT", "status": "ARROW_DETECTED"}],
        "figure_reactions": [{"reaction_id": "top-1", "figure_id": "f1", "reactant_object_ids": ["o1"], "product_object_ids": ["o2"], "arrow_ids": ["arrow-1"], "direction": "LEFT_TO_RIGHT", "evidence_refs": ["arrow"]}],
    }
    paths = (tmp_path / "layout.json", tmp_path / "topology.json", tmp_path / "segments.json", tmp_path / "semantics.json")
    for path, value in zip(paths, (layout, topology, {"document_id": "paper", "segments": segments}, {"document_id": "paper", "reaction_events": []}), strict=True):
        path.write_text(json.dumps(value), encoding="utf-8")
    return paths


def test_figure_label_resolver_keeps_glyph_ambiguity_until_sequence_evidence(tmp_path, default_config) -> None:
    layout_path, topology_path, segments_path, _ = _inputs(tmp_path)
    provider = FixtureLabelOcr({"s1": ("1", [40, 65, 48, 76]), "s2": ("2", [230, 65, 238, 76]), "s2a": ("2a", [15, 155, 30, 170]), "result": ("95% yield", [55, 155, 120, 170])})
    result = FigureLabelResolver(
        FigureLabelSettings(layout_path, topology_path, segments_path),
        ocr_provider=provider,
    ).run(context=RunContext("labels", tmp_path / "labels-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert result.status is ModuleStatus.SUCCESS
    assert len(provider.requests) == 1
    assert provider.requests[0]["structure_id"] == "__FIGURE_TEXT_DETECTION__"
    assert provider.requests[0]["preprocess_variant"] == "GLOBAL_MASKED_RGB"
    bindings = {row["label_normalized"]: row for row in result.artifact["data"]["bindings"]}
    assert bindings["2a"]["segment_id"] == "s2a"
    assert bindings["1"]["figure_object_id"] == "o1"
    assert any(row["label_type"] == "RESULT_TEXT" for row in result.artifact["data"]["labels"])


def test_global_composite_result_box_requires_a_detected_token_confirmation(tmp_path, default_config) -> None:
    layout_path, topology_path, segments_path, _ = _inputs(tmp_path)
    provider = FixtureLabelOcr({"line1": ("1 95% yield", [40, 65, 118, 76]), "line2": ("2 96% yield", [230, 65, 294, 76]), "line3": ("2a 97% yield", [15, 155, 96, 170])})
    result = FigureLabelResolver(
        FigureLabelSettings(layout_path, topology_path, segments_path),
        ocr_provider=provider,
    ).run(context=RunContext("labels", tmp_path / "labels-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert result.status is ModuleStatus.SUCCESS
    assert any(request["structure_id"] == "__GLOBAL_TEXT_LABEL_REFINEMENT__" for request in provider.requests)
    bindings = {row["label_normalized"]: row for row in result.artifact["data"]["bindings"]}
    assert {"1", "2", "2a"} <= set(bindings)


def test_structure_adjacent_ocr_recovers_a_label_masked_by_global_ocr(tmp_path, default_config) -> None:
    layout_path, topology_path, segments_path, _ = _inputs(tmp_path)
    provider = DirectionalOnlyLabelOcr()
    # Topology-derived object IDs use ``:`` in real runs.  Crop materialising
    # must preserve them in provenance but not use them as Windows path parts.
    segments = json.loads(segments_path.read_text(encoding="utf-8"))
    renamed = {"s1": "f1:mol:001", "s2": "f1:mol:002", "s2a": "f1:mol:003"}
    for segment in segments["segments"]:
        segment["segment_id"] = renamed[segment["segment_id"]]
    segments_path.write_text(json.dumps(segments), encoding="utf-8")
    provider.labels = {renamed["s1"]: "1", renamed["s2"]: "2", renamed["s2a"]: "2a"}
    result = FigureLabelResolver(
        FigureLabelSettings(layout_path, topology_path, segments_path),
        ocr_provider=provider,
    ).run(context=RunContext("directional-labels", tmp_path / "labels-run", default_config), dependencies={}, input_fingerprint="fixture")

    assert result.status is ModuleStatus.SUCCESS
    local_requests = [request for request in provider.requests if request.get("preprocess_variant") == "STRUCTURE_ADJACENT_LABEL_ROI_RGB"]
    assert {request["structure_id"] for request in local_requests} >= set(renamed.values())
    assert all(":" not in Path(str(request["image_path"])).parent.name for request in local_requests)
    bindings = {row["label_normalized"]: row for row in result.artifact["data"]["bindings"]}
    assert {"1", "2", "2a"} <= set(bindings)
    assert all(row["mapping_status"] == "MAPPING_CONFIRMED" for row in bindings.values())
    assert any(row["source"] == "LOCAL_LABEL_OCR" and row["normalized_text"] == "2a" for row in result.artifact["data"]["labels"])


def test_series_resolver_marks_template_pair_as_inferred_not_explicit(tmp_path, default_config) -> None:
    layout_path, topology_path, segments_path, semantics_path = _inputs(tmp_path)
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    topology["figures"][0]["caption_text"] = ["Scheme 1. Substrate scope of ketones 3. Conditions: 3 a (0.15 mmol)."]
    topology_path.write_text(json.dumps(topology), encoding="utf-8")
    labels_result = FigureLabelResolver(
        FigureLabelSettings(layout_path, topology_path, segments_path),
        ocr_provider=FixtureLabelOcr({"s1": ("3", [40, 65, 48, 76]), "s2": ("4", [230, 65, 238, 76]), "s2a": ("4a", [15, 155, 30, 170])}),
    ).run(context=RunContext("labels", tmp_path / "labels-run", default_config), dependencies={}, input_fingerprint="fixture")
    labels_path = Path(labels_result.artifact["data"]["source_layout_path"]).parent / "labels.json"
    labels_path.write_text(json.dumps(labels_result.artifact), encoding="utf-8")
    scope_result = ScopeSemanticResolver(
        ScopeSemanticSettings(layout_path, semantics_path, topology_path, labels_path),
    ).run(context=RunContext("scope", tmp_path / "scope-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert scope_result.status is ModuleStatus.SUCCESS
    assert scope_result.artifact["data"]["topology_fusion"]["status"] == "TOPOLOGY_CONFIRMED"
    scope_assignment = scope_result.artifact["data"]["instance_assignments"][0]
    assert scope_assignment["role"] == "PRODUCT_INSTANCE"
    assert scope_assignment["implied_counterpart_label"] == "3a"
    assert scope_assignment["counterpart_is_explicitly_drawn"] is False
    scope_path = tmp_path / "scope.json"
    scope_path.write_text(json.dumps(scope_result.artifact), encoding="utf-8")
    validated_path = tmp_path / "validated.json"
    validated_path.write_text(json.dumps({"schema_name": "chem_workflow.rdkit_validation", "data": {"document_id": "paper", "validated_structures": [
        {"structure_id": "v1", "segment_id": "s1", "parse_pass": True, "sanitize_pass": True, "canonical_smiles_isomeric": "CC(=O)c1ccccc1"},
        {"structure_id": "v2", "segment_id": "s2", "parse_pass": True, "sanitize_pass": True, "canonical_smiles_isomeric": "CC(O)c1ccccc1"},
        {"structure_id": "v2a", "segment_id": "s2a", "parse_pass": True, "sanitize_pass": True, "canonical_smiles_isomeric": "CC(O)c1ccccc1"},
    ]}}), encoding="utf-8")
    result = SeriesReactionResolver(
        SeriesReactionSettings(layout_path, semantics_path, topology_path, labels_path, scope_semantics_path=scope_path, validated_structures_path=validated_path), rdkit_provider=FixtureSeriesRdkit(),
    ).run(context=RunContext("series", tmp_path / "series-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert result.status is ModuleStatus.SUCCESS
    pair = result.artifact["data"]["series_pairs"][0]
    assert pair["relationship_status"] == "SERIES_TEMPLATE_INFERRED_PAIR"
    assert pair["reactant_label"] == "3a"
    assert pair["validation"]["inferred_reactant_label_status"] == "LABEL_SERIES_INFERRED"


def test_scope_caption_never_assigns_lower_structures_as_reactants(tmp_path, default_config) -> None:
    layout_path, topology_path, segments_path, semantics_path = _inputs(tmp_path)
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    topology["figures"][0]["caption_text"] = ["Scheme 1. Substrate scope of ketones 1."]
    topology_path.write_text(json.dumps(topology), encoding="utf-8")
    labels_result = FigureLabelResolver(
        FigureLabelSettings(layout_path, topology_path, segments_path),
        ocr_provider=FixtureLabelOcr({"s1": ("1", [40, 65, 48, 76]), "s2": ("2", [230, 65, 238, 76]), "s2a": ("2a", [15, 155, 30, 170])}),
    ).run(context=RunContext("labels", tmp_path / "labels-run", default_config), dependencies={}, input_fingerprint="fixture")
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(json.dumps(labels_result.artifact), encoding="utf-8")
    result = ScopeSemanticResolver(
        ScopeSemanticSettings(layout_path, semantics_path, topology_path, labels_path),
    ).run(context=RunContext("scope", tmp_path / "scope-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["instance_assignments"] == []
    assert not any(item.get("role") == "REACTANT_INSTANCE" for item in result.artifact["data"]["instance_assignments"])


def test_scope_requires_an_existing_physical_template_arrow(tmp_path, default_config) -> None:
    layout_path, topology_path, segments_path, semantics_path = _inputs(tmp_path)
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    topology["arrow_objects"][0]["status"] = "ARROW_RELATION_INFERRED"
    topology_path.write_text(json.dumps(topology), encoding="utf-8")
    labels_result = FigureLabelResolver(
        FigureLabelSettings(layout_path, topology_path, segments_path),
        ocr_provider=FixtureLabelOcr({"s1": ("1", [40, 65, 48, 76]), "s2": ("2", [230, 65, 238, 76]), "s2a": ("2a", [15, 155, 30, 170])}),
    ).run(context=RunContext("labels", tmp_path / "labels-run", default_config), dependencies={}, input_fingerprint="fixture")
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(json.dumps(labels_result.artifact), encoding="utf-8")
    result = ScopeSemanticResolver(
        ScopeSemanticSettings(layout_path, semantics_path, topology_path, labels_path),
    ).run(context=RunContext("scope", tmp_path / "scope-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert any(item["reason"] == "PHYSICAL_TEMPLATE_ARROW_REQUIRED" for item in result.artifact["data"]["unresolved_objects"])


def test_scope_semantics_does_not_complete_a_partial_series_from_an_upper_bound(tmp_path, default_config) -> None:
    layout_path, topology_path, segments_path, semantics_path = _inputs(tmp_path)
    semantics_path.write_text(
        json.dumps(
            {
                "document_id": "paper",
                "reaction_events": [],
                "scope_relation_templates": [
                    {
                        "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED",
                        "figure_refs": ["Scheme 1"],
                        "source_series": "1",
                        "product_series": "2",
                        "product_label_mentions": [{"compound_label": "2aa"}],
                        "evidence_refs": ["scope-text"],
                    }
                ],
                "condition_templates": [],
            }
        ),
        encoding="utf-8",
    )
    labels_result = FigureLabelResolver(
        FigureLabelSettings(layout_path, topology_path, segments_path),
        ocr_provider=FixtureLabelOcr({"s1": ("1", [40, 65, 48, 76]), "s2": ("2", [230, 65, 238, 76]), "s2a": ("2a", [15, 155, 30, 170])}),
    ).run(context=RunContext("labels", tmp_path / "labels-run", default_config), dependencies={}, input_fingerprint="fixture")
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(json.dumps(labels_result.artifact), encoding="utf-8")
    result = ScopeSemanticResolver(
        ScopeSemanticSettings(layout_path, semantics_path, topology_path, labels_path),
    ).run(context=RunContext("scope", tmp_path / "scope-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["topology_fusion"]["status"] == "TOPOLOGY_REVIEW_REQUIRED"
    assert result.artifact["data"]["instance_assignments"][0]["status"] == "SCOPE_SEMANTICS_REVIEW_REQUIRED"
    issue = next(item for item in result.artifact["data"]["unresolved_objects"] if item["reason"] == "EXPLICIT_TEXT_LABEL_MENTION_NOT_FORMALLY_MAPPED")
    assert issue["missing_product_labels"] == ["2aa"]
