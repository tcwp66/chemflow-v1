from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.evidence_arbitration import EVIDENCE_ARBITRATION_SCHEMA, SCHEMA_NAME


class EvidenceArbitrationModule(BaseModule):
    stage_id = "evidence_arbitration"
    producer_module = "evidence_arbitrator"
    schema_name = SCHEMA_NAME
    output_schema = EVIDENCE_ARBITRATION_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable", "source_candidate_evidence_path": "unavailable",
            "arbitrator_version": "evidence-arbitrator-1.0.0", "decisions": [],
            "outputs": {
                "final_validated_dataset_csv": "unavailable", "supported_candidate_dataset_csv": "unavailable",
                "unresolved_review_queue_csv": "unavailable", "contradicted_records_jsonl": "unavailable",
                "compound_candidates_jsonl": "unavailable",
            },
            "status_summary": {"NO_CANDIDATES": 1}, "document_status": "NO_CANDIDATES",
        }
