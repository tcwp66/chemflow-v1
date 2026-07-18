from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.document_layout import DOCUMENT_LAYOUT_SCHEMA, SCHEMA_NAME


class DocumentParserModule(BaseModule):
    stage_id = "document_parser"
    schema_name = SCHEMA_NAME
    output_schema = DOCUMENT_LAYOUT_SCHEMA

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
            "pages": [],
        }
