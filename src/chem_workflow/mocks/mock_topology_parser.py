from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.mocks.common import mock_provenance
from chem_workflow.modules.topology_parser import TopologyParserModule
from chem_workflow.statuses.common import ModuleStatus


class MockTopologyParser(TopologyParserModule):
    def execute(self, context, inputs) -> ModuleExecution:
        evidence_id = "mock-topology-1"
        return ModuleExecution(
            status=ModuleStatus.SUCCESS,
            data={
                "document_id": "mock-document",
                "source_layout_path": "mock://document_layout.json",
                "source_layout_sha256": "mock-layout-sha256",
                "topology_output_path": "mock://reaction_topology.json",
                "parser_version": "mock-1.0.0",
                "candidate_backend": {"name": "mock", "status": "CANDIDATES_AVAILABLE"},
                "figures": [
                    {
                        "figure_id": "figure-1",
                        "page_number": 1,
                        "page_bbox": [0.1, 0.3, 0.9, 0.8],
                        "image_path": "mock://figure-1.png",
                        "image_sha256": "mock-image-sha256",
                        "image_width": 100,
                        "image_height": 100,
                        "image_origin": "MINERU_FIGURE_IMAGE",
                        "caption_block_ids": ["caption-1"],
                        "caption_text": ["Synthetic reaction fixture."],
                        "figure_refs": [],
                        "evidence_refs": [evidence_id],
                    }
                ],
                "structure_objects": [
                    {
                        "structure_object_id": "structure-A",
                        "figure_id": "figure-1",
                        "page_number": 1,
                        "bbox": [10, 20, 35, 65],
                        "page_bbox": [0.1, 0.2, 0.35, 0.65],
                        "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                        "detection_source": "mock",
                        "raw_score": None,
                        "label_candidates": [],
                        "label_status": "LABEL_UNRESOLVED",
                        "evidence_refs": [evidence_id],
                        "status": "OBJECT_DETECTED",
                    },
                    {
                        "structure_object_id": "structure-B",
                        "figure_id": "figure-1",
                        "page_number": 1,
                        "bbox": [65, 20, 90, 65],
                        "page_bbox": [0.65, 0.2, 0.9, 0.65],
                        "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                        "detection_source": "mock",
                        "raw_score": None,
                        "label_candidates": [],
                        "label_status": "LABEL_UNRESOLVED",
                        "evidence_refs": [evidence_id],
                        "status": "OBJECT_DETECTED",
                    },
                ],
                "arrow_objects": [
                    {
                        "arrow_id": "arrow-1",
                        "figure_id": "figure-1",
                        "page_number": 1,
                        "bbox": [40, 35, 60, 45],
                        "page_bbox": [0.4, 0.35, 0.6, 0.45],
                        "direction": "LEFT_TO_RIGHT",
                        "detection_source": "mock",
                        "raw_score": None,
                        "evidence_refs": [evidence_id],
                        "status": "ARROW_DETECTED",
                    }
                ],
                "condition_regions": [],
                "figure_reactions": [
                    {
                        "reaction_id": "topology-1",
                        "figure_id": "figure-1",
                        "reactant_object_ids": ["structure-A"],
                        "product_object_ids": ["structure-B"],
                        "arrow_ids": ["arrow-1"],
                        "condition_region_ids": [],
                        "direction": "LEFT_TO_RIGHT",
                        "confidence": 1.0,
                        "evidence_refs": [evidence_id],
                        "status": "TOPOLOGY_CONFIRMED",
                    }
                ],
                "unresolved_objects": [],
                "status_summary": {"TOPOLOGY_CONFIRMED": 1},
                "document_status": "TOPOLOGY_CONFIRMED",
            },
            provenance=[mock_provenance(evidence_id, self.stage_id, ["data.figure_reactions[0]"])],
            metrics={"topology_count": 1, "mock": True},
        )
