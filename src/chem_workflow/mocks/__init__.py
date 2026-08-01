from chem_workflow.mocks.mock_crop_qc import MockCropQc
from chem_workflow.mocks.mock_document_parser import MockDocumentParser
from chem_workflow.mocks.mock_exporter import MockExporter
from chem_workflow.mocks.mock_graph_builder import MockGraphBuilder
from chem_workflow.mocks.mock_multimodal_mapper import MockMultimodalMapper
from chem_workflow.mocks.mock_reaction_scene import MockReactionScene
from chem_workflow.mocks.mock_ai_scene_planner import MockAiScenePlanner
from chem_workflow.mocks.mock_ocsr import MockOcsr
from chem_workflow.mocks.mock_semantic_parser import MockSemanticParser
from chem_workflow.mocks.mock_paper_evidence_index import MockPaperEvidenceIndex
from chem_workflow.mocks.mock_candidate_evidence import MockCandidateEvidence
from chem_workflow.mocks.mock_evidence_arbitration import MockEvidenceArbitration
from chem_workflow.mocks.mock_structure_resolver import MockStructureResolver
from chem_workflow.mocks.mock_structure_segmenter import MockStructureSegmenter
from chem_workflow.mocks.mock_stereo_evidence import MockStereoEvidenceResolver
from chem_workflow.mocks.mock_topology_parser import MockTopologyParser
from chem_workflow.mocks.mock_validator import MockValidator
from chem_workflow.mocks.mock_visual_structure_reviewer import MockVisualStructureReviewer
from chem_workflow.mocks.mock_structure_identity import MockStructureIdentity
from chem_workflow.mocks.mock_structure_state_machine import MockStructureStateMachine
from chem_workflow.orchestration.stage_registry import StageRegistry


def create_mock_registry() -> StageRegistry:
    return StageRegistry(
        [
            MockDocumentParser(),
            MockSemanticParser(),
            MockPaperEvidenceIndex(),
            MockTopologyParser(),
            MockMultimodalMapper(),
            MockReactionScene(),
            MockAiScenePlanner(),
            MockStructureSegmenter(),
            MockCropQc(),
            MockOcsr(),
            MockCandidateEvidence(),
            MockEvidenceArbitration(),
            MockStructureResolver(),
            MockValidator(),
            MockVisualStructureReviewer(),
            MockStructureIdentity(),
            MockStereoEvidenceResolver(),
            MockStructureStateMachine(),
            MockGraphBuilder(),
            MockExporter(),
        ]
    )


__all__ = ["create_mock_registry"]
