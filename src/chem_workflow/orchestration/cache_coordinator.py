"""One fail-closed cache contract for deterministic workflow stages.

Stage implementations may retain bounded, local work caches, but replay of a
stage checkpoint is authorised only here.  The coordinator fingerprints the
declared inputs, stage-relevant configuration, code identity, controlled
resources, and declared runtime/model fingerprints.  It never deletes an old
checkpoint: a mismatch simply prevents reuse and is retained in the run log.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
import inspect
from pathlib import Path
from typing import Any, Mapping

import yaml

from chem_workflow import __version__ as CHEM_WORKFLOW_VERSION
from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.orchestration.dependency_graph import DEPENDENCIES, STAGE_ORDER
from chem_workflow.schemas.common import SCHEMA_VERSION


CACHE_COORDINATOR_VERSION = "global-cache-1.0.0"
CACHE_FINGERPRINT_CONTRACT = "global-cache-fingerprint-1.0.0"
_STAGE_ALIASES = {
    "structure_arbitration": "structure_resolver",
    "rdkit_validator": "validator",
    "aho_csv_exporter": "exporter",
}


@dataclass(frozen=True)
class CacheDecision:
    stage_id: str
    policy_stage_id: str
    fingerprint: str
    components: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_id": self.stage_id,
            "policy_stage_id": self.policy_stage_id,
            "fingerprint": self.fingerprint,
            "components": self.components,
        }


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle) or {}
    if not isinstance(value, dict):
        raise ValueError(f"Cache-policy root must be an object: {path}")
    return value


def _lookup(mapping: Mapping[str, Any], dotted_path: str) -> Any:
    current: Any = mapping
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return {"__missing__": True}
        current = current[part]
    return current


def _file_or_value_fingerprint(value: Any) -> Any:
    if isinstance(value, Path):
        return _path_fingerprint(value)
    if isinstance(value, str):
        path = Path(value)
        if path.is_file():
            return _path_fingerprint(path)
        return value
    if isinstance(value, Mapping):
        return {str(key): _file_or_value_fingerprint(item) for key, item in sorted(value.items(), key=lambda row: str(row[0]))}
    if isinstance(value, (list, tuple)):
        return [_file_or_value_fingerprint(item) for item in value]
    return value


def _path_fingerprint(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.is_file():
        return {"path": str(resolved), "status": "MISSING"}
    return {"path": str(resolved), "sha256": sha256_file(resolved), "size_bytes": resolved.stat().st_size}


def _module_identity(module: Any) -> dict[str, Any]:
    source = inspect.getsourcefile(module.__class__)
    source_path = Path(source).resolve() if source else None
    settings = getattr(module, "settings", None)
    if is_dataclass(settings):
        settings = asdict(settings)
    adapter_state: dict[str, Any] = {}
    for name in ("candidate_provider", "molscribe_adapter", "decimer_adapter", "provider", "renderer", "reviewer", "rdkit_comparator"):
        value = getattr(module, name, None)
        config = getattr(value, "provenance_config", None)
        if callable(config):
            adapter_state[name] = config()
    return {
        "class": f"{module.__class__.__module__}.{module.__class__.__qualname__}",
        "source": _path_fingerprint(source_path) if source_path else {"status": "UNAVAILABLE"},
        "producer_module": getattr(module, "producer_module", None) or getattr(module, "stage_id", "unknown"),
        "producer_version": getattr(module, "producer_version", CHEM_WORKFLOW_VERSION),
        "settings": _file_or_value_fingerprint(settings),
        "adapters": _file_or_value_fingerprint(adapter_state),
    }


class CacheCoordinator:
    def __init__(
        self,
        *,
        config: Mapping[str, Any],
        project_root: Path | None = None,
        source_inputs: Mapping[str, Any] | None = None,
        runtime_fingerprints: Mapping[str, Any] | None = None,
        policy_path: Path | None = None,
    ) -> None:
        self.config = dict(config)
        self.project_root = (project_root or _project_root()).resolve()
        configured_policy = _lookup(self.config, "cache.policy_path")
        self.policy_path = (policy_path or self.project_root / str(configured_policy if isinstance(configured_policy, str) else "config/cache_policy.yaml")).resolve()
        self.policy = _load_yaml(self.policy_path).get("cache_policy", {})
        if not isinstance(self.policy, dict):
            raise ValueError("cache_policy.yaml must contain a cache_policy object.")
        self.source_inputs = dict(source_inputs or {})
        self.runtime_fingerprints = dict(runtime_fingerprints or {})
        self._decisions: dict[str, CacheDecision] = {}

    @classmethod
    def from_context(cls, context: Any) -> "CacheCoordinator":
        return cls(
            config=context.config,
            project_root=getattr(context, "project_root", None),
            source_inputs=getattr(context, "source_inputs", {}),
            runtime_fingerprints=getattr(context, "runtime_fingerprints", {}),
            policy_path=getattr(context, "cache_policy_path", None),
        )

    def fingerprint(
        self,
        *,
        stage_id: str,
        dependency_artifacts: Mapping[str, dict[str, Any]],
        module: Any | None,
        explicit_inputs: Mapping[str, Any] | None = None,
    ) -> CacheDecision:
        policy_stage_id = _STAGE_ALIASES.get(stage_id, stage_id)
        stage_policy = self._stage_policy(policy_stage_id)
        dependency_hashes = {name: sha256_value(artifact) for name, artifact in sorted(dependency_artifacts.items())}
        config_paths = [str(item) for item in stage_policy.get("config_paths", [])]
        resources = [self.project_root / str(item) for item in stage_policy.get("resources", [])]
        runtime_keys = [str(item) for item in stage_policy.get("runtime_keys", [])]
        # The immutable source identity remains in every stage fingerprint.
        # This is intentionally redundant with upstream artifact hashes: a
        # producer can legally return an identical no-data envelope after a
        # source change, but that must never authorize downstream replay.
        inputs = {**self.source_inputs, **dict(explicit_inputs or {})}
        components = {
            "coordinator_version": CACHE_COORDINATOR_VERSION,
            "fingerprint_contract": CACHE_FINGERPRINT_CONTRACT,
            "schema_version": SCHEMA_VERSION,
            "chem_workflow_version": CHEM_WORKFLOW_VERSION,
            "stage_id": stage_id,
            "policy_stage_id": policy_stage_id,
            "module": _module_identity(module) if module is not None else {"status": "NOT_DECLARED"},
            "dependency_artifact_sha256": dependency_hashes,
            "explicit_input_fingerprints": _file_or_value_fingerprint(inputs),
            "config_projection": {path: _file_or_value_fingerprint(_lookup(self.config, path)) for path in config_paths},
            "controlled_resource_sha256": [_path_fingerprint(path) for path in resources],
            "runtime_fingerprints": {key: _file_or_value_fingerprint(self.runtime_fingerprints.get(key, {"__missing__": True})) for key in runtime_keys},
        }
        decision = CacheDecision(stage_id=stage_id, policy_stage_id=policy_stage_id, fingerprint=sha256_value(components), components=components)
        self._decisions[stage_id] = decision
        return decision

    def decision_for(self, stage_id: str) -> dict[str, Any] | None:
        decision = self._decisions.get(stage_id)
        return decision.to_dict() if decision else None

    def invalidation_plan(self, change_keys: list[str]) -> dict[str, Any]:
        declared = self.policy.get("change_sources", {})
        if not isinstance(declared, dict):
            raise ValueError("cache_policy.change_sources must be an object.")
        reverse: dict[str, set[str]] = {stage: set() for stage in STAGE_ORDER}
        for child, parents in DEPENDENCIES.items():
            for parent in parents:
                reverse[parent].add(child)
        roots: set[str] = set()
        unknown: list[str] = []
        for change in change_keys:
            stages = declared.get(change)
            if not isinstance(stages, list) or not all(isinstance(stage, str) for stage in stages):
                unknown.append(change)
                continue
            roots.update(stages)
        invalidated = set(roots)
        queue = list(roots)
        while queue:
            parent = queue.pop()
            for child in reverse.get(parent, set()):
                if child not in invalidated:
                    invalidated.add(child)
                    queue.append(child)
        return {
            "change_keys": change_keys,
            "unknown_change_keys": sorted(unknown),
            "root_stages": [stage for stage in STAGE_ORDER if stage in roots],
            "invalidated_stages": [stage for stage in STAGE_ORDER if stage in invalidated],
            "passed": not unknown,
        }

    def verification_report(self) -> dict[str, Any]:
        required = self.policy.get("required_change_keys", [])
        if not isinstance(required, list) or not all(isinstance(item, str) for item in required):
            raise ValueError("cache_policy.required_change_keys must be a string list.")
        checks = [self.invalidation_plan([key]) for key in required]
        required_enforcement = {"pipeline", "single_stage", "external_stage"}
        configured_enforcement = set(self.policy.get("enforcement_paths", []))
        policy_complete = required_enforcement <= configured_enforcement
        return {
            "matrix_version": self.policy.get("version"),
            "fingerprint_contract": CACHE_FINGERPRINT_CONTRACT,
            "policy_path": str(self.policy_path),
            "checks": checks,
            "matrix_pass": all(check["passed"] for check in checks),
            "enforcement_pass": policy_complete,
            "pass": all(check["passed"] for check in checks) and policy_complete,
            "blocking_issue": None if all(check["passed"] for check in checks) and policy_complete else "GLOBAL_CACHE_INVALIDATION_ENFORCEMENT_NOT_WIRED",
            "enforcement_paths": sorted(configured_enforcement),
        }

    def _stage_policy(self, stage_id: str) -> dict[str, Any]:
        stages = self.policy.get("stages", {})
        if not isinstance(stages, dict):
            raise ValueError("cache_policy.stages must be an object.")
        stage = stages.get(stage_id, {})
        if not isinstance(stage, dict):
            raise ValueError(f"Cache policy for {stage_id!r} must be an object.")
        return stage
