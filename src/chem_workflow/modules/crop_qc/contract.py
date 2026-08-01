from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.crop_qc import CROP_QC_SCHEMA, SCHEMA_NAME


class CropQcModule(BaseModule):
    stage_id = "crop_qc"
    schema_name = SCHEMA_NAME
    output_schema = CROP_QC_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_segments_path": None,
            "source_figure_labels_path": None,
            "source_scope_cards_path": None,
            "source_scope_card_result_bindings_v2_path": None,
            "source_reaction_scene_path": None,
            "qc_output_path": None,
            "qc_version": "crop-quality-gate-with-mask-integrity-1.3.0",
            "crops": [],
            "unresolved_objects": [],
            "status_summary": {},
            "document_status": "NO_SEGMENTS",
        }
