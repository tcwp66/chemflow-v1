from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RunContext:
    run_id: str
    run_dir: Path
    config: dict[str, Any]

    @property
    def checkpoint_dir(self) -> Path:
        return self.run_dir / "checkpoints"

    @property
    def artifact_dir(self) -> Path:
        return self.run_dir / "artifacts"

    @property
    def log_dir(self) -> Path:
        return self.run_dir / "logs"

    def prepare(self) -> None:
        for path in (self.run_dir, self.checkpoint_dir, self.artifact_dir, self.log_dir):
            path.mkdir(parents=True, exist_ok=True)
