from __future__ import annotations
import csv, json
from pathlib import Path
from chem_workflow.modules.scope_series_expander import ScopeSeriesExpander, ScopeSeriesExpanderSettings
from chem_workflow.modules.scope_reaction_instances import ScopeReactionInstanceBuilder, ScopeReactionInstanceSettings
from chem_workflow.modules.scope_csv_exporter import ScopeCsvExporter, ScopeCsvExportSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.statuses.common import ModuleStatus

def _scope(path: Path) -> None:
    suffixes=["a","b","l","o","z","aa"]
    relation={"scope_relation_id":"scope-1","figure_id":"scheme-1","topology_reaction_id":"top-1","direction":"LEFT_TO_RIGHT","reactant_template":{"role":"REACTANT_TEMPLATE","label":"1","figure_object_id":"r","segment_id":"rt","is_explicitly_drawn":True,"evidence_refs":["r"]},"product_template":{"role":"PRODUCT_TEMPLATE","label":"2","figure_object_id":"p","segment_id":"pt","is_explicitly_drawn":True,"evidence_refs":["p"]},"caption_scope_evidence":["caption"],"condition_seed_evidence":["caption"],"product_text_evidence":[],"shared_conditions":{"pressure_atm":70,"temperature_c":80,"default_time_h":24,"evidence_refs":["caption"]},"evidence_refs":["caption"],"status":"SCOPE_SEMANTICS_CONFIRMED","reason":None}
    rows=[]
    for s in suffixes:
        rows.append({"scope_instance_id":f"i{s}","scope_relation_id":"scope-1","figure_id":"scheme-1","label":f"2{s}","label_prefix":"2","label_suffix":s,"role":"PRODUCT_INSTANCE","template_role":"PRODUCT_TEMPLATE","segment_id":f"seg-{s}","figure_object_id":None,"is_explicitly_drawn":True,"implied_counterpart_label":f"1{s}","implied_counterpart_role":"REACTANT_INSTANCE","counterpart_is_explicitly_drawn":False,"relationship_status":"SERIES_TEMPLATE_INFERRED_PAIR","evidence_refs":[f"label-{s}"],"status":"SCOPE_SEMANTICS_CONFIRMED"})
    path.write_text(json.dumps({"document_id":"paper","template_relations":[relation],"instance_assignments":rows}),encoding="utf-8")

def test_scope_expansion_is_suffix_matched_and_failure_is_local(tmp_path, default_config) -> None:
    scope=tmp_path/"scope.json"; _scope(scope)
    expanded=ScopeSeriesExpander(ScopeSeriesExpanderSettings(scope)).run(context=RunContext("expand",tmp_path/"expand",default_config),dependencies={},input_fingerprint="x")
    assert expanded.status is ModuleStatus.SUCCESS
    tasks=expanded.artifact["data"]["pair_tasks"]
    assert {(x["reactant_label"],x["product_label"]) for x in tasks}=={("1a","2a"),("1b","2b"),("1l","2l"),("1o","2o"),("1z","2z"),("1aa","2aa")}
    assert ("1a","2b") not in {(x["reactant_label"],x["product_label"]) for x in tasks}
    task_path=tmp_path/"tasks.json";task_path.write_text(json.dumps(expanded.artifact),encoding="utf-8")
    validated={"document_id":"paper","validated_structures":[{"segment_id":"seg-a","structure_id":"a","canonical_smiles_isomeric":"CC(O)c1ccccc1","release_to_graph":True,"evidence_refs":["a"]}]}
    series={"document_id":"paper","template_relations":[]}
    vp=tmp_path/"validated.json";sp=tmp_path/"series.json";vp.write_text(json.dumps(validated),encoding="utf-8");sp.write_text(json.dumps(series),encoding="utf-8")
    built=ScopeReactionInstanceBuilder(ScopeReactionInstanceSettings(task_path,vp,sp)).run(context=RunContext("build",tmp_path/"build",default_config),dependencies={},input_fingerprint="x")
    assert len(built.artifact["data"]["reaction_instances"])==6
    assert all(x["release_status"]=="BLOCKED" for x in built.artifact["data"]["reaction_instances"])

def test_scope_csv_releases_only_verified_rows_and_audits_all(tmp_path, default_config) -> None:
    source={"document_id":"paper","reaction_instances":[
        {"reaction_id":"r-a","reactant_label":"1a","product_label":"2a","reactant_smiles":"CC(=O)c1ccccc1","product_smiles":"CC(O)c1ccccc1","pair_type":"SERIES_TEMPLATE_INFERRED_PAIR","structure_origin":{"stereo_evidence_status":"STEREO_NOT_APPLICABLE"},"conditions":{"pressure_atm":70,"temperature_c":80,"default_time_h":24},"yield":95,"ee":98,"provenance":["a"],"release_status":"REACTION_INSTANCE_VALIDATED","blocking_reasons":[]},
        {"reaction_id":"r-b","reactant_label":"1b","product_label":"2b","reactant_smiles":None,"product_smiles":None,"pair_type":"SERIES_TEMPLATE_INFERRED_PAIR","structure_origin":{},"conditions":{},"yield":None,"ee":None,"provenance":["b"],"release_status":"BLOCKED","blocking_reasons":["PRODUCT_NOT_RELEASED_TO_GRAPH"]}]}
    path=tmp_path/"instances.json";path.write_text(json.dumps(source),encoding="utf-8")
    result=ScopeCsvExporter(ScopeCsvExportSettings(path)).run(context=RunContext("csv",tmp_path/"csv",default_config),dependencies={},input_fingerprint="x")
    assert result.status is ModuleStatus.SUCCESS
    with Path(result.artifact["data"]["delivery_csv"]).open(encoding="utf-8",newline="") as f: assert len(list(csv.reader(f)))==2
    with Path(result.artifact["data"]["audit_csv"]).open(encoding="utf-8",newline="") as f: assert len(list(csv.reader(f)))==3


def test_scope_instances_are_auditable_when_product_pipeline_has_not_started(tmp_path, default_config) -> None:
    scope = tmp_path / "scope.json"; _scope(scope)
    expanded = ScopeSeriesExpander(ScopeSeriesExpanderSettings(scope)).run(context=RunContext("expand", tmp_path / "expand", default_config), dependencies={}, input_fingerprint="x")
    task_path = tmp_path / "tasks.json"; task_path.write_text(json.dumps(expanded.artifact), encoding="utf-8")
    built = ScopeReactionInstanceBuilder(ScopeReactionInstanceSettings(task_path)).run(context=RunContext("build", tmp_path / "build", default_config), dependencies={}, input_fingerprint="x")
    rows = built.artifact["data"]["reaction_instances"]
    assert len(rows) == 6
    assert all(row["release_status"] == "BLOCKED" for row in rows)
    assert all("PRODUCT_PIPELINE_NOT_COMPLETED" in row["blocking_reasons"] for row in rows)
    output = ScopeCsvExporter(ScopeCsvExportSettings(tmp_path / "instances.json"))
    instance_path = tmp_path / "instances.json"; instance_path.write_text(json.dumps(built.artifact), encoding="utf-8")
    exported = output.run(context=RunContext("csv", tmp_path / "csv", default_config), dependencies={}, input_fingerprint="x")
    with Path(exported.artifact["data"]["delivery_csv"]).open(encoding="utf-8", newline="") as handle:
        assert len(list(csv.reader(handle))) == 1
    with Path(exported.artifact["data"]["audit_csv"]).open(encoding="utf-8", newline="") as handle:
        assert len(list(csv.reader(handle))) == 7


def test_scope_expansion_has_27_suffix_matched_pairs_without_cross_pairing(tmp_path, default_config) -> None:
    scope = tmp_path / "scope-27.json"
    suffixes = [chr(ord("a") + index) for index in range(26)] + ["aa"]
    relation = {"scope_relation_id": "scope-1", "figure_id": "scheme-1", "evidence_refs": ["caption"], "status": "SCOPE_SEMANTICS_CONFIRMED", "shared_conditions": {}}
    assignments = [
        {"scope_instance_id": f"i-{suffix}", "scope_relation_id": "scope-1", "figure_id": "scheme-1", "label": f"2{suffix}", "label_suffix": suffix, "role": "PRODUCT_INSTANCE", "implied_counterpart_label": f"1{suffix}", "evidence_refs": [f"label-{suffix}"], "status": "SCOPE_SEMANTICS_CONFIRMED"}
        for suffix in suffixes
    ]
    scope.write_text(json.dumps({"document_id": "guan", "template_relations": [relation], "instance_assignments": assignments}), encoding="utf-8")
    result = ScopeSeriesExpander(ScopeSeriesExpanderSettings(scope)).run(context=RunContext("scope-27", tmp_path / "run", default_config), dependencies={}, input_fingerprint="scope-27")
    pairs = {(row["reactant_label"], row["product_label"]) for row in result.artifact["data"]["pair_tasks"]}
    assert result.status is ModuleStatus.SUCCESS
    assert len(pairs) == 27
    assert pairs == {(f"1{suffix}", f"2{suffix}") for suffix in suffixes}
