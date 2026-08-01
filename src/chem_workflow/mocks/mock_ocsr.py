from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.ocsr import OcsrModule
from chem_workflow.statuses.common import ModuleStatus


class MockOcsr(OcsrModule):
    def execute(self, context, inputs) -> ModuleExecution:
        crops = inputs["crop_qc"]["data"]["crops"]
        targets = [
            {
                "target_id": crop["segment_id"],
                "segment_id": crop["segment_id"],
                "figure_object_id": None,
                "reaction_id": None,
                "reaction_role": "unknown",
                "compound_label": None,
                "selected_crop_path": crop.get("selected_crop_path"),
                "input_image_hash": None,
                "input_status": "SKIPPED_CROP_GATE",
                "input_rejection_reason": "MOCK_OCSR_NOT_CONNECTED",
                "candidates": [],
                "model_statuses": [],
                "raw_string_match": None,
                "output_comparison_status": "NOT_COMPARED",
                "aggregate_status": "SKIPPED_CROP_GATE",
                "checkpoint_status": "NOT_APPLICABLE",
                "provenance_ids": ["mock-ocsr-" + crop["segment_id"]],
                "run_mode": "single_primary_with_escalation",
                "secondary_escalation_required": False,
                "secondary_escalation_reasons": [],
                "secondary_model_status": "NOT_REQUESTED",
                "input_quality": {},
                "input_plan": {},
            }
            for crop in crops
        ]
        return ModuleExecution(
            status=ModuleStatus.NO_DATA,
            data={
                "document_id": "mock-document",
                "source_segments_path": None,
                "source_crop_qc_path": None,
                "ocsr_output_path": None,
                "ocsr_version": "mock-ocsr-1.0.0",
                "execution_config": {"mock": True},
                "targets": targets,
                "status_summary": {"SKIPPED_CROP_GATE": len(targets)},
                "document_status": "NO_ELIGIBLE_CROPS",
            },
            issues=[
                {
                    "code": "MOCK_OCSR_NOT_CONNECTED",
                    "message": "MolScribe and DECIMER adapters are intentionally absent in this phase.",
                    "severity": "INFO",
                    "details": {"ai_generated_smiles": False},
                }
            ],
            metrics={"target_count": len(targets), "candidate_count": 0, "mock": True},
        )
