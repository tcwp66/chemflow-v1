from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.mocks.common import field_value, mock_provenance
from chem_workflow.modules.reaction_graph import ReactionGraphModule
from chem_workflow.statuses.chemistry import FieldStatus
from chem_workflow.statuses.common import ModuleStatus


class MockGraphBuilder(ReactionGraphModule):
    def execute(self, context, inputs) -> ModuleExecution:
        mappings = inputs["multimodal_mapper"]["data"]["provisional_reactions"]
        resolutions = {
            item["target_id"]: item
            for item in inputs["structure_resolver"]["data"]["resolutions"]
        }
        evidence_id = "mock-reaction-graph-1"
        nodes_by_id = {}
        edges = []
        for index, mapping in enumerate(mappings, start=1):
            for binding in mapping["reactant_bindings"] + mapping["product_bindings"]:
                node_id = binding["compound_label"] or binding["figure_object_id"]
                resolution = resolutions.get(f"target:{binding['figure_object_id']}")
                if resolution and resolution["selected_smiles"]:
                    structure = field_value(
                        resolution["selected_smiles"],
                        FieldStatus.VERIFIED,
                        resolution["provenance_ids"],
                    )
                else:
                    structure = field_value(
                        None,
                        FieldStatus.UNRESOLVED,
                        binding["mapping_evidence"],
                        "MOCK_NO_OCSR_CANDIDATE",
                    )
                nodes_by_id[node_id] = {
                    "node_id": node_id,
                    "label": node_id,
                    "structure": structure,
                    "provenance_ids": binding["mapping_evidence"],
                }

            edges.append(
                {
                    "reaction_id": f"R{index:04d}",
                    "reactant_node_ids": [item["compound_label"] or item["figure_object_id"] for item in mapping["reactant_bindings"]],
                    "product_node_ids": [item["compound_label"] or item["figure_object_id"] for item in mapping["product_bindings"]],
                    "doi": field_value(None, FieldStatus.NOT_EVALUATED, [], "MOCK_DOCUMENT_HAS_NO_DOI"),
                    "conditions": {
                        name: field_value(value, FieldStatus.NOT_EVALUATED, mapping["provenance_ids"], "MOCK_VALUE")
                        for name, value in mapping["conditions"].items()
                    },
                    "validation": field_value(None, FieldStatus.NOT_EVALUATED, [], "MOCK_VALIDATOR_NOT_CONNECTED"),
                    "provenance_ids": mapping["provenance_ids"] + [evidence_id],
                }
            )

        status = ModuleStatus.REVIEW_REQUIRED if edges else ModuleStatus.NO_DATA
        inherited_provenance = []
        for dependency in ("multimodal_mapper", "structure_resolver", "validator", "visual_structure_reviewer", "stereo_evidence"):
            inherited_provenance.extend(inputs[dependency]["provenance"])
        return ModuleExecution(
            status=status,
            data={
                "graph_id": f"graph:{context.run_id}",
                "document_id": "mock-document",
                "source_paths": {"mock": "mock://pipeline"},
                "compound_nodes": [],
                "reaction_nodes": [],
                "relations": [],
                "routes": [],
                "graph_status": "GRAPH_PARTIAL",
                "graph_builder_version": "reaction-graph-builder-1.0.0",
                "graph_provenance": [],
                "outputs": {
                    "reaction_graph": "mock://reaction_graph.json",
                    "graph_build_report": "mock://graph_build_report.json",
                    "graph_review_queue": "mock://graph_review_queue.json",
                },
                "status_summary": {"GRAPH_PARTIAL": 1},
                "nodes": list(nodes_by_id.values()),
                "edges": edges,
            },
            provenance=inherited_provenance + [mock_provenance(evidence_id, self.stage_id, ["data.nodes", "data.edges"])],
            issues=[
                {
                    "code": "REACTION_GRAPH_CONTAINS_UNRESOLVED_STRUCTURES",
                    "message": "The mock graph preserves reaction relations while structure values remain unresolved.",
                    "severity": "WARNING",
                    "details": {"unresolved_node_count": len(nodes_by_id)},
                }
            ],
            metrics={"node_count": len(nodes_by_id), "edge_count": len(edges), "mock": True},
        )
