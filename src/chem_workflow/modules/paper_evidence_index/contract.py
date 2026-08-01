from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.paper_evidence_index import PAPER_EVIDENCE_INDEX_SCHEMA, SCHEMA_NAME


class PaperEvidenceIndexModule(BaseModule):
    stage_id = "paper_evidence_index"
    producer_module = "paper_evidence_indexer"
    schema_name = SCHEMA_NAME
    output_schema = PAPER_EVIDENCE_INDEX_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_document_layout_path": "unavailable",
            "source_chemical_semantics_path": "unavailable",
            "source_si_layout_paths": [],
            "index_version": "paper-evidence-index-1.2.0",
            "evidence_records": [], "compound_registry": [], "reaction_registry": [],
            "abbreviation_registry": [], "condition_registry": [],
            "outputs": {
                "paper_evidence_index_jsonl": "unavailable", "compound_registry_json": "unavailable",
                "reaction_registry_json": "unavailable", "abbreviation_registry_json": "unavailable",
                "condition_registry_json": "unavailable", "index_manifest_json": "unavailable",
            },
            "status_summary": {"NO_EVIDENCE": 1}, "document_status": "NO_EVIDENCE",
        }
