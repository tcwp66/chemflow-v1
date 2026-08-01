from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.mocks.common import mock_provenance
from chem_workflow.modules.document_parser import DocumentParserModule
from chem_workflow.statuses.common import ModuleStatus


class MockDocumentParser(DocumentParserModule):
    def execute(self, context, inputs) -> ModuleExecution:
        evidence_id = "mock-document-page-1"
        return ModuleExecution(
            status=ModuleStatus.SUCCESS,
            data={
                "document_id": "mock-document",
                "source_file": "mock://document.pdf",
                "source_sha256": None,
                "source_size_bytes": None,
                "raw_mineru_outputs": [],
                "page_selection": [1],
                "normalizer_version": "mock-1.0.0",
                "layout_json_path": "mock://document_layout.json",
                "normalizer_unmapped_blocks_path": "mock://normalizer_unmapped_blocks.json",
                "normalizer_unmapped_blocks_sha256": None,
                "normalization": {
                    "content_list_adapter": "mock-document-layout",
                    "content_list_format": "MOCK",
                    "mineru_version": None,
                    "parse_mode": None,
                    "raw_valid_counts": {"text": 1, "image": 1},
                    "normalized_counts": {"text": 1, "image": 1, "table": 0, "caption": 1},
                    "unmapped_block_count": 0,
                },
                "pages": [
                    {
                        "page_number": 1,
                        "raw_page_index": 0,
                        "width": 1.0,
                        "height": 1.0,
                        "rendered_image_path": "mock://page-1.png",
                        "rendered_image_sha256": None,
                        "rendered_width": None,
                        "rendered_height": None,
                        "visualization_path": None,
                        "coordinate_system": {
                            "canonical_units": "MINERU_PAGE",
                            "origin": "TOP_LEFT",
                            "raw_coordinate_space": "NORMALIZED_0_1",
                            "raw_to_canonical": {"scale_x": 1.0, "scale_y": 1.0},
                            "canonical_to_rendered": {"scale_x": 1.0, "scale_y": 1.0},
                        },
                        "text_blocks": [
                            {
                                "block_id": "text-1",
                                "block_type": "TEXT",
                                "page_number": 1,
                                "bbox": [0.1, 0.1, 0.9, 0.2],
                                "raw_bbox": [0.1, 0.1, 0.9, 0.2],
                                "raw_coordinate_space": "NORMALIZED_0_1",
                                "reading_order_index": 0,
                                "confidence": None,
                                "source_type": "MINERU_CONTENT_LIST",
                                "source_locator": {"raw_file": None, "entry_index": 0, "raw_page_index": 0, "raw_type": "text", "raw_block_id": None},
                                "content": "MOCK_ENTITY_A is transformed into MOCK_ENTITY_B.",
                                "image_path": None,
                                "payload_status": "PRESENT",
                                "raw_type": "text",
                            }
                        ],
                        "figure_blocks": [
                            {
                                "block_id": "figure-1",
                                "block_type": "FIGURE",
                                "page_number": 1,
                                "bbox": [0.1, 0.3, 0.9, 0.8],
                                "raw_bbox": [0.1, 0.3, 0.9, 0.8],
                                "raw_coordinate_space": "NORMALIZED_0_1",
                                "reading_order_index": 1,
                                "confidence": None,
                                "source_type": "MINERU_CONTENT_LIST",
                                "source_locator": {"raw_file": None, "entry_index": 1, "raw_page_index": 0, "raw_type": "image", "raw_block_id": None},
                                "content": None,
                                "image_path": "mock://figure-1.png",
                                "payload_status": "PRESENT",
                                "raw_type": "image",
                            }
                        ],
                        "table_blocks": [],
                        "unlocated_blocks": [],
                        "captions": [
                            {
                                "block_id": "caption-1",
                                "block_type": "CAPTION",
                                "page_number": 1,
                                "bbox": [0.1, 0.81, 0.9, 0.86],
                                "raw_bbox": [0.1, 0.81, 0.9, 0.86],
                                "raw_coordinate_space": "NORMALIZED_0_1",
                                "reading_order_index": 2,
                                "confidence": None,
                                "source_type": "MINERU_CONTENT_LIST",
                                "source_locator": {"raw_file": None, "entry_index": 2, "raw_page_index": 0, "raw_type": "image_caption", "raw_block_id": None},
                                "content": "Synthetic reaction fixture.",
                                "image_path": None,
                                "payload_status": "PRESENT",
                                "raw_type": "image_caption",
                                "associated_block_ids": ["figure-1"],
                                "association_method": "READING_ORDER_PRECEDING",
                                "association_status": "MATCHED",
                            }
                        ],
                        "reading_order": ["text-1", "figure-1", "caption-1"],
                    }
                ],
            },
            provenance=[mock_provenance(evidence_id, self.stage_id, ["data.pages[0]"])],
            metrics={"document_count": 1, "page_count": 1, "mock": True},
        )
