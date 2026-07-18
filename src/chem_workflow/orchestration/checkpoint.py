from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.schemas.common import SCHEMA_VERSION
from chem_workflow.statuses.common import REUSABLE_STATUSES


class CheckpointStore:
    def __init__(self, root: Path, *, coordinator: CacheCoordinator | None = None) -> None:
        self.root = root
        self.coordinator = coordinator
        self._decisions: dict[str, dict[str, Any]] = {}
        self._replay_status: dict[str, str] = {}
        self.root.mkdir(parents=True, exist_ok=True)

    def fingerprint(
        self,
        stage_id: str,
        dependency_artifacts: dict[str, dict[str, Any]],
        config: dict[str, Any],
        *,
        module: Any | None = None,
        explicit_inputs: dict[str, Any] | None = None,
    ) -> str:
        if self.coordinator is not None:
            decision = self.coordinator.fingerprint(
                stage_id=stage_id,
                dependency_artifacts=dependency_artifacts,
                module=module,
                explicit_inputs=explicit_inputs,
            )
            self._decisions[stage_id] = decision.to_dict()
            return decision.fingerprint
        return sha256_value(
            {
                "stage_id": stage_id,
                "dependencies": dependency_artifacts,
                "config": config,
                "checkpoint_contract": "1.0.0",
            }
        )

    def path_for(self, stage_id: str) -> Path:
        return self.root / f"{stage_id}.json"

    def decision_for(self, stage_id: str) -> dict[str, Any] | None:
        return self._decisions.get(stage_id)

    def replay_status_for(self, stage_id: str) -> str | None:
        return self._replay_status.get(stage_id)

    def mark_forced(self, stage_id: str) -> None:
        self._replay_status[stage_id] = "MISS_FORCED"

    def load(self, stage_id: str, input_fingerprint: str) -> ModuleResult | None:
        path = self.path_for(stage_id)
        if not path.exists():
            self._replay_status[stage_id] = "MISS_CHECKPOINT_NOT_FOUND"
            return None
        try:
            result = ModuleResult.from_dict(load_json(path))
        except Exception:
            self._replay_status[stage_id] = "MISS_CHECKPOINT_UNREADABLE"
            return None
        artifact = result.artifact
        required_envelope_fields = {"schema_name", "schema_version", "producer_module", "producer_version", "data"}
        if not isinstance(artifact, dict) or not required_envelope_fields <= set(artifact):
            self._replay_status[stage_id] = "MISS_LEGACY_CHECKPOINT"
            return None
        if artifact.get("schema_version") != SCHEMA_VERSION:
            self._replay_status[stage_id] = "MISS_SCHEMA_VERSION_CHANGED"
            return None
        if result.input_fingerprint != input_fingerprint or result.status not in REUSABLE_STATUSES:
            self._replay_status[stage_id] = "MISS_FINGERPRINT_OR_STATUS_CHANGED"
            return None
        self._replay_status[stage_id] = "HIT"
        return result.with_checkpoint_hit()

    def save(self, result: ModuleResult) -> None:
        atomic_write_json(self.path_for(result.stage_id), result.to_dict())


def run_external_stage(
    *,
    context: Any,
    module: Any,
    explicit_inputs: dict[str, Any],
    force: bool = False,
) -> ModuleResult:
    """Run one CLI-adapted stage with the same cache contract as Pipeline.

    Standalone adapters intentionally have no hidden dependency checkpoint
    inputs.  Their declared public JSON/PDF/image paths are hashed here and
    become the stage's explicit cache inputs.
    """

    context.prepare()
    store = CheckpointStore(context.checkpoint_dir, coordinator=CacheCoordinator.from_context(context))
    fingerprint = store.fingerprint(
        module.stage_id,
        {},
        context.config,
        module=module,
        explicit_inputs=explicit_inputs,
    )
    result = None if force else store.load(module.stage_id, fingerprint)
    if force:
        store.mark_forced(module.stage_id)
    if result is None:
        result = module.run(context=context, dependencies={}, input_fingerprint=fingerprint)
        store.save(result)
    cache_record = {
        "cache_decision": store.decision_for(module.stage_id),
        "replay_status": store.replay_status_for(module.stage_id),
        "checkpoint_hit": result.checkpoint_hit,
    }
    atomic_write_json(context.artifact_dir / "cache" / f"{module.stage_id}.json", cache_record)
    return result
