from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.statuses.common import BLOCKING_STATUSES, ModuleStatus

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
            provenance=execution.provenance,
            issues=execution.issues,
            metrics=execution.metrics,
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
                issues=[
                    {
                        "code": "OUTPUT_SCHEMA_VALIDATION_FAILED",
                        "message": f"{type(exc).__name__}: {exc}",
                        "severity": "ERROR",
                        "details": {},
                    }
                ],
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
