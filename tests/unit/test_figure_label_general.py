"""Generic contracts for Figure label layout and global matching.

These fixtures intentionally contain no publication identifier, page number,
or assumed compound series.  They test visual evidence mechanics only.
"""

from __future__ import annotations

from chem_workflow.modules.figure_label_resolver.general import (
    build_exclusion_masks,
    build_layout,
    classify_label,
    generate_label_rois,
    looks_like_condition_text,
    normalise_label,
    resolve_global_mapping,
    sequence_hints,
)
from chem_workflow.modules.figure_label_resolver.resolver import FigureLabelResolver


def _structure(identifier: str, box: tuple[float, float, float, float], *, object_id: str | None = None) -> dict[str, object]:
    return {"structure_id": identifier, "segment_id": identifier, "figure_object_id": object_id or identifier, "bbox": box}


def _label(identifier: str, text: str, box: tuple[float, float, float, float], *, candidates: list[str] | None = None, status: str = "DIRECT_OCR_CONFIRMED") -> dict[str, object]:
    return {"label_id": identifier, "figure_id": "figure", "raw_text": text, "normalized_text": text, "label_type": "COMPOUND_LABEL", "bbox": box, "candidate_structure_ids": candidates or [], "evidence_status": status, "evidence_refs": [f"evidence:{identifier}"]}


def _layout(structures: list[dict[str, object]]) -> dict[str, object]:
    return build_layout(figure_id="figure", structures=structures, topology_reactions=[], exclusion_regions={"arrow_region": [], "condition_region": [], "result_text_region": [], "table_region": []})


def test_review_queue_externalizes_repeated_figure_context_with_hashes(tmp_path) -> None:
    items = [{
        "review_id": "review-1",
        "figure_id": "figure",
        "layout": {"figure_id": "figure", "objects": [{"structure_object_id": "s1"}]},
        "rejected_ocr_words": [{"raw_text": "condition", "bbox": [1, 2, 3, 4]}],
        "reason": "LABEL_UNRESOLVED",
    }]
    compact = FigureLabelResolver._compact_review_items(
        items,
        layout_path=tmp_path / "figure_layout.json",
        layout_sha256="a" * 64,
        audit_path=tmp_path / "figure_label_resolution_report.json",
        audit_sha256="b" * 64,
    )
    row = compact[0]
    assert "layout" not in row
    assert "rejected_ocr_words" not in row
    assert row["layout_ref"] == {"path": str((tmp_path / "figure_layout.json").resolve()), "sha256": "a" * 64, "figure_id": "figure"}
    assert row["figure_audit_ref"] == {"path": str((tmp_path / "figure_label_resolution_report.json").resolve()), "sha256": "b" * 64, "figure_id": "figure"}
    assert row["review_context_version"] == "SIDECAR_REFERENCES_V1"


def test_labels_below_a_structure_get_a_bounded_bottom_roi() -> None:
    rois = generate_label_rois(structures=[_structure("s", (40, 40, 100, 80))], width=220, height=180, exclusions=[])
    bottom = next(row for row in rois if row["direction"] == "BOTTOM")
    assert bottom["bbox"][1] < 80 < bottom["bbox"][3]
    assert bottom["structure_id"] == "s"


def test_vertically_overlapping_neighbour_does_not_collapse_bottom_roi() -> None:
    structures = [_structure("target", (40, 40, 100, 120)), _structure("overlap", (140, 70, 200, 150)), _structure("next_row", (40, 220, 100, 280))]
    rois = generate_label_rois(structures=structures, width=280, height=360, exclusions=[])
    bottom = next(row for row in rois if row["structure_id"] == "target" and row["direction"] == "BOTTOM")
    assert bottom["bbox"][3] > 120


def test_labels_above_a_structure_can_be_globally_bound() -> None:
    structures = [_structure("s", (80, 80, 140, 130))]
    mapping, unresolved = resolve_global_mapping(labels=[_label("above", "A1", (100, 55, 120, 70), candidates=["s"])], structures=structures, layout=_layout(structures), min_score=0.2, min_margin=0.05)
    assert mapping[0]["mapping_status"] == "MAPPING_CONFIRMED"
    assert not unresolved


def test_multiline_multicolumn_layout_is_inferred_from_geometry() -> None:
    structures = [_structure("a", (10, 10, 40, 40)), _structure("b", (90, 10, 120, 40)), _structure("c", (10, 90, 40, 120)), _structure("d", (90, 90, 120, 120))]
    layout = _layout(structures)
    objects = {row["structure_object_id"]: row for row in layout["objects"]}
    assert objects["a"]["row_id"] == objects["b"]["row_id"]
    assert objects["a"]["row_id"] != objects["c"]["row_id"]


def test_yield_and_ee_text_are_not_compound_labels() -> None:
    structures = [_structure("s", (0, 0, 50, 50))]
    assert classify_label(raw_text="92% yield", normalized=None, box=(55, 55, 100, 70), structures=structures, regions={"condition_region": []}) == "RESULT_TEXT"
    assert classify_label(raw_text="97% ee", normalized=None, box=(55, 55, 100, 70), structures=structures, regions={"condition_region": []}) == "RESULT_TEXT"


def test_ocr_damaged_temperature_and_duration_is_condition_text_not_a_label() -> None:
    raw = "35'C)24h"
    assert looks_like_condition_text(raw) is True
    assert normalise_label(raw) == (None, "CONDITION_TEXT")
    assert classify_label(raw_text=raw, normalized=None, box=(55, 55, 120, 70), structures=[], regions={"condition_region": []}) == "CONDITION_TEXT"


def test_two_structures_competing_for_one_label_have_one_global_winner() -> None:
    structures = [_structure("left", (0, 0, 40, 40)), _structure("right", (80, 0, 120, 40))]
    mapping, _ = resolve_global_mapping(labels=[_label("single", "X1", (88, 46, 106, 60), candidates=["left", "right"])], structures=structures, layout=_layout(structures), min_score=0.2, min_margin=0.01)
    assert mapping[0]["mapping_status"] == "MAPPING_CONFIRMED"
    assert mapping[0]["segment_id"] == "right"


def test_duplicate_ocr_of_the_same_label_blocks_formal_mapping() -> None:
    structures = [_structure("left", (0, 0, 40, 40)), _structure("right", (80, 0, 120, 40))]
    labels = [_label("one", "X1", (8, 45, 25, 58), candidates=["left"]), _label("two", "X1", (88, 45, 105, 58), candidates=["right"])]
    mapping, unresolved = resolve_global_mapping(labels=labels, structures=structures, layout=_layout(structures), min_score=0.2, min_margin=0.01)
    assert {row["mapping_status"] for row in mapping} == {"MAPPING_CONFLICT"}
    assert len(unresolved) == 2


def test_missing_number_is_not_created_from_visible_neighbours() -> None:
    labels = [{"normalized_text": "A1"}, {"normalized_text": "A3"}]
    hints = sequence_hints(labels)
    assert "A2" not in {value for values in hints.values() for value in values}


def test_noncontinuous_labels_remain_observed_not_repaired() -> None:
    assert normalise_label("Q1") == ("Q1", "GENERIC_LABEL_TOKEN")
    assert normalise_label("Q9") == ("Q9", "GENERIC_LABEL_TOKEN")


def test_visible_label_joined_to_equivalents_annotation_retains_only_its_leading_token() -> None:
    assert normalise_label("2a/(2.5equiv)") == ("2a", "LEADING_LABEL_WITH_QUANTIFIER")


def test_equivalents_qualified_label_requests_a_direct_token_confirmation_crop() -> None:
    result = FigureLabelResolver._composite_label_prefix("2a/(2.5equiv)")
    assert result is not None
    assert result[0] == "2a"


def test_nested_token_confirmation_merges_with_its_global_ocr_observation() -> None:
    def candidate(raw: str, box: tuple[float, float, float, float], confidence: float, variant: str) -> dict[str, object]:
        return {
            "raw_text": raw,
            "normalized_text": "2a",
            "rule_match": "GENERIC_LABEL_TOKEN",
            "rejection_reason": None,
            "bbox": box,
            "confidence": confidence,
            "source": "GLOBAL_FIGURE_OCR",
            "preprocess_variant": variant,
            "roi_path": "fixture://ocr.png",
            "roi_sha256": "fixture",
            "roi_bbox": [0, 0, 100, 20],
            "candidate_structure_ids": [],
        }

    labels = FigureLabelResolver._aggregate(
        "figure",
        1,
        [
            candidate("2a/(2.5equiv)", (0, 0, 100, 20), 0.42, "GLOBAL_MASKED_RGB"),
            candidate("2a", (1, 1, 22, 18), 0.99, "GLOBAL_TEXT_TOKEN_CONFIRMATION"),
        ],
        structures=[],
        regions={"condition_region": []},
    )

    assert len(labels) == 1
    assert labels[0]["normalized_text"] == "2a"
    assert labels[0]["evidence_status"] == "MULTIVARIANT_OCR_CONFIRMED"


def test_multiletter_suffix_is_a_generic_visible_token() -> None:
    assert normalise_label("Paa") == ("Paa", "GENERIC_LABEL_TOKEN")


def test_atom_label_resembling_compound_label_is_classified_from_structure_overlap() -> None:
    structures = [_structure("s", (10, 10, 80, 80))]
    assert classify_label(raw_text="Cl", normalized="Cl", box=(30, 30, 40, 40), structures=structures, regions={"condition_region": []}) == "ATOM_LABEL"


def test_non_element_text_inside_a_structure_is_never_a_compound_label() -> None:
    structures = [_structure("s", (10, 10, 80, 80))]
    assert classify_label(raw_text="OMe", normalized="OMe", box=(35, 35, 58, 48), structures=structures, regions={"condition_region": []}) == "STRUCTURE_TEXT"


def test_external_substituent_text_is_not_promoted_when_attached_to_structure_edge() -> None:
    structures = [_structure("s", (10, 10, 110, 90))]
    # The topology box ends at the bond; the printed atom/substituent sits just
    # outside it.  This must be classified from visual attachment, not by an
    # assumed compound-label grammar.
    assert classify_label(raw_text="Br", normalized="Br", box=(112, 38, 126, 51), structures=structures, regions={"condition_region": []}) == "ATOM_LABEL"
    assert classify_label(raw_text="OMe", normalized="OMe", box=(112, 57, 138, 70), structures=structures, regions={"condition_region": []}) == "STRUCTURE_TEXT"


def test_terminal_substituent_outside_molecular_bbox_is_not_promoted() -> None:
    structures = [_structure("s", (10, 10, 570, 390))]
    # The gap represents an omitted terminal bond; the vertical projections
    # still show that the text is attached to the molecular drawing.
    assert classify_label(raw_text="Me", normalized="Me", box=(625, 100, 690, 148), structures=structures, regions={"condition_region": []}) == "STRUCTURE_TEXT"


def test_detached_label_remains_available_after_structure_text_filtering() -> None:
    structures = [_structure("s", (10, 10, 110, 90))]
    assert classify_label(raw_text="A1", normalized="A1", box=(45, 118, 64, 132), structures=structures, regions={"condition_region": []}) == "COMPOUND_LABEL"


def test_unanchored_chemical_short_text_is_held_for_review_not_promoted() -> None:
    assert classify_label(raw_text="OMe", normalized="OMe", box=(200, 200, 228, 215), structures=[], regions={"condition_region": []}) == "UNKNOWN_TEXT"


def test_global_text_mask_is_derived_from_observed_structure_and_annotation_regions() -> None:
    masks = build_exclusion_masks(
        structures=[_structure("s", (20, 20, 80, 70))],
        regions={"arrow_region": [[90, 40, 150, 44]], "condition_region": [[90, 10, 160, 35]], "result_text_region": [[90, 55, 150, 75]], "table_region": []},
        native_text_boxes=[(5, 5, 18, 12)],
        width=200,
        height=100,
    )
    assert {row["mask_type"] for row in masks} >= {"MOLECULAR_STRUCTURE", "ARROW", "CONDITION", "RESULT_TEXT", "PDF_NATIVE_TEXT"}


def test_layout_records_label_baseline_without_using_it_as_a_label_identity() -> None:
    structures = [_structure("left", (0, 0, 40, 40)), _structure("right", (80, 0, 120, 40))]
    layout = build_layout(
        figure_id="figure",
        structures=structures,
        topology_reactions=[],
        exclusion_regions={"arrow_region": [], "condition_region": [], "result_text_region": [], "table_region": []},
        text_boxes=[_label("one", "A1", (8, 48, 28, 60)), _label("two", "B1", (88, 48, 108, 60))],
    )
    assert layout["regions"]["label_baselines"]
    assert all(row["label_baseline"] is not None for row in layout["objects"])


def test_mechanism_like_figure_without_reaction_stays_outside_scope_layout() -> None:
    layout = _layout([_structure("m1", (0, 0, 40, 40)), _structure("m2", (80, 0, 120, 40))])
    assert layout["layout_type"] == "MIXED_OR_MECHANISM"


def test_multiple_independent_series_are_not_collapsed() -> None:
    structures = [_structure("a", (0, 0, 40, 40)), _structure("b", (80, 0, 120, 40))]
    labels = [_label("a", "A1", (10, 45, 30, 58), candidates=["a"]), _label("b", "B1", (90, 45, 110, 58), candidates=["b"])]
    mapping, unresolved = resolve_global_mapping(labels=labels, structures=structures, layout=_layout(structures), min_score=0.2, min_margin=0.01)
    assert {row["compound_label"] for row in mapping} == {"A1", "B1"}
    assert not unresolved


def test_structure_adjacent_ocr_cannot_bind_a_neighbouring_structure() -> None:
    structures = [_structure("left", (0, 0, 40, 40)), _structure("right", (120, 0, 160, 40))]
    mapping, _ = resolve_global_mapping(labels=[_label("label", "K2", (130, 46, 150, 60), candidates=["left"])], structures=structures, layout=_layout(structures), min_score=0.2, min_margin=0.01)
    assert mapping[0]["segment_id"] == "left"


def test_geometry_can_confirm_a_low_confidence_ocr_observation_without_changing_text() -> None:
    structures = [_structure("s", (0, 0, 50, 50))]
    label = _label("low", "R7", (12, 56, 33, 68), candidates=["s"])
    label["confidence"] = 0.12
    mapping, _ = resolve_global_mapping(labels=[label], structures=structures, layout=_layout(structures), min_score=0.2, min_margin=0.01)
    assert mapping[0]["mapping_status"] == "MAPPING_CONFIRMED"
    assert mapping[0]["compound_label"] == "R7"


def test_evidence_conflict_enters_review_instead_of_ai_invention() -> None:
    structures = [_structure("s", (0, 0, 50, 50))]
    mapping, unresolved = resolve_global_mapping(labels=[_label("conflict", "Z1", (12, 56, 33, 68), candidates=["s"], status="LABEL_CONFLICT")], structures=structures, layout=_layout(structures), min_score=0.2, min_margin=0.01)
    assert mapping[0]["mapping_status"] == "MAPPING_CONFLICT"
    assert unresolved[0]["reason"] == "DUPLICATE_LABEL_EVIDENCE"
