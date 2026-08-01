from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.validator import ValidatorModule
from chem_workflow.statuses.common import ModuleStatus


class MockValidator(ValidatorModule):
    def execute(self, context, inputs) -> ModuleExecution:
        resolutions = inputs["structure_resolver"]["data"]["resolutions"]
        # Structure validation now runs independently of topology/mapping.
        reactions = inputs.get("multimodal_mapper", {"data": {"provisional_reactions": []}})["data"]["provisional_reactions"]
        structure_checks = [
            {
                "target_id": item["target_id"],
                "validation_status": "NOT_RUN",
                "diagnostics": {},
                "failure_codes": ["MOCK_VALIDATOR_NOT_CONNECTED"],
            }
            for item in resolutions
        ]
        reaction_checks = [
            {
                "provisional_reaction_id": item["provisional_reaction_id"],
                "validation_status": "NOT_RUN",
                "diagnostics": {},
                "failure_codes": ["MOCK_VALIDATOR_NOT_CONNECTED"],
            }
            for item in reactions
        ]
        return ModuleExecution(
            status=ModuleStatus.NO_DATA,
            data={"structure_checks": structure_checks, "reaction_checks": reaction_checks},
            issues=[
                {
                    "code": "MOCK_VALIDATOR_NOT_CONNECTED",
                    "message": "Chemical validation is intentionally not implemented in the scaffold phase.",
                    "severity": "INFO",
                    "details": {},
                }
            ],
            metrics={
                "structure_check_count": len(structure_checks),
                "reaction_check_count": len(reaction_checks),
                "validated_count": 0,
                "mock": True,
            },
        )
