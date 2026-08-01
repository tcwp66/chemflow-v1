from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.structure_segment import SCHEMA_NAME, STRUCTURE_SEGMENT_SCHEMA


class StructureSegmenterModule(BaseModule):
    stage_id = "structure_segmenter"
    schema_name = SCHEMA_NAME
    output_schema = STRUCTURE_SEGMENT_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_layout_path": None,
            "source_topology_path": None,
            "source_mapping_path": None,
            "source_reaction_scene_path": None,
            "source_ai_scene_plan_path": None,
            "segment_output_path": None,
            "segmenter_version": "structure-segmenter-1.5.0",
            "candidate_backend": {},
            "figures": [],
            "segments": [],
            "unresolved_objects": [],
            "status_summary": {},
            "document_status": "NO_SEGMENTS",
        }
