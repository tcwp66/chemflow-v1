from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.statuses.common import REUSABLE_STATUSES


class CheckpointStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def fingerprint(
        self,
        stage_id: str,
        dependency_artifacts: dict[str, dict[str, Any]],
        config: dict[str, Any],
    ) -> str:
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

    def load(self, stage_id: str, input_fingerprint: str) -> ModuleResult | None:
        path = self.path_for(stage_id)
        if not path.exists():
            return None
        result = ModuleResult.from_dict(load_json(path))
        if result.input_fingerprint != input_fingerprint or result.status not in REUSABLE_STATUSES:
            return None
        return result.with_checkpoint_hit()

    def save(self, result: ModuleResult) -> None:
        atomic_write_json(self.path_for(result.stage_id), result.to_dict())
