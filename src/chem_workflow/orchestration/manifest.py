from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.module_result import ModuleResult
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.orchestration.dependency_graph import STAGE_ORDER
from chem_workflow.statuses.common import ModuleStatus


class RunManifest:
    def __init__(self, path: Path, run_id: str, config: dict[str, Any], *, resume: bool = False) -> None:
        self.path = path
        if resume and path.exists():
            self.value = load_json(path)
            return
        self.value: dict[str, Any] = {
            "manifest_version": "1.0.0",
            "run_id": run_id,
            "config_hash": sha256_value(config),
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "overall_status": ModuleStatus.RUNNING.value,
            "stages": {},
        }
        self.save()

    def record(self, result: ModuleResult, *, cache_decision: dict[str, Any] | None = None) -> None:
        self.value["stages"][result.stage_id] = {
            "status": result.status.value,
            "started_at": result.started_at,
            "finished_at": result.finished_at,
            "input_fingerprint": result.input_fingerprint,
            "artifact_hash": sha256_value(result.artifact),
            "checkpoint_hit": result.checkpoint_hit,
            "issue_codes": [issue["code"] for issue in result.artifact["issues"]],
            "cache_decision": cache_decision,
        }
        self.save()

    def finish(self, status: ModuleStatus) -> None:
        self.value["overall_status"] = status.value
        self.value["finished_at"] = datetime.now(UTC).isoformat()
        self.save()

    def refresh_overall_status(self) -> None:
        recorded = self.value["stages"]
        if set(recorded) != set(STAGE_ORDER):
            self.value["overall_status"] = ModuleStatus.RUNNING.value
            self.value["finished_at"] = None
            self.save()
            return
        statuses = {ModuleStatus(item["status"]) for item in recorded.values()}
        if ModuleStatus.FAILED in statuses:
            status = ModuleStatus.FAILED
        elif ModuleStatus.BLOCKED_DEPENDENCY in statuses:
            status = ModuleStatus.BLOCKED_DEPENDENCY
        elif ModuleStatus.REVIEW_REQUIRED in statuses or ModuleStatus.NO_DATA in statuses:
            status = ModuleStatus.REVIEW_REQUIRED
        else:
            status = ModuleStatus.SUCCESS
        self.finish(status)

    def save(self) -> None:
        atomic_write_json(self.path, self.value)
