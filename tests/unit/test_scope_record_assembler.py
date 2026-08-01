"""Paper-agnostic contracts for result-line Scope-card assembly."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from chem_workflow.modules.figure_label_resolver.general import build_layout
from chem_workflow.modules.figure_label_resolver.resolver import FigureLabelResolver, FigureLabelSettings
from chem_workflow.modules.figure_label_resolver.scope_record_assembler import ScopeRecordAssembler
from chem_workflow.modules.topology_parser.openchemie_adapter import OpenChemIEImageCandidateResult


def _candidate(text: str, box: list[float], *, confidence: float = 0.98) -> dict[str, object]:
    return {
        "raw_text": text,
        "bbox": box,
        "confidence": confidence,
        "source": "GLOBAL_FIGURE_OCR",
        "preprocess_variant": "GLOBAL_MASKED_RGB",
        "roi_sha256": "a" * 64,
    }


def _structure(identifier: str, box: tuple[float, float, float, float], *, template: bool = False) -> dict[str, object]:
    return {"structure_id": identifier, "segment_id": identifier, "figure_object_id": identifier if template else None, "bbox": box}


def _layout(structures: list[dict[str, object]]) -> dict[str, object]:
    return build_layout(
        figure_id="figure",
        structures=structures,
        topology_reactions=[{"reactant_object_ids": ["template-a"], "product_object_ids": ["template-b"]}],
        exclusion_regions={"arrow_region": [], "condition_region": [], "result_text_region": [], "table_region": []},
    )


def test_result_line_is_split_into_label_metrics_and_footnote_without_series_completion() -> None:
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(
        figure_id="figure", page_number=1,
        candidates=[_candidate("A12 76% yield, >99% ee[a]", [20, 80, 230, 100])],
    )
    assert lines[0]["line_type"] == "INSTANCE_RESULT_LINE"
    assert lines[0]["compound_label"] == "A12"
    assert {token["token_type"] for token in tokens} >= {"compound_label_token", "yield_token", "ee_token", "footnote_token"}
    assert next(token for token in tokens if token["token_type"] == "compound_label_token")["normalized_text"] == "A12"
    assert "A11" not in {str(token["normalized_text"]) for token in tokens}


def test_unspaced_ocr_result_line_and_multiletter_suffix_remain_observed() -> None:
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(
        figure_id="figure", page_number=1,
        candidates=[_candidate("Paa98%yield,97%ee", [20, 80, 220, 100])],
    )
    assert lines[0]["compound_label"] == "Paa"
    assert any(token["token_type"] == "yield_token" and token["raw_text"].strip() == "98%" for token in tokens)
    assert any(token["token_type"] == "ee_token" and token["raw_text"].strip() == "97%" for token in tokens)


def test_standalone_label_on_same_result_baseline_has_its_own_text_bbox() -> None:
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(
        figure_id="figure", page_number=1,
        candidates=[_candidate("Int-4", [20, 80, 62, 100]), _candidate("92% yield", [72, 80, 168, 100])],
    )
    label = next(token for token in tokens if token["token_type"] == "compound_label_token")
    assert lines[0]["compound_label"] == "Int-4"
    assert label["bbox"] == [20.0, 80.0, 62.0, 100.0]
    assert label["bbox_provenance"] == "OCR_WORD_BBOX"


def test_result_line_without_label_is_not_upgraded_to_a_scope_instance() -> None:
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=[_candidate("76% yield", [20, 80, 110, 100])])
    assert lines[0]["line_type"] == "INSTANCE_RESULT_LINE"
    assert not any(token["token_type"] == "compound_label_token" for token in tokens)


def test_split_selectivity_footnote_is_attached_to_the_one_result_line() -> None:
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(
        figure_id="figure",
        page_number=1,
        candidates=[
            _candidate("2y 99% yield, 91% ee", [20, 80, 190, 100]),
            _candidate("eela)", [188, 80, 228, 100]),
        ],
    )
    primary = next(line for line in lines if line["compound_label"] == "2y")
    continuation = next(line for line in lines if line is not primary)
    assert continuation["line_type"] == "FOOTNOTE_LINE"
    footnotes = [token for token in tokens if token["parent_line_id"] == primary["line_id"] and token["token_type"] == "footnote_token"]
    assert [(token["raw_text"], token["normalized_text"]) for token in footnotes] == [("eela)", "[a]")]

    structure = _structure("product", (20, 20, 180, 70))
    outcome = assembler.assemble(
        figure_id="figure", figure_image_path="figure.png", figure_image_sha256="b" * 64,
        lines=lines, tokens=tokens, structures=[structure], layout=_layout([structure]), min_score=0.42, min_margin=0.10,
    )
    assert len(outcome.cards) == 1
    assert outcome.cards[0]["compound_label"] == "2y"
    assert outcome.cards[0]["footnotes"] == ["a"]


def test_compound_name_containing_er_is_not_misclassified_as_result_text() -> None:
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=[_candidate("(R)-Cloperastine", [20, 80, 160, 100])])
    assert lines == []
    assert tokens == []


def test_molecular_atom_text_without_result_metrics_never_becomes_a_scope_line() -> None:
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=[_candidate("Br", [20, 20, 35, 35]), _candidate("OMe", [45, 20, 75, 35])])
    assert lines == []
    assert tokens == []


def test_cards_bind_below_structure_by_global_one_to_one_geometry() -> None:
    structures = [_structure("template-a", (20, 10, 100, 45), template=True), _structure("template-b", (240, 10, 320, 45), template=True), _structure("left", (20, 100, 130, 150)), _structure("right", (230, 100, 340, 150))]
    layout = _layout(structures)
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=[_candidate("X1 80% yield", [30, 164, 135, 184]), _candidate("Y7 81% yield", [240, 164, 345, 184])])
    outcome = assembler.assemble(figure_id="figure", figure_image_path="figure.png", figure_image_sha256="b" * 64, lines=lines, tokens=tokens, structures=structures, layout=layout, min_score=0.42, min_margin=0.10)
    assert {card["structure_object_id"] for card in outcome.cards} == {"left", "right"}
    assert {card["mapping_status"] for card in outcome.cards} == {"INSTANCE_CONFIRMED"}
    assert len({mapping["structure_object_id"] for mapping in outcome.mappings}) == 2


def test_template_result_text_is_kept_out_of_scope_cards() -> None:
    structures = [_structure("template-a", (20, 10, 100, 45), template=True), _structure("template-b", (240, 10, 320, 45), template=True), _structure("instance", (20, 100, 130, 150))]
    layout = _layout(structures)
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=[_candidate("1 95% yield", [30, 55, 130, 75]), _candidate("X1 80% yield", [30, 164, 135, 184])])
    outcome = assembler.assemble(figure_id="figure", figure_image_path="figure.png", figure_image_sha256="b" * 64, lines=lines, tokens=tokens, structures=structures, layout=layout, min_score=0.42, min_margin=0.10)
    assert any(line["line_type"] == "TEMPLATE_LABEL_LINE" for line in outcome.lines)
    assert len(outcome.cards) == 1


def test_result_anchor_without_structure_creates_nonreleasing_redetection_task() -> None:
    structures = [_structure("template-a", (20, 10, 100, 45), template=True), _structure("template-b", (240, 10, 320, 45), template=True)]
    layout = _layout(structures)
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=[_candidate("Z9 80% yield", [430, 260, 535, 280])])
    outcome = assembler.assemble(figure_id="figure", figure_image_path="figure.png", figure_image_sha256="b" * 64, lines=lines, tokens=tokens, structures=structures, layout=layout, min_score=0.42, min_margin=0.10)
    assert outcome.cards[0]["mapping_status"] == "STRUCTURE_MISSING"
    assert outcome.redetection_tasks[0]["requires_real_structure_detector"] is True
    assert outcome.redetection_tasks[0]["requires_crop_qc"] is True
    assert outcome.redetection_tasks[0]["release_to_graph"] is False
    assert outcome.cards[0]["release_to_csv"] is False


def test_census_only_deactivates_evidence_identical_duplicate_not_same_text_in_another_card() -> None:
    structures = [_structure("left", (20, 20, 100, 70)), _structure("right", (220, 20, 300, 70))]
    layout = _layout(structures)
    assembler = ScopeRecordAssembler()
    candidates = [
        _candidate("A1 80% yield", [20, 84, 130, 104]),
        _candidate("A1 80% yield", [21, 84, 131, 104]),  # overlapping same OCR parent/image
        _candidate("A1 80% yield", [220, 84, 330, 104]),  # separate Figure card
    ]
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=candidates)
    census, active = assembler.scope_card_census(figure_id="figure", candidates=candidates, lines=lines, structures=structures, layout=layout)
    assert sum(row["line_type"] == "DUPLICATE_RESULT_LINE" for row in census) == 1
    assert len(active) == 2
    outcome = assembler.assemble(figure_id="figure", figure_image_path="figure.png", figure_image_sha256="b" * 64, lines=active, tokens=tokens, structures=structures, layout=layout, min_score=0.42, min_margin=0.10, census=census, figure_size=(400, 200))
    assert len(outcome.cards) == 2
    assert all(card["release_to_graph"] is False and card["release_to_csv"] is False for card in outcome.cards)
    assert all(card["ready_for_structure_extraction"] is (card["mapping_status"] == "INSTANCE_CONFIRMED") for card in outcome.cards)


def test_card_regions_are_independent_and_missing_detection_is_bounded_to_its_region() -> None:
    structures = [_structure("left", (20, 20, 100, 70))]
    layout = _layout(structures)
    assembler = ScopeRecordAssembler()
    lines, tokens = assembler.result_lines(figure_id="figure", page_number=1, candidates=[_candidate("A1 80% yield", [20, 84, 130, 104]), _candidate("B2 81% yield", [220, 84, 330, 104])])
    outcome = assembler.assemble(figure_id="figure", figure_image_path="figure.png", figure_image_sha256="b" * 64, lines=lines, tokens=tokens, structures=structures, layout=layout, min_score=0.42, min_margin=0.10, figure_size=(400, 200))
    missing = next(card for card in outcome.cards if card["mapping_status"] == "STRUCTURE_MISSING")
    task = outcome.redetection_tasks[0]
    assert task["card_region_id"] == missing["card_region_id"]
    assert task["card_region"] == missing["card_region"]
    assert all(region["bbox"][0] < region["bbox"][2] and region["bbox"][1] < region["bbox"][3] for region in outcome.card_regions)


def test_census_classifies_noninstance_text_without_creating_cards() -> None:
    structures = [_structure("template", (20, 20, 100, 70), template=True)]
    layout = _layout(structures)
    assembler = ScopeRecordAssembler()
    candidates = [
        _candidate("[a]", [10, 100, 30, 116]),
        _candidate("Cu catalyst", [110, 20, 190, 40]),
        _candidate("Br", [30, 40, 45, 55]),
    ]
    lines, _ = assembler.result_lines(figure_id="figure", page_number=1, candidates=candidates)
    census, active = assembler.scope_card_census(
        figure_id="figure", candidates=candidates, lines=lines, structures=structures, layout=layout,
        condition_boxes=[(100, 10, 200, 50)],
    )
    assert {row["line_type"] for row in census} >= {"FOOTNOTE_LINE", "CONDITION_LINE", "OCR_FRAGMENT"}
    assert active == []


class _FixtureRedetector:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []

    def extract(self, request: dict[str, object]) -> OpenChemIEImageCandidateResult:
        self.requests.append(dict(request))
        return OpenChemIEImageCandidateResult(
            status="CANDIDATES_PARTIAL", backend={"name": "fixture-moldetect", "status": "CANDIDATES_PARTIAL"},
            structure_regions=[{"bbox": [10, 12, 58, 54], "score": 0.8}], arrows=[], condition_regions=[], label_observations=[], reaction_candidates=[], issues=[],
        )


def test_result_anchor_redetection_uses_a_real_detector_boundary_and_stays_pending_qc(tmp_path) -> None:
    image_path = tmp_path / "figure.png"
    Image.new("RGB", (240, 180), "white").save(image_path)
    provider = _FixtureRedetector()
    resolver = FigureLabelResolver(
        FigureLabelSettings(Path("layout.json"), Path("topology.json")),
        structure_redetect_provider=provider,
    )
    task = {
        "task_id": "redetect-1", "figure_id": "figure", "search_bbox": [80, 50, 170, 130],
        "status": "STRUCTURE_MISSING_REVIEW_REQUIRED", "requires_real_structure_detector": True,
    }
    candidates = resolver._redetect_from_result_anchors(
        figure={"image_path": str(image_path)}, tasks=[task], output_dir=tmp_path / "redetection",
    )
    assert len(provider.requests) == 1
    assert candidates[0]["redetected_pending_qc"] is True
    assert candidates[0]["bbox"] == (90.0, 62.0, 138.0, 104.0)
    assert task["status"] == "STRUCTURE_REDETECTED_FROM_RESULT_ANCHOR"
    assert task["requires_crop_qc"] is True
