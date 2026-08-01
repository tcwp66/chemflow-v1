from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from chem_workflow.modules.crop_qc import CropQcSettings, CropQualityGate
from chem_workflow.modules.structure_segmenter import (
    DecimerSegmentationCandidateResult,
    DecimerStructureSegmenter,
    SegmentationSettings,
)
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact
from chem_workflow.schemas.scope_instances_v2 import (
    SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
)
from chem_workflow.statuses.common import ModuleStatus


def _mask_payload(width: int, height: int, bbox: tuple[int, int, int, int]) -> str:
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rectangle(bbox, fill=255)
    buffer = io.BytesIO()
    mask.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class ControlledDecimerCandidates:
    def extract(self, request: dict[str, object]) -> DecimerSegmentationCandidateResult:
        width, height = int(request["image_width"]), int(request["image_height"])

        def instance(bbox: tuple[int, int, int, int], *hints: str) -> dict[str, object]:
            encoded = _mask_payload(width, height, bbox)
            return {
                "bbox": list(bbox),
                "detection_score": 0.95,
                "raw_mask_png_base64": encoded,
                "expanded_mask_png_base64": encoded,
                "classifier_hints": list(hints),
            }

        return DecimerSegmentationCandidateResult(
            status="CANDIDATES_AVAILABLE",
            backend={"name": "controlled-decimer", "status": "CANDIDATES_AVAILABLE"},
            instances=[
                instance((10, 20, 30, 50)),  # clean
                instance((40, 20, 52, 50)),  # one half of a split object
                instance((53, 20, 65, 50)),  # the other half
                instance((80, 20, 130, 50)),  # merges two topology objects
                instance((140, 20, 165, 50)),  # overlaps condition text region
                instance((170, 20, 190, 50), "GENERIC_SCAFFOLD"),
                instance((10, 75, 30, 105), "VALID_MULTICOMPONENT"),
                instance((40, 75, 60, 105), "OPEN_FRAGMENT"),
                instance((70, 75, 95, 105)),  # overlaps detected arrow
            ],
            issues=[],
        )


def _write_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    image_path = tmp_path / "scheme.png"
    image = Image.new("RGB", (200, 120), "white")
    draw = ImageDraw.Draw(image)
    for bbox in [(10, 20, 30, 50), (40, 20, 65, 50), (80, 20, 100, 50), (110, 20, 130, 50), (140, 20, 165, 50), (170, 20, 190, 50), (10, 75, 30, 105), (40, 75, 60, 105), (70, 75, 95, 105)]:
        draw.rectangle(bbox, outline="black", width=2)
    image.save(image_path)
    digest = __import__("hashlib").sha256(image_path.read_bytes()).hexdigest()
    object_boxes = {
        "clean": [10, 20, 30, 50],
        "split": [40, 20, 65, 50],
        "merged-left": [80, 20, 100, 50],
        "merged-right": [110, 20, 130, 50],
        "text": [140, 20, 165, 50],
        "generic": [170, 20, 190, 50],
        "multi": [10, 75, 30, 105],
        "open": [40, 75, 60, 105],
        "arrow": [70, 75, 95, 105],
    }
    topology = {
        "document_id": "fixture-paper",
        "figures": [{"figure_id": "scheme-1", "page_number": 1, "page_bbox": [0, 0, 200, 120], "image_path": str(image_path), "image_sha256": digest, "image_width": 200, "image_height": 120, "image_origin": "MINERU_FIGURE_IMAGE"}],
        "structure_objects": [{"structure_object_id": key, "figure_id": "scheme-1", "page_number": 1, "bbox": value} for key, value in object_boxes.items()],
        "arrow_objects": [{"arrow_id": "physical-arrow", "figure_id": "scheme-1", "bbox": [75, 80, 80, 100], "status": "ARROW_DETECTED"}],
        "condition_regions": [{"condition_region_id": "yield-text", "figure_id": "scheme-1", "bbox": [145, 25, 154, 45]}],
        "figure_reactions": [
            {"reaction_id": "r1", "reactant_object_ids": ["clean", "split", "merged-left", "text", "generic", "multi", "open", "arrow"], "product_object_ids": ["merged-right"]}
        ],
    }
    mapping = {
        "document_id": "fixture-paper",
        "mappings": [
            {"figure_object_id": key, "compound_label": None, "reaction_role": "PRODUCT" if key == "merged-right" else "REACTANT"}
            for key in object_boxes
        ],
    }
    layout = {"document_id": "fixture-paper", "pages": [{"page_number": 1, "text_blocks": []}]}
    paths = (tmp_path / "document_layout.json", tmp_path / "reaction_topology.json", tmp_path / "multimodal_mapping.json")
    for path, value in zip(paths, (layout, topology, mapping)):
        path.write_text(json.dumps(value), encoding="utf-8")
    return paths


def test_decimer_segmentation_alignment_and_crop_qc_gates(tmp_path, default_config) -> None:
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmenter = DecimerStructureSegmenter(
        SegmentationSettings(document_layout_path=layout_path, reaction_topology_path=topology_path, multimodal_mapping_path=mapping_path),
        candidate_provider=ControlledDecimerCandidates(),
    )
    segmentation = segmenter.run(
        context=RunContext("controlled-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert segmentation.status is ModuleStatus.REVIEW_REQUIRED
    data = segmentation.artifact["data"]
    assert len(data["segments"]) == 9
    assert all(Path(item["raw_mask_path"]).is_file() for item in data["segments"])
    assert all(Path(item["expanded_mask_path"]).is_file() for item in data["segments"])
    assert all(Path(item["structure_crop_path"]).is_file() for item in data["segments"])
    assert (tmp_path / "segments-run" / "artifacts" / "structure_segmenter" / "visualizations" / "scheme-1-segments.png").is_file()

    qc = CropQualityGate(CropQcSettings(structure_segments_path=Path(data["segment_output_path"]))).run(
        context=RunContext("controlled-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    assert qc.status is ModuleStatus.REVIEW_REQUIRED
    records = {item["segment_id"]: item for item in qc.artifact["data"]["crops"]}
    ordered = data["segments"]
    assert records[ordered[0]["segment_id"]]["release_to_ocsr"] is True
    assert records[ordered[1]["segment_id"]]["status"] == "SEGMENT_SPLIT"
    assert records[ordered[2]["segment_id"]]["status"] == "SEGMENT_SPLIT"
    assert records[ordered[3]["segment_id"]]["status"] == "SEGMENT_MERGED"
    assert records[ordered[4]["segment_id"]]["status"] == "SEGMENT_CONTAMINATED"
    assert records[ordered[5]["segment_id"]]["status"] == "GENERIC_SCAFFOLD"
    assert records[ordered[6]["segment_id"]]["special_type"] == "VALID_MULTICOMPONENT"
    assert records[ordered[6]["segment_id"]]["release_to_ocsr"] is True
    assert records[ordered[7]["segment_id"]]["status"] == "OPEN_FRAGMENT"
    assert records[ordered[8]["segment_id"]]["arrow_contamination"] is True


def test_alignment_conflict_never_rebinds_to_nearest_object(tmp_path, default_config) -> None:
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)

    class AmbiguousCandidates(ControlledDecimerCandidates):
        def extract(self, request):
            result = super().extract(request)
            result.instances[:] = result.instances[:1]
            result.instances[0]["raw_mask_png_base64"] = _mask_payload(200, 120, (80, 20, 130, 50))
            result.instances[0]["expanded_mask_png_base64"] = result.instances[0]["raw_mask_png_base64"]
            return result

    result = DecimerStructureSegmenter(
        SegmentationSettings(document_layout_path=layout_path, reaction_topology_path=topology_path, multimodal_mapping_path=mapping_path),
        candidate_provider=AmbiguousCandidates(),
    ).run(context=RunContext("ambiguous", tmp_path / "ambiguous-run", default_config), dependencies={}, input_fingerprint="fixture")
    segment = result.artifact["data"]["segments"][0]
    assert segment["figure_object_id"] is None
    assert segment["alignment_status"] == "OBJECT_ALIGNMENT_CONFLICT"


def test_explicit_topology_geometry_fallback_never_calls_decimer(tmp_path, default_config) -> None:
    """MolScribe-only runs can crop only already-detected topology objects."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)

    result = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
            decimer_command=(),
        )
    ).run(
        context=RunContext("topology-geometry", tmp_path / "topology-geometry-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )

    assert result.status is ModuleStatus.SUCCESS
    data = result.artifact["data"]
    assert len(data["segments"]) == 9
    assert all(row["figure_object_id"] is not None for row in data["segments"])
    assert all(row["alignment_status"] == "OBJECT_ALIGNMENT_CONFIRMED" for row in data["segments"])
    assert data["candidate_backend"]["figures"][0]["name"] == "reaction-topology-geometry-bridge"
    assert data["candidate_backend"]["figures"][0]["mode"] == "EXPLICIT_TOPOLOGY_BBOX"
    metadata = json.loads(Path(data["segments"][0]["metadata_path"]).read_text(encoding="utf-8"))
    assert metadata["raw_mask_operation"] == "TOPOLOGY_BBOX_RECTANGLE"


def test_unique_confirmed_label_geometry_permits_clean_alignment_conflict_for_ocsr(tmp_path, default_config) -> None:
    """A confirmed label may establish input geometry, but not chemistry or role."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
        ),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(
        context=RunContext("geometry-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    segment_payload = segmentation.artifact["data"]
    target = segment_payload["segments"][0]
    target["figure_object_id"] = None
    target["alignment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    target["segment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    segments_path = tmp_path / "segments-for-geometry-qc.json"
    segments_path.write_text(json.dumps(segment_payload), encoding="utf-8")
    labels_path = tmp_path / "figure-labels.json"
    labels_path.write_text(
        json.dumps(
            {
                "schema_name": "chem_workflow.figure_labels",
                "data": {
                    "document_id": "fixture-paper",
                    "bindings": [
                        {
                            "binding_id": "label-geometry-1",
                            "segment_id": target["segment_id"],
                            "label_normalized": "2a",
                            "status": "GEOMETRY_CONFIRMED",
                            "mapping_status": "MAPPING_CONFIRMED",
                            "uniqueness_status": "UNIQUE",
                            "evidence_refs": ["fixture-label-evidence"],
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    qc = CropQualityGate(
        CropQcSettings(structure_segments_path=segments_path, figure_labels_path=labels_path)
    ).run(
        context=RunContext("geometry-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is True
    assert row["status"] == "CROP_PASS"
    assert "OBJECT_ALIGNMENT_CONFLICT" not in row["reasons"]
    assert any(item.get("use") == "OCSR_INPUT_GEOMETRY_ONLY" for item in row["evidence"])


def test_hash_bound_ai_scene_geometry_permits_clean_unbound_crop_for_ocsr(tmp_path, default_config) -> None:
    """AI scene geometry can route a crop, never an object identity or release."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
        ),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(
        context=RunContext("ai-scene-geometry-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    segment_payload = segmentation.artifact["data"]
    target = segment_payload["segments"][0]
    target["figure_object_id"] = None
    target["alignment_status"] = "AI_SCENE_GEOMETRY_CONFIRMED"
    target["segment_status"] = "AI_SCENE_GEOMETRY_CONFIRMED"
    target["classifier_hints"] = ["AI_SCENE_PLAN", "AI_SCENE_INSTANCE"]
    segments_path = tmp_path / "segments-for-ai-scene-geometry-qc.json"
    segments_path.write_text(json.dumps(segment_payload), encoding="utf-8")

    qc = CropQualityGate(CropQcSettings(structure_segments_path=segments_path)).run(
        context=RunContext("ai-scene-geometry-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is True
    assert row["status"] == "CROP_PASS"
    assert "OBJECT_ALIGNMENT_CONFLICT" not in row["reasons"]
    assert any(item.get("alignment_status") == "AI_SCENE_GEOMETRY_CONFIRMED" and item.get("use") == "OCSR_INPUT_GEOMETRY_ONLY" for item in row["evidence"])


def test_scope_card_unique_result_line_can_establish_crop_geometry_only(tmp_path, default_config) -> None:
    """A confirmed ScopeCard can repair topology alignment, but not release chemistry."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
        ),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(
        context=RunContext("scope-card-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    payload = segmentation.artifact["data"]
    target = payload["segments"][0]
    target["figure_object_id"] = None
    target["alignment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    target["segment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    segments_path = tmp_path / "segments-for-scope-card-qc.json"
    segments_path.write_text(json.dumps(payload), encoding="utf-8")
    cards_path = tmp_path / "scope-cards.json"
    cards_path.write_text(
        json.dumps(
            {
                "schema_name": "chem_workflow.scope_cards",
                "data": {
                    "document_id": "fixture-paper",
                    "cards": [
                        {
                            "scope_card_id": "scope-card-2a",
                            "structure_object_id": target["segment_id"],
                            "result_line_id": "result-line-2a",
                            "mapping_status": "INSTANCE_CONFIRMED",
                            "matching_status": "INSTANCE_CONFIRMED",
                            "ready_for_structure_extraction": True,
                            "evidence_refs": ["fixture-result-line"],
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )

    qc = CropQualityGate(
        CropQcSettings(structure_segments_path=segments_path, scope_cards_path=cards_path)
    ).run(
        context=RunContext("scope-card-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is True
    assert row["status"] == "CROP_PASS"
    assert "OBJECT_ALIGNMENT_CONFLICT" not in row["reasons"]
    assert qc.artifact["data"]["source_scope_cards_path"] == str(cards_path.resolve())
    assert any(item.get("scope_card_id") == "scope-card-2a" and item.get("use") == "OCSR_INPUT_GEOMETRY_ONLY" for item in row["evidence"])


def test_v2_result_line_binding_permits_clean_scope_crop_without_label_or_topology_overlap(tmp_path, default_config) -> None:
    """A v2 binding may establish crop geometry, never chemical identity."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
        ),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(
        context=RunContext("v2-scope-card-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    payload = segmentation.artifact["data"]
    target = payload["segments"][0]
    target["figure_object_id"] = None
    target["alignment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    target["segment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    segments_path = tmp_path / "segments-for-v2-scope-card-qc.json"
    segments_path.write_text(json.dumps(payload), encoding="utf-8")
    bindings_path = tmp_path / "scope-card-result-bindings-v2.json"
    binding = {
        "binding_id": "scope-card-result-binding-v2-fixture-0001",
        "document_id": "fixture-paper",
        "scope_card_id": "scope-card-null-label",
        "figure_id": "scheme-1",
        "structure_object_id": target["segment_id"],
        "result_line_id": "result-line-fixture",
        "label": None,
        "source_mapping_status": "RESULT_LINE_UNRESOLVED",
        "status": "RESULT_LINE_BOUND",
        "binding_basis": ["CARD_GEOMETRY_ONE_TO_ONE", "NULLABLE_LABEL_NO_INFERENCE"],
        "card_region": [0, 0, 200, 120],
        "structure_region": [10, 20, 30, 50],
        "result_line_region": [0, 55, 60, 65],
        "card_region_sha256": "a" * 64,
        "candidate_structure_ids": [target["segment_id"]],
        "evidence_refs": ["fixture-result-line"],
        "reason": None,
    }
    bindings_path.write_text(
        json.dumps(
            make_artifact(
                schema_name=SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME,
                run_id="fixture", stage_id="scope_card_result_binding_resolver_v2", status=ModuleStatus.SUCCESS,
                data={
                    "document_id": "fixture-paper", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION,
                    "bindings": [binding], "unresolved_bindings": [],
                    "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
                },
            )
        ),
        encoding="utf-8",
    )
    qc = CropQualityGate(
        CropQcSettings(
            structure_segments_path=segments_path,
            scope_card_result_bindings_v2_path=bindings_path,
        )
    ).run(
        context=RunContext("v2-scope-card-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is True
    assert row["status"] == "CROP_PASS"
    assert "OBJECT_ALIGNMENT_CONFLICT" not in row["reasons"]
    assert qc.artifact["data"]["source_scope_card_result_bindings_v2_path"] == str(bindings_path.resolve())
    assert any(item.get("scope_card_result_binding_id") == binding["binding_id"] and item.get("use") == "OCSR_INPUT_GEOMETRY_ONLY" for item in row["evidence"])


def test_unique_scope_v2_binding_satisfies_scope_scene_object_membership_only(tmp_path, default_config) -> None:
    """A bound Scope instance is not rejected merely because topology selected its shared template."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(document_layout_path=layout_path, reaction_topology_path=topology_path, multimodal_mapping_path=mapping_path),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(context=RunContext("scope-scene-segments", tmp_path / "segments-run", default_config), dependencies={}, input_fingerprint="fixture")
    payload = segmentation.artifact["data"]
    target = payload["segments"][0]
    target["figure_object_id"] = None
    target["alignment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    target["segment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    segments_path = tmp_path / "segments-for-scope-scene.json"
    segments_path.write_text(json.dumps(payload), encoding="utf-8")
    binding = {
        "binding_id": "scope-card-result-binding-v2-scene", "document_id": "fixture-paper", "scope_card_id": "scope-card-scene",
        "figure_id": "scheme-1", "structure_object_id": target["segment_id"], "result_line_id": "result-line-scene", "label": None,
        "source_mapping_status": "RESULT_LINE_UNRESOLVED", "status": "RESULT_LINE_BOUND",
        "binding_basis": ["CARD_GEOMETRY_ONE_TO_ONE", "NULLABLE_LABEL_NO_INFERENCE"],
        "card_region": [0, 0, 200, 120], "structure_region": [10, 20, 30, 50], "result_line_region": [0, 55, 60, 65],
        "card_region_sha256": "c" * 64, "candidate_structure_ids": [target["segment_id"]], "evidence_refs": ["fixture-result-line"], "reason": None,
    }
    bindings_path = tmp_path / "scope-card-result-bindings-v2.json"
    bindings_path.write_text(json.dumps(make_artifact(
        schema_name=SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME, run_id="fixture", stage_id="scope_card_result_binding_resolver_v2", status=ModuleStatus.SUCCESS,
        data={"document_id": "fixture-paper", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "bindings": [binding], "unresolved_bindings": [], "release_to_graph": False, "release_to_csv": False, "false_release_count": 0},
    )), encoding="utf-8")
    scene_path = tmp_path / "reaction-scene.json"
    scene_path.write_text(json.dumps({"schema_name": "chem_workflow.reaction_scene", "data": {
        "document_id": "fixture-paper", "figures": [{"figure_id": "scheme-1", "scene_kind": "SCOPE_SCENE", "selection_status": "SELECTED_FOR_SEGMENTATION", "ocsr_eligible": True, "selected_structure_object_ids": ["shared-template"], "evidence_refs": ["scope-scene"]}],
    }}), encoding="utf-8")
    qc = CropQualityGate(CropQcSettings(
        structure_segments_path=segments_path, scope_card_result_bindings_v2_path=bindings_path, reaction_scene_path=scene_path,
    )).run(context=RunContext("scope-scene-qc", tmp_path / "qc-run", default_config), dependencies={}, input_fingerprint="fixture")
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is True
    assert "SCENE_ELIGIBILITY_SCOPE_SCENE" not in row["reasons"]


def test_bound_scope_segments_only_selects_only_unique_result_line_candidates(tmp_path, default_config) -> None:
    """The OCSR batch may be derived from public unique bindings, never from labels."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(document_layout_path=layout_path, reaction_topology_path=topology_path, multimodal_mapping_path=mapping_path),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(context=RunContext("bound-only-segments", tmp_path / "segments-run", default_config), dependencies={}, input_fingerprint="fixture")
    payload = segmentation.artifact["data"]
    target = payload["segments"][0]
    bindings_path = tmp_path / "scope-card-result-bindings-v2.json"
    binding = {
        "binding_id": "scope-card-result-binding-v2-bound-only",
        "document_id": "fixture-paper", "scope_card_id": "scope-card-bound-only", "figure_id": "scheme-1",
        "structure_object_id": target["segment_id"], "result_line_id": "result-line-bound-only", "label": None,
        "source_mapping_status": "RESULT_LINE_UNRESOLVED", "status": "RESULT_LINE_BOUND",
        "binding_basis": ["CARD_GEOMETRY_ONE_TO_ONE", "NULLABLE_LABEL_NO_INFERENCE"],
        "card_region": [0, 0, 200, 120], "structure_region": [10, 20, 30, 50],
        "result_line_region": [0, 55, 60, 65], "card_region_sha256": "b" * 64,
        "candidate_structure_ids": [target["segment_id"]], "evidence_refs": ["fixture-result-line"], "reason": None,
    }
    bindings_path.write_text(json.dumps(make_artifact(
        schema_name=SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME, run_id="fixture", stage_id="scope_card_result_binding_resolver_v2", status=ModuleStatus.SUCCESS,
        data={"document_id": "fixture-paper", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "bindings": [binding], "unresolved_bindings": [], "release_to_graph": False, "release_to_csv": False, "false_release_count": 0},
    )), encoding="utf-8")
    qc = CropQualityGate(CropQcSettings(
        structure_segments_path=Path(payload["segment_output_path"]), scope_card_result_bindings_v2_path=bindings_path,
        bound_scope_segments_only=True,
    )).run(context=RunContext("bound-only-qc", tmp_path / "qc-run", default_config), dependencies={}, input_fingerprint="fixture")
    assert [row["segment_id"] for row in qc.artifact["data"]["crops"]] == [target["segment_id"]]
    assert qc.artifact["metrics"]["bound_scope_segments_only"] is True


def test_crop_qc_prefers_raw_mask_when_expanded_variant_loses_terminal_ink(tmp_path, default_config) -> None:
    """A damaged expansion can be diagnosed, but never replace a complete raw crop."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
        ),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(
        context=RunContext("mask-integrity-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    payload = segmentation.artifact["data"]
    target = payload["segments"][0]
    expanded_path = Path(target["candidate_crop_paths"]["expanded_masked"])
    with Image.open(expanded_path) as expanded:
        Image.new("RGB", expanded.size, "white").save(expanded_path)
    segments_path = tmp_path / "segments-mask-integrity.json"
    segments_path.write_text(json.dumps(payload), encoding="utf-8")

    qc = CropQualityGate(CropQcSettings(structure_segments_path=segments_path)).run(
        context=RunContext("mask-integrity-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is True
    assert row["selected_crop_kind"] == "raw_masked"
    assert row["mask_integrity_status"] == "PASS"
    assert row["mask_damage_codes"] == []
    assert "MASK_TOPOLOGY_DAMAGE" in row["crop_variant_diagnostics"]["expanded_damage_codes"]


def test_crop_qc_blocks_damaged_expansion_when_raw_is_explicitly_incomplete(tmp_path, default_config) -> None:
    """The bounded expansion path fails closed when it drops source ink."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
        ),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(
        context=RunContext("damaged-expansion-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    payload = segmentation.artifact["data"]
    target = payload["segments"][0]
    target["classifier_hints"] = ["RAW_MASK_INCOMPLETE"]
    expanded_path = Path(target["candidate_crop_paths"]["expanded_masked"])
    with Image.open(expanded_path) as expanded:
        Image.new("RGB", expanded.size, "white").save(expanded_path)
    segments_path = tmp_path / "segments-damaged-expansion.json"
    segments_path.write_text(json.dumps(payload), encoding="utf-8")

    qc = CropQualityGate(CropQcSettings(structure_segments_path=segments_path)).run(
        context=RunContext("damaged-expansion-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is False
    assert row["visual_crop_status"] == "BLOCKED"
    assert row["mask_integrity_status"] == "BLOCKED"
    assert "MASK_TOPOLOGY_DAMAGE" in row["mask_damage_codes"]


def test_visual_crop_status_is_independent_from_object_alignment(tmp_path, default_config) -> None:
    """Clean crop geometry remains visible while identity alignment stays blocking."""
    layout_path, topology_path, mapping_path = _write_inputs(tmp_path)
    segmentation = DecimerStructureSegmenter(
        SegmentationSettings(
            document_layout_path=layout_path,
            reaction_topology_path=topology_path,
            multimodal_mapping_path=mapping_path,
        ),
        candidate_provider=ControlledDecimerCandidates(),
    ).run(
        context=RunContext("separate-status-segments", tmp_path / "segments-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    payload = segmentation.artifact["data"]
    target = payload["segments"][0]
    target["figure_object_id"] = None
    target["alignment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    target["segment_status"] = "OBJECT_ALIGNMENT_CONFLICT"
    target["alignment_candidates"] = []
    segments_path = tmp_path / "segments-separate-status.json"
    segments_path.write_text(json.dumps(payload), encoding="utf-8")

    qc = CropQualityGate(CropQcSettings(structure_segments_path=segments_path)).run(
        context=RunContext("separate-status-qc", tmp_path / "qc-run", default_config),
        dependencies={},
        input_fingerprint="fixture",
    )
    row = next(item for item in qc.artifact["data"]["crops"] if item["segment_id"] == target["segment_id"])
    assert row["release_to_ocsr"] is False
    assert row["status"] == "REVIEW_REQUIRED"
    assert row["content_crop_status"] == "PASS"
    assert row["visual_crop_status"] == "PASS"
    assert row["alignment_status"] == "BLOCKED"
    assert row["selected_crop_kind"] == "raw_masked"
    assert Path(row["selected_crop_path"]).is_file()
    assert row["recommended_action"] == "RESOLVE_OBJECT_ALIGNMENT"
