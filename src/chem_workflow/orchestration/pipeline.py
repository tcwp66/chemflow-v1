from __future__ import annotations

from dataclasses import dataclass

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.logging.events import WorkflowEvent
from chem_workflow.logging.logger import JsonlEventLogger
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.orchestration.checkpoint import CheckpointStore
from chem_workflow.orchestration.dependency_graph import DEPENDENCIES, STAGE_ORDER, validate_dependency_graph
from chem_workflow.orchestration.manifest import RunManifest
from chem_workflow.orchestration.run_context import RunContext
from chem_workflow.orchestration.stage_registry import StageRegistry
from chem_workflow.statuses.common import ModuleStatus


@dataclass(frozen=True)
class PipelineRun:
    status: ModuleStatus
    results: dict[str, ModuleResult]


class Pipeline:
    def __init__(self, registry: StageRegistry) -> None:
        validate_dependency_graph()
        self.registry = registry

    def run(self, context: RunContext, *, force: bool = False) -> PipelineRun:
        context.prepare()
        logger = JsonlEventLogger(context.log_dir / context.config["logging"]["jsonl_filename"])
        checkpoint_store = CheckpointStore(context.checkpoint_dir, coordinator=CacheCoordinator.from_context(context))
        manifest = RunManifest(context.run_dir / "manifest.json", context.run_id, context.config)
        results: dict[str, ModuleResult] = {}

        logger.emit(WorkflowEvent("RUN_STARTED", context.run_id, None, "Deterministic mock pipeline started"))
        for stage_id in STAGE_ORDER:
            dependencies = {name: results[name] for name in DEPENDENCIES[stage_id]}
            dependency_artifacts = {name: result.artifact for name, result in dependencies.items()}
            module = self.registry.get(stage_id)
            fingerprint = checkpoint_store.fingerprint(
                stage_id,
                dependency_artifacts,
                context.config,
                module=module,
                explicit_inputs=context.source_inputs if not dependencies else None,
            )
            result = None if force else checkpoint_store.load(stage_id, fingerprint)
            if result is None:
                logger.emit(WorkflowEvent("STAGE_STARTED", context.run_id, stage_id, "Stage started"))
                result = module.run(
                    context=context,
                    dependencies=dependencies,
                    input_fingerprint=fingerprint,
                )
                checkpoint_store.save(result)
            else:
                logger.emit(WorkflowEvent("CHECKPOINT_HIT", context.run_id, stage_id, "Reused valid checkpoint"))

            results[stage_id] = result
            cache_decision = checkpoint_store.decision_for(stage_id) or {}
            cache_decision["replay_status"] = checkpoint_store.replay_status_for(stage_id)
            manifest.record(result, cache_decision=cache_decision)
            logger.emit(
                WorkflowEvent(
                    "STAGE_FINISHED",
                    context.run_id,
                    stage_id,
                    f"Stage finished with {result.status.value}",
                    {"status": result.status.value, "checkpoint_hit": result.checkpoint_hit},
                )
            )

        overall_status = self._overall_status(results)
        manifest.finish(overall_status)
        logger.emit(
            WorkflowEvent(
                "RUN_FINISHED",
                context.run_id,
                None,
                f"Pipeline finished with {overall_status.value}",
            )
        )
        return PipelineRun(status=overall_status, results=results)

    @staticmethod
    def _overall_status(results: dict[str, ModuleResult]) -> ModuleStatus:
        statuses = {result.status for result in results.values()}
        if ModuleStatus.FAILED in statuses:
            return ModuleStatus.FAILED
        if ModuleStatus.BLOCKED_DEPENDENCY in statuses:
            return ModuleStatus.BLOCKED_DEPENDENCY
        if ModuleStatus.REVIEW_REQUIRED in statuses or ModuleStatus.NO_DATA in statuses:
            return ModuleStatus.REVIEW_REQUIRED
        return ModuleStatus.SUCCESS
