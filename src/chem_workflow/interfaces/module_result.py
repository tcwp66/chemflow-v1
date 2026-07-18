from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from chem_workflow.statuses.common import ModuleStatus


@dataclass(frozen=True)
class ModuleResult:
    stage_id: str
    status: ModuleStatus
    artifact: dict[str, Any]
    started_at: str
    finished_at: str
    input_fingerprint: str
    checkpoint_hit: bool = False

    def with_checkpoint_hit(self) -> "ModuleResult":
        return replace(self, checkpoint_hit=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_id": self.stage_id,
            "status": self.status.value,
            "artifact": self.artifact,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "input_fingerprint": self.input_fingerprint,
            "checkpoint_hit": self.checkpoint_hit,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ModuleResult":
        return cls(
            stage_id=value["stage_id"],
            status=ModuleStatus(value["status"]),
            artifact=value["artifact"],
            started_at=value["started_at"],
            finished_at=value["finished_at"],
            input_fingerprint=value["input_fingerprint"],
            checkpoint_hit=bool(value.get("checkpoint_hit", False)),
        )
