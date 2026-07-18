from chem_workflow.interfaces.base_module import BaseModule
from chem_workflow.schemas.validation import RESOLUTION_SCHEMA_NAME, STRUCTURE_RESOLUTION_SCHEMA


class StructureResolverModule(BaseModule):
    stage_id = "structure_resolver"
    schema_name = RESOLUTION_SCHEMA_NAME
    output_schema = STRUCTURE_RESOLUTION_SCHEMA

    def empty_data(self) -> dict:
        return {"resolutions": []}
