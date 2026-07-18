from __future__ import annotations

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.io import load_json
from chem_workflow.orchestration.checkpoint import CheckpointStore
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.orchestration.dependency_graph import DEPENDENCIES, STAGE_ORDER
from chem_workflow.orchestration.manifest import RunManifest
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.orchestration.stage_registry import StageRegistry


def run_single_stage(
    *,
    context: RunContext,
    registry: StageRegistry,
    stage_id: str,
    force: bool = False,
) -> ModuleResult:
    if stage_id not in STAGE_ORDER:
        raise ValueError(f"Unknown stage: {stage_id}")
    context.prepare()
    checkpoints = CheckpointStore(context.checkpoint_dir, coordinator=CacheCoordinator.from_context(context))
    dependencies: dict[str, ModuleResult] = {}
    for dependency_id in DEPENDENCIES[stage_id]:
        dependency_path = checkpoints.path_for(dependency_id)
        if not dependency_path.exists():
            raise FileNotFoundError(
                f"Missing declared dependency checkpoint for {stage_id}: {dependency_path}"
            )
        dependencies[dependency_id] = ModuleResult.from_dict(load_json(dependency_path))

    dependency_artifacts = {name: result.artifact for name, result in dependencies.items()}
    module = registry.get(stage_id)
    fingerprint = checkpoints.fingerprint(
        stage_id,
        dependency_artifacts,
        context.config,
        module=module,
        explicit_inputs=context.source_inputs if not dependencies else None,
    )
    result = None if force else checkpoints.load(stage_id, fingerprint)
    if result is None:
        result = module.run(
            context=context,
            dependencies=dependencies,
            input_fingerprint=fingerprint,
        )
        checkpoints.save(result)
    manifest = RunManifest(
        context.run_dir / "manifest.json",
        context.run_id,
        context.config,
        resume=True,
    )
    cache_decision = checkpoints.decision_for(stage_id) or {}
    cache_decision["replay_status"] = checkpoints.replay_status_for(stage_id)
    manifest.record(result, cache_decision=cache_decision)
    manifest.refresh_overall_status()
    return result
