from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.mocks.common import mock_provenance
from chem_workflow.modules.multimodal_mapper import MultimodalMapperModule
from chem_workflow.statuses.common import ModuleStatus


class MockMultimodalMapper(MultimodalMapperModule):
    def execute(self, context, inputs) -> ModuleExecution:
        semantics = inputs["semantic_parser"]["data"]
        topologies = inputs["topology_parser"]["data"]
        if not semantics["text_reactions"] or not topologies["figure_reactions"]:
            return ModuleExecution(status=ModuleStatus.NO_DATA, data=self.empty_data())

        text_reaction = semantics["text_reactions"][0]
        topology = topologies["figure_reactions"][0]
        evidence_id = "mock-mapping-1"
        return ModuleExecution(
            status=ModuleStatus.SUCCESS,
            data={
                "document_id": "mock-document",
                "source_semantics_path": "mock://chemical_semantics.json",
                "source_topology_path": "mock://reaction_topology.json",
                "mapping_output_path": "mock://multimodal_mapping.json",
                "mapper_version": "mock-1.0.0",
                "mappings": [
                    {
                        "figure_object_id": "structure-A",
                        "compound_label": "MOCK_ENTITY_A",
                        "reaction_role": "REACTANT",
                        "text_event_id": text_reaction["mention_id"],
                        "mapping_evidence": [evidence_id],
                        "confidence": 1.0,
                        "status": "MULTIMODAL_CONFIRMED",
                        "label_status": "LABEL_PRESENT",
                    },
                    {
                        "figure_object_id": "structure-B",
                        "compound_label": "MOCK_ENTITY_B",
                        "reaction_role": "PRODUCT",
                        "text_event_id": text_reaction["mention_id"],
                        "mapping_evidence": [evidence_id],
                        "confidence": 1.0,
                        "status": "MULTIMODAL_CONFIRMED",
                        "label_status": "LABEL_PRESENT",
                    },
                ],
                "provisional_reactions": [
                    {
                        "provisional_reaction_id": "provisional-reaction-1",
                        "text_event_id": text_reaction["mention_id"],
                        "topology_reaction_id": topology["reaction_id"],
                        "figure_id": topology["figure_id"],
                        "reactant_bindings": [
                            {
                                "figure_object_id": "structure-A",
                                "compound_label": "MOCK_ENTITY_A",
                                "reaction_role": "REACTANT",
                                "text_event_id": text_reaction["mention_id"],
                                "mapping_evidence": [evidence_id],
                                "confidence": 1.0,
                                "status": "MULTIMODAL_CONFIRMED",
                                "label_status": "LABEL_PRESENT",
                            }
                        ],
                        "product_bindings": [
                            {
                                "figure_object_id": "structure-B",
                                "compound_label": "MOCK_ENTITY_B",
                                "reaction_role": "PRODUCT",
                                "text_event_id": text_reaction["mention_id"],
                                "mapping_evidence": [evidence_id],
                                "confidence": 1.0,
                                "status": "MULTIMODAL_CONFIRMED",
                                "label_status": "LABEL_PRESENT",
                            }
                        ],
                        "conditions": {},
                        "confidence": 1.0,
                        "provenance_ids": [evidence_id],
                        "status": "MULTIMODAL_CONFIRMED",
                    }
                ],
                "unresolved_objects": [],
                "status_summary": {"MULTIMODAL_CONFIRMED": 1},
                "document_status": "MULTIMODAL_CONFIRMED",
            },
            provenance=[mock_provenance(evidence_id, self.stage_id, ["data.provisional_reactions[0]"])],
            metrics={"mapped_reaction_count": 1, "mock": True},
        )
