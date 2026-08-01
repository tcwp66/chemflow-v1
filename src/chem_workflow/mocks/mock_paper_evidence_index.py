from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.paper_evidence_index import PaperEvidenceIndexModule
from chem_workflow.statuses.common import ModuleStatus


class MockPaperEvidenceIndex(PaperEvidenceIndexModule):
    def execute(self, context, inputs) -> ModuleExecution:
        data = self.empty_data()
        data.update({
            "document_id": str(inputs["document_parser"]["data"]["document_id"]),
            "source_document_layout_path": "mock://document_layout.json",
            "source_chemical_semantics_path": "mock://chemical_semantics.json",
            "outputs": {
                "paper_evidence_index_jsonl": "mock://paper_evidence_index.jsonl",
                "compound_registry_json": "mock://compound_registry.json",
                "reaction_registry_json": "mock://reaction_registry.json",
                "abbreviation_registry_json": "mock://abbreviation_registry.json",
                "condition_registry_json": "mock://condition_registry.json",
                "index_manifest_json": "mock://index_manifest.json",
            },
        })
        return ModuleExecution(status=ModuleStatus.NO_DATA, data=data, metrics={"mock": True, "model_invocation_count": 0})
