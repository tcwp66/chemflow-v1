from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.modules.multimodal_mapper import MultimodalMappingSettings, ReactionMultimodalMapper
from chem_workflow.modules.topology_parser import OpenChemIEReactionTopologyParser, TopologySettings
from chem_workflow.modules.topology_parser.openchemie_adapter import OpenChemIEImageCandidateResult
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class ControlledTopologyCandidates:
    """A pinned candidate-runner substitute for topology contract tests."""

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        figure_id = request["figure_id"]
        common = {"coordinate_system": "NORMALIZED_TOP_LEFT", "source": "controlled-openchemie-candidate"}
        if figure_id == "scheme-1":
            return OpenChemIEImageCandidateResult(
                status="CANDIDATES_AVAILABLE",
                backend={"name": "controlled-openchemie", "status": "CANDIDATES_AVAILABLE"},
                structure_regions=[
                    {**common, "bbox": [0.08, 0.28, 0.28, 0.66]},
                    {**common, "bbox": [0.70, 0.28, 0.90, 0.66]},
                ],
                arrows=[{**common, "bbox": [0.40, 0.42, 0.60, 0.52], "direction": "LEFT_TO_RIGHT"}],
                condition_regions=[{**common, "bbox": [0.39, 0.08, 0.61, 0.24], "text": "Cu, H2"}],
                label_observations=[
                    {**common, "bbox": [0.14, 0.68, 0.22, 0.75], "text": "2a", "source": "LOCAL_OCR", "confidence": 0.99},
                    {**common, "bbox": [0.76, 0.68, 0.84, 0.75], "text": "3a", "source": "LOCAL_OCR", "confidence": 0.99},
                ],
                reaction_candidates=[],
                issues=[],
            )
        if figure_id == "scheme-2":
            return OpenChemIEImageCandidateResult(
                status="CANDIDATES_AVAILABLE",
                backend={"name": "controlled-openchemie", "status": "CANDIDATES_AVAILABLE"},
                structure_regions=[
                    {**common, "bbox": [0.04, 0.30, 0.19, 0.66]},
                    {**common, "bbox": [0.42, 0.30, 0.57, 0.66]},
                    {**common, "bbox": [0.80, 0.30, 0.95, 0.66]},
                ],
                arrows=[
                    {**common, "bbox": [0.24, 0.43, 0.35, 0.52], "direction": "LEFT_TO_RIGHT"},
                    {**common, "bbox": [0.64, 0.43, 0.75, 0.52], "direction": "LEFT_TO_RIGHT"},
                ],
                condition_regions=[],
                label_observations=[
                    {**common, "bbox": [0.08, 0.68, 0.15, 0.75], "text": "2a", "source": "MOLCOREF", "confidence": 0.99},
                    {**common, "bbox": [0.46, 0.68, 0.53, 0.75], "text": "3a", "source": "MOLCOREF", "confidence": 0.99},
                    {**common, "bbox": [0.84, 0.68, 0.91, 0.75], "text": "4a", "source": "MOLCOREF", "confidence": 0.99},
                ],
                reaction_candidates=[],
                issues=[],
            )
        return OpenChemIEImageCandidateResult(
            status="CANDIDATES_AVAILABLE",
            backend={"name": "controlled-openchemie", "status": "CANDIDATES_AVAILABLE"},
            structure_regions=[
                {**common, "bbox": [0.05, 0.12, 0.25, 0.38]},
                {**common, "bbox": [0.40, 0.12, 0.60, 0.38]},
                {**common, "bbox": [0.75, 0.12, 0.95, 0.38]},
            ],
            arrows=[],
            condition_regions=[],
            label_observations=[],
            reaction_candidates=[],
            issues=[],
        )


def _image(path: Path, title: str) -> None:
    image = Image.new("RGB", (600, 320), "white")
    draw = ImageDraw.Draw(image)
    draw.text((10, 10), title, fill="black")
    draw.rectangle((50, 90, 170, 220), outline="black", width=2)
    draw.line((240, 155, 350, 155), fill="black", width=3)
    draw.polygon([(350, 155), (335, 148), (335, 162)], fill="black")
    draw.rectangle((420, 90, 540, 220), outline="black", width=2)
    image.save(path)


def _layout(tmp_path: Path) -> Path:
    figures = []
    captions = []
    for index, (figure_id, reference) in enumerate((("scheme-1", "Scheme 1"), ("scheme-2", "Scheme 2"), ("scope-1", "Figure 3")), 1):
        image_path = tmp_path / f"{figure_id}.png"
        _image(image_path, reference)
        figures.append(
            {
                "block_id": figure_id,
                "block_type": "FIGURE",
                "page_number": index,
                "bbox": [50, 100, 550, 400],
                "image_path": str(image_path),
            }
        )
        captions.append(
            {
                "block_id": f"caption-{index}",
                "block_type": "CAPTION",
                "page_number": index,
                "bbox": [50, 420, 550, 450],
                "content": f"{reference}. Controlled topology fixture.",
                "associated_block_ids": [figure_id],
            }
        )
    payload = {
        "document_id": "topology-fixture-paper",
        "source_file": "fixture://topology.pdf",
        "pages": [
            {"page_number": index, "figure_blocks": [figure], "captions": [caption]}
            for index, (figure, caption) in enumerate(zip(figures, captions), 1)
        ],
    }
    path = tmp_path / "document_layout.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _conditions() -> dict[str, object]:
    return {
        "temperature_c": None,
        "pressure_atm": None,
        "time_h": None,
        "equivalents": [],
        "mol_percent": [],
        "yield_percent": None,
        "ee_percent": None,
        "dr": None,
        "inherited_from": None,
    }


def _semantics(tmp_path: Path) -> Path:
    evidence = []
    events = []
    for index, (reactant, product, reference) in enumerate(
        (("2a", "3a", "Scheme 1"), ("2a", "3a", "Scheme 2"), ("3a", "4a", "Scheme 2")), 1
    ):
        evidence_id = f"text-evidence-{index}"
        evidence.append(
            {
                "evidence_id": evidence_id,
                "source_block_id": f"text-{index}",
                "page_number": index,
                "bbox": [10, 10, 500, 30],
                "block_type": "TEXT",
                "source_type": "MINERU_CONTENT_LIST",
                "text": f"Compound {reactant} afforded {product} ({reference}).",
                "selection_reasons": ["FIXTURE"],
            }
        )
        field = {"confidence": 0.98, "status": "RULE_CONFIRMED", "evidence_refs": [evidence_id], "reason": "fixture"}
        events.append(
            {
                "event_id": f"text-rxn-{index:03d}",
                "source_blocks": [f"text-{index}"],
                "reactant_labels": [reactant],
                "product_labels": [product],
                "reaction_type": None,
                "metal": [],
                "catalysts": [],
                "ligand": [],
                "solvents": [],
                "additives": [],
                "gases": [],
                "conditions": _conditions(),
                "figure_refs": [reference],
                "table_refs": [],
                "entry_refs": [],
                "field_confidences": {"reactant_labels": field, "product_labels": field},
                "evidence_refs": [evidence_id],
                "coreference_status": "NOT_APPLICABLE",
                "status": "TEXT_CONFIRMED",
            }
        )
    payload = {
        "document_id": "topology-fixture-paper",
        "source_layout_path": "fixture://document_layout.json",
        "source_layout_sha256": "fixture",
        "semantic_output_path": "fixture://chemical_semantics.json",
        "parser_version": "fixture",
        "candidate_backend": {"status": "NOT_CONFIGURED"},
        "retrieved_blocks": ["text-1", "text-2", "text-3"],
        "evidence_records": evidence,
        "entities": [],
        "compound_registry": [],
        "reaction_events": events,
        "text_reactions": [],
        "status_summary": {"TEXT_CONFIRMED": 3},
        "document_status": "TEXT_CONFIRMED",
        "model_candidates": [],
    }
    path = tmp_path / "chemical_semantics.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_topology_adapter_splits_multistep_edges_preserves_scope_and_renders_overlay(tmp_path, default_config) -> None:
    layout_path = _layout(tmp_path)
    context = RunContext("topology-fixture", tmp_path / "topology-run", default_config)
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path), candidate_provider=ControlledTopologyCandidates()
    ).run(context=context, dependencies={}, input_fingerprint="fixture")

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    data = result.artifact["data"]
    assert Path(data["topology_output_path"]).is_file()
    assert len(data["figure_reactions"]) == 3
    first = next(row for row in data["figure_reactions"] if row["figure_id"] == "scheme-1")
    assert first["direction"] == "LEFT_TO_RIGHT"
    assert len(first["condition_region_ids"]) == 1
    multistep = [row for row in data["figure_reactions"] if row["figure_id"] == "scheme-2"]
    assert len(multistep) == 2
    assert multistep[0]["product_object_ids"] == multistep[1]["reactant_object_ids"]
    assert not any(row["figure_id"] == "scope-1" for row in data["figure_reactions"])
    assert any(row["figure_id"] == "scope-1" and row["status"] == "TOPOLOGY_PARTIAL" for row in data["unresolved_objects"])
    assert (context.artifact_dir / "topology_parser" / "visualizations" / "scheme-1-topology.png").is_file()
    assert all(item["page_bbox"][0] >= 50 for item in data["structure_objects"])


def test_physical_arrow_lane_structure_is_retained_as_a_reactant(tmp_path, default_config) -> None:
    class ArrowLaneCandidates:
        def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
            common = {"coordinate_system": "NORMALIZED_TOP_LEFT", "source": "controlled-openchemie-candidate"}
            return OpenChemIEImageCandidateResult(
                status="CANDIDATES_AVAILABLE",
                backend={"name": "controlled-openchemie", "status": "CANDIDATES_AVAILABLE"},
                structure_regions=[
                    {**common, "bbox": [0.05, 0.35, 0.25, 0.70]},
                    {**common, "bbox": [0.43, 0.05, 0.57, 0.28]},
                    {**common, "bbox": [0.75, 0.35, 0.95, 0.70]},
                ],
                arrows=[{**common, "bbox": [0.35, 0.45, 0.65, 0.55], "direction": "LEFT_TO_RIGHT"}],
                condition_regions=[], label_observations=[], reaction_candidates=[], issues=[],
            )

    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=_layout(tmp_path)), candidate_provider=ArrowLaneCandidates()
    ).run(
        context=RunContext("arrow-lane", tmp_path / "arrow-lane-run", default_config), dependencies={}, input_fingerprint="fixture",
    )
    reaction = result.artifact["data"]["figure_reactions"][0]
    assert len(reaction["reactant_object_ids"]) == 2
    assert len(reaction["product_object_ids"]) == 1


def test_multimodal_mapping_requires_caption_reference_and_exact_local_labels(tmp_path, default_config) -> None:
    layout_path = _layout(tmp_path)
    topology_context = RunContext("topology-for-mapping", tmp_path / "topology-run", default_config)
    topology = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path), candidate_provider=ControlledTopologyCandidates()
    ).run(context=topology_context, dependencies={}, input_fingerprint="fixture")
    semantics_path = _semantics(tmp_path)
    mapping_context = RunContext("mapping-fixture", tmp_path / "mapping-run", default_config)
    result = ReactionMultimodalMapper(
        MultimodalMappingSettings(
            chemical_semantics_path=semantics_path,
            reaction_topology_path=Path(topology.artifact["data"]["topology_output_path"]),
        )
    ).run(context=mapping_context, dependencies={}, input_fingerprint="fixture")

    assert result.status is ModuleStatus.SUCCESS
    data = result.artifact["data"]
    assert data["document_status"] == "MULTIMODAL_CONFIRMED"
    assert len(data["provisional_reactions"]) == 3
    confirmed = [item for item in data["provisional_reactions"] if item["status"] == "MULTIMODAL_CONFIRMED"]
    assert len(confirmed) == 3
    assert {binding["compound_label"] for item in confirmed for binding in item["reactant_bindings"] + item["product_bindings"]} == {"2a", "3a", "4a"}


def test_multimodal_mapping_uses_table_subpanel_reference_for_a_numbered_template(tmp_path, default_config) -> None:
    semantics_path = tmp_path / "table_semantics.json"
    topology_path = tmp_path / "table_topology.json"
    semantics_path.write_text(
        json.dumps(
            {
                "document_id": "table-mapping-paper",
                "reaction_events": [
                    {
                        "event_id": "table-event-1",
                        "status": "TEXT_CONFIRMED",
                        "reactant_labels": ["1a"],
                        "product_labels": ["2a"],
                        "figure_refs": [],
                        "table_refs": ["Table 1b"],
                        "evidence_refs": ["text-evidence-1"],
                        "coreference_status": "NOT_APPLICABLE",
                        "conditions": _conditions(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    topology_path.write_text(
        json.dumps(
            {
                "document_id": "table-mapping-paper",
                "figures": [{"figure_id": "table-1", "figure_refs": ["Table 1"], "page_number": 3, "page_bbox": [0, 0, 600, 320]}],
                "structure_objects": [
                    {"structure_object_id": "table-1:mol:001", "figure_id": "table-1", "label_status": "LABEL_RESOLVED", "label_candidates": [{"label": "1a"}]},
                    {"structure_object_id": "table-1:mol:002", "figure_id": "table-1", "label_status": "LABEL_RESOLVED", "label_candidates": [{"label": "2a"}]},
                ],
                "figure_reactions": [
                    {"reaction_id": "table-rxn-1", "figure_id": "table-1", "reactant_object_ids": ["table-1:mol:001"], "product_object_ids": ["table-1:mol:002"], "status": "TOPOLOGY_CONFIRMED", "evidence_refs": ["topology-evidence-1"]}
                ],
            }
        ),
        encoding="utf-8",
    )
    result = ReactionMultimodalMapper(
        MultimodalMappingSettings(chemical_semantics_path=semantics_path, reaction_topology_path=topology_path)
    ).run(
        context=RunContext("table-mapping", tmp_path / "table-mapping-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.SUCCESS
    record = result.artifact["data"]["provisional_reactions"][0]
    assert record["status"] == "MULTIMODAL_CONFIRMED"
    assert record["figure_id"] == "table-1"


def test_topology_model_failure_is_explicit_not_an_empty_success(tmp_path, default_config) -> None:
    class FailingCandidates:
        def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
            return OpenChemIEImageCandidateResult(
                status="MODEL_INFERENCE_FAILED",
                backend={"name": "controlled-openchemie", "status": "MODEL_INFERENCE_FAILED"},
                structure_regions=[],
                arrows=[],
                condition_regions=[],
                label_observations=[],
                reaction_candidates=[],
                issues=[{"code": "MODEL_INFERENCE_FAILED", "message": "fixture failure", "severity": "WARNING", "details": {}}],
            )

    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=_layout(tmp_path)), candidate_provider=FailingCandidates()
    ).run(
        context=RunContext("topology-failure", tmp_path / "failure-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["structure_objects"] == []
    assert any(issue["code"] == "MODEL_INFERENCE_FAILED" for issue in result.artifact["issues"])
    assert any(row["reason"] == "OPENCHEMIE_MODEL_INFERENCE_FAILED" for row in result.artifact["data"]["unresolved_objects"])


def test_topology_adapter_crops_figure_from_rendered_page_when_mineru_image_is_missing(tmp_path, default_config) -> None:
    page_image = tmp_path / "page.png"
    _image(page_image, "page source")
    layout = {
        "document_id": "crop-fallback-paper",
        "source_file": "fixture://crop.pdf",
        "pages": [
            {
                "page_number": 1,
                "rendered_image_path": str(page_image),
                "coordinate_system": {"canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0}},
                "figure_blocks": [{"block_id": "crop-figure", "page_number": 1, "bbox": [50, 60, 550, 300], "image_path": None}],
                "captions": [],
            }
        ],
    }
    layout_path = tmp_path / "crop_layout.json"
    layout_path.write_text(json.dumps(layout), encoding="utf-8")
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path), candidate_provider=ControlledTopologyCandidates()
    ).run(
        context=RunContext("crop-fallback", tmp_path / "crop-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    figure = result.artifact["data"]["figures"][0]
    assert figure["image_origin"] == "PAGE_BBOX_CROP"
    assert Path(figure["image_path"]).is_file()
    assert (figure["image_width"], figure["image_height"]) == (500, 240)


def test_topology_includes_public_table_block_as_an_audited_visual_reaction_input(tmp_path, default_config) -> None:
    page_image = tmp_path / "table_page.png"
    _image(page_image, "table template")
    layout = {
        "document_id": "table-template-paper",
        "source_file": "fixture://table-template.pdf",
        "pages": [
            {
                "page_number": 1,
                "rendered_image_path": str(page_image),
                "coordinate_system": {"canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0}},
                "figure_blocks": [],
                "table_blocks": [{"block_id": "table-1", "block_type": "TABLE", "page_number": 1, "bbox": [50, 60, 550, 300], "image_path": None}],
                "captions": [{"block_id": "caption-table-1", "content": "Table 1. Optimization template.", "associated_block_ids": ["table-1"]}],
            }
        ],
    }
    layout_path = tmp_path / "table_layout.json"
    layout_path.write_text(json.dumps(layout), encoding="utf-8")
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path), candidate_provider=ControlledTopologyCandidates()
    ).run(
        context=RunContext("table-template", tmp_path / "table-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    figure = result.artifact["data"]["figures"][0]
    assert figure["figure_id"] == "table-1"
    assert figure["figure_refs"] == ["Table 1"]
    provenance = next(item for item in result.artifact["provenance"] if item["evidence_id"] == figure["evidence_refs"][0])
    assert provenance["source_type"] == "DOCUMENT_LAYOUT_TABLE"


def test_high_dpi_figure_crop_is_bounded_for_model_inference(tmp_path, default_config) -> None:
    page_image = tmp_path / "large_page.png"
    Image.new("RGB", (3000, 2500), "white").save(page_image)
    layout = {
        "document_id": "large-crop-paper",
        "source_file": "fixture://large-crop.pdf",
        "pages": [
            {
                "page_number": 1,
                "rendered_image_path": str(page_image),
                "coordinate_system": {"canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0}},
                "figure_blocks": [{"block_id": "large-figure", "page_number": 1, "bbox": [0, 0, 3000, 2500], "image_path": None}],
                "captions": [],
            }
        ],
    }
    layout_path = tmp_path / "large_crop_layout.json"
    layout_path.write_text(json.dumps(layout), encoding="utf-8")
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path), candidate_provider=ControlledTopologyCandidates()
    ).run(
        context=RunContext("large-crop", tmp_path / "large-crop-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    figure = result.artifact["data"]["figures"][0]
    assert figure["image_origin"] == "PAGE_BBOX_CROP"
    assert max(figure["image_width"], figure["image_height"]) == 2048
    assert "model_bounded_inputs" in figure["image_path"]


def test_topology_uses_global_semantic_contract_to_create_audited_page_target(tmp_path, default_config) -> None:
    """A missing MinerU panel is searched from its text-confirmed page target."""

    page_image = tmp_path / "page.png"
    _image(page_image, "semantic target")
    layout = {
        "document_id": "semantic-target-paper",
        "source_file": "fixture://semantic-target.pdf",
        "pages": [
            {
                "page_number": 1,
                "width": 600,
                "height": 320,
                "rendered_image_path": str(page_image),
                "coordinate_system": {"canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0}},
                "figure_blocks": [],
                "captions": [],
            }
        ],
    }
    layout_path = tmp_path / "layout.json"
    layout_path.write_text(json.dumps(layout), encoding="utf-8")
    semantics_path = tmp_path / "semantics.json"
    semantics_path.write_text(
        json.dumps(
            {
                "document_id": "semantic-target-paper",
                "evidence_records": [{"evidence_id": "event-evidence", "page_number": 1}],
                "reaction_events": [
                    {
                        "event_id": "text-template-1",
                        "status": "TEXT_CONFIRMED",
                        "reactant_labels": ["1a", "2a"],
                        "product_labels": ["3a"],
                        "figure_refs": ["Scheme 1"],
                        "evidence_refs": ["event-evidence"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class TargetAwareCandidates:
        def __init__(self) -> None:
            self.requests: list[dict[str, object]] = []

        def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
            self.requests.append(request)
            return OpenChemIEImageCandidateResult(
                status="CANDIDATES_AVAILABLE",
                backend={"name": "controlled-openchemie", "status": "CANDIDATES_AVAILABLE"},
                structure_regions=[], arrows=[], condition_regions=[], label_observations=[], reaction_candidates=[], issues=[],
            )

    provider = TargetAwareCandidates()
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path, chemical_semantics_path=semantics_path),
        candidate_provider=provider,
    ).run(
        context=RunContext("semantic-page-target", tmp_path / "target-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    figure = result.artifact["data"]["figures"][0]
    assert figure["image_origin"] == "PAGE_BBOX_CROP"
    assert figure["figure_refs"] == ["Scheme 1"]
    assert Path(figure["image_path"]).is_file()
    assert provider.requests[0]["semantic_target"] == {
        "event_ids": ["text-template-1"],
        "participant_labels": ["1a", "2a", "3a"],
        "evidence_refs": ["event-evidence"],
        "role_source": "TEXT_CONFIRMED_REACTION_EVENT",
        "arrow_direction_required": False,
    }
    assert result.artifact["metrics"]["semantic_page_target_count"] == 1


def test_semantic_page_target_is_bounded_without_changing_its_page_provenance(tmp_path, default_config) -> None:
    """A high-DPI semantic fallback must not exhaust the visual-model budget."""

    page_image = tmp_path / "large_page.png"
    Image.new("RGB", (3000, 2500), "white").save(page_image)
    layout = {
        "document_id": "large-semantic-target-paper",
        "source_file": "fixture://large-semantic-target.pdf",
        "pages": [
            {
                "page_number": 1,
                "width": 3000,
                "height": 2500,
                "rendered_image_path": str(page_image),
                "coordinate_system": {"canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0}},
                "figure_blocks": [],
                "captions": [],
            }
        ],
    }
    layout_path = tmp_path / "large_layout.json"
    layout_path.write_text(json.dumps(layout), encoding="utf-8")
    semantics_path = tmp_path / "large_semantics.json"
    semantics_path.write_text(
        json.dumps(
            {
                "document_id": "large-semantic-target-paper",
                "evidence_records": [{"evidence_id": "event-evidence", "page_number": 1}],
                "reaction_events": [
                    {
                        "event_id": "text-template-1",
                        "status": "TEXT_CONFIRMED",
                        "reactant_labels": ["1a"],
                        "product_labels": ["2a"],
                        "figure_refs": ["Scheme 1"],
                        "evidence_refs": ["event-evidence"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path, chemical_semantics_path=semantics_path),
        candidate_provider=ControlledTopologyCandidates(),
    ).run(
        context=RunContext("large-semantic-target", tmp_path / "large-target-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    figure = result.artifact["data"]["figures"][0]
    assert figure["page_bbox"] == [0.0, 0.0, 3000.0, 2500.0]
    assert max(figure["image_width"], figure["image_height"]) == 2048
    assert Path(figure["image_path"]).is_file()


def test_topology_adapter_can_explicitly_prefer_a_public_high_dpi_page_crop(tmp_path, default_config) -> None:
    page_image = tmp_path / "page.png"
    mineru_image = tmp_path / "mineru.png"
    _image(page_image, "high dpi page source")
    _image(mineru_image, "lower dpi mineru source")
    layout = {
        "document_id": "preferred-page-crop-paper",
        "source_file": "fixture://crop.pdf",
        "pages": [
            {
                "page_number": 1,
                "rendered_image_path": str(page_image),
                "coordinate_system": {"canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0}},
                "figure_blocks": [{"block_id": "crop-figure", "page_number": 1, "bbox": [50, 60, 550, 300], "image_path": str(mineru_image)}],
                "captions": [],
            }
        ],
    }
    layout_path = tmp_path / "preferred_crop_layout.json"
    layout_path.write_text(json.dumps(layout), encoding="utf-8")
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path, prefer_rendered_page_crops=True), candidate_provider=ControlledTopologyCandidates()
    ).run(
        context=RunContext("preferred-page-crop", tmp_path / "preferred-crop-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    figure = result.artifact["data"]["figures"][0]
    assert figure["image_origin"] == "PAGE_BBOX_CROP"
    assert Path(figure["image_path"]).is_file()
    assert Path(figure["image_path"]).read_bytes() != mineru_image.read_bytes()


def test_topology_adapter_records_missing_declared_mineru_asset_before_bbox_fallback(tmp_path, default_config) -> None:
    page_image = tmp_path / "page.png"
    _image(page_image, "page source")
    missing_asset = tmp_path / "missing-mineru-figure.png"
    layout = {
        "document_id": "missing-asset-paper",
        "source_file": "fixture://crop.pdf",
        "pages": [
            {
                "page_number": 1,
                "rendered_image_path": str(page_image),
                "coordinate_system": {"canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0}},
                "figure_blocks": [{"block_id": "missing-asset-figure", "page_number": 1, "bbox": [50, 60, 550, 300], "image_path": str(missing_asset)}],
                "captions": [],
            }
        ],
    }
    layout_path = tmp_path / "missing_asset_layout.json"
    layout_path.write_text(json.dumps(layout), encoding="utf-8")
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path), candidate_provider=ControlledTopologyCandidates()
    ).run(
        context=RunContext("missing-asset-fallback", tmp_path / "crop-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.artifact["data"]["figures"][0]["image_origin"] == "PAGE_BBOX_CROP"
    assert any(issue["code"] == "MINERU_FIGURE_IMAGE_ASSET_MISSING_FALLBACK_CROP" for issue in result.artifact["issues"])


def test_rxnscribe_role_candidate_without_physical_arrow_bbox_is_partial(tmp_path, default_config) -> None:
    class RxnScribeOnlyCandidates:
        def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
            common = {"coordinate_system": "NORMALIZED_TOP_LEFT", "source": "OpenChemIE-RxnScribe"}
            reactant = {**common, "bbox": [0.08, 0.30, 0.28, 0.66]}
            product = {**common, "bbox": [0.70, 0.30, 0.90, 0.66]}
            return OpenChemIEImageCandidateResult(
                status="CANDIDATES_PARTIAL",
                backend={"name": "OpenChemIE-RxnScribe", "status": "CANDIDATES_PARTIAL"},
                structure_regions=[reactant, product],
                arrows=[],
                condition_regions=[],
                label_observations=[],
                reaction_candidates=[
                    {"candidate_id": "rxn-001", "reactants": [reactant], "products": [product], "conditions": [], "direction": "LEFT_TO_RIGHT", "arrow_bbox": None, "source": "OpenChemIE-RxnScribe"}
                ],
                issues=[],
            )

    layout_path = _layout(tmp_path)
    result = OpenChemIEReactionTopologyParser(
        TopologySettings(document_layout_path=layout_path), candidate_provider=RxnScribeOnlyCandidates()
    ).run(
        context=RunContext("rxnscribe-partial", tmp_path / "rxnscribe-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    data = result.artifact["data"]
    assert data["figure_reactions"]
    assert all(row["status"] == "TOPOLOGY_PARTIAL" for row in data["figure_reactions"])
    assert any(row["status"] == "ARROW_RELATION_INFERRED" for row in data["arrow_objects"])
    assert any(row["reason"] == "RXNSCRIBE_ROLE_RELATION_WITHOUT_PHYSICAL_ARROW_BBOX" for row in data["unresolved_objects"])
