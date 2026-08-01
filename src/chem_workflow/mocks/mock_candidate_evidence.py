from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.candidate_evidence import CandidateEvidenceModule
from chem_workflow.statuses.common import ModuleStatus


class MockCandidateEvidence(CandidateEvidenceModule):
    def execute(self, context, inputs) -> ModuleExecution:
        data = self.empty_data()
        data.update({
            "document_id": str(inputs["ocsr"]["data"]["document_id"]),
            "source_paper_evidence_index_path": "mock://paper_evidence_index.json",
            "source_crop_qc_path": "mock://crop_qc.json",
            "source_ocsr_candidates_path": "mock://ocsr_candidates.json",
            "outputs": {
                "candidate_evidence_bundles_json": "mock://candidate_evidence_bundles.json",
                "structure_candidate_store_json": "mock://structure_candidate_store.json",
                "evidence_bundle_root": "mock://evidence_bundles",
            },
        })
        return ModuleExecution(status=ModuleStatus.NO_DATA, data=data, metrics={"mock": True, "model_invocation_count": 0})
