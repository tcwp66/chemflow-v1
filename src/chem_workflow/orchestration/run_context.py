from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RunContext:
    run_id: str
    run_dir: Path
    config: dict[str, Any]
    # Source/model identities are explicit inputs to the cache contract.  They
    # are supplied by a real runner; mock tests may leave them empty.
    source_inputs: dict[str, Any] = field(default_factory=dict)
    runtime_fingerprints: dict[str, Any] = field(default_factory=dict)
    project_root: Path | None = None
    cache_policy_path: Path | None = None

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
