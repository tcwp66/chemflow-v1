from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.candidate_evidence import CANDIDATE_EVIDENCE_SCHEMA, SCHEMA_NAME


class CandidateEvidenceModule(BaseModule):
    stage_id = "candidate_evidence"
    producer_module = "candidate_evidence_retriever"
    schema_name = SCHEMA_NAME
    output_schema = CANDIDATE_EVIDENCE_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable", "source_paper_evidence_index_path": "unavailable",
            "source_crop_qc_path": "unavailable", "source_ocsr_candidates_path": "unavailable",
            "bundle_version": "candidate-evidence-retriever-1.0.0", "structure_candidate_store": [], "bundles": [],
            "outputs": {"candidate_evidence_bundles_json": "unavailable", "structure_candidate_store_json": "unavailable", "evidence_bundle_root": "unavailable"},
            "status_summary": {"NO_STRUCTURE_TARGETS": 1}, "document_status": "NO_STRUCTURE_TARGETS",
        }
