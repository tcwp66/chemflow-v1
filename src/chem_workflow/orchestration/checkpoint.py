from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.orchestration.cache_coordinator import CacheCoordinator
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import SCHEMA_VERSION, refresh_artifact_identity, validate_artifact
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
        required_envelope_fields = {"schema_name", "schema_version", "artifact_id", "producer_module", "producer_version", "input_fingerprints", "config_fingerprints", "model_weight_sha256", "data", "payload", "warnings", "errors"}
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
        _bind_external_fingerprints(result.artifact, store.decision_for(module.stage_id))
        store.save(result)
    cache_record = {
        "cache_decision": store.decision_for(module.stage_id),
        "replay_status": store.replay_status_for(module.stage_id),
        "checkpoint_hit": result.checkpoint_hit,
    }
    atomic_write_json(context.artifact_dir / "cache" / f"{module.stage_id}.json", cache_record)
    _publish_external_projection(context, module, result)
    return result


def _bind_external_fingerprints(artifact: dict[str, Any], decision: dict[str, Any] | None) -> None:
    """Copy the cache decision into an envelope before it becomes replayable."""

    if not isinstance(decision, dict):
        return
    components = decision.get("components")
    if not isinstance(components, dict):
        return
    artifact["input_fingerprints"] = {
        "stage_input_fingerprint": decision.get("fingerprint"),
        "explicit_inputs": components.get("explicit_input_fingerprints", {}),
        "dependency_artifact_sha256": components.get("dependency_artifact_sha256", {}),
    }
    artifact["config_fingerprints"] = {
        "config_projection": components.get("config_projection", {}),
        "controlled_resource_sha256": components.get("controlled_resource_sha256", []),
        "runtime_fingerprints": components.get("runtime_fingerprints", {}),
    }
    module_data = components.get("module")
    if isinstance(module_data, dict):
        adapters = module_data.get("adapters")
        if isinstance(adapters, dict):
            weights: dict[str, str | None] = {}
            for name, details in adapters.items():
                if isinstance(details, dict):
                    digest = details.get("checkpoint_hash") or details.get("weights_sha256")
                    weights[str(name)] = str(digest) if isinstance(digest, str) else None
            artifact["model_weight_sha256"] = weights
    refresh_artifact_identity(artifact)
    schema = SCHEMA_REGISTRY.get(artifact.get("schema_name"))
    if schema is None:
        raise ValueError(f"No schema registered for external artifact {artifact.get('schema_name')!r}.")
    validate_artifact(artifact, schema)


def _publish_external_projection(context: Any, module: Any, result: ModuleResult) -> None:
    """Publish only validated envelopes and projections for declared modules.

    A checkpoint is the authoritative cache object.  The readable
    ``*.json`` companion is deliberately regenerated from ``payload`` on each
    replay, so no bare JSON can be used as a cache input.
    """

    filename = getattr(module, "public_artifact_filename", None)
    envelope_filename = getattr(module, "public_envelope_filename", None)
    if not isinstance(filename, str) or not filename:
        return
    if envelope_filename is not None and (not isinstance(envelope_filename, str) or not envelope_filename):
        raise ValueError("public_envelope_filename must be a non-empty string when declared.")
    schema = SCHEMA_REGISTRY.get(result.artifact.get("schema_name"))
    if schema is None:
        raise ValueError(f"No schema registered for published artifact {result.artifact.get('schema_name')!r}.")
    validate_artifact(result.artifact, schema)
    destination = context.artifact_dir / module.stage_id
    envelope_path = destination / (envelope_filename or f"{Path(filename).stem}.artifact.json")
    projection_path = destination / filename
    if envelope_path == projection_path:
        raise ValueError("The public envelope and payload projection paths must be distinct.")
    atomic_write_json(envelope_path, result.artifact)
    atomic_write_json(projection_path, result.artifact["payload"])
