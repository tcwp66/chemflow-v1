from chem_workflow.mocks.mock_crop_qc import MockCropQc
from chem_workflow.mocks.mock_document_parser import MockDocumentParser
from chem_workflow.mocks.mock_exporter import MockExporter
from chem_workflow.mocks.mock_graph_builder import MockGraphBuilder
from chem_workflow.mocks.mock_multimodal_mapper import MockMultimodalMapper
from chem_workflow.mocks.mock_ocsr import MockOcsr
from chem_workflow.mocks.mock_semantic_parser import MockSemanticParser
from chem_workflow.mocks.mock_structure_resolver import MockStructureResolver
from chem_workflow.mocks.mock_structure_segmenter import MockStructureSegmenter
from chem_workflow.mocks.mock_topology_parser import MockTopologyParser
from chem_workflow.mocks.mock_validator import MockValidator
from chem_workflow.mocks.mock_visual_structure_reviewer import MockVisualStructureReviewer
from chem_workflow.orchestration.stage_registry import StageRegistry


def create_mock_registry() -> StageRegistry:
    return StageRegistry(
        [
            MockDocumentParser(),
            MockSemanticParser(),
            MockTopologyParser(),
            MockMultimodalMapper(),
            MockStructureSegmenter(),
            MockCropQc(),
            MockOcsr(),
            MockStructureResolver(),
            MockValidator(),
            MockVisualStructureReviewer(),
            MockGraphBuilder(),
            MockExporter(),
        ]
    )


__all__ = ["create_mock_registry"]
