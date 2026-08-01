"""Non-releasing mock for the formal stereochemistry evidence boundary."""

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.schemas.stereo_evidence import SCHEMA_NAME, STEREO_EVIDENCE_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


class MockStereoEvidenceResolver(BaseModule):
    """Preserve the stage contract without claiming document stereo evidence."""

    stage_id = "stereo_evidence"
    schema_name = SCHEMA_NAME
    output_schema = STEREO_EVIDENCE_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "mock-document",
            "source_document_layout_path": "mock://document_parser",
            "source_chemical_semantics_path": "mock://semantic_parser",
            "source_multimodal_mapping_path": "mock://multimodal_mapper",
            "source_resolved_structures_path": "mock://structure_resolver",
            "source_validated_structures_path": "mock://validator",
            "source_visual_structure_review_path": "mock://visual_structure_reviewer",
            "source_reaction_topology_path": "mock://topology_parser",
            "source_scope_semantics_path": None,
            "source_si_document_layout_paths": [],
            "source_si_text_paths": [],
            "resolver_version": "mock-stereo-evidence-1.1.0",
            "rdkit_backend": {"status": "MOCK_NOT_CONNECTED"},
            "outputs": {
                "stereo_evidence": "mock://stereo_evidence.json",
                "stereo_review_queue": "mock://stereo_review_queue.json",
                "review_bundles_dir": "mock://stereo_review_bundles",
                "stereo_renders_dir": "mock://stereo_renders",
            },
            "records": [],
            "review_queue": [],
            "status_summary": {"NO_STEREO_TARGETS": 1},
            "document_status": "NO_STEREO_TARGETS",
        }

    def execute(self, context, inputs) -> ModuleExecution:
        del context, inputs
        return ModuleExecution(
            status=ModuleStatus.NO_DATA,
            data=self.empty_data(),
            issues=[{
                "code": "MOCK_STEREO_EVIDENCE_NOT_CONNECTED",
                "message": "The mock pipeline records the required stereo gate without fabricating a release.",
                "severity": "INFO",
                "details": {},
            }],
            metrics={"record_count": 0, "release_to_graph_count": 0, "mock": True},
        )
