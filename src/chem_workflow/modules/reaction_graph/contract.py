from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.reaction_graph import REACTION_GRAPH_SCHEMA, REACTION_GRAPH_SCHEMA_NAME


class ReactionGraphModule(BaseModule):
    stage_id = "reaction_graph"
    schema_name = REACTION_GRAPH_SCHEMA_NAME
    output_schema = REACTION_GRAPH_SCHEMA

    def empty_data(self) -> dict:
        return {
            "graph_id": "unavailable",
            "document_id": "unavailable",
            "source_paths": {},
            "compound_nodes": [],
            "reaction_nodes": [],
            "relations": [],
            "routes": [],
            "graph_status": "GRAPH_PARTIAL",
            "graph_builder_version": "reaction-graph-builder-1.0.0",
            "graph_provenance": [],
            "outputs": {
                "reaction_graph": "unavailable",
                "graph_build_report": "unavailable",
                "graph_review_queue": "unavailable",
            },
            "status_summary": {"GRAPH_PARTIAL": 1},
            "nodes": [],
            "edges": [],
        }
