import json
from pathlib import Path

from chem_workflow.modules.semantic_parser import OpenChemIESemanticParser, TextSemanticSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


def test_text_semantic_adapter_preserves_evidence_and_explicit_statuses(tmp_path, default_config) -> None:
    fixture = Path(__file__).resolve().parents[1] / "fixtures" / "semantic" / "document_layout.json"
    context = RunContext("semantic-fixture", tmp_path / "semantic-fixture", default_config)
    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=fixture)).run(
        context=context,
        dependencies={},
        input_fingerprint="semantic-fixture",
    )

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    data = result.artifact["data"]
    assert Path(data["semantic_output_path"]).is_file()
    assert data["candidate_backend"]["status"] == "NOT_CONFIGURED"
    assert {record["source_block_id"] for record in data["evidence_records"]} >= {"text-forward", "text-reverse", "table-ligand"}

    forward = next(event for event in data["reaction_events"] if event["source_blocks"][0] == "text-forward")
    assert forward["reactant_labels"] == ["2a"]
    assert forward["product_labels"] == ["3a"]
    assert forward["reaction_type"] == "hydrogenation"
    assert forward["conditions"]["temperature_c"] == 80.0
    assert forward["conditions"]["pressure_atm"] == 70.0
    assert forward["conditions"]["inherited_from"]
    assert forward["metal"] == ["Cu"]
    assert forward["ligand"] == ["DTBM-GarPhos"]
    assert forward["field_confidences"]["conditions.temperature_c"]["status"] == "INHERITED_STANDARD_CONDITION"

    reverse = next(event for event in data["reaction_events"] if event["source_blocks"][0] == "text-reverse")
    assert reverse["reactant_labels"] == ["5a"]
    assert reverse["product_labels"] == ["4a"]
    assert reverse["ligand"] == ["L1"]
    assert reverse["solvents"] == ["THF"]
    assert reverse["conditions"]["time_h"] == 1.0
    assert reverse["conditions"]["yield_percent"] == 90.0
    assert reverse["figure_refs"] == ["Figure 2"]

    unresolved = next(event for event in data["reaction_events"] if event["source_blocks"][0] == "text-coref")
    assert unresolved["status"] == "COREFERENCE_UNRESOLVED"
    assert unresolved["product_labels"] == []
    assert not any(event["source_blocks"][0] == "text-discussion" for event in data["reaction_events"])
    assert any(issue["code"] == "COREFERENCE_UNRESOLVED" for issue in result.artifact["issues"])
    assert any(issue["code"] == "ROLE_UNRESOLVED" for issue in result.artifact["issues"])


def test_malformed_public_layout_fails_instead_of_emitting_empty_success(tmp_path, default_config) -> None:
    malformed = tmp_path / "malformed_layout.json"
    malformed.write_text('{"document_id":"bad","pages":[]}', encoding="utf-8")
    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=malformed)).run(
        context=RunContext("malformed-semantic", tmp_path / "malformed-semantic", default_config),
        dependencies={},
        input_fingerprint="malformed",
    )

    assert result.status is ModuleStatus.FAILED
    assert result.artifact["data"]["document_status"] == "NO_REACTION_EVIDENCE"
    assert result.artifact["issues"][0]["code"] == "MODULE_EXCEPTION"


def test_paper05_numeric_relations_reach_evidence_bound_reaction_events(tmp_path, default_config) -> None:
    layout = tmp_path / "paper05-numeric-relations.json"
    layout.write_text(
        """{
          "document_id": "paper05-regression",
          "pages": [{
            "page_number": 2,
            "text_blocks": [
              {
                "block_id": "paper05-fragment", "block_type": "TEXT", "page_number": 2,
                "bbox": [20, 100, 500, 180], "reading_order_index": 1,
                "source_type": "MINERU_CONTENT_LIST",
                "content": "Fragment connection of silyl enol ether 3 and aldehyde 7 was realized via a Mukaiyama aldol reaction by treatment with TiCl, delivering the aldol product 26 as a single, unassigned diastereomer on a 200 mg scale in 59% yield (Scheme 4)."
              },
              {
                "block_id": "paper05-cyclization", "block_type": "TEXT", "page_number": 2,
                "bbox": [20, 200, 500, 280], "reading_order_index": 2,
                "source_type": "MINERU_CONTENT_LIST",
                "content": "A radical cyclization cascade of epoxynitrile 5 upon treatment with titanocene (III) chloride produced tricyclic ketone 4."
              }
            ],
            "captions": [],
            "table_blocks": []
          }]
        }""",
        encoding="utf-8",
    )

    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=layout)).run(
        context=RunContext("paper05-numeric-relations", tmp_path / "paper05-run", default_config),
        dependencies={},
        input_fingerprint="paper05-numeric-relations",
    )

    assert result.status is ModuleStatus.SUCCESS
    data = result.artifact["data"]
    assert data["parser_version"] == "openchemie-text-adapter-1.8.0"
    events = {event["source_blocks"][0]: event for event in data["reaction_events"]}
    assert events["paper05-fragment"]["reactant_labels"] == ["3", "7"]
    assert events["paper05-fragment"]["product_labels"] == ["26"]
    assert events["paper05-fragment"]["figure_refs"] == ["Scheme 4"]
    assert events["paper05-cyclization"]["reactant_labels"] == ["5"]
    assert events["paper05-cyclization"]["product_labels"] == ["4"]

    fragment_mentions = {
        mention["compound_label"]
        for mention in data["compound_mentions"]
        if mention["source_block_id"] == "paper05-fragment"
    }
    assert fragment_mentions == {"3", "7", "26"}
    fragment_event = events["paper05-fragment"]
    assert fragment_event["evidence_refs"]
    assert fragment_event["field_confidences"]["reactant_labels"]["evidence_refs"] == fragment_event["evidence_refs"]


def test_event_display_references_are_relation_local_unique_and_adjacent_only(tmp_path, default_config) -> None:
    layout = tmp_path / "local-display-layout.json"
    blocks = [
        {
            "block_id": "two-events", "block_type": "TEXT", "page_number": 1,
            "bbox": [10, 10, 500, 80], "reading_order_index": 1,
            "source_type": "MINERU_CONTENT_LIST",
            "content": "Compound 2a afforded product 3a (Scheme 1). Compound 4a afforded product 5a (Scheme 2).",
        },
        {
            "block_id": "adjacent-display", "block_type": "TEXT", "page_number": 1,
            "bbox": [10, 90, 500, 150], "reading_order_index": 2,
            "source_type": "MINERU_CONTENT_LIST",
            "content": "Compound 6a afforded product 7a. Scheme 4.",
        },
        {
            "block_id": "table-event", "block_type": "TEXT", "page_number": 1,
            "bbox": [10, 160, 500, 220], "reading_order_index": 3,
            "source_type": "MINERU_CONTENT_LIST",
            "content": "Compound 8a afforded product 9a (Table 3).",
        },
        {
            "block_id": "ambiguous-display", "block_type": "TEXT", "page_number": 1,
            "bbox": [10, 230, 500, 290], "reading_order_index": 4,
            "source_type": "MINERU_CONTENT_LIST",
            "content": "Compound 10a afforded product 11a (Scheme 5, Table 4).",
        },
    ]
    layout.write_text(
        json.dumps({
            "document_id": "local-display-paper",
            "pages": [{"page_number": 1, "text_blocks": blocks, "captions": [], "table_blocks": []}],
        }),
        encoding="utf-8",
    )

    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=layout)).run(
        context=RunContext("local-display", tmp_path / "local-display-run", default_config),
        dependencies={},
        input_fingerprint="local-display",
    )
    events = {
        (tuple(event["reactant_labels"]), tuple(event["product_labels"])): event
        for event in result.artifact["data"]["reaction_events"]
    }

    assert events[(("2a",), ("3a",))]["figure_refs"] == ["Scheme 1"]
    assert events[(("4a",), ("5a",))]["figure_refs"] == ["Scheme 2"]
    assert events[(("6a",), ("7a",))]["figure_refs"] == ["Scheme 4"]
    assert events[(("8a",), ("9a",))]["figure_refs"] == []
    assert events[(("8a",), ("9a",))]["table_refs"] == ["Table 3"]
    assert events[(("10a",), ("11a",))]["figure_refs"] == []
    assert events[(("10a",), ("11a",))]["table_refs"] == []
    assert any(issue["code"] == "DISPLAY_REFERENCE_AMBIGUOUS" for issue in result.artifact["issues"])


def test_text_relation_uses_a_normalizer_recorded_scheme_group_caption(tmp_path, default_config) -> None:
    """A prose-only 2a -> 3a event can cite a split Scheme, never a guessed panel."""

    layout = tmp_path / "grouped-scheme-layout.json"
    layout.write_text(
        """{
          "document_id": "grouped-scheme-paper",
          "pages": [{
            "page_number": 1,
            "text_blocks": [{
              "block_id": "text-relation", "block_type": "TEXT", "page_number": 1,
              "bbox": [50, 420, 400, 450], "reading_order_index": 10,
              "source_type": "MINERU_CONTENT_LIST", "content": "Compound 3a was obtained from 2a."
            }],
            "captions": [{
              "block_id": "caption-scheme-1", "block_type": "CAPTION", "page_number": 1,
              "bbox": [50, 370, 300, 395], "reading_order_index": 9,
              "source_type": "MINERU_CONTENT_LIST", "content": "Scheme 1. Reaction overview.",
              "associated_block_ids": ["figure-1a", "figure-1b", "figure-1c"],
              "association_method": "SCHEME_GROUP_SPATIAL", "association_status": "MATCHED"
            }],
            "table_blocks": []
          }]
        }""",
        encoding="utf-8",
    )
    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=layout)).run(
        context=RunContext("semantic-grouped-scheme", tmp_path / "semantic-grouped-scheme", default_config),
        dependencies={},
        input_fingerprint="grouped-scheme",
    )

    event = result.artifact["data"]["reaction_events"][0]
    assert event["reactant_labels"] == ["2a"]
    assert event["product_labels"] == ["3a"]
    assert event["figure_refs"] == ["Scheme 1"]
    assert len(event["evidence_refs"]) == 2


def test_global_reaction_contract_merges_explicit_model_substrate_with_outcome(tmp_path, default_config) -> None:
    """The article contract retains 1a + 2a -> 3a before any image search."""

    layout = tmp_path / "global-contract-layout.json"
    layout.write_text(
        """{
          "document_id": "global-contract-paper",
          "pages": [{
            "page_number": 2,
            "text_blocks": [
              {
                "block_id": "text-outcome", "block_type": "TEXT", "page_number": 2,
                "bbox": [20, 300, 500, 340], "reading_order_index": 10,
                "source_type": "MINERU_CONTENT_LIST",
                "content": "When diaryliodonium salt 2a was employed, the reaction afforded desired product 3a (Scheme 1)."
              },
              {
                "block_id": "text-model-substrate", "block_type": "TEXT", "page_number": 2,
                "bbox": [20, 350, 500, 410], "reading_order_index": 11,
                "source_type": "MINERU_CONTENT_LIST",
                "content": "For enantioselective hydroarylation, we evaluated 2a using enamide (1a) as the model substrate."
              }
            ],
            "captions": [],
            "table_blocks": []
          }]
        }""",
        encoding="utf-8",
    )
    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=layout)).run(
        context=RunContext("global-contract", tmp_path / "global-contract", default_config),
        dependencies={},
        input_fingerprint="global-contract",
    )

    assert result.status is ModuleStatus.SUCCESS
    event = result.artifact["data"]["reaction_events"][0]
    assert event["reactant_labels"] == ["1a", "2a"]
    assert event["product_labels"] == ["3a"]
    assert event["reaction_type"] == "hydroarylation"
    assert set(event["source_blocks"]) == {"text-outcome", "text-model-substrate"}
    assert len(event["field_confidences"]["reactant_labels"]["evidence_refs"]) == 2
    assert result.artifact["data"]["status_summary"]["GLOBAL_TEMPLATE_ROLE_ENRICHED"] == 1


def test_screening_variant_semantics_inherit_only_the_confirmed_model_target(tmp_path, default_config) -> None:
    """Textual reagent replacements remain non-releasing outcome variants."""

    layout = tmp_path / "screening-variants-layout.json"
    layout.write_text(
        """{
          "document_id": "screening-variants-paper",
          "pages": [{
            "page_number": 2,
            "text_blocks": [
              {
                "block_id": "text-outcome", "block_type": "TEXT", "page_number": 2,
                "bbox": [20, 300, 500, 340], "reading_order_index": 10,
                "source_type": "MINERU_CONTENT_LIST",
                "content": "When diaryliodonium salt 2a was employed, the reaction afforded desired product 3a (Table 1)."
              },
              {
                "block_id": "text-screen", "block_type": "TEXT", "page_number": 2,
                "bbox": [20, 350, 500, 490], "reading_order_index": 11,
                "source_type": "MINERU_CONTENT_LIST",
                "content": "We evaluated 2a using enamide (1a) as the model substrate. Replacing tetrafluoroborate anion (2a) with triflate (2b) or chloride (2c) completely suppressed the reaction (entry 4). Only the iodonium salts with fluoride-containing anions exhibited reactivity with high enantioselectivity (entry 5). An unsymmetrical iodonium salt with a trimethoxybenzene dummy ligand $( 2 \\\\mathbf { e } )$ delivered similar reactivity (entry 6). In contrast, a mesityl dummy ligand (2f) resulted in decreased yield and selectivity (entry 7)."
              }
            ],
            "captions": [],
            "table_blocks": []
          }]
        }""",
        encoding="utf-8",
    )
    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=layout)).run(
        context=RunContext("screening-variants", tmp_path / "screening-variants", default_config),
        dependencies={},
        input_fingerprint="screening-variants",
    )

    assert result.status is ModuleStatus.SUCCESS
    data = result.artifact["data"]
    families = data["reaction_families"]
    assert len(families) == 1
    assert families[0]["model_reactant_labels"] == ["1a"]
    assert families[0]["base_reagent_label"] == "2a"
    assert families[0]["target_product_label"] == "3a"
    assert not families[0]["release_to_graph"]
    assert not families[0]["release_to_csv"]

    variants = {row["variant_reagent_label"]: row for row in data["screening_reaction_variants"] if row["variant_reagent_label"]}
    assert variants["2b"]["outcome_status"] == "REACTION_SUPPRESSED"
    assert variants["2c"]["outcome_status"] == "REACTION_SUPPRESSED"
    assert variants["2e"]["outcome_status"] == "SIMILAR_REACTIVITY"
    assert variants["2f"]["outcome_status"] == "DECREASED_YIELD_AND_SELECTIVITY"
    assert any(
        mention["compound_label"] == "2e"
        and mention["mention_text"] == "2 \\mathbf { e }"
        for mention in data["compound_mentions"]
    )
    for variant in variants.values():
        assert variant["model_reactant_labels"] == ["1a"]
        assert variant["target_product_label"] == "3a"
        assert variant["product_relation"] == "MODEL_TARGET_INHERITED_NOT_OBSERVED"
        assert variant["status"] == "VARIANT_SEMANTICS_CONFIRMED"
        assert not variant["release_to_graph"]
        assert not variant["release_to_csv"]

    unresolved = [row for row in data["screening_reaction_variants"] if row["variant_reagent_label"] is None]
    assert len(unresolved) == 1
    assert unresolved[0]["variant_descriptor"] == "iodonium salts with fluoride-containing anions"
    assert unresolved[0]["status"] == "VARIANT_LABEL_UNRESOLVED"


def test_text_semantics_emits_symbol_definition_provenance(tmp_path, default_config) -> None:
    layout = tmp_path / "layout.json"
    layout.write_text(
        """{
          "document_id": "symbol-paper",
          "pages": [{
            "page_number": 3,
            "text_blocks": [{
              "block_id": "text-ar",
              "block_type": "TEXT",
              "page_number": 3,
              "bbox": [120, 650, 260, 680],
              "reading_order_index": 1,
              "source_type": "MINERU_CONTENT_LIST",
              "content": "where Ar = Ph"
            }],
            "captions": [],
            "table_blocks": []
          }]
        }""",
        encoding="utf-8",
    )
    result = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=layout)).run(
        context=RunContext("symbol-text", tmp_path / "symbol-text", default_config),
        dependencies={},
        input_fingerprint="symbol-text",
    )

    row = result.artifact["data"]["symbol_definitions"][0]
    assert row["normalized_symbol"] == "Ar"
    assert row["resolved_value"] == "phenyl"
    assert row["resolved_smiles"] == "c1ccccc1"
    assert row["provenance"][0]["page"] == 3
    assert row["provenance"][0]["text_bbox"] == [120, 650, 260, 680]
