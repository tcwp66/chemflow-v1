from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.mocks.common import mock_provenance
from chem_workflow.modules.semantic_parser import SemanticParserModule
from chem_workflow.statuses.common import ModuleStatus


class MockSemanticParser(SemanticParserModule):
    """Schema-valid fixed fixture; production text parsing is not used by mock-run."""

    def execute(self, context, inputs) -> ModuleExecution:
        evidence_id = "mock-text-reaction-1"
        mention_a = {"mention_text": "MOCK_ENTITY_A", "source_block_id": "text-1", "evidence_ref": evidence_id, "confidence": 1.0, "status": "RESOLVED"}
        mention_b = {"mention_text": "MOCK_ENTITY_B", "source_block_id": "text-1", "evidence_ref": evidence_id, "confidence": 1.0, "status": "RESOLVED"}
        confidence = {"confidence": 1.0, "status": "RULE_CONFIRMED", "evidence_refs": [evidence_id], "reason": "Mock fixture."}
        conditions = {"temperature_c": None, "pressure_atm": None, "time_h": None, "equivalents": [], "mol_percent": [], "yield_percent": None, "ee_percent": None, "dr": None, "inherited_from": None}
        return ModuleExecution(
            status=ModuleStatus.SUCCESS,
            data={
                "document_id": "mock-document",
                "source_layout_path": "mock://document_layout.json",
                "source_layout_sha256": None,
                "semantic_output_path": "mock://chemical_semantics.json",
                "parser_version": "mock-1.0.0",
                "candidate_backend": {"name": "OpenChemIE", "status": "NOT_CONFIGURED"},
                "retrieved_blocks": ["text-1"],
                "evidence_records": [{"evidence_id": evidence_id, "source_block_id": "text-1", "page_number": 1, "bbox": [0.1, 0.1, 0.9, 0.2], "block_type": "TEXT", "source_type": "MOCK", "text": "MOCK_ENTITY_A -> MOCK_ENTITY_B", "selection_reasons": ["MOCK"], "text_window_char_span": [0, 30]}],
                "entities": [
                    {"entity_id": "entity-A", "label": "MOCK_ENTITY_A", "normalized_label": "MOCK_ENTITY_A", "entity_type": "COMPOUND_LABEL", "mentions": [mention_a], "source_refs": [evidence_id], "confidence": 1.0, "status": "RESOLVED"},
                    {"entity_id": "entity-B", "label": "MOCK_ENTITY_B", "normalized_label": "MOCK_ENTITY_B", "entity_type": "COMPOUND_LABEL", "mentions": [mention_b], "source_refs": [evidence_id], "confidence": 1.0, "status": "RESOLVED"},
                ],
                "compound_registry": [
                    {"compound_label": "MOCK_ENTITY_A", "mentions": [mention_a], "source_blocks": ["text-1"], "evidence_refs": [evidence_id], "status": "RESOLVED"},
                    {"compound_label": "MOCK_ENTITY_B", "mentions": [mention_b], "source_blocks": ["text-1"], "evidence_refs": [evidence_id], "status": "RESOLVED"},
                ],
                "compound_mentions": [],
                "reaction_events": [{"event_id": "text-rxn-001", "source_blocks": ["text-1"], "reactant_labels": ["MOCK_ENTITY_A"], "product_labels": ["MOCK_ENTITY_B"], "reaction_type": None, "metal": [], "catalysts": [], "ligand": [], "solvents": [], "additives": [], "gases": [], "conditions": conditions, "figure_refs": [], "table_refs": [], "entry_refs": [], "field_confidences": {"reactant_labels": confidence, "product_labels": confidence}, "evidence_refs": [evidence_id], "coreference_status": "NOT_APPLICABLE", "status": "TEXT_CONFIRMED"}],
                "explicit_reaction_events": [{"event_id": "text-rxn-001", "source_blocks": ["text-1"], "reactant_labels": ["MOCK_ENTITY_A"], "product_labels": ["MOCK_ENTITY_B"], "reaction_type": None, "metal": [], "catalysts": [], "ligand": [], "solvents": [], "additives": [], "gases": [], "conditions": conditions, "figure_refs": [], "table_refs": [], "entry_refs": [], "field_confidences": {"reactant_labels": confidence, "product_labels": confidence}, "evidence_refs": [evidence_id], "coreference_status": "NOT_APPLICABLE", "status": "TEXT_CONFIRMED"}],
                "reaction_families": [],
                "screening_reaction_variants": [],
                "condition_templates": [],
                "condition_evidence_graph": {
                    "graph_version": "condition-evidence-graph-1.0.0",
                    "contexts": [], "agents": [], "relations": [], "derived_fields": [], "unresolved_bindings": [],
                },
                "scope_relation_templates": [],
                "text_reactions": [{"mention_id": "text-rxn-001", "reactant_entity_ids": ["entity-A"], "product_entity_ids": ["entity-B"], "conditions": conditions, "confidence": 1.0, "source_refs": [evidence_id]}],
                "symbol_definitions": [],
                "status_summary": {"TEXT_CONFIRMED": 1},
                "document_status": "TEXT_CONFIRMED",
                "model_candidates": [],
                "model_window_failures": [],
            },
            provenance=[mock_provenance(evidence_id, self.stage_id, ["data.entities", "data.text_reactions[0]"])],
            metrics={"entity_count": 2, "reaction_mention_count": 1, "mock": True},
        )
