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
