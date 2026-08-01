"""Mock record for the required final visual gate in the scaffold pipeline."""

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.schemas.visual_structure_review import SCHEMA_NAME, VISUAL_STRUCTURE_REVIEW_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


class MockVisualStructureReviewer(BaseModule):
    stage_id = "visual_structure_reviewer"
    schema_name = SCHEMA_NAME
    output_schema = VISUAL_STRUCTURE_REVIEW_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "mock-document",
            "source_validated_structures_path": "mock://validator",
            "source_resolved_structures_path": "mock://structure_resolver",
            "source_structure_segments_path": "mock://structure_segmenter",
            "source_crop_qc_path": "mock://crop_qc",
            "source_symbol_definitions_path": None,
            "source_paper_evidence_index_path": None,
            "reviewer_version": "mock-visual-reviewer-1.0.0",
            "renderer_backend": {"status": "MOCK_NOT_CONNECTED"},
            "reviewer_backend": {"status": "MOCK_NOT_CONNECTED"},
            "outputs": {
                "visual_structure_review": "mock://visual_structure_review.json",
                "visual_review_queue": "mock://visual_review_queue.json",
                "visual_review_validation": "mock://visual_review_validation.json",
                "depiction_equivalence_report": "mock://depiction_equivalence_report.json",
                "review_bundles_dir": "mock://review_bundles",
                "rendered_structures_dir": "mock://rendered_structures",
            },
            "reviews": [],
            "review_queue": [],
            "status_summary": {"NO_ELIGIBLE_STRUCTURES": 1},
            "document_status": "NO_ELIGIBLE_STRUCTURES",
        }

    def execute(self, context, inputs) -> ModuleExecution:
        del context, inputs
        return ModuleExecution(
            status=ModuleStatus.NO_DATA,
            data=self.empty_data(),
            issues=[
                {
                    "code": "MOCK_VISUAL_REVIEWER_NOT_CONNECTED",
                    "message": "The scaffold records the mandatory final visual gate without fabricating a visual pass.",
                    "severity": "INFO",
                    "details": {},
                }
            ],
            metrics={"review_count": 0, "release_to_graph_count": 0, "mock": True},
        )
