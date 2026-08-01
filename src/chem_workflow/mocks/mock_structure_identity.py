"""Non-releasing mock contract for the independent structure-identity stage."""

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.schemas.structure_identity import STRUCTURE_IDENTITY_RESOLUTION_SCHEMA, STRUCTURE_IDENTITY_RESOLUTION_SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


class MockStructureIdentity(BaseModule):
    stage_id = "structure_identity"
    schema_name = STRUCTURE_IDENTITY_RESOLUTION_SCHEMA_NAME
    output_schema = STRUCTURE_IDENTITY_RESOLUTION_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "mock-document", "resolver_version": "mock-structure-identity-1.0.0", "mode": "PRODUCTION", "structures": [],
            "crop_ready_count": 0, "structure_identity_confirmed_count": 0,
            "connectivity_only_count": 0, "stereo_unresolved_count": 0,
            "evidence_recovery_required_count": 0, "visual_mismatch_count": 0,
            "stale_confirmation_count": 0, "confirmed_without_label_count": 0,
            "structure_output_confirmed_count": 0, "release_to_structure_output": False,
            "false_release_count": 0, "outputs": {},
        }

    def execute(self, context, inputs) -> ModuleExecution:
        del context, inputs
        return ModuleExecution(status=ModuleStatus.NO_DATA, data=self.empty_data(), metrics={"mock": True, "false_release_count": 0})
