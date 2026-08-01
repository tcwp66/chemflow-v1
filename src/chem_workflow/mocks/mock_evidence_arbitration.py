from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.evidence_arbitration import EvidenceArbitrationModule
from chem_workflow.statuses.common import ModuleStatus


class MockEvidenceArbitration(EvidenceArbitrationModule):
    def execute(self, context, inputs) -> ModuleExecution:
        data = self.empty_data()
        data.update({
            "document_id": str(inputs["candidate_evidence"]["data"]["document_id"]),
            "source_candidate_evidence_path": "mock://candidate_evidence_bundles.json",
            "outputs": {
                "final_validated_dataset_csv": "mock://final_validated_dataset.csv",
                "supported_candidate_dataset_csv": "mock://supported_candidate_dataset.csv",
                "unresolved_review_queue_csv": "mock://unresolved_review_queue.csv",
                "contradicted_records_jsonl": "mock://contradicted_records.jsonl",
                "compound_candidates_jsonl": "mock://compound_candidates.jsonl",
            },
        })
        return ModuleExecution(status=ModuleStatus.NO_DATA, data=data, metrics={"mock": True, "model_invocation_count": 0})
