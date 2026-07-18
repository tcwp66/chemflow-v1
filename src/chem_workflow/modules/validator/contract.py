from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.validation import VALIDATION_SCHEMA, VALIDATION_SCHEMA_NAME


class ValidatorModule(BaseModule):
    stage_id = "validator"
    schema_name = VALIDATION_SCHEMA_NAME
    output_schema = VALIDATION_SCHEMA

    def empty_data(self) -> dict:
        return {"structure_checks": [], "reaction_checks": []}
