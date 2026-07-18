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
