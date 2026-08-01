from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.reaction_graph import DELIVERY_SCHEMA, DELIVERY_SCHEMA_NAME
from chem_workflow.schemas.aho_export import AHO_CSV_EXPORT_SCHEMA, AHO_CSV_EXPORT_SCHEMA_NAME


class ExporterModule(BaseModule):
    stage_id = "exporter"
    schema_name = DELIVERY_SCHEMA_NAME
    output_schema = DELIVERY_SCHEMA

    def empty_data(self) -> dict:
        return {"files": [], "row_count": 0, "delivery_status": "EMPTY"}


class AhoCsvExportModule(BaseModule):
    stage_id = "aho_csv_exporter"
    schema_name = AHO_CSV_EXPORT_SCHEMA_NAME
    output_schema = AHO_CSV_EXPORT_SCHEMA
    public_artifact_filename = "aho_csv_export_payload.json"
    public_envelope_filename = "aho_csv_export.json"

    def empty_data(self) -> dict:
        return {
            "exporter_version": "unavailable",
            "outputs": {
                "aho_dataset_csv": "unavailable",
                "provenance_csv": "unavailable",
                "report_json": "unavailable",
                "blocked_records_json": "unavailable",
                "delivery_rows_jsonl": "unavailable",
                "delivery_manifest_json": "unavailable",
            },
            "report": {}, "blocked_records": [],
            "status_summary": {"EXPORTED": 0, "BLOCKED": 0, "DUPLICATE_REMOVED": 0, "SEALED_ROWS": 0},
        }
