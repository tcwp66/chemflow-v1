from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.schemas.structure_state_machine import SCHEMA_NAME, STATE_MACHINE_VERSION, STRUCTURE_STATE_MACHINE_SCHEMA
from chem_workflow.statuses.common import ModuleStatus


class MockStructureStateMachine(BaseModule):
    stage_id = "structure_state_machine"
    schema_name = SCHEMA_NAME
    output_schema = STRUCTURE_STATE_MACHINE_SCHEMA

    def empty_data(self) -> dict:
        return {
            "document_id": "mock-document", "state_machine_version": STATE_MACHINE_VERSION,
            "source_paths": {"mock": "mock://pipeline"}, "retry_policy": {"max_local_repairs": 2, "max_regenerations": 1},
            "records": [], "generator_requests": [], "universal_reviewer_requests": [], "review_queue": [],
            "formal_release_eligible_count": 0, "formal_release": False,
            "status_summary": {"NO_STRUCTURES": 1}, "document_status": "NO_STRUCTURES",
            "outputs": {"state_machine": "mock://structure_state_machine.json", "generator_requests": "mock://generator_requests.json", "universal_reviewer_requests": "mock://universal_reviewer_requests.json", "review_queue": "mock://state_machine_queue.json"},
        }

    def execute(self, context, inputs) -> ModuleExecution:
        del context, inputs
        return ModuleExecution(status=ModuleStatus.NO_DATA, data=self.empty_data())
