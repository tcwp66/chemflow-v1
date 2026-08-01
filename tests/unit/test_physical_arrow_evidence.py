from __future__ import annotations

from pathlib import Path

import cv2
import fitz
import numpy as np
import pytest

from chem_workflow.modules.topology_resume.physical_arrow_evidence import PhysicalArrowEvidenceBuilder


def _vector_pdf(path: Path, *, start: tuple[float, float], end: tuple[float, float], arms: tuple[tuple[float, float], tuple[float, float]]) -> None:
    document = fitz.open()
    page = document.new_page(width=400, height=240)
    page.draw_line(start, end, color=(0, 0, 0), width=1.4)
    shape = page.new_shape()
    shape.draw_polyline([end, arms[0], arms[1], end])
    shape.finish(color=None, fill=(0, 0, 0))
    shape.commit()
    document.save(path)
    document.close()


def _builder(pdf: Path, *, arrow_bbox: list[float], arrow_id: str = "raw-arrow", figure_image_path: str = "missing.png") -> PhysicalArrowEvidenceBuilder:
    topology = {
        "figures": [{"figure_id": "fig-a", "page_number": 1, "page_bbox": [0, 0, 400, 240], "image_width": 400, "image_height": 240, "image_path": figure_image_path}],
        "structure_objects": [
            {"structure_object_id": "reactant", "bbox": [20, 60, 70, 140]},
            {"structure_object_id": "product", "bbox": [330, 60, 380, 140]},
        ],
        "arrow_objects": [{"arrow_id": arrow_id, "figure_id": "fig-a", "bbox": arrow_bbox, "page_bbox": arrow_bbox, "direction": "UNKNOWN", "status": "ARROW_RELATION_INFERRED", "evidence_refs": ["raw"]}],
        "figure_reactions": [{"reaction_id": "rxn-a", "figure_id": "fig-a", "arrow_ids": [arrow_id], "reactant_object_ids": ["reactant"], "product_object_ids": ["product"]}],
    }
    templates = [{"template_id": "template-a", "figure_id": "fig-a", "topology_reaction_id": "rxn-a", "evidence_refs": ["template"]}]
    return PhysicalArrowEvidenceBuilder(topology=topology, document_layout={"source_file": str(pdf)}, template_records=templates)


@pytest.mark.parametrize(
    ("start", "end", "arms", "seed", "expected"),
    [
        ((80, 100), (320, 100), ((298, 89), (298, 111)), [70, 85, 330, 115], "LEFT_TO_RIGHT"),
        ((320, 100), (80, 100), ((102, 89), (102, 111)), [70, 85, 330, 115], "RIGHT_TO_LEFT"),
        ((200, 50), (200, 190), ((189, 168), (211, 168)), [185, 40, 215, 200], "TOP_TO_BOTTOM"),
    ],
)
def test_pdf_vector_arrow_evidence_recovers_observed_direction(tmp_path: Path, start, end, arms, seed, expected) -> None:
    pdf = tmp_path / "vector-arrow.pdf"
    _vector_pdf(pdf, start=start, end=end, arms=arms)
    evidence = _builder(pdf, arrow_bbox=seed).build()
    detected = [item for item in evidence["candidates"] if item["candidate_status"] == "ARROW_DETECTED"]
    assert len(detected) == 1
    assert evidence["arrows"][0]["arrow_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
    assert evidence["arrows"][0]["direction"] == expected
    assert evidence["arrows"][0]["arrowhead_bbox"] is not None


def test_shaft_without_observed_head_never_confirms_direction(tmp_path: Path) -> None:
    pdf = tmp_path / "shaft-only.pdf"
    document = fitz.open(); page = document.new_page(width=400, height=240); page.draw_line((80, 100), (320, 100), color=(0, 0, 0), width=1.4); document.save(pdf); document.close()
    evidence = _builder(pdf, arrow_bbox=[70, 85, 330, 115]).build()
    assert evidence["arrows"][0]["arrow_status"] == "ARROW_SHAFT_ONLY"
    assert evidence["arrows"][0]["direction"] == "UNKNOWN"


def test_pdf_page_raster_fallback_recovers_a_local_image_arrow(tmp_path: Path) -> None:
    image_path = tmp_path / "arrow.png"
    image = np.full((240, 400, 3), 255, dtype=np.uint8)
    cv2.line(image, (80, 100), (320, 100), (0, 0, 0), 3)
    cv2.fillConvexPoly(image, np.array([(320, 100), (296, 87), (296, 113)], dtype=np.int32), (0, 0, 0))
    assert cv2.imwrite(str(image_path), image)
    pdf = tmp_path / "embedded-raster-arrow.pdf"
    document = fitz.open(); page = document.new_page(width=400, height=240)
    page.insert_image(fitz.Rect(0, 0, 400, 240), filename=str(image_path))
    document.save(pdf); document.close()

    evidence = _builder(pdf, arrow_bbox=[70, 85, 330, 115]).build()
    detected = [item for item in evidence["candidates"] if item["source_type"] == "IMAGE_GEOMETRY_CANDIDATE" and item["candidate_status"] == "ARROW_DETECTED"]
    assert len(detected) >= 1
    assert any("pdf-page-raster:" in ref for ref in detected[0]["evidence_refs"])
    assert evidence["arrows"][0]["arrow_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
    selected_shaft = [item for item in evidence["refined_shafts"] if item["refinement_status"] == "REFINED_SHAFT_SELECTED"]
    assert len(selected_shaft) == 1
    assert selected_shaft[0]["start_point"][0] < selected_shaft[0]["end_point"][0]
    assert len(evidence["arrowhead_clusters"]) == 1
    assert evidence["associations"][0]["resolution_status"] == "SHAFT_HEAD_ASSOCIATION_CONFIRMED"


def test_thin_page_raster_arrowhead_is_detected_only_with_bilateral_endpoint_evidence(tmp_path: Path) -> None:
    image_path = tmp_path / "thin-arrow.png"
    image = np.full((240, 400, 3), 255, dtype=np.uint8)
    cv2.line(image, (80, 100), (320, 100), (0, 0, 0), 1)
    cv2.fillConvexPoly(image, np.array([(320, 100), (312, 97), (312, 103)], dtype=np.int32), (0, 0, 0))
    assert cv2.imwrite(str(image_path), image)
    pdf = tmp_path / "thin-arrow.pdf"
    document = fitz.open(); document.new_page(width=400, height=240); document.save(pdf); document.close()

    evidence = _builder(pdf, arrow_bbox=[70, 90, 330, 110], figure_image_path=str(image_path)).build()
    assert evidence["arrows"][0]["arrow_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
    assert evidence["arrows"][0]["direction"] == "LEFT_TO_RIGHT"
    assert evidence["arrows"][0]["arrowhead_bbox"] is not None


def test_duplicate_vector_and_raster_head_observations_form_one_cluster(tmp_path: Path) -> None:
    pdf = tmp_path / "vector-arrow.pdf"
    _vector_pdf(pdf, start=(80, 100), end=(320, 100), arms=((298, 89), (298, 111)))
    evidence = _builder(pdf, arrow_bbox=[70, 85, 330, 115]).build()
    assert len(evidence["arrowhead_observations"]) >= 2
    assert len(evidence["arrowhead_clusters"]) == 1
    assert set(evidence["arrowhead_clusters"][0]["source_types"]) == {"IMAGE_ENDPOINT_RASTER", "PDF_VECTOR_PATH"}


def test_close_competing_heads_stay_conflicted_not_direction_confirmed(tmp_path: Path) -> None:
    pdf = tmp_path / "none.pdf"; fitz.open().new_page().parent.save(pdf)
    builder = _builder(pdf, arrow_bbox=[70, 85, 330, 115])
    cluster = builder.clusters()[0]
    shaft = {
        "refined_shaft_id": "shaft-a", "shaft_candidate_id": "shaft-candidate", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"],
        "figure_id": "fig-a", "refined_shaft_bbox": [80, 99, 320, 101], "start_point": [80, 100], "end_point": [320, 100],
        "shaft_length": 240.0, "refinement_status": "REFINED_SHAFT_SELECTED", "evidence_refs": ["shaft"], "source_type": "IMAGE_GEOMETRY_CANDIDATE",
    }
    heads = [
        {"arrowhead_cluster_id": "head-a", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"], "arrowhead_bbox": [310, 90, 320, 110], "tip_point": [320, 100], "orientation_vector": [1.0, 0.0], "confidence": 0.8, "evidence_refs": ["head-a"], "source_types": ["IMAGE_ENDPOINT_RASTER"]},
        {"arrowhead_cluster_id": "head-b", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"], "arrowhead_bbox": [309, 90, 319, 110], "tip_point": [319, 100], "orientation_vector": [1.0, 0.0], "confidence": 0.8, "evidence_refs": ["head-b"], "source_types": ["IMAGE_ENDPOINT_RASTER"]},
    ]
    associations = builder.associate_shafts_and_heads([cluster], [shaft], heads)
    assert any(item["resolution_status"] == "MULTIPLE_ARROW_CONFLICT" for item in associations)
    resolved = builder.resolve([cluster], [], refined_shafts=[shaft], arrowhead_clusters=heads, associations=associations)
    assert resolved[0]["arrow_status"] == "MULTIPLE_ARROW_CONFLICT"


def test_condition_overlap_is_negative_evidence_for_a_nearby_false_head(tmp_path: Path) -> None:
    pdf = tmp_path / "none.pdf"; fitz.open().new_page().parent.save(pdf)
    builder = _builder(pdf, arrow_bbox=[70, 85, 330, 115])
    builder.condition_boxes_by_figure["fig-a"] = [[290, 82, 315, 118]]
    cluster = builder.clusters()[0]
    shaft = {
        "refined_shaft_id": "shaft-a", "shaft_candidate_id": "shaft-candidate", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"],
        "figure_id": "fig-a", "refined_shaft_bbox": [80, 99, 320, 101], "start_point": [80, 100], "end_point": [320, 100],
        "shaft_length": 240.0, "refinement_status": "REFINED_SHAFT_SELECTED", "evidence_refs": ["shaft"], "source_type": "IMAGE_GEOMETRY_CANDIDATE",
    }
    heads = [
        {"arrowhead_cluster_id": "false-text", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"], "arrowhead_bbox": [290, 82, 315, 118], "tip_point": [315, 100], "orientation_vector": [1.0, 0.0], "confidence": 0.9, "evidence_refs": ["condition"], "source_types": ["IMAGE_GEOMETRY_CANDIDATE"]},
        {"arrowhead_cluster_id": "true-head", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"], "arrowhead_bbox": [315, 95, 320, 105], "tip_point": [320, 100], "orientation_vector": [1.0, 0.0], "confidence": 0.8, "evidence_refs": ["head"], "source_types": ["IMAGE_ENDPOINT_RASTER"]},
    ]
    associations = builder.associate_shafts_and_heads([cluster], [shaft], heads)
    false_association = next(item for item in associations if item["arrowhead_cluster_id"] == "false-text")
    true_association = next(item for item in associations if item["arrowhead_cluster_id"] == "true-head")
    assert false_association["text_overlap_penalty"] > 0
    assert true_association["resolution_status"] == "SHAFT_HEAD_ASSOCIATION_CONFIRMED"


def test_hash_bound_template_review_can_confirm_a_unique_pdf_vector_head_near_threshold(tmp_path: Path) -> None:
    """A review may attest to an existing PDF head, but cannot create one."""

    pdf = tmp_path / "none.pdf"; fitz.open().new_page().parent.save(pdf)
    builder = _builder(pdf, arrow_bbox=[70, 85, 330, 115])
    cluster = builder.clusters()[0]
    shaft = {
        "refined_shaft_id": "shaft-a", "shaft_candidate_id": "shaft-candidate", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"],
        "figure_id": "fig-a", "refined_shaft_bbox": [80, 99, 320, 101], "start_point": [80, 100], "end_point": [320, 100],
        "shaft_length": 240.0, "refinement_status": "REFINED_SHAFT_SELECTED", "evidence_refs": ["shaft"], "source_type": "IMAGE_GEOMETRY_CANDIDATE",
    }
    heads = [{
        "arrowhead_cluster_id": "vector-head", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"],
        "arrowhead_bbox": [317, 96, 325, 104], "tip_point": [324.8, 100], "orientation_vector": None,
        "confidence": 0.3, "evidence_refs": ["pdf-vector"], "source_types": ["PDF_VECTOR_PATH"],
    }]

    unresolved = builder.associate_shafts_and_heads([cluster], [shaft], heads)
    assert unresolved[0]["resolution_status"] == "SHAFT_HEAD_ASSOCIATION_UNRESOLVED"

    reviewed = builder.associate_shafts_and_heads([cluster], [shaft], heads, {"template-a"})
    assert reviewed[0]["resolution_status"] == "SHAFT_HEAD_ASSOCIATION_CONFIRMED"
    resolved = builder.resolve([cluster], [], refined_shafts=[shaft], arrowhead_clusters=heads, associations=reviewed)
    assert resolved[0]["arrow_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
    assert resolved[0]["direction"] == "LEFT_TO_RIGHT"


def test_unicode_figure_image_path_is_decoded_without_cv2_path_fallback(tmp_path: Path) -> None:
    image_path = tmp_path / "箭头图.png"
    image = np.full((240, 400, 3), 255, dtype=np.uint8)
    cv2.line(image, (80, 100), (320, 100), (0, 0, 0), 3)
    cv2.fillConvexPoly(image, np.array([(320, 100), (296, 87), (296, 113)], dtype=np.int32), (0, 0, 0))
    assert cv2.imencode(".png", image)[0]
    image_path.write_bytes(cv2.imencode(".png", image)[1].tobytes())
    pdf = tmp_path / "empty.pdf"
    document = fitz.open(); document.new_page(width=400, height=240); document.save(pdf); document.close()

    evidence = _builder(pdf, arrow_bbox=[70, 85, 330, 115], figure_image_path=str(image_path)).build()
    detected = [item for item in evidence["candidates"] if item["source_type"] == "IMAGE_GEOMETRY_CANDIDATE" and item["candidate_status"] == "ARROW_DETECTED"]
    assert detected
    assert any(ref.startswith("figure-image:fig-a:") for ref in detected[0]["evidence_refs"])


def test_same_seed_geometry_is_clustered_once_but_two_templates_conflict(tmp_path: Path) -> None:
    pdf = tmp_path / "none.pdf"; fitz.open().new_page().parent.save(pdf)
    builder = _builder(pdf, arrow_bbox=[70, 85, 330, 115], arrow_id="arrow-a")
    builder.topology["arrow_objects"].append({"arrow_id": "arrow-b", "figure_id": "fig-a", "bbox": [70, 85, 330, 115], "page_bbox": [70, 85, 330, 115], "direction": "UNKNOWN", "status": "ARROW_RELATION_INFERRED", "evidence_refs": ["raw-b"]})
    builder.arrows["arrow-b"] = builder.topology["arrow_objects"][-1]
    builder.topology["figure_reactions"].append({"reaction_id": "rxn-b", "figure_id": "fig-a", "arrow_ids": ["arrow-b"], "reactant_object_ids": ["reactant"], "product_object_ids": ["product"]})
    builder.reactions["rxn-b"] = builder.topology["figure_reactions"][-1]
    builder.template_ids_by_reaction["rxn-b"] = ["template-b"]
    clusters = builder.clusters()
    assert len(clusters) == 1
    assert clusters[0]["candidate_template_ids"] == ["template-a", "template-b"]
    assert builder.resolve(clusters, [])[0]["arrow_status"] == "MULTIPLE_ARROW_CONFLICT"


def test_two_opposite_observed_candidates_are_reversible_not_a_forced_single_direction(tmp_path: Path) -> None:
    pdf = tmp_path / "none.pdf"; fitz.open().new_page().parent.save(pdf)
    builder = _builder(pdf, arrow_bbox=[70, 85, 330, 115])
    cluster = builder.clusters()[0]
    candidates = [
        {"candidate_id": "forward", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"], "candidate_status": "ARROW_DETECTED", "shaft_bbox": [80, 95, 320, 105], "arrowhead_bbox": [300, 90, 320, 110], "vector_path": [[80, 100, 320, 100]], "start_point": [80, 100], "end_point": [320, 100], "direction_vector": [1.0, 0.0], "source_type": "PDF_VECTOR_PATH", "confidence": 1.0, "evidence_refs": ["f"]},
        {"candidate_id": "reverse", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"], "candidate_status": "ARROW_DETECTED", "shaft_bbox": [80, 95, 320, 105], "arrowhead_bbox": [80, 90, 100, 110], "vector_path": [[320, 100, 80, 100]], "start_point": [320, 100], "end_point": [80, 100], "direction_vector": [-1.0, 0.0], "source_type": "PDF_VECTOR_PATH", "confidence": 1.0, "evidence_refs": ["r"]},
    ]
    result = builder.resolve([cluster], candidates)[0]
    assert result["arrow_type"] == "REVERSIBLE"
    assert result["direction"] == "REVERSIBLE"
    assert result["arrow_status"] == "PHYSICAL_ARROW_DETECTED_REVERSIBLE"


def test_observed_arrow_with_nonunique_displayed_sides_preserves_template_role_relation(tmp_path: Path) -> None:
    pdf = tmp_path / "none.pdf"; fitz.open().new_page().parent.save(pdf)
    builder = _builder(pdf, arrow_bbox=[70, 85, 330, 115])
    builder.topology["figure_reactions"][0]["reactant_object_ids"] = ["reactant", "product"]
    builder.reactions["rxn-a"] = builder.topology["figure_reactions"][0]
    cluster = builder.clusters()[0]
    candidate = {
        "candidate_id": "observed", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"],
        "candidate_status": "ARROW_DETECTED", "shaft_bbox": [80, 95, 320, 105], "arrowhead_bbox": [300, 90, 320, 110],
        "vector_path": [[80, 100, 320, 100]], "start_point": [80, 100], "end_point": [320, 100],
        "direction_vector": [1.0, 0.0], "source_type": "PDF_VECTOR_PATH", "confidence": 1.0, "evidence_refs": ["arrow"],
    }
    result = builder.resolve([cluster], [candidate])[0]
    assert result["arrow_status"] == "TEMPLATE_ROLE_ASSOCIATED"
    assert result["release_to_graph"] is False


def test_observed_arrow_with_two_disjoint_reactants_confirms_direction(tmp_path: Path) -> None:
    pdf = tmp_path / "none.pdf"; fitz.open().new_page().parent.save(pdf)
    builder = _builder(pdf, arrow_bbox=[70, 85, 330, 115])
    builder.topology["structure_objects"].append({"structure_object_id": "co-reactant", "bbox": [90, 60, 140, 140]})
    builder.topology["figure_reactions"][0]["reactant_object_ids"] = ["reactant", "co-reactant"]
    builder.reactions["rxn-a"] = builder.topology["figure_reactions"][0]
    cluster = builder.clusters()[0]
    candidate = {
        "candidate_id": "observed", "physical_arrow_cluster_id": cluster["physical_arrow_cluster_id"],
        "candidate_status": "ARROW_DETECTED", "shaft_bbox": [150, 95, 320, 105], "arrowhead_bbox": [300, 90, 320, 110],
        "vector_path": [[150, 100, 320, 100]], "start_point": [150, 100], "end_point": [320, 100],
        "direction_vector": [1.0, 0.0], "source_type": "PDF_VECTOR_PATH", "confidence": 1.0, "evidence_refs": ["arrow"],
    }
    result = builder.resolve([cluster], [candidate])[0]
    assert result["arrow_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
    assert result["direction"] == "LEFT_TO_RIGHT"
