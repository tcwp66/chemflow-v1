from __future__ import annotations

import csv
import json
from pathlib import Path

from chem_workflow.modules.reaction_graph.builder import ReactionGraphBuilder, ReactionGraphSettings
from chem_workflow.modules.reaction_instances_v2 import ScopeReactionInstanceBuilderV2, ScopeReactionInstanceV2Settings, audit_v1_pair_tasks, validate_v2_artifact
from chem_workflow.modules.multimodal_binding_resolver_v2 import MultimodalBindingResolverV2, MultimodalBindingResolverV2Settings
from chem_workflow.modules.scope_csv_exporter_v2 import ScopeCsvExporterV2, ScopeCsvExportV2Settings
from chem_workflow.modules.scope_semantic_attestation_v2 import ScopeSemanticAttestationV2, ScopeSemanticAttestationV2Settings
from chem_workflow.modules.scope_card_result_binding_v2 import ScopeCardResultBindingResolverV2, ScopeCardResultBindingV2Settings
from chem_workflow.modules.scope_pair_tasks_v2 import ScopeSeriesExpanderV2, ScopeSeriesExpanderV2Settings, deterministic_participant_id
from chem_workflow.modules.scope_semantic_resolver_v2 import ScopeSemanticResolverV2, ScopeSemanticV2Settings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact
from chem_workflow.schemas.scope_instances_v2 import (
    REACTION_INSTANCES_V2_SCHEMA_NAME,
    SCOPE_INSTANCE_V2_VERSION,
    SCOPE_PAIR_TASKS_V2_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


def _participant(*, structure_id: str, fingerprint: str, status: str, label=None, crop_sha=None) -> dict:
    common = {"document_id": "paper-v2", "figure_id": "scheme-1", "template_id": "template-1", "scope_card_id": "card-1", "structure_object_id": structure_id, "structure_confirmation_fingerprint": fingerprint}
    return {
        "participant_id": deterministic_participant_id(**common), **common, "label": label,
        "selected_crop_sha256": crop_sha, "structure_status": status,
        "structure_identity_status": "STRUCTURE_IDENTITY_CONFIRMED" if status == "STRUCTURE_CONFIRMED" else "TEMPLATE_DERIVED_PENDING",
        "stereo_status": "STEREO_CONFIRMED" if status == "STRUCTURE_CONFIRMED" else "STEREO_UNRESOLVED",
        "canonical_smiles": None, "provenance_ids": ["evidence-card-1"],
    }


def _task() -> dict:
    product = _participant(structure_id="product-object", fingerprint="f" * 32, status="STRUCTURE_CONFIRMED", label=None, crop_sha="c" * 64)
    reactant = _participant(structure_id="template-derived-reactant:card-1", fingerprint="d" * 32, status="TEMPLATE_DERIVED_PENDING", label=None)
    return {
        "pair_task_id": "scope-pair-task-v2-00000001", "document_id": "paper-v2", "figure_id": "scheme-1", "template_id": "template-1",
        "scope_card": {"scope_card_id": "card-1", "figure_id": "scheme-1", "structure_object_id": "product-object", "evidence_refs": ["evidence-card-1"]},
        "reactant_label": None, "product_label": None, "reactant_participant_id": reactant["participant_id"], "product_participant_id": product["participant_id"],
        "reactant_participant": reactant, "product_participant": product,
        "template_membership": {"membership_id": "membership-1", "status": "TEMPLATE_MEMBERSHIP_CONFIRMED", "role": "PRODUCT_INSTANCE", "evidence_refs": ["evidence-membership"], "source_relation_id": "template-1"},
        "binding_resolution_id": "multimodal-binding-v2-00000001", "binding_status": "BINDING_RESOLVED",
        "direction_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED", "direction_source": "physical-arrow:arrow-1",
        "result_line_binding": {"scope_card_id": "card-1", "result_line_id": "result-line-1", "status": "RESULT_LINE_BOUND", "evidence_refs": ["evidence-line-1"]},
        "condition_layers": [{"layer_id": "condition-layer-1", "layer_type": "SHARED_TEMPLATE", "fields": {"temperature_c": {"value": 25, "status": "INHERITED", "provenance_ids": ["evidence-condition-1"], "source": "caption", "reason": None}}, "provenance_ids": ["evidence-condition-1"]}],
        "footnote_overrides": [], "result_fields": {name: {"value": None, "status": "NOT_APPLICABLE", "provenance_ids": ["evidence-line-1"], "source": "result-line", "reason": "NOT_DECLARED"} for name in ("yield", "ee", "dr", "er", "reaction_type")}, "evidence_refs": ["evidence-card-1", "evidence-membership", "evidence-line-1", "evidence-condition-1"], "status": "READY_FOR_INSTANCE_BUILD",
    }


def _write_sources(tmp_path, *, partial_conditions: bool = False) -> tuple:
    task = _task()
    if partial_conditions:
        task["condition_layers"][0]["fields"]["time_h"] = {
            "value": None,
            "status": "UNRESOLVED",
            "provenance_ids": ["evidence-condition-time"],
            "source": "caption",
            "reason": "TIME_NOT_STATED_IN_SOURCE",
        }
    task_artifact = make_artifact(schema_name=SCOPE_PAIR_TASKS_V2_SCHEMA_NAME, run_id="v2", stage_id="scope_series_expander_v2", status=ModuleStatus.SUCCESS, data={"document_id": "paper-v2", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "pair_tasks": [task], "migration_audit": [], "release_to_graph": False, "release_to_csv": False, "false_release_count": 0})
    pool_artifact = make_artifact(schema_name="chem_workflow.confirmed_structure_pool", run_id="v2", stage_id="structure_identity_resolver", status=ModuleStatus.SUCCESS, data={"document_id": "paper-v2", "resolver_version": "test", "structures": [{"structure_object_id": "product-object", "confirmation_fingerprint": "f" * 32, "source_crop_sha256": "c" * 64, "structure_identity_status": "STRUCTURE_IDENTITY_CONFIRMED", "stereo_status": "STEREO_CONFIRMED", "release_connectivity": True, "canonical_smiles": "CCO", "evidence_refs": ["evidence-product"]}], "status_summary": {}, "release_to_graph": False, "release_to_csv": False, "false_release_count": 0})
    task_path, pool_path = tmp_path / "scope_pair_tasks_v2.json", tmp_path / "confirmed_structure_pool.json"
    import json
    task_path.write_text(json.dumps(task_artifact), encoding="utf-8")
    pool_path.write_text(json.dumps(pool_artifact), encoding="utf-8")
    return task_path, pool_path


def _write_direct_v2_semantic_sources(tmp_path, *, label=None) -> tuple:
    """Create only explicit upstream evidence; no v1 Scope artifact exists."""
    import json

    topology = make_artifact(
        schema_name="chem_workflow.reaction_topology", run_id="v2", stage_id="topology_parser", status=ModuleStatus.SUCCESS,
        data={"document_id": "paper-v2", "figure_reactions": [{"reaction_id": "reaction-1", "figure_id": "scheme-1"}], "structure_objects": [{"structure_object_id": "product-object", "figure_id": "scheme-1"}]},
    )
    semantics = make_artifact(
        schema_name="chem_workflow.chemical_semantics", run_id="v2", stage_id="semantic_parser", status=ModuleStatus.SUCCESS,
        data={
            "document_id": "paper-v2",
            "scope_relation_templates": [{"scope_relation_template_id": "semantic-template-1", "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED", "applicable_conditions": ["condition-1"], "evidence_refs": ["evidence-semantic"]}],
            "condition_templates": [{"condition_template_id": "condition-1", "status": "CONDITION_TEMPLATE_CONFIRMED", "metal": ["Cu"], "catalysts": [], "ligand": ["L"], "solvents": ["THF"], "additives": [], "gases": ["H2"], "conditions": {"temperature_c": 25}, "field_confidences": {"metal": {"evidence_refs": ["evidence-condition"]}}, "evidence_refs": ["evidence-condition"], "provenance": []}],
        },
    )
    template_roles = make_artifact(
        schema_name="chem_workflow.template_role_resolution", run_id="v2", stage_id="topology_resume", status=ModuleStatus.SUCCESS,
        data={"document_id": "paper-v2", "templates": [{"template_id": "template-1", "figure_id": "scheme-1", "topology_reaction_id": "reaction-1", "template_role_status": "TEMPLATE_ROLE_CONFIRMED", "semantic_consistency": "LABEL_OPTIONAL_CONSISTENT", "semantic_scope_template_ids": ["semantic-template-1"], "evidence_refs": ["evidence-template"]}], "status_summary": {}, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False},
    )
    arrows = make_artifact(
        schema_name="chem_workflow.physical_arrow_resolution", run_id="v2", stage_id="topology_resume", status=ModuleStatus.SUCCESS,
        data={"document_id": "paper-v2", "arrows": [{"physical_arrow_id": "arrow-1", "template_id": "template-1", "template_reaction_ids": ["reaction-1"], "figure_id": "scheme-1", "product_side_object_ids": ["product-object"], "arrow_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED", "direction": "LEFT_TO_RIGHT", "evidence_refs": ["evidence-arrow"]}], "status_summary": {}, "release_to_scope": False, "release_to_graph": False, "release_to_csv": False},
    )
    cards = make_artifact(
        schema_name="chem_workflow.scope_cards", run_id="v2", stage_id="figure_label_resolver", status=ModuleStatus.SUCCESS,
        data={"document_id": "paper-v2", "cards": [{"scope_card_id": "card-1", "figure_id": "scheme-1", "structure_object_id": "product-object", "result_line_id": "result-line-1", "mapping_status": "INSTANCE_CONFIRMED", "compound_label": label, "footnotes": ["a"], "evidence_refs": ["evidence-card"]}]},
    )
    paths = {
        "reaction_topology": tmp_path / "reaction_topology.json",
        "chemical_semantics": tmp_path / "chemical_semantics.json",
        "template_role_resolution": tmp_path / "template_role_resolution.json",
        "physical_arrow_resolution": tmp_path / "physical_arrow_resolution.json",
        "scope_cards": tmp_path / "scope_cards.json",
    }
    for name, artifact in (("reaction_topology", topology), ("chemical_semantics", semantics), ("template_role_resolution", template_roles), ("physical_arrow_resolution", arrows), ("scope_cards", cards)):
        paths[name].write_text(json.dumps(artifact), encoding="utf-8")
    return paths["reaction_topology"], paths["chemical_semantics"], paths["template_role_resolution"], paths["physical_arrow_resolution"], paths["scope_cards"]


def test_null_labels_use_deterministic_participant_ids_and_complete_template_inverse_provenance(tmp_path, default_config, monkeypatch) -> None:
    task_path, pool_path = _write_sources(tmp_path)
    import chem_workflow.modules.reaction_instances_v2.builder as builder_module
    monkeypatch.setattr(builder_module, "_run_rdkit", lambda *args, **kwargs: {"status": "INVERSE_CONFIRMED", "reactant_smiles": "CC=O", "rule_id": "rule-carbonyl-1", "atom_mapping": {"0": 0}, "rdkit_validation": {"sanitize_pass": True, "reaction_center_unique": True, "inverse_roundtrip_pass": True}, "stereo_status": "NOT_APPLICABLE", "provenance_id": "evidence-rdkit-1"})
    module = ScopeReactionInstanceBuilderV2(ScopeReactionInstanceV2Settings(task_path, pool_path, migration_complete=False))
    result = module.run(context=RunContext("v2", tmp_path / "run", default_config), dependencies={}, input_fingerprint="v2")
    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["reaction_instances"][0]
    assert row["reactant_label"] is None and row["product_label"] is None
    assert row["reactant_participant_id"] == deterministic_participant_id(document_id="paper-v2", figure_id="scheme-1", template_id="template-1", scope_card_id="card-1", structure_object_id="template-derived-reactant:card-1", structure_confirmation_fingerprint="d" * 32)
    assert row["instance_status"] == "FORMAL_REACTION_READY"
    assert row["release_to_graph"] is False and row["release_to_csv"] is False
    transform = row["transformation_provenance"]
    assert transform["method"] == "REACTANT_STRUCTURE_TEMPLATE_DERIVED"
    assert transform["atom_mapping"] == {"0": 0}
    assert transform["rdkit_validation"]["inverse_roundtrip_pass"] is True
    assert result.artifact["data"]["false_release_count"] == 0


def test_partial_instances_route_only_to_partial_csv(tmp_path, default_config) -> None:
    task_path, pool_path = _write_sources(tmp_path)
    built = ScopeReactionInstanceBuilderV2(ScopeReactionInstanceV2Settings(task_path, pool_path)).run(context=RunContext("v2-partial", tmp_path / "build", default_config), dependencies={}, input_fingerprint="v2")
    row = built.artifact["data"]["reaction_instances"][0]
    assert row["instance_status"] == "PARTIAL_REACTION_VERIFIED"
    assert not row["release_to_graph"] and not row["release_to_csv"]
    instances_path = tmp_path / "reaction_instances_v2.json"
    instances_path.write_text(json.dumps(built.artifact), encoding="utf-8")
    exported = ScopeCsvExporterV2(ScopeCsvExportV2Settings(instances_path)).run(context=RunContext("v2-csv", tmp_path / "csv", default_config), dependencies={}, input_fingerprint="v2")
    assert exported.status is ModuleStatus.SUCCESS
    assert exported.artifact["data"]["formal_row_count"] == 0
    assert exported.artifact["data"]["partial_row_count"] == 1
    assert exported.artifact["data"]["audit_only_count"] == 0
    with open(exported.artifact["data"]["partial_reaction_results_csv"], encoding="utf-8", newline="") as handle:
        assert len(list(csv.reader(handle))) == 2
    delivery_rows = [json.loads(line) for line in Path(exported.artifact["data"]["delivery_rows_jsonl"]).read_text(encoding="utf-8").splitlines()]
    assert len(delivery_rows) == 1
    assert delivery_rows[0]["delivery_exit"] == "PARTIAL_CSV"
    assert delivery_rows[0]["participants"]["reactant"]["canonical_smiles"] is None
    assert delivery_rows[0]["participants"]["product"]["canonical_smiles"] == "CCO"
    assert len(delivery_rows[0]["source_instance_sha256"]) == 64
    manifest = json.loads(Path(exported.artifact["data"]["delivery_manifest_json"]).read_text(encoding="utf-8"))
    assert manifest["coverage"]["coverage_scope"] == "BUILT_REACTION_INSTANCES_V2_ONLY"
    assert manifest["coverage"]["delivery_exit_counts"] == {"FORMAL_CSV": 0, "PARTIAL_CSV": 1, "AUDIT_ONLY": 0}
    assert manifest["coverage"]["all_input_instances_accounted"] is True
    assert len(manifest["manifest_sha256"]) == 64
    nodes, reactions, _, queue = ReactionGraphBuilder._scope_instance_rows(built.artifact["data"])
    assert nodes == [] and reactions == [] and len(queue) == 1


def test_partial_condition_bundle_exports_confirmed_fields_without_formal_release(tmp_path, default_config, monkeypatch) -> None:
    """One unreported condition field must not erase a reviewed reaction."""
    task_path, pool_path = _write_sources(tmp_path, partial_conditions=True)
    import chem_workflow.modules.reaction_instances_v2.builder as builder_module

    monkeypatch.setattr(builder_module, "_run_rdkit", lambda *args, **kwargs: {
        "status": "INVERSE_CONFIRMED", "reactant_smiles": "CC=O", "rule_id": "rule-carbonyl-1",
        "atom_mapping": {"0": 0}, "stereo_status": "NOT_APPLICABLE",
        "rdkit_validation": {"sanitize_pass": True, "reaction_center_unique": True, "inverse_roundtrip_pass": True},
        "provenance_id": "evidence-rdkit-1",
    })
    built = ScopeReactionInstanceBuilderV2(ScopeReactionInstanceV2Settings(task_path, pool_path)).run(
        context=RunContext("v2-condition-partial", tmp_path / "build", default_config), dependencies={}, input_fingerprint="v2"
    )
    row = built.artifact["data"]["reaction_instances"][0]
    assert row["instance_status"] == "PARTIAL_REACTION_VERIFIED"
    assert row["blocking_reasons"] == ["CONDITION_TEMPLATE_PARTIAL"]
    assert not row["release_to_graph"] and not row["release_to_csv"]
    instances_path = tmp_path / "reaction_instances_v2.json"
    instances_path.write_text(json.dumps(built.artifact), encoding="utf-8")
    exported = ScopeCsvExporterV2(ScopeCsvExportV2Settings(instances_path)).run(
        context=RunContext("v2-condition-partial-csv", tmp_path / "csv", default_config), dependencies={}, input_fingerprint="v2"
    )
    assert exported.artifact["data"]["formal_row_count"] == 0
    assert exported.artifact["data"]["partial_row_count"] == 1
    with Path(exported.artifact["data"]["partial_reaction_results_csv"]).open(encoding="utf-8", newline="") as handle:
        row = next(csv.DictReader(handle))
    assert json.loads(row["confirmed_conditions"]) == {"temperature_c": 25}
    statuses = json.loads(row["condition_field_statuses"])
    assert any(item["field"] == "time_h" and item["status"] == "UNRESOLVED" and item["reason"] == "TIME_NOT_STATED_IN_SOURCE" for item in statuses)
    assert "CONDITION_TEMPLATE_PARTIAL" in row["blocking_reasons"]


def test_scope_v2_delivery_refuses_to_overwrite_a_sealed_exit(tmp_path, default_config) -> None:
    task_path, pool_path = _write_sources(tmp_path)
    built = ScopeReactionInstanceBuilderV2(ScopeReactionInstanceV2Settings(task_path, pool_path)).run(context=RunContext("v2-partial", tmp_path / "build", default_config), dependencies={}, input_fingerprint="v2")
    instances_path = tmp_path / "reaction_instances_v2.json"
    instances_path.write_text(json.dumps(built.artifact), encoding="utf-8")
    context = RunContext("v2-csv", tmp_path / "csv", default_config)
    first = ScopeCsvExporterV2(ScopeCsvExportV2Settings(instances_path)).run(context=context, dependencies={}, input_fingerprint="v2")
    assert first.status is ModuleStatus.SUCCESS
    partial_path = Path(first.artifact["data"]["partial_reaction_results_csv"])
    original_bytes = partial_path.read_bytes()
    second = ScopeCsvExporterV2(ScopeCsvExportV2Settings(instances_path)).run(context=context, dependencies={}, input_fingerprint="v2")
    assert second.status is ModuleStatus.FAILED
    assert second.artifact["issues"][0]["code"] == "DELIVERY_OUTPUT_EXISTS"
    assert partial_path.read_bytes() == original_bytes


def test_connectivity_only_product_enters_partial_but_never_formal_release(tmp_path, default_config) -> None:
    """A fingerprint-bound connectivity review is useful partial evidence.

    It must not be downgraded to an unresolved binding, nor can it bypass the
    strict-stereo requirement of the formal v2 validator.
    """
    task_path, pool_path = _write_sources(tmp_path)
    import json
    pool = json.loads(pool_path.read_text(encoding="utf-8"))
    record = pool["data"]["structures"][0]
    record["structure_identity_status"] = "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"
    record["stereo_status"] = "STEREO_UNRESOLVED"
    pool_path.write_text(json.dumps(pool), encoding="utf-8")
    built = ScopeReactionInstanceBuilderV2(ScopeReactionInstanceV2Settings(task_path, pool_path)).run(context=RunContext("v2-connectivity-only", tmp_path / "build", default_config), dependencies={}, input_fingerprint="v2")
    row = built.artifact["data"]["reaction_instances"][0]
    assert row["product_participant"]["canonical_smiles"] == "CCO"
    assert row["product_participant"]["structure_identity_status"] == "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"
    assert row["instance_status"] == "PARTIAL_REACTION_VERIFIED"
    assert not row["release_to_graph"] and not row["release_to_csv"]


def test_v1_scope_artifacts_are_contract_mismatches_and_never_enter_v2_csv(tmp_path, default_config) -> None:
    import json
    legacy_path = tmp_path / "reaction_instances.json"
    legacy_path.write_text(json.dumps(make_artifact(schema_name="chem_workflow.reaction_instances", run_id="legacy", stage_id="scope_reaction_instance_builder", status=ModuleStatus.NO_DATA, data={"document_id": "paper-v2", "source_pair_tasks_path": "x", "source_validated_structures_path": "x", "source_series_reactions_path": "x", "source_stereo_evidence_path": "x", "builder_version": "1", "reaction_instances": [], "status_summary": {}, "document_status": "NO_REACTION_INSTANCES"})), encoding="utf-8")
    assert validate_v2_artifact(legacy_path, REACTION_INSTANCES_V2_SCHEMA_NAME)["status"] == "SCOPE_INSTANCE_CONTRACT_MISMATCH"
    result = ScopeCsvExporterV2(ScopeCsvExportV2Settings(legacy_path)).run(context=RunContext("v2-legacy", tmp_path / "csv", default_config), dependencies={}, input_fingerprint="v1")
    assert result.status is ModuleStatus.FAILED
    assert result.artifact["issues"][0]["code"] == "SCOPE_INSTANCE_CONTRACT_MISMATCH"
    placeholder_paths = []
    for name in ("validated_structures", "validated_reactions", "visual_reviews", "resolved_structures", "reaction_topology", "multimodal_mapping", "chemical_semantics", "stereo_evidence"):
        path = tmp_path / f"{name}.json"
        path.write_text("{}", encoding="utf-8")
        placeholder_paths.append(path)
    graph = ReactionGraphBuilder(ReactionGraphSettings(*placeholder_paths[:7], stereo_evidence_path=placeholder_paths[7], reaction_instances_path=legacy_path))
    graph_result = graph.run(context=RunContext("v2-legacy-graph", tmp_path / "graph", default_config), dependencies={}, input_fingerprint="v1")
    assert graph_result.status is ModuleStatus.FAILED
    assert graph_result.artifact["issues"][0]["code"] == "SCOPE_INSTANCE_CONTRACT_MISMATCH"


def test_v2_semantics_and_expander_preserve_scope_card_binding_without_a_label_or_confirmed_arrow(tmp_path, default_config) -> None:
    import json
    topology_path, chemical_path, template_path, arrow_path, cards_path = _write_direct_v2_semantic_sources(tmp_path, label=None)
    arrows = json.loads(arrow_path.read_text(encoding="utf-8"))
    arrows["data"]["arrows"][0].update({"arrow_status": "ARROW_SHAFT_ONLY", "direction": "UNKNOWN"})
    arrows["payload"] = arrows["data"]
    arrow_path.write_text(json.dumps(arrows), encoding="utf-8")
    semantic_result = ScopeSemanticResolverV2(ScopeSemanticV2Settings(topology_path, chemical_path, template_path, arrow_path, cards_path)).run(context=RunContext("semantic-v2", tmp_path / "semantic", default_config), dependencies={}, input_fingerprint="v2")
    assert semantic_result.status is ModuleStatus.SUCCESS
    assert semantic_result.artifact["data"]["memberships"][0]["label"] is None
    template = semantic_result.artifact["data"]["shared_templates"][0]
    assert template["direction_status"] == "TEXT_TEMPLATE_DIRECTION_CONFIRMED"
    assert template["visual_topology"]["status"] == "NOT_AVAILABLE"
    assert "SEMANTIC_SCOPE_TEMPLATE_UNIQUE" in semantic_result.artifact["data"]["memberships"][0]["membership_evidence"]["binding_basis"]
    semantic_v2_path = tmp_path / "scope_semantics_v2.json"
    semantic_v2_path.write_text(json.dumps(semantic_result.artifact), encoding="utf-8")
    fingerprints_path = tmp_path / "fingerprints.json"
    fingerprints_path.write_text(json.dumps({"schema_name": "chem_workflow.structure_confirmation_fingerprints", "data": {"document_id": "paper-v2", "fingerprints": [{"structure_id": "product-object", "confirmation_fingerprint": "f" * 32}]}}), encoding="utf-8")
    pool_path = tmp_path / "confirmed_pool.json"
    pool_path.write_text(json.dumps({"schema_name": "chem_workflow.confirmed_structure_pool", "data": {"document_id": "paper-v2", "structures": [{"structure_object_id": "product-object", "confirmation_fingerprint": "f" * 32, "source_crop_sha256": "c" * 64, "structure_identity_status": "STRUCTURE_IDENTITY_CONFIRMED", "stereo_status": "STEREO_CONFIRMED", "release_connectivity": True, "canonical_smiles": "CCO"}]}}), encoding="utf-8")
    binding_result = MultimodalBindingResolverV2(MultimodalBindingResolverV2Settings(semantic_v2_path, cards_path, fingerprints_path, pool_path)).run(context=RunContext("binding-v2", tmp_path / "binding", default_config), dependencies={}, input_fingerprint="v2")
    assert binding_result.status is ModuleStatus.SUCCESS
    binding = binding_result.artifact["data"]["bindings"][0]
    assert binding["label"] is None and binding["participant_id"]
    assert "LABEL_OPTIONAL_UNRESOLVED" in binding["review_categories"]
    binding_path = tmp_path / "multimodal_binding_resolution_v2.json"
    binding_path.write_text(json.dumps(binding_result.artifact), encoding="utf-8")
    result = ScopeSeriesExpanderV2(ScopeSeriesExpanderV2Settings(semantic_v2_path, binding_path)).run(context=RunContext("expand-v2", tmp_path / "expand", default_config), dependencies={}, input_fingerprint="v2")
    assert result.status is ModuleStatus.SUCCESS
    task = result.artifact["data"]["pair_tasks"][0]
    assert task["product_label"] is None and task["reactant_label"] is None
    assert task["scope_card"]["scope_card_id"] == "card-1"
    assert task["result_line_binding"]["result_line_id"] == "result-line-1"
    assert task["footnote_overrides"] and task["product_participant"]["structure_confirmation_fingerprint"] == "f" * 32
    assert task["product_participant"]["selected_crop_sha256"] == "c" * 64


def test_v2_semantics_refuses_to_use_arrows_to_break_a_multiple_template_semantic_tie(tmp_path, default_config) -> None:
    """Arrows support a semantic relation but never choose between two of them."""
    import json

    topology_path, chemical_path, template_path, arrow_path, cards_path = _write_direct_v2_semantic_sources(tmp_path)
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    topology["data"]["figure_reactions"].append({"reaction_id": "reaction-2", "figure_id": "scheme-1"})
    topology["data"]["structure_objects"].extend([
        {"structure_object_id": "product-two", "figure_id": "scheme-1"},
        {"structure_object_id": "off-arrow", "figure_id": "scheme-1"},
    ])
    topology["payload"] = topology["data"]
    topology_path.write_text(json.dumps(topology), encoding="utf-8")
    chemical = json.loads(chemical_path.read_text(encoding="utf-8"))
    chemical["data"]["scope_relation_templates"].append({"scope_relation_template_id": "semantic-template-2", "status": "SCOPE_RELATION_TEMPLATE_CONFIRMED", "applicable_conditions": ["condition-1"], "evidence_refs": ["evidence-semantic-2"]})
    chemical["payload"] = chemical["data"]
    chemical_path.write_text(json.dumps(chemical), encoding="utf-8")
    roles = json.loads(template_path.read_text(encoding="utf-8"))
    roles["data"]["templates"].append({"template_id": "template-2", "figure_id": "scheme-1", "topology_reaction_id": "reaction-2", "template_role_status": "TEMPLATE_ROLE_CONFIRMED", "semantic_consistency": "LABEL_OPTIONAL_CONSISTENT", "semantic_scope_template_ids": ["semantic-template-2"], "evidence_refs": ["evidence-template-2"]})
    roles["payload"] = roles["data"]
    template_path.write_text(json.dumps(roles), encoding="utf-8")
    arrows = json.loads(arrow_path.read_text(encoding="utf-8"))
    arrows["data"]["arrows"].append({"physical_arrow_id": "arrow-2", "template_id": "template-2", "template_reaction_ids": ["reaction-2"], "figure_id": "scheme-1", "product_side_object_ids": ["product-two"], "arrow_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED", "direction": "LEFT_TO_RIGHT", "evidence_refs": ["evidence-arrow-2"]})
    arrows["payload"] = arrows["data"]
    arrow_path.write_text(json.dumps(arrows), encoding="utf-8")
    cards = json.loads(cards_path.read_text(encoding="utf-8"))
    cards["data"]["cards"].extend([
        {"scope_card_id": "card-two", "figure_id": "scheme-1", "structure_object_id": "product-two", "result_line_id": "result-line-two", "mapping_status": "INSTANCE_CONFIRMED", "compound_label": None, "footnotes": [], "evidence_refs": ["evidence-card-two"]},
        {"scope_card_id": "card-off-arrow", "figure_id": "scheme-1", "structure_object_id": "off-arrow", "result_line_id": "result-line-off-arrow", "mapping_status": "INSTANCE_CONFIRMED", "compound_label": None, "footnotes": [], "evidence_refs": ["evidence-card-off-arrow"]},
    ])
    cards["payload"] = cards["data"]
    cards_path.write_text(json.dumps(cards), encoding="utf-8")

    result = ScopeSemanticResolverV2(ScopeSemanticV2Settings(
        topology_path, chemical_path, template_path, arrow_path, cards_path,
    )).run(context=RunContext("physical-product-side", tmp_path / "semantic", default_config), dependencies={}, input_fingerprint="v2")
    memberships = {row["scope_card_id"]: row for row in result.artifact["data"]["memberships"]}
    assert memberships == {}
    unresolved = {
        row.get("scope_card_id"): row.get("reason")
        for row in result.artifact["data"]["unresolved_objects"]
        if row.get("scope_card_id") is not None
    }
    assert unresolved == {
        "card-1": "UNIQUE_SEMANTIC_TEMPLATE_FOR_SCOPE_FIGURE_REQUIRED",
        "card-two": "UNIQUE_SEMANTIC_TEMPLATE_FOR_SCOPE_FIGURE_REQUIRED",
        "card-off-arrow": "UNIQUE_SEMANTIC_TEMPLATE_FOR_SCOPE_FIGURE_REQUIRED",
    }


def test_v2_geometry_binding_can_recover_an_unlabeled_declared_scope_card(tmp_path, default_config) -> None:
    """A null label must not block a strictly-contained, one-to-one binding."""
    import json

    topology_path, chemical_path, template_path, arrow_path, cards_path = _write_direct_v2_semantic_sources(tmp_path, label=None)
    cards_artifact = json.loads(cards_path.read_text(encoding="utf-8"))
    card = cards_artifact["data"]["cards"][0]
    card.update({
        "mapping_status": "RESULT_LINE_UNRESOLVED",
        "card_region": [0, 0, 100, 100],
        "structure_region": [50, 10, 90, 70],
        "result_line_region": [5, 75, 45, 90],
        "card_region_sha256": "a" * 64,
        "candidate_structure_ids": ["product-object"],
        "reason": "RESULT_LINE_HAS_NO_EXPLICIT_COMPOUND_LABEL",
    })
    cards_artifact["payload"] = cards_artifact["data"]
    cards_path.write_text(json.dumps(cards_artifact), encoding="utf-8")
    binding = ScopeCardResultBindingResolverV2(ScopeCardResultBindingV2Settings(cards_path)).run(
        context=RunContext("result-binding-v2", tmp_path / "result-binding", default_config), dependencies={}, input_fingerprint="v2",
    )
    assert binding.status is ModuleStatus.SUCCESS
    record = binding.artifact["data"]["bindings"][0]
    assert record["label"] is None
    assert record["status"] == "RESULT_LINE_BOUND"
    assert "CARD_GEOMETRY_ONE_TO_ONE" in record["binding_basis"]
    assert not binding.artifact["data"]["release_to_graph"] and not binding.artifact["data"]["release_to_csv"]
    binding_path = tmp_path / "scope_card_result_bindings_v2.json"
    binding_path.write_text(json.dumps(binding.artifact), encoding="utf-8")
    semantic = ScopeSemanticResolverV2(ScopeSemanticV2Settings(
        topology_path, chemical_path, template_path, arrow_path, cards_path,
        scope_card_result_bindings_v2_path=binding_path,
    )).run(context=RunContext("semantic-v2-geometry", tmp_path / "semantic", default_config), dependencies={}, input_fingerprint="v2")
    assert semantic.status is ModuleStatus.SUCCESS
    membership = semantic.artifact["data"]["memberships"][0]
    assert membership["label"] is None
    assert "SCOPE_CARD_RESULT_BINDING_V2" in membership["membership_evidence"]["binding_basis"]


def test_v2_local_segment_geometry_repairs_a_mispartitioned_unlabeled_card(tmp_path, default_config) -> None:
    """A bad legacy card boundary may be repaired only from one existing segment."""
    import json

    cards = make_artifact(
        schema_name="chem_workflow.scope_cards", run_id="geometry-repair", stage_id="figure_label_resolver", status=ModuleStatus.SUCCESS,
        data={"document_id": "paper-v2", "cards": [{
            "scope_card_id": "card-repair", "figure_id": "scheme-1", "structure_object_id": "segment-a",
            "result_line_id": "line-a", "compound_label": None, "mapping_status": "RESULT_LINE_UNRESOLVED",
            "card_region": [200, 200, 260, 260], "structure_region": [10, 10, 80, 60],
            "result_line_region": [10, 70, 80, 90], "candidate_structure_ids": ["segment-a", "segment-b"],
            "evidence_refs": ["line-a:ocr"],
        }]},
    )
    segments = {
        "document_id": "paper-v2",
        "segments": [
            {"segment_id": "segment-a", "figure_id": "scheme-1", "bbox_figure": [10, 10, 80, 60], "provenance_ids": ["segment-a-evidence"]},
            {"segment_id": "segment-b", "figure_id": "scheme-1", "bbox_figure": [120, 10, 190, 60], "provenance_ids": ["segment-b-evidence"]},
        ],
    }
    cards_path, segments_path = tmp_path / "scope_cards.json", tmp_path / "structure_segments.json"
    cards_path.write_text(json.dumps(cards), encoding="utf-8")
    segments_path.write_text(json.dumps(segments), encoding="utf-8")

    result = ScopeCardResultBindingResolverV2(
        ScopeCardResultBindingV2Settings(cards_path, segments_path)
    ).run(context=RunContext("geometry-repair", tmp_path / "binding", default_config), dependencies={}, input_fingerprint="v2")

    assert result.status is ModuleStatus.SUCCESS
    row = result.artifact["data"]["bindings"][0]
    assert row["structure_object_id"] == "segment-a"
    assert row["candidate_structure_ids"] == ["segment-a"]
    assert row["card_region"] == [10.0, 10.0, 80.0, 90.0]
    assert "CARD_REGION_REBUILT_FROM_DECLARED_STRUCTURE_AND_RESULT_LINE" in row["binding_basis"]
    assert row["label"] is None and not result.artifact["data"]["release_to_graph"]


def test_v2_local_segment_geometry_resolves_only_a_unique_valid_label_card(tmp_path, default_config) -> None:
    """A valid observed label cannot rescue a selected structure outside its card band."""
    import json

    cards = make_artifact(
        schema_name="chem_workflow.scope_cards", run_id="geometry-band", stage_id="figure_label_resolver", status=ModuleStatus.SUCCESS,
        data={"document_id": "paper-v2", "cards": [
            {
                "scope_card_id": "card-unique", "figure_id": "scheme-1", "structure_object_id": "segment-a",
                "result_line_id": "line-a", "compound_label": "2a", "mapping_status": "INSTANCE_REVIEW_REQUIRED",
                "card_region": [0, 0, 100, 100], "structure_search_band": [0, 0, 100, 60],
                "structure_region": [10, 10, 60, 50], "result_line_region": [10, 70, 80, 90],
                "candidate_structure_ids": ["segment-a", "segment-b"], "evidence_refs": ["line-a:ocr", "result-token-a"],
            },
            {
                "scope_card_id": "card-conflict", "figure_id": "scheme-1", "structure_object_id": "segment-a",
                "result_line_id": "line-b", "compound_label": "2b", "mapping_status": "INSTANCE_REVIEW_REQUIRED",
                "card_region": [0, 0, 100, 100], "structure_search_band": [0, 60, 100, 100],
                "structure_region": [10, 10, 60, 50], "result_line_region": [10, 70, 80, 90],
                "candidate_structure_ids": ["segment-a", "segment-b"], "evidence_refs": ["line-b:ocr", "result-token-b"],
            },
        ]},
    )
    segments = {
        "document_id": "paper-v2",
        "segments": [
            {"segment_id": "segment-a", "figure_id": "scheme-1", "bbox_figure": [10, 10, 60, 50]},
            {"segment_id": "segment-b", "figure_id": "scheme-1", "bbox_figure": [10, 65, 60, 95]},
        ],
    }
    cards_path, segments_path = tmp_path / "scope_cards.json", tmp_path / "structure_segments.json"
    cards_path.write_text(json.dumps(cards), encoding="utf-8")
    segments_path.write_text(json.dumps(segments), encoding="utf-8")

    result = ScopeCardResultBindingResolverV2(
        ScopeCardResultBindingV2Settings(cards_path, segments_path)
    ).run(context=RunContext("geometry-band", tmp_path / "binding", default_config), dependencies={}, input_fingerprint="v2")

    assert result.status is ModuleStatus.REVIEW_REQUIRED
    bound = result.artifact["data"]["bindings"]
    unresolved = result.artifact["data"]["unresolved_bindings"]
    assert len(bound) == 1 and bound[0]["scope_card_id"] == "card-unique"
    assert "CARD_SEARCH_BAND_SEGMENT_ONE_TO_ONE" in bound[0]["binding_basis"]
    assert {row["scope_card_id"] for row in unresolved} == {"card-conflict"}
    assert unresolved[0]["reason"] == "LOCAL_CARD_GEOMETRY_NOT_ONE_TO_ONE"
    assert result.artifact["data"]["false_release_count"] == 0


def test_v2_result_binding_rejects_duplicate_declared_result_line(tmp_path, default_config) -> None:
    """One result line cannot silently bind two different structures."""
    import json

    cards = make_artifact(
        schema_name="chem_workflow.scope_cards", run_id="binding-conflict", stage_id="figure_label_resolver", status=ModuleStatus.SUCCESS,
        data={"document_id": "paper-v2", "cards": [
            {"scope_card_id": "card-one", "figure_id": "scheme-1", "structure_object_id": "structure-one", "result_line_id": "line-one", "mapping_status": "INSTANCE_CONFIRMED", "compound_label": "2a", "evidence_refs": ["line-one:ocr"]},
            {"scope_card_id": "card-two", "figure_id": "scheme-1", "structure_object_id": "structure-two", "result_line_id": "line-one", "mapping_status": "INSTANCE_CONFIRMED", "compound_label": "2b", "evidence_refs": ["line-one:ocr"]},
        ]},
    )
    cards_path = tmp_path / "duplicate-scope-cards.json"
    cards_path.write_text(json.dumps(cards), encoding="utf-8")
    result = ScopeCardResultBindingResolverV2(ScopeCardResultBindingV2Settings(cards_path)).run(
        context=RunContext("result-binding-conflict", tmp_path / "binding", default_config), dependencies={}, input_fingerprint="v2",
    )
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    assert result.artifact["data"]["bindings"] == []
    assert {row["reason"] for row in result.artifact["data"]["unresolved_bindings"]} == {"ONE_TO_ONE_RESOURCE_CONFLICT"}
    assert result.artifact["data"]["false_release_count"] == 0


def test_curated_scope_attestation_recovers_only_existing_arrow_relation_condition_and_card_candidates(tmp_path, default_config) -> None:
    """A reviewed source-arrow selection is explicit evidence, not a release bypass."""
    import json

    topology_path, chemical_path, template_path, arrow_path, cards_path = _write_direct_v2_semantic_sources(tmp_path, label="2a")
    template_artifact = json.loads(template_path.read_text(encoding="utf-8"))
    template = template_artifact["data"]["templates"][0]
    template.update({
        "template_role_status": "ARROW_DIRECTION_UNRESOLVED",
        "semantic_consistency": "CONFLICT",
        "semantic_scope_template_ids": [],
        "arrow_candidates": [{"arrow_id": "source-arrow-1", "direction": "LEFT_TO_RIGHT", "status": "ARROW_RELATION_INFERRED"}],
    })
    template_artifact["payload"] = template_artifact["data"]
    template_path.write_text(json.dumps(template_artifact), encoding="utf-8")
    arrow_artifact = json.loads(arrow_path.read_text(encoding="utf-8"))
    arrow_artifact["data"]["arrows"][0].update({"arrow_status": "ARROW_SHAFT_ONLY", "direction": "UNKNOWN"})
    arrow_artifact["payload"] = arrow_artifact["data"]
    arrow_path.write_text(json.dumps(arrow_artifact), encoding="utf-8")
    choices_path = tmp_path / "review_choices.json"
    choices_path.write_text(json.dumps({
        "document_id": "paper-v2", "reviewer": "CANDIDATE_REVIEW",
        "template_choices": [{
            "template_id": "template-1", "scope_relation_template_id": "semantic-template-1",
            "arrow_candidate_id": "source-arrow-1", "direction": "LEFT_TO_RIGHT",
            "condition_template_ids": ["condition-1"],
        }],
        "scope_card_choices": [{
            "scope_card_id": "card-1", "structure_object_id": "product-object",
            "result_line_id": "result-line-1", "role": "PRODUCT_INSTANCE",
        }],
    }), encoding="utf-8")
    attested = ScopeSemanticAttestationV2(ScopeSemanticAttestationV2Settings(
        topology_path, chemical_path, template_path, cards_path, choices_path,
    )).run(context=RunContext("attestation-v2", tmp_path / "attestation", default_config), dependencies={}, input_fingerprint="attestation")
    assert attested.status is ModuleStatus.SUCCESS
    assert not attested.artifact["data"]["release_to_graph"] and attested.artifact["data"]["false_release_count"] == 0
    attestation_path = tmp_path / "curated_scope_semantic_evidence_v2.json"
    attestation_path.write_text(json.dumps(attested.artifact), encoding="utf-8")
    semantics = ScopeSemanticResolverV2(ScopeSemanticV2Settings(
        topology_path, chemical_path, template_path, arrow_path, cards_path, attestation_path,
    )).run(context=RunContext("semantic-v2", tmp_path / "semantic", default_config), dependencies={}, input_fingerprint="attested")
    assert semantics.artifact["data"]["shared_templates"][0]["direction_status"] == "PHYSICAL_ARROW_DIRECTION_CONFIRMED"
    assert semantics.artifact["data"]["memberships"][0]["scope_card_id"] == "card-1"
    assert semantics.artifact["data"]["condition_layers"]
    assert not semantics.artifact["data"]["release_to_csv"]


def test_curated_scope_attestation_can_select_existing_text_semantics_without_an_arrow(tmp_path, default_config) -> None:
    """Review may retain a cited semantic relation when no arrow is reliable."""
    import json

    topology_path, chemical_path, template_path, arrow_path, cards_path = _write_direct_v2_semantic_sources(tmp_path, label="2a")
    roles = json.loads(template_path.read_text(encoding="utf-8"))
    roles["data"]["templates"][0].update({
        "template_role_status": "ARROW_DIRECTION_UNRESOLVED",
        "semantic_consistency": "CONFLICT",
        "semantic_scope_template_ids": [],
    })
    roles["payload"] = roles["data"]
    template_path.write_text(json.dumps(roles), encoding="utf-8")
    arrows = json.loads(arrow_path.read_text(encoding="utf-8"))
    arrows["data"]["arrows"][0].update({"arrow_status": "ARROW_SHAFT_ONLY", "direction": "UNKNOWN"})
    arrows["payload"] = arrows["data"]
    arrow_path.write_text(json.dumps(arrows), encoding="utf-8")
    choices_path = tmp_path / "semantic_only_review_choices.json"
    choices_path.write_text(json.dumps({
        "document_id": "paper-v2", "reviewer": "CANDIDATE_REVIEW",
        "template_choices": [{
            "template_id": "template-1", "scope_relation_template_id": "semantic-template-1",
            "condition_template_ids": ["condition-1"],
        }],
        "scope_card_choices": [{
            "scope_card_id": "card-1", "structure_object_id": "product-object",
            "result_line_id": "result-line-1", "role": "PRODUCT_INSTANCE",
        }],
    }), encoding="utf-8")
    attested = ScopeSemanticAttestationV2(ScopeSemanticAttestationV2Settings(
        topology_path, chemical_path, template_path, cards_path, choices_path,
    )).run(context=RunContext("semantic-only-attestation", tmp_path / "attestation", default_config), dependencies={}, input_fingerprint="semantic-only")
    assert attested.status is ModuleStatus.SUCCESS
    assert attested.artifact["data"]["template_attestations"][0]["direction_status"] == "TEXT_TEMPLATE_DIRECTION_CONFIRMED"
    attestation_path = tmp_path / "semantic_only_attestation.json"
    attestation_path.write_text(json.dumps(attested.artifact), encoding="utf-8")
    semantics = ScopeSemanticResolverV2(ScopeSemanticV2Settings(
        topology_path, chemical_path, template_path, arrow_path, cards_path, attestation_path,
    )).run(context=RunContext("semantic-only-scope", tmp_path / "semantic", default_config), dependencies={}, input_fingerprint="semantic-only")
    template = semantics.artifact["data"]["shared_templates"][0]
    assert template["direction_status"] == "TEXT_TEMPLATE_DIRECTION_CONFIRMED"
    assert template["visual_topology"]["status"] == "NOT_AVAILABLE"
    assert semantics.artifact["data"]["memberships"][0]["scope_card_id"] == "card-1"


def test_curated_scope_attestation_rejects_noncandidate_fields(tmp_path, default_config) -> None:
    import json

    topology_path, chemical_path, template_path, _arrow_path, cards_path = _write_direct_v2_semantic_sources(tmp_path)
    choices_path = tmp_path / "invalid_review_choices.json"
    choices_path.write_text(json.dumps({
        "document_id": "paper-v2", "reviewer": "CANDIDATE_REVIEW", "template_choices": [],
        "scope_card_choices": [], "smiles": "CCO",
    }), encoding="utf-8")
    result = ScopeSemanticAttestationV2(ScopeSemanticAttestationV2Settings(
        topology_path, chemical_path, template_path, cards_path, choices_path,
    )).run(context=RunContext("invalid-attestation", tmp_path / "attestation", default_config), dependencies={}, input_fingerprint="invalid")
    assert result.status is ModuleStatus.FAILED
    assert result.artifact["issues"][0]["code"] == "MODULE_EXCEPTION"


def test_v1_series_template_assignment_stays_read_only_migration_audit(tmp_path, default_config) -> None:
    """A v1 suffix relation cannot silently become v2 membership evidence."""
    import json
    legacy_path = tmp_path / "legacy_pair_tasks.json"
    legacy_path.write_text(json.dumps({"schema_name": "chem_workflow.scope_pair_tasks", "data": {"pair_tasks": [{"relationship_status": "SERIES_TEMPLATE_INFERRED_PAIR"}]}}), encoding="utf-8")
    audit = audit_v1_pair_tasks(legacy_path)
    assert audit["status"] == "LEGACY_INSTANCE_MIGRATION_REVIEW_REQUIRED"
    assert not audit["participant_created"] and not audit["formal_instance_created"]
    assert not audit["release_to_graph"] and not audit["release_to_csv"]


def test_binding_resolver_blocks_duplicate_structure_or_result_line_without_creating_participants(tmp_path, default_config) -> None:
    import json
    memberships = []
    cards = []
    for card_id in ("card-1", "card-2"):
        refs = [f"evidence-{card_id}"]
        memberships.append({
            "membership_id": f"membership-{card_id}", "template_id": "template-1", "scope_card_id": card_id,
            "figure_id": "scheme-1", "structure_object_id": "product-object", "role": "PRODUCT_INSTANCE",
            "status": "TEMPLATE_MEMBERSHIP_CONFIRMED", "result_line_binding": {"scope_card_id": card_id, "result_line_id": "result-line-1", "status": "RESULT_LINE_BOUND", "evidence_refs": refs},
            "membership_evidence": {"source_relation_id": "template-1", "scope_card_evidence_refs": refs, "template_evidence_refs": ["evidence-arrow"]},
            "evidence_refs": [*refs, "evidence-arrow"], "label": None, "footnotes": [],
        })
        cards.append({"scope_card_id": card_id, "figure_id": "scheme-1", "structure_object_id": "product-object", "result_line_id": "result-line-1", "mapping_status": "INSTANCE_CONFIRMED", "compound_label": None, "evidence_refs": refs})
    semantics = make_artifact(schema_name="chem_workflow.scope_semantics_v2", run_id="binding", stage_id="scope_semantic_resolver_v2", status=ModuleStatus.SUCCESS, data={"document_id": "paper-v2", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "shared_templates": [{"template_id": "template-1", "figure_id": "scheme-1", "direction_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED", "direction_source": "arrow-1", "evidence_refs": ["evidence-arrow"]}], "memberships": memberships, "condition_layers": [], "unresolved_objects": [], "release_to_graph": False, "release_to_csv": False, "false_release_count": 0})
    paths = {"semantics": tmp_path / "semantics.json", "cards": tmp_path / "cards.json", "fingerprints": tmp_path / "fingerprints.json", "pool": tmp_path / "pool.json"}
    paths["semantics"].write_text(json.dumps(semantics), encoding="utf-8")
    paths["cards"].write_text(json.dumps({"schema_name": "chem_workflow.scope_cards", "data": {"document_id": "paper-v2", "cards": cards}}), encoding="utf-8")
    paths["fingerprints"].write_text(json.dumps({"schema_name": "chem_workflow.structure_confirmation_fingerprints", "data": {"document_id": "paper-v2", "fingerprints": [{"structure_id": "product-object", "confirmation_fingerprint": "f" * 32}]}}), encoding="utf-8")
    paths["pool"].write_text(json.dumps({"schema_name": "chem_workflow.confirmed_structure_pool", "data": {"document_id": "paper-v2", "structures": [{"structure_object_id": "product-object", "confirmation_fingerprint": "f" * 32, "source_crop_sha256": "c" * 64, "structure_identity_status": "STRUCTURE_IDENTITY_CONFIRMED", "stereo_status": "STEREO_CONFIRMED", "release_connectivity": True, "canonical_smiles": "CCO"}]}}), encoding="utf-8")
    result = MultimodalBindingResolverV2(MultimodalBindingResolverV2Settings(paths["semantics"], paths["cards"], paths["fingerprints"], paths["pool"])).run(context=RunContext("binding-conflict", tmp_path / "binding", default_config), dependencies={}, input_fingerprint="v2")
    assert result.status is ModuleStatus.REVIEW_REQUIRED
    rows = result.artifact["data"]["unresolved_bindings"]
    assert len(rows) == 2 and all(row["resolution_status"] == "BINDING_CONFLICT" for row in rows)
    assert all(row["participant_id"] is None and "BINDING_CONFLICT" in row["review_categories"] for row in rows)


def test_binding_uses_only_declared_segment_alias_for_canonical_structure_object(tmp_path, default_config) -> None:
    """A ScopeCard segment ID may resolve to exactly one pool structure ID."""
    import json
    semantics = make_artifact(schema_name="chem_workflow.scope_semantics_v2", run_id="binding", stage_id="scope_semantic_resolver_v2", status=ModuleStatus.SUCCESS, data={"document_id": "paper-v2", "v2_contract_version": SCOPE_INSTANCE_V2_VERSION, "shared_templates": [{"template_id": "template-1", "figure_id": "scheme-1", "direction_status": "PHYSICAL_ARROW_DIRECTION_CONFIRMED", "direction_source": "arrow-1", "evidence_refs": ["evidence-arrow"]}], "memberships": [{"membership_id": "membership-1", "template_id": "template-1", "scope_card_id": "card-1", "figure_id": "scheme-1", "structure_object_id": "segment-003", "role": "PRODUCT_INSTANCE", "status": "TEMPLATE_MEMBERSHIP_CONFIRMED", "result_line_binding": {"scope_card_id": "card-1", "result_line_id": "result-line-1", "status": "RESULT_LINE_BOUND", "evidence_refs": ["evidence-card"]}, "membership_evidence": {"source_relation_id": "template-1", "scope_card_evidence_refs": ["evidence-card"], "template_evidence_refs": ["evidence-arrow"]}, "evidence_refs": ["evidence-card", "evidence-arrow"], "label": None, "footnotes": []}], "condition_layers": [], "unresolved_objects": [], "release_to_graph": False, "release_to_csv": False, "false_release_count": 0})
    paths = {"semantics": tmp_path / "semantics.json", "cards": tmp_path / "cards.json", "fingerprints": tmp_path / "fingerprints.json", "pool": tmp_path / "pool.json"}
    paths["semantics"].write_text(json.dumps(semantics), encoding="utf-8")
    paths["cards"].write_text(json.dumps({"schema_name": "chem_workflow.scope_cards", "data": {"document_id": "paper-v2", "cards": [{"scope_card_id": "card-1", "figure_id": "scheme-1", "structure_object_id": "segment-003", "result_line_id": "result-line-1", "mapping_status": "INSTANCE_CONFIRMED", "compound_label": None, "evidence_refs": ["evidence-card"]}]}}), encoding="utf-8")
    paths["fingerprints"].write_text(json.dumps({"schema_name": "chem_workflow.structure_confirmation_fingerprints", "data": {"document_id": "paper-v2", "fingerprints": [{"structure_id": "structure:canonical-003", "confirmation_fingerprint": "f" * 32}]}}), encoding="utf-8")
    paths["pool"].write_text(json.dumps({"schema_name": "chem_workflow.confirmed_structure_pool", "data": {"document_id": "paper-v2", "structures": [{"structure_object_id": "structure:canonical-003", "segment_id": "segment-003", "confirmation_fingerprint": "f" * 32, "source_crop_sha256": "c" * 64, "structure_identity_status": "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY", "stereo_status": "STEREO_UNRESOLVED", "release_connectivity": True, "canonical_smiles": "CCO"}]}}), encoding="utf-8")
    result = MultimodalBindingResolverV2(MultimodalBindingResolverV2Settings(paths["semantics"], paths["cards"], paths["fingerprints"], paths["pool"])).run(context=RunContext("segment-alias", tmp_path / "binding", default_config), dependencies={}, input_fingerprint="v2")
    row = result.artifact["data"]["bindings"][0]
    assert row["structure_object_id"] == "structure:canonical-003"
    assert row["participant_id"]
