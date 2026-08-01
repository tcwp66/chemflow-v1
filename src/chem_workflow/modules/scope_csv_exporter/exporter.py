from __future__ import annotations
import csv
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json
from chem_workflow.schemas.scope_series import SCOPE_CSV_SCHEMA
from chem_workflow.statuses.common import ModuleStatus
DELIVERY_HEADERS=["reaction_id","Reactant SMILES","Product SMILES","Pressure/atm","Temperature/C","Time/h","yield","ee","pair_type"]
AUDIT_HEADERS=DELIVERY_HEADERS+["reactant_label","product_label","release_status","blocking_reasons","candidate_summary","provenance"]
_FORMAL_STEREO_STATUSES={"STEREO_NOT_APPLICABLE","STEREO_TEXT_CONFIRMED","STEREO_IMAGE_CONFIRMED","STEREO_TEXT_IMAGE_CONFIRMED","STEREO_XRAY_CONFIRMED","STEREO_CONFIRMED"}
@dataclass(frozen=True)
class ScopeCsvExportSettings: reaction_instances_path:Path
def _data(path:Path)->dict[str,Any]:
    v=load_json(path);v=v.get("data",v) if isinstance(v,dict) else v
    if not isinstance(v,dict):raise ValueError("reaction_instances must be JSON object")
    return v
def _write(path:Path,headers:list[str],rows:list[list[str]]):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+".tmp")
    with temporary.open("w",encoding="utf-8",newline="") as f:
        csv.writer(f,lineterminator="\r\n").writerows([headers,*rows])
        f.flush();os.fsync(f.fileno())
    temporary.replace(path)
class ScopeCsvExporter(BaseModule):
    stage_id="scope_csv_exporter";schema_name="chem_workflow.scope_csv_export";output_schema=SCOPE_CSV_SCHEMA
    def __init__(self,settings:ScopeCsvExportSettings):self.settings=settings
    def empty_data(self):return {"delivery_csv":"unavailable","audit_csv":"unavailable","report_json":"unavailable","exported_rows":0,"audit_rows":0,"blocked_rows":0,"validation_pass":False}
    def execute(self,context,inputs):
        del inputs;source=_data(self.settings.reaction_instances_path.resolve()); rows=source.get("reaction_instances",[]); context.prepare();out=context.artifact_dir/self.stage_id;delivery=out/"scope_delivery.csv";audit=out/"scope_audit.csv"; report_path=out/"scope_csv_export_report.json"; delivered=[];audited=[]
        for r in rows:
            if not isinstance(r,dict):continue
            cond=r.get("conditions",{}) if isinstance(r.get("conditions"),dict) else {}; base=[str(r.get("reaction_id") or ""),str(r.get("reactant_smiles") or ""),str(r.get("product_smiles") or ""),"" if cond.get("pressure_atm") is None else str(cond.get("pressure_atm")),"" if cond.get("temperature_c") is None else str(cond.get("temperature_c")),"" if cond.get("default_time_h") is None else str(cond.get("default_time_h")),"" if r.get("yield") is None else str(r.get("yield")),"" if r.get("ee") is None else str(r.get("ee")),str(r.get("pair_type") or "")]
            origin=r.get("structure_origin") if isinstance(r.get("structure_origin"),dict) else {}
            audited.append(base+[str(r.get("reactant_label") or ""),str(r.get("product_label") or ""),str(r.get("release_status") or ""),";".join(r.get("blocking_reasons",[])),str(origin),";".join(r.get("provenance",[]))])
            stereo_status=str(origin.get("stereo_evidence_status") or "")
            if r.get("release_status")=="REACTION_INSTANCE_VALIDATED" and base[1] and base[2] and stereo_status in _FORMAL_STEREO_STATUSES: delivered.append(base)
        _write(delivery,DELIVERY_HEADERS,delivered);_write(audit,AUDIT_HEADERS,audited)
        valid=all(len(x)==len(DELIVERY_HEADERS) and x[1] and x[2] for x in delivered) and len(audited)==len(rows);report={"exported_rows":len(delivered),"audit_rows":len(audited),"blocked_rows":len(rows)-len(delivered),"validation_pass":valid};atomic_write_json(report_path,report)
        data={"delivery_csv":str(delivery),"audit_csv":str(audit),"report_json":str(report_path),**report}
        return ModuleExecution(status=ModuleStatus.SUCCESS if valid else ModuleStatus.REVIEW_REQUIRED,data=data)
