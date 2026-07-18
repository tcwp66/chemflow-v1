from __future__ import annotations

from pathlib import Path

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.modules.validator.rdkit_validation import RdkitChemicalValidator, RdkitValidationSettings
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.rdkit_validation import RDKIT_VALIDATION_SCHEMA, SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


def test_rdkit_validation_empty_artifact_obeys_public_contract(tmp_path, default_config) -> None:
    module = RdkitChemicalValidator(
        RdkitValidationSettings(
            resolved_structures_path=Path("resolved.json"),
            reaction_topology_path=Path("topology.json"),
            multimodal_mapping_path=Path("mapping.json"),
            chemical_semantics_path=Path("semantics.json"),
        )
    )
    context = RunContext("contract", tmp_path / "run", default_config)
    execution = ModuleExecution(ModuleStatus.NO_DATA, module.empty_data())
    artifact = make_artifact(
        schema_name=SCHEMA_NAME,
        run_id=context.run_id,
        stage_id=module.stage_id,
        status=execution.status,
        data=execution.data,
    )
    validate_artifact(artifact, RDKIT_VALIDATION_SCHEMA)
