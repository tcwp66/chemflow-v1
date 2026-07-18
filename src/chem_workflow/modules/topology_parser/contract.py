from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.reaction_topology import REACTION_TOPOLOGY_SCHEMA, SCHEMA_NAME


class TopologyParserModule(BaseModule):
    stage_id = "topology_parser"
    schema_name = SCHEMA_NAME
    output_schema = REACTION_TOPOLOGY_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable-document",
            "source_layout_path": None,
            "source_layout_sha256": None,
            "topology_output_path": None,
            "parser_version": "unavailable",
            "candidate_backend": {"status": "NOT_EXECUTED"},
            "figures": [],
            "structure_objects": [],
            "arrow_objects": [],
            "condition_regions": [],
            "figure_reactions": [],
            "unresolved_objects": [],
            "status_summary": {"REVIEW_REQUIRED": 1},
            "document_status": "REVIEW_REQUIRED",
        }
