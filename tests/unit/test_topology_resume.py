from __future__ import annotations

from chem_workflow.modules.topology_resume.resolver import (
    _caption_audit,
    _category_from_row,
    _physical_arrow_resolution,
    _root_cause_groups,
    _review_decision_audit,
    _scope_direction_inheritance,
    _template_role_resolution,
)
from chem_workflow.io import atomic_write_json, sha256_value
from chem_workflow.schemas.common import make_artifact
from chem_workflow.schemas.topology_resume import TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


def test_resume_classifies_distinct_unresolved_evidence_categories() -> None:
    assert _category_from_row({"status": "LABEL_UNRESOLVED", "reason": "LOW_CONFIDENCE_OCR"})[0] == "OCR_TOKEN_UNRESOLVED"
    assert _category_from_row({"status": "RESULT_LINE_UNRESOLVED", "reason": "TOKEN_BOUNDARY"})[0] == "RESULT_LINE_SPLIT_UNRESOLVED"
    assert _category_from_row({"status": "INSTANCE_REVIEW_REQUIRED", "reason": "GLOBAL_BINDING"})[0] == "STRUCTURE_RESULT_BINDING_UNRESOLVED"
    assert _category_from_row({"status": "LABEL_CONFLICT", "reason": "DUPLICATE_ROI"})[0] == "DUPLICATE_LABEL_CONFLICT"


def test_template_role_resolver_requires_physical_arrow_and_never_releases_from_series_text() -> None:
    topology = {
        "figures": [{"figure_id": "fig-a", "caption_text": ["Scheme 1 substrate scope"]}],
        "arrow_objects": [{"arrow_id": "arrow-1", "direction": "LEFT_TO_RIGHT", "status": "DIRECTION_UNRESOLVED", "bbox": [1, 1, 2, 2], "evidence_refs": ["arrow-e"]}],
        "figure_reactions": [{"reaction_id": "reaction-a", "figure_id": "fig-a", "reactant_object_ids": ["s1"], "product_object_ids": ["s2"], "arrow_ids": ["arrow-1"], "evidence_refs": ["reaction-e"]}],
    }
    layout = {"figures": [{"figure_id": "fig-a", "objects": [{"structure_object_id": "s1", "region_role": "TEMPLATE"}, {"structure_object_id": "s2", "region_role": "TEMPLATE"}], "regions": {"template_region": [[0, 0, 10, 10]]}}]}
    mapping = {"mappings": [
        {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "s1", "compound_label": "1", "evidence_refs": ["label-1"]},
        {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "s2", "compound_label": "2", "evidence_refs": ["label-2"]},
    ]}
    semantics = {"scope_relation_templates": [{"scope_relation_template_id": "scope-template-1", "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED", "source_series": "1", "product_series": "2", "figure_refs": ["Scheme 1"], "evidence_refs": ["scope-text"]}]}
    records = _template_role_resolution(topology, layout, mapping, semantics)
    assert records[0]["template_role_status"] == "ARROW_DIRECTION_UNRESOLVED"
    assert records[0]["arrow_direction"] is None


def test_template_role_resolver_aligns_distinct_layout_and_topology_object_ids() -> None:
    topology = {
        "figures": [{"figure_id": "fig-a", "caption_text": ["Scheme 1 substrate scope"]}],
        "structure_objects": [
            {"structure_object_id": "mol:001", "figure_id": "fig-a", "bbox": [0, 0, 10, 10]},
            {"structure_object_id": "mol:002", "figure_id": "fig-a", "bbox": [30, 0, 40, 10]},
        ],
        "arrow_objects": [{"arrow_id": "arrow-1", "direction": "LEFT_TO_RIGHT", "status": "ARROW_DETECTED", "bbox": [12, 4, 28, 6], "evidence_refs": ["arrow-e"]}],
        "figure_reactions": [{"reaction_id": "reaction-a", "figure_id": "fig-a", "reactant_object_ids": ["mol:001"], "product_object_ids": ["mol:002"], "arrow_ids": ["arrow-1"], "evidence_refs": ["reaction-e"]}],
    }
    layout = {"figures": [{"figure_id": "fig-a", "objects": [
        {"structure_object_id": "segment:001", "region_role": "TEMPLATE", "bbox": [0.2, 0.1, 10.1, 10.2]},
        {"structure_object_id": "segment:002", "region_role": "TEMPLATE", "bbox": [29.9, 0.0, 40.1, 10.0]},
    ], "regions": {"template_region": [[0, 0, 40, 10]]}}]}
    mapping = {"mappings": [
        {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "segment:001", "compound_label": "1", "evidence_refs": ["label-1"]},
        {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "segment:002", "compound_label": "2", "evidence_refs": ["label-2"]},
    ]}
    semantics = {"scope_relation_templates": [{"scope_relation_template_id": "scope-template-1", "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED", "source_series": "1", "product_series": "2", "figure_refs": ["Scheme 1"], "evidence_refs": ["scope-text"]}]}
    records = _template_role_resolution(topology, layout, mapping, semantics, _physical_arrow_resolution(topology))
    assert records[0]["template_role_status"] == "TEMPLATE_ROLE_CONFIRMED"
    assert {item["alignment_status"] for item in records[0]["layout_topology_alignment"]} == {"BBOX_ONE_TO_ONE"}


def test_template_role_resolver_allows_unique_caption_linked_template_without_labels() -> None:
    topology = {
        "figures": [{"figure_id": "fig-a", "caption_text": ["Scheme 1 substrate scope"]}],
        "arrow_objects": [{"arrow_id": "arrow-1", "direction": "LEFT_TO_RIGHT", "status": "ARROW_DETECTED", "bbox": [12, 4, 28, 6], "evidence_refs": ["arrow-e"]}],
        "figure_reactions": [{"reaction_id": "reaction-a", "figure_id": "fig-a", "reactant_object_ids": ["s1"], "product_object_ids": ["s2"], "arrow_ids": ["arrow-1"], "evidence_refs": ["reaction-e"]}],
    }
    layout = {"figures": [{"figure_id": "fig-a", "objects": [{"structure_object_id": "s1", "region_role": "TEMPLATE"}, {"structure_object_id": "s2", "region_role": "TEMPLATE"}], "regions": {"template_region": [[0, 0, 40, 10]]}}]}
    semantics = {"scope_relation_templates": [{"scope_relation_template_id": "scope-template-1", "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED", "source_series": "1", "product_series": "2", "figure_refs": ["Scheme 1"], "evidence_refs": ["scope-text"]}]}
    records = _template_role_resolution(topology, layout, {"mappings": []}, semantics, _physical_arrow_resolution(topology))
    assert records[0]["template_role_status"] == "TEMPLATE_ROLE_CONFIRMED"
    assert records[0]["reactant_label_pattern"] is None
    assert records[0]["product_label_pattern"] is None
    assert records[0]["semantic_consistency"] == "LABEL_OPTIONAL_CONSISTENT"
    assert records[0]["semantic_scope_template_ids"] == ["scope-template-1"]


def test_template_review_confirms_observed_disjoint_multi_reactant_sides_without_semantic_template() -> None:
    topology = {
        "figures": [{"figure_id": "fig-a", "caption_text": []}],
        "arrow_objects": [{"arrow_id": "arrow-1", "direction": "LEFT_TO_RIGHT", "status": "ARROW_DETECTED", "bbox": [150, 4, 280, 6], "evidence_refs": ["arrow-e"]}],
        "figure_reactions": [{"reaction_id": "reaction-a", "figure_id": "fig-a", "reactant_object_ids": ["s1", "s2"], "product_object_ids": ["s3"], "arrow_ids": ["arrow-1"], "evidence_refs": ["reaction-e"]}],
    }
    layout = {"figures": [{"figure_id": "fig-a", "objects": [
        {"structure_object_id": "s1", "region_role": "TEMPLATE"}, {"structure_object_id": "s2", "region_role": "TEMPLATE"},
        {"structure_object_id": "s3", "region_role": "TEMPLATE"},
    ], "regions": {"template_region": [[0, 0, 300, 10]]}}]}
    template_id = f"template-{sha256_value({'figure': 'fig-a', 'reaction': 'reaction-a'})[:16]}"
    records = _template_role_resolution(
        topology, layout, {"mappings": []}, {"scope_relation_templates": []}, _physical_arrow_resolution(topology),
        {template_id: ["review-template-a"]},
    )
    assert records[0]["template_role_status"] == "TEMPLATE_ROLE_CONFIRMED"
    assert records[0]["semantic_consistency"] == "USER_REVIEW_CONFIRMED"
    assert records[0]["review_decision_ids"] == ["review-template-a"]


def test_template_role_resolver_treats_nonlocal_global_label_as_optional_when_topology_label_is_unresolved() -> None:
    topology = {
        "figures": [{"figure_id": "fig-a", "caption_text": ["Scheme 1 substrate scope"]}],
        "structure_objects": [
            {"structure_object_id": "s1", "figure_id": "fig-a", "label_status": "LABEL_UNRESOLVED"},
            {"structure_object_id": "s2", "figure_id": "fig-a", "label_status": "LABEL_UNRESOLVED"},
        ],
        "arrow_objects": [{"arrow_id": "arrow-1", "direction": "LEFT_TO_RIGHT", "status": "ARROW_DETECTED", "bbox": [12, 4, 28, 6], "evidence_refs": ["arrow-e"]}],
        "figure_reactions": [{"reaction_id": "reaction-a", "figure_id": "fig-a", "reactant_object_ids": ["s1"], "product_object_ids": ["s2"], "arrow_ids": ["arrow-1"], "evidence_refs": ["reaction-e"]}],
    }
    layout = {"figures": [{"figure_id": "fig-a", "objects": [{"structure_object_id": "s1", "region_role": "TEMPLATE"}, {"structure_object_id": "s2", "region_role": "TEMPLATE"}], "regions": {"template_region": [[0, 0, 40, 10]]}}]}
    mapping = {"mappings": [
        {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "s1", "compound_label": "2a", "evidence_refs": ["global-instance-label"]},
        {"mapping_status": "MAPPING_CONFIRMED", "figure_object_id": "s2", "compound_label": "2", "evidence_refs": ["global-product-label"]},
    ]}
    semantics = {"scope_relation_templates": [{"scope_relation_template_id": "scope-template-1", "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED", "source_series": "1", "product_series": "2", "figure_refs": ["Scheme 1"], "evidence_refs": ["scope-text"]}]}

    records = _template_role_resolution(topology, layout, mapping, semantics, _physical_arrow_resolution(topology))
    assert records[0]["template_role_status"] == "TEMPLATE_ROLE_CONFIRMED"
    assert records[0]["semantic_consistency"] == "LABEL_OPTIONAL_CONSISTENT"
    assert records[0]["reactant_label_pattern"] is None
    assert records[0]["product_label_pattern"] is None


def test_unassociated_caption_unrelated_to_target_figure_is_nonblocking() -> None:
    layout = {"pages": [{"page_number": 3, "captions": [{"block_id": "caption-3", "association_status": "UNMATCHED", "content": "Figure 9 control experiment", "bbox": [0, 0, 2, 2]}]}]}
    topology = {"figures": [{"figure_id": "fig-1", "page_number": 2, "figure_refs": ["Scheme 1"], "caption_text": []}]}
    records = _caption_audit(layout, topology)
    assert records == [{"caption_block_id": "caption-3", "page_number": 3, "caption_text": "Figure 9 control experiment", "caption_bbox": [0, 0, 2, 2], "candidate_figure_ids": [], "linked_figure_id": None, "status": "CAPTION_WARNING_NON_BLOCKING", "evidence_refs": ["document-layout-caption:caption-3"]}]


def test_physical_arrow_is_template_evidence_but_inferred_connector_never_is() -> None:
    topology = {
        "arrow_objects": [
            {"arrow_id": "physical", "figure_id": "f", "bbox": [10, 20, 40, 24], "direction": "LEFT_TO_RIGHT", "detection_source": "pdf_vector_arrow", "raw_score": 0.9, "evidence_refs": ["a"], "status": "ARROW_DETECTED"},
            {"arrow_id": "connector", "figure_id": "f", "bbox": [10, 20, 40, 24], "direction": "LEFT_TO_RIGHT", "detection_source": "RxnScribe", "raw_score": 0.9, "evidence_refs": ["b"], "status": "ARROW_RELATION_INFERRED"},
        ],
        "figure_reactions": [
            {"reaction_id": "r1", "arrow_ids": ["physical"]},
            {"reaction_id": "r2", "arrow_ids": ["connector"]},
        ],
    }
    records = {item["arrow_id"]: item for item in _physical_arrow_resolution(topology)}
    assert records["physical"]["arrow_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
    assert records["physical"]["source_type"] == "PDF_VECTOR_ARROW"
    assert records["physical"]["start_point"] == [10.0, 22.0]
    assert records["connector"]["arrow_status"] == "ARROW_DIRECTION_UNRESOLVED"


def test_scope_inheritance_requires_one_confirmed_template_and_existing_card_binding() -> None:
    cards = {"card-a": {"scope_card_id": "card-a", "figure_id": "fig-a", "mapping_status": "INSTANCE_CONFIRMED", "structure_object_id": "instance", "evidence_refs": ["card"]}}
    templates = [{"template_id": "template-a", "figure_id": "fig-a", "topology_reaction_id": "reaction-a", "template_role_status": "TEMPLATE_ROLE_CONFIRMED", "semantic_consistency": "CONSISTENT", "evidence_refs": ["template"]}]
    arrows = [{"arrow_id": "arrow-a", "template_reaction_ids": ["reaction-a"], "direction": "LEFT_TO_RIGHT", "arrow_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED"}]
    inherited = _scope_direction_inheritance(cards, templates, arrows)
    assert inherited[0]["inheritance_status"] == "TEMPLATE_DIRECTION_INHERITED"
    assert inherited[0]["inherited_arrow_id"] == "arrow-a"
    assert inherited[0]["release_to_scope"] is False


def test_root_cause_groups_preserve_all_dependent_records() -> None:
    unresolved = [
        {"object_id": "token-a", "scope_card_id": "card-a", "figure_id": "fig-a", "failure_category": "RESULT_LINE_SPLIT_UNRESOLVED", "required_next_action": "TARGETED_RESULT_LINE_TOKEN_REVIEW", "evidence_refs": ["e1"]},
        {"object_id": "token-b", "scope_card_id": "card-a", "figure_id": "fig-a", "failure_category": "RESULT_LINE_SPLIT_UNRESOLVED", "required_next_action": "TARGETED_RESULT_LINE_TOKEN_REVIEW", "evidence_refs": ["e2"]},
    ]
    groups = _root_cause_groups(unresolved)
    assert len(groups) == 1
    assert groups[0]["dependent_unresolved_object_ids"] == ["token-a", "token-b"]


def test_review_decision_must_be_bound_to_packet_and_cannot_set_release(tmp_path) -> None:
    packet = {
        "review_item_id": "review-a",
        "allowed_ai_actions": ["SELECT_EXISTING_LABEL_CANDIDATE", "EVIDENCE_INSUFFICIENT"],
        "current_label_candidates": [{"label_id": "label-a"}],
    }
    packet["review_evidence_sha256"] = sha256_value(packet)
    queue_sha = sha256_value({"document_id": "doc-a", "review_items": [packet]})
    safe = make_artifact(
        schema_name=TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME,
        run_id="test", stage_id="review", status=ModuleStatus.SUCCESS,
        data={"document_id": "doc-a", "review_queue_sha256": queue_sha, "decisions": [{"review_item_id": "review-a", "review_item_evidence_sha256": packet["review_evidence_sha256"], "action": "SELECT_EXISTING_LABEL_CANDIDATE", "selected_candidate_id": "label-a", "conclusion": "existing candidate only"}]},
        producer_module="review", producer_version="test", input_fingerprints={"review_queue_sha256": queue_sha}, config_fingerprints={}, model_weight_sha256={},
    )
    path = tmp_path / "decisions.json"
    atomic_write_json(path, safe)
    audit, _ = _review_decision_audit(path, "doc-a", [packet])
    assert audit["decision_status"] == "VALIDATED"
    assert audit["release_to_scope"] is False

    unsafe = make_artifact(
        schema_name=TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME,
        run_id="test", stage_id="review", status=ModuleStatus.SUCCESS,
        data={"document_id": "doc-a", "review_queue_sha256": queue_sha, "decisions": [{"review_item_id": "review-a", "review_item_evidence_sha256": packet["review_evidence_sha256"], "action": "SELECT_EXISTING_LABEL_CANDIDATE", "selected_candidate_id": "label-a", "release_to_scope": True}]},
        producer_module="review", producer_version="test", input_fingerprints={"review_queue_sha256": queue_sha}, config_fingerprints={}, model_weight_sha256={},
    )
    atomic_write_json(path, unsafe)
    audit, _ = _review_decision_audit(path, "doc-a", [packet])
    assert audit["accepted_decisions"] == []
    assert audit["rejected_decisions"][0]["reason"] == "REVIEW_DECISION_OUT_OF_SCOPE"


def test_review_decision_rejects_stale_queue_and_non_packet_candidate(tmp_path) -> None:
    packet = {
        "review_item_id": "review-a",
        "allowed_ai_actions": ["SELECT_EXISTING_LABEL_CANDIDATE"],
        "current_label_candidates": [{"label_id": "label-a"}],
    }
    packet["review_evidence_sha256"] = sha256_value(packet)
    queue_sha = sha256_value({"document_id": "doc-a", "review_items": [packet]})
    artifact = make_artifact(
        schema_name=TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME,
        run_id="test", stage_id="review", status=ModuleStatus.SUCCESS,
        data={"document_id": "doc-a", "review_queue_sha256": queue_sha, "decisions": [{
            "review_item_id": "review-a", "review_item_evidence_sha256": packet["review_evidence_sha256"],
            "action": "SELECT_EXISTING_LABEL_CANDIDATE", "selected_candidate_id": "not-in-packet",
        }]},
        producer_module="review", producer_version="test", input_fingerprints={"review_queue_sha256": queue_sha}, config_fingerprints={}, model_weight_sha256={},
    )
    path = tmp_path / "decisions.json"
    atomic_write_json(path, artifact)
    audit, _ = _review_decision_audit(path, "doc-a", [packet])
    assert audit["rejected_decisions"][0]["reason"] == "REVIEW_DECISION_OUT_OF_SCOPE"

    stale = make_artifact(
        schema_name=TOPOLOGY_REVIEW_DECISIONS_SCHEMA_NAME,
        run_id="test", stage_id="review", status=ModuleStatus.SUCCESS,
        data={"document_id": "doc-a", "review_queue_sha256": "stale", "decisions": []},
        producer_module="review", producer_version="test", input_fingerprints={"review_queue_sha256": "stale"}, config_fingerprints={}, model_weight_sha256={},
    )
    atomic_write_json(path, stale)
    audit, _ = _review_decision_audit(path, "doc-a", [packet])
    assert audit["rejected_decisions"][0]["reason"] == "REVIEW_QUEUE_HASH_MISMATCH"
