from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.document_layout import DOCUMENT_LAYOUT_SCHEMA, SCHEMA_NAME


class DocumentParserModule(BaseModule):
    stage_id = "document_parser"
    schema_name = SCHEMA_NAME
    output_schema = DOCUMENT_LAYOUT_SCHEMA
    # ``document_layout.json`` is the public, schema-auditable envelope.  The
    # data-only projection is deliberately named separately so a legacy bare
    # JSON can never be mistaken for the formal source artifact.
    public_artifact_filename = "document_layout.payload.json"
    public_envelope_filename = "document_layout.json"

    def empty_data(self) -> dict:
        return {
            "document_id": "unavailable",
            "source_file": None,
            "source_sha256": None,
            "source_size_bytes": None,
            "raw_mineru_outputs": [],
            "page_selection": [],
            "normalizer_version": "1.0.0",
            "layout_json_path": None,
            "normalizer_unmapped_blocks_path": None,
            "normalizer_unmapped_blocks_sha256": None,
            "normalization": {
                "content_list_adapter": "unavailable",
                "content_list_format": "UNAVAILABLE",
                "mineru_version": None,
                "parse_mode": None,
                "raw_valid_counts": {"text": 0, "image": 0},
                "normalized_counts": {"text": 0, "image": 0, "table": 0, "caption": 0},
                "unmapped_block_count": 0,
            },
            "pages": [],
        }
