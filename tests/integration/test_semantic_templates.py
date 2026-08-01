from chem_workflow.modules.semantic_parser import OpenChemIESemanticParser, TextSemanticSettings
from chem_workflow.modules.semantic_parser.openchemie_adapter import OpenChemIECandidateResult
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus


class _WindowFailingProvider:
    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult:
        return OpenChemIECandidateResult(
            status="MODEL_INFERENCE_FAILED",
            backend={
                "name": "OpenChemIE",
                "status": "MODEL_INFERENCE_FAILED",
                "runtime": {"error_type": "AssertionError", "message": "fixture", "traceback": "Traceback: fixture"},
            },
            candidates=[],
            issues=[{"code": "MODEL_WINDOW_FAILED", "message": "fixture", "severity": "WARNING", "details": {}}],
        )


def test_scope_and_condition_templates_pass_without_a_numbered_reaction_event(tmp_path, default_config) -> None:
    layout = tmp_path / "layout.json"
    layout.write_text(
        """{
          "document_id": "template-paper",
          "pages": [
            {
              "page_number": 3,
              "text_blocks": [{
                "block_id": "scope-text", "block_type": "TEXT", "page_number": 3,
                "bbox": [1, 1, 2, 2], "reading_order_index": 1, "source_type": "TEST",
                "content": "A series of benzophenones were subjected to hydrogenation. All products 2a–2aa were obtained (Scheme 1)."
              }], "captions": [], "table_blocks": []
            },
            {
              "page_number": 4,
              "text_blocks": [],
              "captions": [{
                "block_id": "scheme-caption", "block_type": "CAPTION", "page_number": 4,
                "bbox": [1, 1, 2, 2], "reading_order_index": 1, "source_type": "TEST",
                "content": "Scheme 1. Substrate scope of benzophenones 1. Conditions: 1 a, [Cu(NO3)(PPh3)2] (3.0 mol%), (R)-DTBM-GarPhos (6.0 mol%), tBuONa (15 mol%), H2 (70 atm), tBuOH, 80 °C, 24 h. [a] 36 h."
              }], "table_blocks": []
            }
          ]
        }""",
        encoding="utf-8",
    )
    parser = OpenChemIESemanticParser(TextSemanticSettings(document_layout_path=layout, openchemie_command=("fixture",)))
    parser.candidate_provider = _WindowFailingProvider()
    result = parser.run(
        context=RunContext("semantic-template", tmp_path / "semantic-template", default_config),
        dependencies={},
        input_fingerprint="semantic-template",
    )

    assert result.status is ModuleStatus.SUCCESS
    data = result.artifact["data"]
    assert data["document_status"] == "SEMANTIC_TEMPLATES_CONFIRMED"
    assert data["reaction_events"] == []
    assert data["explicit_reaction_events"] == []
    assert len(data["condition_templates"]) == 1
    assert len(data["scope_relation_templates"]) == 1

    condition = data["condition_templates"][0]
    assert condition["metal"] == ["Cu"]
    assert condition["catalysts"] == ["[Cu(NO3)(PPh3)2]"]
    assert condition["ligand"] == ["(R)-DTBM-GarPhos"]
    assert condition["solvents"] == ["tBuOH"]
    assert condition["additives"] == ["tBuONa"]
    assert condition["gases"] == ["H2"]
    assert condition["conditions"]["pressure_atm"] == 70.0
    assert condition["conditions"]["temperature_c"] == 80.0
    assert condition["conditions"]["time_h"] == 24.0
    assert round(condition["conditions"]["substrate_catalyst_ratio"], 6) == round(100 / 3, 6)
    assert condition["derived_condition_fields"][0]["rule_id"] == "SUBSTRATE_CATALYST_RATIO_FROM_UNIQUE_CATALYST_MOL_PERCENT"
    assert condition["condition_context_id"]

    condition_graph = data["condition_evidence_graph"]
    assert [row["context_label"] for row in condition_graph["contexts"]] == [None, "a"]
    assert condition["condition_context_id"] == condition_graph["contexts"][0]["context_id"]
    assert any(row["status"] == "AGENT_QUANTITY_CONFIRMED" for row in condition_graph["relations"])
    assert condition_graph["derived_fields"][0]["formula"] == "100 / catalyst_loading_mol_percent"

    scope = data["scope_relation_templates"][0]
    assert scope["source_series"] == "1"
    assert scope["product_series"] == "2"
    assert scope["scope_type"] == "SUBSTRATE_SCOPE"
    assert scope["reaction_type"] == "hydrogenation"
    assert {item["compound_label"] for item in scope["product_label_mentions"]} >= {"2a", "2aa"}
    assert scope["applicable_conditions"] == [condition["condition_template_id"]]

    assert len(data["model_window_failures"]) == 2
    assert all(row["status"] == "MODEL_WINDOW_FAILED" for row in data["model_window_failures"])
    assert all(row["exception_type"] == "AssertionError" for row in data["model_window_failures"])
    assert all(row["traceback"] == "Traceback: fixture" for row in data["model_window_failures"])
