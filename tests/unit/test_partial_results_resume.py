from __future__ import annotations

import csv
import json
from pathlib import Path

from chem_workflow.modules.partial_results import PartialResultsResumeResolver, PartialResultsResumeSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.figure_labels import (
    RESULT_LINE_TOKENS_SCHEMA,
    RESULT_LINE_TOKENS_SCHEMA_NAME,
    SCOPE_CARDS_SCHEMA,
    SCOPE_CARDS_SCHEMA_NAME,
    STRUCTURE_LABEL_MAPPING_SCHEMA,
    STRUCTURE_LABEL_MAPPING_SCHEMA_NAME,
)
from chem_workflow.schemas.partial_results import (
    PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA,
    VERIFIED_PARTIAL_RECORDS_SCHEMA,
)
from chem_workflow.schemas.scope_instances_v2 import (
    SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA,
    SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
)
from chem_workflow.schemas.structure_identity import CONFIRMED_STRUCTURE_POOL_SCHEMA, CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME
from chem_workflow.schemas.topology_resume import (
    TOPOLOGY_RESUME_REPORT_SCHEMA,
    TOPOLOGY_RESUME_REPORT_SCHEMA_NAME,
    TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA,
    TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


def _write_artifact(tmp_path: Path, name: str, schema_name: str, schema: dict, data: dict) -> Path:
    artifact = make_artifact(
        schema_name=schema_name,
        run_id="source", stage_id="source-stage", status=ModuleStatus.REVIEW_REQUIRED,
        data=data, producer_module="source", producer_version="test",
        input_fingerprints={"source_sha256": "a" * 64}, config_fingerprints={}, model_weight_sha256={},
    )
    validate_artifact(artifact, schema)
    path = tmp_path / name
    path.write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
    return path


def _card() -> dict:
    return {
        "scope_card_id": "card-a", "figure_id": "fig-a", "structure_object_id": "structure-a",
        "result_line_id": "line-a", "compound_label": "A12", "yield": 91.0, "ee": 94.0,
        "dr": None, "er": None, "rr": None, "footnotes": [], "row_id": "row-1",
        "column_id": "column-1", "local_group_id": "group-1", "structure_region": [1, 1, 30, 20],
        "structure_search_band": [1, 1, 30, 25], "result_line_region": [1, 26, 30, 32],
        "result_metrics": {"yield": 91.0, "ee": 94.0, "dr": None, "er": None, "rr": None},
        "matching_score": 0.98, "score_margin": 0.2, "candidate_structure_ids": ["structure-a"],
        "matching_status": "INSTANCE_CONFIRMED", "mapping_status": "INSTANCE_CONFIRMED",
        "card_region_id": "region-a", "card_region": [0, 0, 32, 33],
        "ready_for_structure_extraction": False, "release_to_scope": False,
        "release_to_graph": False, "release_to_csv": False, "evidence_refs": ["card-evidence"],
        "reason": "UNIQUE_RESULT_LINE_STRUCTURE_BINDING",
    }


def _token(token_id: str, token_type: str, text: str, index: int) -> dict:
    return {
        "token_id": token_id, "parent_line_id": "line-a", "figure_id": "fig-a", "raw_text": text,
        "normalized_text": text, "bbox": [float(index), 1, float(index + 1), 2],
        "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT", "token_type": token_type,
        "ocr_confidence": 0.99, "preprocess_variant": "RGB", "source": "PDF_NATIVE_GLYPH",
        "image_sha256": "b" * 64, "bbox_provenance": "OCR_WORD_BBOX",
        "evidence_refs": [f"{token_id}-evidence"], "token_index": index,
    }


def _mapping() -> dict:
    return {
        "structure_object_id": "structure-a", "label_id": "label-a", "compound_label": "A12",
        "reaction_role": "UNKNOWN", "matching_score": 0.98, "competing_label_ids": [],
        "uniqueness_status": "UNIQUE", "mapping_status": "MAPPING_CONFIRMED",
        "evidence_refs": ["mapping-evidence"], "binding_id": "binding-a", "figure_id": "fig-a",
        "label_observation_id": "label-a", "label_raw": "A12", "label_normalized": "A12",
        "segment_id": None, "figure_object_id": "structure-a", "binding_candidates": [],
        "binding_score": 0.98, "score_margin": 0.2, "status": "DIRECT_OCR_CONFIRMED",
    }


def _paths(tmp_path: Path, *, local_block: bool = False) -> dict[str, Path]:
    paths = {
        "cards": _write_artifact(
            tmp_path, "scope_cards.json", SCOPE_CARDS_SCHEMA_NAME, SCOPE_CARDS_SCHEMA,
            {"document_id": "paper", "resolver_version": "test", "cards": [_card()], "redetection_tasks": [], "release_to_scope": False},
        ),
        "mapping": _write_artifact(
            tmp_path, "mapping.json", STRUCTURE_LABEL_MAPPING_SCHEMA_NAME, STRUCTURE_LABEL_MAPPING_SCHEMA,
            {"document_id": "paper", "resolver_version": "test", "mappings": [_mapping()], "unresolved_objects": [], "release_to_scope": False},
        ),
        "tokens": _write_artifact(
            tmp_path, "tokens.json", RESULT_LINE_TOKENS_SCHEMA_NAME, RESULT_LINE_TOKENS_SCHEMA,
            {"document_id": "paper", "resolver_version": "test", "tokens": [
                _token("t-label", "compound_label_token", "A12", 0),
                _token("t-yield", "yield_token", "91%", 1),
                _token("t-ee", "ee_token", "94%", 2),
            ]},
        ),
        "resume": _write_artifact(
            tmp_path, "resume.json", TOPOLOGY_RESUME_REPORT_SCHEMA_NAME, TOPOLOGY_RESUME_REPORT_SCHEMA,
            {
                "document_id": "paper", "resume_status": "TOPOLOGY_REVIEW_REQUIRED", "input_artifacts": {}, "input_validation": {},
                "unresolved_object_count": 1, "targeted_review_count": 1, "template_role_status_summary": {},
                "caption_status_summary": {}, "physical_arrow_status_summary": {}, "direction_inheritance_status_summary": {},
                "root_cause_group_count": 1, "review_decision_status": "NOT_PROVIDED", "topology_fusion_status": "TOPOLOGY_REVIEW_REQUIRED",
                "release_to_scope": False, "release_to_graph": False, "release_to_csv": False, "false_release_count": 0, "outputs": {},
            },
        ),
        "unresolved": _write_artifact(
            tmp_path, "unresolved.json", TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME, TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA,
            {
                "document_id": "paper", "objects": [
                    {"object_id": "arrow-a", "figure_id": "fig-a", "scope_card_id": None,
                     "failure_category": "DIRECTION_EVIDENCE_MISSING", "required_next_action": "REVIEW_ARROW", "evidence_refs": ["arrow-evidence"]}
                ] + ([
                    {"object_id": "card-a", "figure_id": "fig-a", "scope_card_id": "card-a",
                     "failure_category": "RESULT_LINE_SPLIT_UNRESOLVED", "required_next_action": "REVIEW_TOKENS", "evidence_refs": ["token-conflict"]}
                ] if local_block else []),
                "category_counts": {}, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False,
            },
        ),
        "pool": _write_artifact(
            tmp_path, "pool.json", CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME, CONFIRMED_STRUCTURE_POOL_SCHEMA,
            {
                "document_id": "paper", "resolver_version": "test", "structures": [
                    {"structure_object_id": "structure-a", "structure_identity_status": "STRUCTURE_IDENTITY_CONFIRMED", "evidence_refs": ["structure-evidence"]}
                ], "status_summary": {"STRUCTURE_IDENTITY_CONFIRMED": 1},
                "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
            },
        ),
    }
    return paths


def _run(tmp_path: Path, default_config, *, local_block: bool = False):
    paths = _paths(tmp_path, local_block=local_block)
    resolver = PartialResultsResumeResolver(
        PartialResultsResumeSettings(
            scope_cards_path=paths["cards"], structure_label_mapping_path=paths["mapping"],
            result_line_tokens_path=paths["tokens"], topology_resume_report_path=paths["resume"],
            topology_unresolved_objects_path=paths["unresolved"], confirmed_structure_pool_path=paths["pool"],
        )
    )
    return resolver.run(context=RunContext("partial", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")


def test_partial_records_preserve_confirmed_fields_when_figure_direction_is_unresolved(tmp_path, default_config):
    result = _run(tmp_path, default_config)
    assert result.status is ModuleStatus.SUCCESS
    data = result.artifact["data"]
    validate_artifact(result.artifact, VERIFIED_PARTIAL_RECORDS_SCHEMA)
    record = data["records"][0]
    assert record["record_status"] == "PARTIAL_VERIFIED"
    assert {"compound_label", "yield", "ee", "structure_result_binding", "structure_identity"} <= set(record["confirmed_fields"])
    assert record["compound_label"] == "A12"
    assert record["yield"] == 91.0 and record["ee"] == 94.0
    assert record["reaction_direction"] is None
    assert record["field_statuses"]["reaction_direction"]["reason"] == "SHARED_TEMPLATE_DIRECTION_REVIEW_REQUIRED"
    assert record["release_to_partial"] is True
    assert record["release_to_graph"] is False
    assert record["release_to_csv_formal"] is False
    assert data["figure_statuses"][0]["status"] == "TOPOLOGY_REVIEW_REQUIRED"
    assert data["false_release_count"] == 0
    assert result.artifact["metrics"]["model_invocation_count"] == 0
    report = json.loads(Path(data["outputs"]["partial_verified_results_report"]).read_text(encoding="utf-8"))
    validate_artifact(report, PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA)
    with Path(data["outputs"]["partial_verified_results_csv"]).open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["release_to_graph"] == "False"
    assert "SMILES" not in rows[0]


def test_local_token_problem_only_withholds_that_cards_fields(tmp_path, default_config):
    result = _run(tmp_path, default_config, local_block=True)
    record = result.artifact["data"]["records"][0]
    assert record["compound_label"] is None
    assert record["yield"] is None
    assert record["ee"] is None
    assert record["field_statuses"]["compound_label"]["reason"] == "LOCAL_TOKEN_OR_OCR_REVIEW_REQUIRED"
    # The separately audited structure remains visible, but it never becomes
    # a formal mapping, Graph node, or formal CSV value through this module.
    assert record["structure_object_id"] == "structure-a"
    assert record["field_statuses"]["structure_identity"]["status"] == "VERIFIED"
    assert record["release_to_graph"] is False
    assert record["release_to_csv_formal"] is False


def test_v2_result_line_binding_supports_an_enumerated_product_without_reaction_direction(tmp_path, default_config):
    """A scope table can verify a product/result row without inventing a reaction pair."""
    paths = _paths(tmp_path)
    cards = json.loads(paths["cards"].read_text(encoding="utf-8"))
    cards["data"]["cards"][0]["mapping_status"] = "RESULT_LINE_UNRESOLVED"
    cards["data"]["cards"][0]["matching_status"] = "RESULT_LINE_UNRESOLVED"
    cards["data"]["cards"][0]["ready_for_structure_extraction"] = False
    cards["data"]["cards"][0]["reason"] = "RESULT_LINE_HAS_NO_EXPLICIT_COMPOUND_LABEL"
    cards["payload"] = cards["data"]
    paths["cards"].write_text(json.dumps(cards), encoding="utf-8")
    binding = {
        "binding_id": "scope-card-result-binding-v2-0001", "document_id": "paper", "scope_card_id": "card-a",
        "figure_id": "fig-a", "structure_object_id": "structure-a", "result_line_id": "line-a", "label": None,
        "source_mapping_status": "RESULT_LINE_UNRESOLVED", "status": "RESULT_LINE_BOUND",
        "binding_basis": ["CARD_GEOMETRY_ONE_TO_ONE"], "card_region": [0, 0, 32, 33],
        "structure_region": [1, 1, 30, 20], "result_line_region": [1, 26, 30, 32],
        "card_region_sha256": "a" * 64, "candidate_structure_ids": ["structure-a"],
        "evidence_refs": ["v2-result-line-evidence"], "reason": None,
    }
    binding_path = _write_artifact(
        tmp_path, "scope_card_result_bindings_v2.json", SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME,
        SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA,
        {"document_id": "paper", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "bindings": [binding], "unresolved_bindings": [], "release_to_graph": False, "release_to_csv": False, "false_release_count": 0},
    )
    result = PartialResultsResumeResolver(PartialResultsResumeSettings(
        scope_cards_path=paths["cards"], structure_label_mapping_path=paths["mapping"],
        result_line_tokens_path=paths["tokens"], topology_resume_report_path=paths["resume"],
        topology_unresolved_objects_path=paths["unresolved"], confirmed_structure_pool_path=paths["pool"],
        scope_card_result_bindings_v2_path=binding_path,
    )).run(context=RunContext("partial-v2-binding", tmp_path / "run", default_config), dependencies={}, input_fingerprint="fixture")
    record = result.artifact["data"]["records"][0]
    assert record["field_statuses"]["structure_result_binding"]["status"] == "VERIFIED"
    assert record["reaction_direction"] is None
    assert record["release_to_partial"] is True
    assert record["release_to_graph"] is False and record["release_to_csv_formal"] is False
