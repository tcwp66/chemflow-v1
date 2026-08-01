from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.io import sha256_value
from chem_workflow.statuses.common import BLOCKING_STATUSES, ModuleStatus
from chem_workflow import __version__ as CHEM_WORKFLOW_VERSION

if TYPE_CHECKING:
    from chem_workflow.orchestration.run_context import RunContext


@dataclass(frozen=True)
class ModuleExecution:
    status: ModuleStatus
    data: dict[str, Any]
    provenance: list[dict[str, Any]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


class BaseModule(ABC):
    stage_id: str
    schema_name: str
    output_schema: dict[str, Any]
    # A stage may expose a stable producer identity different from the
    # executable stage id (for example, ``rdkit_validator`` is produced by the
    # ``validator`` module).  This is contract metadata, not inferred output.
    producer_module: str | None = None
    producer_version: str = CHEM_WORKFLOW_VERSION
    # External single-stage commands may publish a bare public projection,
    # but only this declared name is allowed to be projected from the formal
    # validated envelope by ``run_external_stage``.
    public_artifact_filename: str | None = None
    # Most stages publish ``<projection>.artifact.json`` beside their readable
    # payload.  A source stage may instead require the stable public name to be
    # the canonical envelope itself; its projection then uses the declared
    # ``public_artifact_filename`` sidecar name.
    public_envelope_filename: str | None = None

    @abstractmethod
    def empty_data(self) -> dict[str, Any]:
        """Return a schema-valid empty payload for failure and dependency-blocked records."""

    @abstractmethod
    def execute(self, context: "RunContext", inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        """Run one deterministic stage using only declared JSON input artifacts."""

    def run(
        self,
        *,
        context: "RunContext",
        dependencies: dict[str, ModuleResult],
        input_fingerprint: str,
    ) -> ModuleResult:
        started_at = datetime.now(UTC).isoformat()
        blockers = [name for name, result in dependencies.items() if result.status in BLOCKING_STATUSES]
        if blockers:
            execution = ModuleExecution(
                status=ModuleStatus.BLOCKED_DEPENDENCY,
                data=self.empty_data(),
                issues=[
                    {
                        "code": "UPSTREAM_DEPENDENCY_BLOCKED",
                        "message": f"Stage was not executed because dependencies failed: {', '.join(blockers)}",
                        "severity": "ERROR",
                        "details": {"dependencies": blockers},
                    }
                ],
            )
        else:
            try:
                execution = self.execute(
                    context,
                    {name: result.artifact for name, result in dependencies.items()},
                )
            except Exception as exc:  # The failure is converted into an explicit artifact.
                execution = ModuleExecution(
                    status=ModuleStatus.FAILED,
                    data=self.empty_data(),
                    issues=[
                        {
                            "code": "MODULE_EXCEPTION",
                            "message": f"{type(exc).__name__}: {exc}",
                            "severity": "ERROR",
                            "details": {},
                        }
                    ],
                )

        artifact = make_artifact(
            schema_name=self.schema_name,
            run_id=context.run_id,
            stage_id=self.stage_id,
            status=execution.status,
            data=execution.data,
            producer_module=self.producer_module or self.stage_id,
            producer_version=self.producer_version,
            provenance=execution.provenance,
            issues=execution.issues,
            metrics=execution.metrics,
            input_fingerprints={"stage_input_fingerprint": input_fingerprint},
            config_fingerprints={"config_sha256": sha256_value(context.config)},
            model_weight_sha256=self._model_weight_sha256(),
        )
        try:
            validate_artifact(artifact, self.output_schema)
        except Exception as exc:
            artifact = make_artifact(
                schema_name=self.schema_name,
                run_id=context.run_id,
                stage_id=self.stage_id,
                status=ModuleStatus.FAILED,
                data=self.empty_data(),
                producer_module=self.producer_module or self.stage_id,
                producer_version=self.producer_version,
                issues=[
                    {
                        "code": "OUTPUT_SCHEMA_VALIDATION_FAILED",
                        "message": f"{type(exc).__name__}: {exc}",
                        "severity": "ERROR",
                        "details": {},
                    }
                ],
                input_fingerprints={"stage_input_fingerprint": input_fingerprint},
                config_fingerprints={"config_sha256": sha256_value(context.config)},
                model_weight_sha256=self._model_weight_sha256(),
            )
            validate_artifact(artifact, self.output_schema)
            execution = ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data())
        finished_at = datetime.now(UTC).isoformat()
        return ModuleResult(
            stage_id=self.stage_id,
            status=execution.status,
            artifact=artifact,
            started_at=started_at,
            finished_at=finished_at,
            input_fingerprint=input_fingerprint,
        )

    def _model_weight_sha256(self) -> dict[str, str | None]:
        """Collect declared adapter checkpoint hashes without inspecting models."""

        values: dict[str, str | None] = {}
        for attribute in (
            "candidate_provider",
            "molscribe_adapter",
            "decimer_adapter",
            "provider",
            "renderer",
            "reviewer",
            "rdkit_comparator",
            "auditor",
        ):
            adapter = getattr(self, attribute, None)
            config = getattr(adapter, "provenance_config", None)
            if not callable(config):
                continue
            details = config()
            if not isinstance(details, dict):
                continue
            name = str(details.get("model_name") or details.get("name") or attribute)
            digest = details.get("checkpoint_hash") or details.get("weights_sha256")
            values[name] = str(digest) if isinstance(digest, str) else None
        return values
