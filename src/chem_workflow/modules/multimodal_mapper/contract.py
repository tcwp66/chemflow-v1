from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.multimodal_mapping import MULTIMODAL_MAPPING_SCHEMA, SCHEMA_NAME


class MultimodalMapperModule(BaseModule):
    stage_id = "multimodal_mapper"
    schema_name = SCHEMA_NAME
    output_schema = MULTIMODAL_MAPPING_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable-document",
            "source_semantics_path": None,
            "source_topology_path": None,
            "source_figure_labels_path": None,
            "mapping_output_path": None,
            "mapper_version": "unavailable",
            "mappings": [],
            "provisional_reactions": [],
            "unresolved_objects": [],
            "status_summary": {"REVIEW_REQUIRED": 1},
            "document_status": "REVIEW_REQUIRED",
        }
