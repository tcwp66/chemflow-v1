from __future__ import annotations
import json, subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.schemas.scope_series import REACTION_INSTANCES_SCHEMA
from chem_workflow.statuses.common import ModuleStatus

@dataclass(frozen=True)
class ScopeReactionInstanceSettings:
    pair_tasks_path: Path; validated_structures_path: Path | None = None; series_reactions_path: Path | None = None; stereo_evidence_path: Path | None = None; rdkit_command: tuple[str,...]=(); timeout_seconds:int=60
def _data(path:Path)->dict[str,Any]:
    value=load_json(path); value=value.get("data",value) if isinstance(value,dict) else value
    if not isinstance(value,dict): raise ValueError(f"invalid public JSON: {path}")
    return value
def _rdkit(command:tuple[str,...], request:dict[str,Any], timeout:int)->dict[str,Any]:
    if not command:return {"status":"RDKIT_NOT_CONFIGURED"}
    try: result=subprocess.run(list(command),input=json.dumps(request).encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False)
    except subprocess.TimeoutExpired:return {"status":"RDKIT_TIMEOUT"}
    if result.returncode:return {"status":"RDKIT_FAILED"}
    try: value=json.loads(result.stdout.decode())
    except (UnicodeDecodeError,json.JSONDecodeError):value=None
    return value if isinstance(value,dict) else {"status":"RDKIT_INVALID_OUTPUT"}
class ScopeReactionInstanceBuilder(BaseModule):
    stage_id="scope_reaction_instance_builder"; schema_name="chem_workflow.reaction_instances"; output_schema=REACTION_INSTANCES_SCHEMA
    public_artifact_filename="reaction_instances.json"
    def __init__(self,settings:ScopeReactionInstanceSettings): self.settings=settings
    def empty_data(self): return {"document_id":"unavailable","source_pair_tasks_path":"unavailable","source_validated_structures_path":"unavailable","source_series_reactions_path":"unavailable","source_stereo_evidence_path":"unavailable","builder_version":"1.1.0","reaction_instances":[],"status_summary":{},"document_status":"NO_REACTION_INSTANCES"}
    def execute(self,context,inputs):
        del inputs
        paths={"tasks":self.settings.pair_tasks_path.resolve()}
        if self.settings.validated_structures_path is not None: paths["validated"]=self.settings.validated_structures_path.resolve()
        if self.settings.series_reactions_path is not None: paths["series"]=self.settings.series_reactions_path.resolve()
        if self.settings.stereo_evidence_path is not None: paths["stereo"]=self.settings.stereo_evidence_path.resolve()
        tasks=_data(paths["tasks"])
        validated=_data(paths["validated"]) if "validated" in paths else {"document_id":tasks.get("document_id"),"validated_structures":[]}
        series=_data(paths["series"]) if "series" in paths else {"document_id":tasks.get("document_id"),"template_relations":[]}
        stereo=_data(paths["stereo"]) if "stereo" in paths else {"document_id":tasks.get("document_id"),"records":[]}
        ids={str(x.get("document_id")) for x in (tasks,validated,series,stereo)}
        if len(ids)!=1: raise ValueError("scope task, validation, and series artifacts must share document_id")
        structures={str(x.get("segment_id")):x for x in validated.get("validated_structures",[]) if isinstance(x,dict) and isinstance(x.get("segment_id"),str)}
        stereo_by_structure={str(x.get("structure_id")):x for x in stereo.get("records",[]) if isinstance(x,dict) and isinstance(x.get("structure_id"),str)}
        templates={str(x.get("figure_id")):x for x in series.get("template_relations",[]) if isinstance(x,dict) and x.get("status")=="SERIES_TEMPLATE_INFERRED_PAIR" and isinstance(x.get("reaction_delta"),dict)}
        rows=[]
        for task in tasks.get("pair_tasks",[]):
            if not isinstance(task,dict):continue
            blockers=[]; product=structures.get(str(task.get("product_segment_id"))); template=templates.get(str(task.get("figure_id")))
            product_smiles=product.get("canonical_smiles_isomeric") if isinstance(product,dict) else None
            if not isinstance(product,dict): blockers.append("PRODUCT_PIPELINE_NOT_COMPLETED" if "validated" not in paths else "PRODUCT_NOT_RELEASED_TO_GRAPH")
            elif product.get("release_to_graph") is not True or not isinstance(product_smiles,str): blockers.append("PRODUCT_NOT_RELEASED_TO_GRAPH")
            stereo_record=stereo_by_structure.get(str(product.get("structure_id"))) if isinstance(product,dict) else None
            if isinstance(product,dict) and (not isinstance(stereo_record,dict) or stereo_record.get("release_to_csv") is not True): blockers.append("STEREO_EVIDENCE_NOT_RELEASED_FOR_CSV")
            if template is None: blockers.append("TEMPLATE_DELTA_NOT_VALIDATED")
            inverse={"status":"NOT_RUN"}; reactant=None
            if not blockers:
                inverse=_rdkit(self.settings.rdkit_command,{"operation":"infer_inverse","product_smiles":product_smiles,"reaction_delta":template["reaction_delta"]},self.settings.timeout_seconds)
                if inverse.get("status")!="INVERSE_CONFIRMED" or inverse.get("sanitize_pass") is not True or inverse.get("heavy_atom_count_preserved") is not True or inverse.get("connectivity_preserved") is not True: blockers.append(str(inverse.get("status") or "INVERSE_UNRESOLVED"))
                else: reactant=inverse.get("reactant_smiles")
            released=not blockers and isinstance(reactant,str)
            rid="scope-rxn-"+sha256_value({"task":task.get("pair_task_id"),"product":product_smiles})[:16]
            refs=list(dict.fromkeys([*task.get("evidence_refs",[]),*(product.get("evidence_refs",[]) if isinstance(product,dict) else []),*(stereo_record.get("evidence_refs",[]) if isinstance(stereo_record,dict) else [])])) or [rid]
            rows.append({"reaction_id":rid,"reactant_label":task["reactant_label"],"product_label":task["product_label"],"reactant_smiles":reactant if released else None,"product_smiles":product_smiles if released else None,"pair_type":"SERIES_TEMPLATE_INFERRED_PAIR","structure_origin":{"product_structure_id":product.get("structure_id") if isinstance(product,dict) else None,"product_segment_id":task.get("product_segment_id"),"product_validation_status":product.get("validation_status") if isinstance(product,dict) else None,"stereo_evidence_status":stereo_record.get("stereo_status") if isinstance(stereo_record,dict) else None,"reactant_method":"RDKIT_TEMPLATE_INVERSE" if released else None,"template_reaction_id":template.get("template_reaction_id") if template else None,"inverse_validation":inverse},"conditions":task.get("conditions",{}),"yield":task.get("yield"),"ee":task.get("ee"),"provenance":refs,"release_status":"REACTION_INSTANCE_VALIDATED" if released else "BLOCKED","blocking_reasons":sorted(set(blockers))})
        status="REACTION_INSTANCES_RELEASED" if rows and all(x["release_status"]=="REACTION_INSTANCE_VALIDATED" for x in rows) else "REACTION_INSTANCES_PARTIAL" if rows else "NO_REACTION_INSTANCES"; module=ModuleStatus.SUCCESS if status=="REACTION_INSTANCES_RELEASED" else ModuleStatus.REVIEW_REQUIRED if rows else ModuleStatus.NO_DATA
        data={"document_id":ids.pop(),"source_pair_tasks_path":str(paths["tasks"]),"source_validated_structures_path":str(paths.get("validated") or "UPSTREAM_NOT_PROVIDED"),"source_series_reactions_path":str(paths.get("series") or "UPSTREAM_NOT_PROVIDED"),"source_stereo_evidence_path":str(paths.get("stereo") or "UPSTREAM_NOT_PROVIDED"),"builder_version":"1.1.0","reaction_instances":rows,"status_summary":dict(Counter(x["release_status"] for x in rows)),"document_status":status}
        return ModuleExecution(status=module,data=data,metrics={"instance_count":len(rows),"released_count":sum(x["release_status"]=="REACTION_INSTANCE_VALIDATED" for x in rows),"blocked_count":sum(x["release_status"]!="REACTION_INSTANCE_VALIDATED" for x in rows)})
