from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.ocsr_candidate import OCSR_CANDIDATE_SCHEMA, SCHEMA_NAME


class OcsrModule(BaseModule):
    stage_id = "ocsr"
    schema_name = SCHEMA_NAME
    output_schema = OCSR_CANDIDATE_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_segments_path": None,
            "source_crop_qc_path": None,
            "ocsr_output_path": None,
            "ocsr_version": "primary-ocsr-with-escalation-1.0.0",
            "execution_config": {},
            "targets": [],
            "status_summary": {},
            "document_status": "NO_ELIGIBLE_CROPS",
        }
