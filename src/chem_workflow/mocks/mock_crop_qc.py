from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.crop_qc import CropQcModule
from chem_workflow.statuses.common import ModuleStatus


class MockCropQc(CropQcModule):
    def execute(self, context, inputs) -> ModuleExecution:
        segments = inputs["structure_segmenter"]["data"]["segments"]
        crops = [
            {
                "segment_id": item["segment_id"],
                "figure_id": item["figure_id"],
                "structure_complete": False,
                "border_touch": False,
                "truncated_bond_risk": False,
                "neighbor_contamination": False,
                "arrow_contamination": False,
                "text_contamination": [],
                "panel_marker_contamination": False,
                "split_detected": False,
                "merge_detected": False,
                "special_type": None,
                "mask_difference_ratio": 0.0,
                "selected_crop_path": None,
                "selected_crop_kind": None,
                "release_to_ocsr": False,
                "status": "REVIEW_REQUIRED",
                "content_crop_status": "BLOCKED",
                "visual_crop_status": "BLOCKED",
                "alignment_status": "BLOCKED",
                "scene_status": "BLOCKED",
                "mask_integrity_status": "NOT_EVALUATED",
                "mask_damage_codes": [],
                "crop_variant_diagnostics": {},
                "selected_variant_reason": "NO_SAFE_VARIANT",
                "native_resolution_status": "NOT_EVALUATED",
                "detail_resolution_status": "NOT_EVALUATED",
                "margin_status": "NOT_EVALUATED",
                "source_provenance_status": "NOT_EVALUATED",
                "ocsr_input_status": "CONTENT_BLOCKED",
                "recommended_action": "RESOLVE_CROP_QC",
                "ocsr_input_policy_sha256": "0" * 64,
                "ocsr_input_preflight": {},
                "reasons": ["MOCK_CROP_QC_NOT_RUN"],
                "evidence": [],
                "provenance_ids": item["provenance_ids"],
            }
            for item in segments
        ]
        return ModuleExecution(
            status=ModuleStatus.NO_DATA,
            data={"document_id": inputs["structure_segmenter"]["data"]["document_id"], "source_segments_path": "mock://structure_segments.json", "source_reaction_scene_path": inputs.get("reaction_scene", {"data": {}})["data"].get("scene_output_path"), "qc_output_path": "mock://crop_qc.json", "qc_version": "mock-1.0.0", "crops": crops, "unresolved_objects": [{"reason": "MOCK_CROP_QC_NOT_RUN"}] if crops else [], "status_summary": {"REVIEW_REQUIRED": len(crops)}, "document_status": "REVIEW_REQUIRED" if crops else "NO_SEGMENTS"},
            issues=[{"code": "MOCK_CROP_QC_NOT_RUN", "message": "Crop gates are declared but not evaluated by the mock.", "severity": "INFO", "details": {}}],
            metrics={"crop_count": len(crops), "ocsr_eligible_count": 0, "mock": True},
        )
