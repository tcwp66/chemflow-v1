from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.structure_segmenter import StructureSegmenterModule
from chem_workflow.statuses.common import ModuleStatus


class MockStructureSegmenter(StructureSegmenterModule):
    """Schema-valid placeholder; it never claims to have run DECIMER."""

    def execute(self, context, inputs) -> ModuleExecution:
        layout = inputs["document_parser"]["data"]
        # Production segmentation is now document/figure based.  Mapping and
        # topology can enrich the result later but are not hard dependencies.
        topology = inputs.get("topology_parser", {"data": {"figure_reactions": [], "figures": [], "structure_objects": []}})["data"]
        mappings = {item["figure_object_id"]: item for item in inputs.get("multimodal_mapper", {"data": {"mappings": []}})["data"]["mappings"]}
        reactions = {
            object_id: reaction
            for reaction in topology["figure_reactions"]
            for object_id in [*reaction["reactant_object_ids"], *reaction["product_object_ids"]]
        }
        figures = [
            {key: item[key] for key in ("figure_id", "page_number", "image_path", "image_sha256", "image_width", "image_height", "page_bbox", "image_origin")}
            for item in topology["figures"]
        ]
        segments = []
        for index, item in enumerate(topology["structure_objects"], 1):
            mapping = mappings.get(item["structure_object_id"], {})
            reaction = reactions.get(item["structure_object_id"], {})
            role = str(mapping.get("reaction_role") or "UNKNOWN").lower()
            segments.append(
                {
                    "segment_id": f"mock-segment-{index}",
                    "figure_id": item["figure_id"],
                    "page_number": item["page_number"],
                    "figure_object_id": item["structure_object_id"],
                    "reaction_id": reaction.get("reaction_id"),
                    "reaction_role": role if role in {"reactant", "product"} else "unknown",
                    "compound_label": mapping.get("compound_label"),
                    "raw_mask_path": f"mock://segment-{index}/raw_mask.png",
                    "expanded_mask_path": f"mock://segment-{index}/expanded_mask.png",
                    "bbox_crop_path": f"mock://segment-{index}/bbox_crop.png",
                    "structure_crop_path": f"mock://segment-{index}/structure_crop.png",
                    "context_crop_path": f"mock://segment-{index}/context_crop.png",
                    "candidate_crop_paths": {"raw_masked": f"mock://segment-{index}/structure_crop.png", "expanded_masked": f"mock://segment-{index}/expanded_structure_crop.png", "bbox": f"mock://segment-{index}/bbox_crop.png"},
                    "metadata_path": f"mock://segment-{index}/metadata.json",
                    "bbox_figure": item["bbox"],
                    "bbox_page": item["page_bbox"],
                    "raw_mask_bbox_figure": item["bbox"],
                    "expanded_mask_bbox_figure": item["bbox"],
                    "coordinate_system": "FIGURE_IMAGE_PX_TOP_LEFT",
                    "detection_score": None,
                    "alignment_confidence": 1.0,
                    "alignment_status": "OBJECT_ALIGNMENT_CONFIRMED",
                    "alignment_candidates": [{"figure_object_id": item["structure_object_id"], "score": 1.0, "iou": 1.0, "center_distance": 0.0}],
                    "context_regions": [],
                    "classifier_hints": [],
                    "segment_status": "OBJECT_ALIGNMENT_CONFIRMED",
                    "provenance_ids": ["mock-topology-1"],
                }
            )
        return ModuleExecution(
            status=ModuleStatus.REVIEW_REQUIRED if segments else ModuleStatus.NO_DATA,
            data={
                "document_id": layout["document_id"],
                "source_layout_path": layout["layout_json_path"],
                "source_topology_path": topology.get("topology_output_path"),
                "source_mapping_path": inputs.get("multimodal_mapper", {"data": {}})["data"].get("mapping_output_path"),
                "source_reaction_scene_path": inputs.get("reaction_scene", {"data": {}})["data"].get("scene_output_path"),
                "source_ai_scene_plan_path": inputs.get("ai_scene_planner", {"data": {}})["data"].get("scene_plan_output_path"),
                "segment_output_path": "mock://structure_segments.json",
                "segmenter_version": "mock-1.0.0",
                "candidate_backend": {"name": "mock", "status": "NOT_EVALUATED"},
                "figures": figures,
                "segments": segments,
                "unresolved_objects": [{"reason": "MOCK_SEGMENTATION_NOT_RUN"}] if segments else [],
                "status_summary": {"OBJECT_ALIGNMENT_CONFIRMED": len(segments)},
                "document_status": "REVIEW_REQUIRED" if segments else "NO_SEGMENTS",
            },
            issues=[{"code": "MOCK_SEGMENTATION_NOT_RUN", "message": "No DECIMER model is run by the mock pipeline.", "severity": "INFO", "details": {}}],
            metrics={"segment_count": len(segments), "mock": True},
        )
