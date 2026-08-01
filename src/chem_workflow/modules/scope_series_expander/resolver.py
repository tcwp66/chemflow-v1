from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.schemas.scope_series import PAIR_TASKS_SCHEMA
from chem_workflow.statuses.common import ModuleStatus

@dataclass(frozen=True)
class ScopeSeriesExpanderSettings: scope_semantics_path: Path
def _data(path: Path) -> dict[str, Any]:
    value=load_json(path); value=value.get("data",value) if isinstance(value,dict) else value
    if not isinstance(value,dict): raise ValueError("scope_semantics must be a JSON object")
    return value
class ScopeSeriesExpander(BaseModule):
    stage_id="scope_series_expander"; schema_name="chem_workflow.scope_pair_tasks"; output_schema=PAIR_TASKS_SCHEMA
    public_artifact_filename="pair_tasks.json"
    def __init__(self,settings:ScopeSeriesExpanderSettings): self.settings=settings
    def empty_data(self): return {"document_id":"unavailable","source_scope_semantics_path":"unavailable","expander_version":"1.0.0","pair_tasks":[],"unresolved_objects":[],"status_summary":{"NO_PAIR_TASKS":1},"document_status":"NO_PAIR_TASKS"}
    def execute(self,context,inputs):
        del inputs; path=self.settings.scope_semantics_path.resolve(); source=_data(path); tasks=[]; unresolved=[]
        relations={str(x.get("scope_relation_id")):x for x in source.get("template_relations",[]) if isinstance(x,dict) and x.get("status")=="SCOPE_SEMANTICS_CONFIRMED"}
        for item in source.get("instance_assignments",[]):
            if not isinstance(item,dict) or item.get("status")!="SCOPE_SEMANTICS_CONFIRMED": continue
            relation=relations.get(str(item.get("scope_relation_id")))
            if relation is None or item.get("role")!="PRODUCT_INSTANCE" or not isinstance(item.get("implied_counterpart_label"),str):
                unresolved.append({"scope_instance_id":item.get("scope_instance_id"),"reason":"SCOPE_INSTANCE_SEMANTICS_INCOMPLETE"}); continue
            task_id="scope-pair-"+sha256_value({"relation":item["scope_relation_id"],"product":item.get("label"),"segment":item.get("segment_id")})[:16]
            refs=list(dict.fromkeys([*relation.get("evidence_refs",[]),*item.get("evidence_refs",[])])) or [task_id]
            tasks.append({"pair_task_id":task_id,"scope_relation_id":item["scope_relation_id"],"figure_id":item["figure_id"],"reactant_label":item["implied_counterpart_label"],"product_label":item["label"],"product_segment_id":item.get("segment_id"),"pair_type":"SERIES_TEMPLATE_INFERRED_PAIR","conditions":relation.get("shared_conditions",{}),"evidence_refs":refs,"status":"PENDING_PRODUCT_PIPELINE"})
        tasks.sort(key=lambda x:(x["product_label"],x["pair_task_id"]))
        status="PAIR_TASKS_READY" if tasks and not unresolved else "REVIEW_REQUIRED" if tasks or unresolved else "NO_PAIR_TASKS"; module=ModuleStatus.SUCCESS if status=="PAIR_TASKS_READY" else ModuleStatus.REVIEW_REQUIRED if status=="REVIEW_REQUIRED" else ModuleStatus.NO_DATA
        data={"document_id":source["document_id"],"source_scope_semantics_path":str(path),"expander_version":"1.0.0","pair_tasks":tasks,"unresolved_objects":unresolved,"status_summary":dict(Counter(x["status"] for x in tasks)),"document_status":status}
        return ModuleExecution(status=module,data=data,metrics={"pair_task_count":len(tasks),"unresolved_count":len(unresolved)})
