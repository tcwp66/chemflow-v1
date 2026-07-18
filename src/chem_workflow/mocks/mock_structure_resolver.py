from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.structure_resolver import StructureResolverModule
from chem_workflow.statuses.common import ModuleStatus


class MockStructureResolver(StructureResolverModule):
    def execute(self, context, inputs) -> ModuleExecution:
        targets = inputs["ocsr"]["data"]["targets"]
        resolutions = [
            {
                "target_id": target["target_id"],
                "resolution_status": "UNRESOLVED",
                "selected_candidate_id": None,
                "selected_smiles": None,
                "provenance_ids": [],
                "conflict_codes": ["NO_OCSR_CANDIDATE"],
            }
            for target in targets
        ]
        return ModuleExecution(
            status=ModuleStatus.REVIEW_REQUIRED,
            data={"resolutions": resolutions},
            issues=[
                {
                    "code": "NO_OCSR_CANDIDATE",
                    "message": "Mock resolver preserves unresolved targets and never creates a SMILES candidate.",
                    "severity": "WARNING",
                    "details": {"target_count": len(resolutions)},
                }
            ],
            metrics={"resolution_count": len(resolutions), "formal_smiles_count": 0, "mock": True},
        )
