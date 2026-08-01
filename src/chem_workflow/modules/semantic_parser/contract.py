from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.chemical_semantics import CHEMICAL_SEMANTICS_SCHEMA, SCHEMA_NAME


class SemanticParserModule(BaseModule):
    stage_id = "semantic_parser"
    schema_name = SCHEMA_NAME
    output_schema = CHEMICAL_SEMANTICS_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_layout_path": None,
            "source_layout_sha256": None,
            "semantic_output_path": None,
            "parser_version": "semantic-parser-1.0.0",
            "candidate_backend": {"status": "NOT_RUN"},
            "retrieved_blocks": [],
            "evidence_records": [],
            "entities": [],
            "compound_registry": [],
            "compound_mentions": [],
            "reaction_events": [],
            "explicit_reaction_events": [],
            "reaction_families": [],
            "screening_reaction_variants": [],
            "condition_templates": [],
            "condition_evidence_graph": {
                "graph_version": "condition-evidence-graph-1.0.0",
                "contexts": [], "agents": [], "relations": [], "derived_fields": [], "unresolved_bindings": [],
            },
            "scope_relation_templates": [],
            "text_reactions": [],
            "symbol_definitions": [],
            "status_summary": {"NO_REACTION_EVIDENCE": 1},
            "document_status": "NO_REACTION_EVIDENCE",
            "model_window_failures": [],
        }
