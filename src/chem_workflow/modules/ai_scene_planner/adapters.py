"""Narrow JSON boundary for a multimodal Figure scene planner."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol

from chem_workflow.subprocess_utils import utf8_subprocess_env


@dataclass(frozen=True)
class ScenePlanResult:
    status: str
    plan: dict[str, Any] | None
    raw_response: dict[str, Any] | None
    planner_model: str | None
    prompt_version: str | None
    error_code: str | None
    error_message: str | None


class ScenePlanner(Protocol):
    def plan_scene(self, request: dict[str, Any]) -> ScenePlanResult: ...
    def provenance_config(self) -> dict[str, object]: ...


_TOP_LEVEL_KEYS = {"status", "plan", "planner_model", "prompt_version", "error_code", "error_message"}
_PLAN_KEYS = {"template_regions", "instance_regions", "excluded_regions"}
_FORBIDDEN_KEY_FRAGMENTS = ("smiles", "reaction", "role", "release", "label", "identity", "candidate")


def _forbidden_key(value: object) -> bool:
    if isinstance(value, dict):
        for key, nested in value.items():
            if any(fragment in str(key).casefold() for fragment in _FORBIDDEN_KEY_FRAGMENTS):
                return True
            if _forbidden_key(nested):
                return True
    elif isinstance(value, list):
        return any(_forbidden_key(item) for item in value)
    return False


class JsonCommandScenePlanner:
    """Run a configured visual model, accepting geometry-only JSON output."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 180) -> None:
        if not command:
            raise ValueError("AI scene-planner command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def provenance_config(self) -> dict[str, object]:
        return {
            "model_name": "ai-scene-planner-command",
            "command": list(self.command),
            "timeout_seconds": self.timeout_seconds,
            "contract": "ai-scene-plan-geometry-only-v1",
        }

    def plan_scene(self, request: dict[str, Any]) -> ScenePlanResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
                text=True,
                encoding="utf-8",
                errors="strict",
                env=utf8_subprocess_env(),
            )
        except subprocess.TimeoutExpired:
            return ScenePlanResult("FAILED", None, None, None, None, "SCENE_PLANNER_TIMEOUT", f"AI scene planner exceeded {self.timeout_seconds} seconds.")
        except UnicodeError as exc:
            return ScenePlanResult("FAILED", None, None, None, None, "SCENE_PLANNER_UTF8_DECODE_FAILED", f"AI scene planner output was not strict UTF-8: {type(exc).__name__}.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "AI scene planner failed.").strip()[:500]
            return ScenePlanResult("FAILED", None, None, None, None, "SCENE_PLANNER_FAILED", message)
        try:
            payload = json.loads(completed.stdout)
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict) or set(payload) - _TOP_LEVEL_KEYS:
            return ScenePlanResult("FAILED", None, None, None, None, "SCENE_PLANNER_INVALID_OUTPUT", "AI scene planner did not return the declared JSON contract.")
        if _forbidden_key(payload):
            return ScenePlanResult("FAILED", None, payload, None, None, "SCENE_PLANNER_SCOPE_VIOLATION", "AI scene planner attempted to return chemistry, identity, or release authority.")
        if payload.get("status") != "SUCCESS":
            return ScenePlanResult(
                "FAILED", None, payload,
                payload.get("planner_model") if isinstance(payload.get("planner_model"), str) else None,
                payload.get("prompt_version") if isinstance(payload.get("prompt_version"), str) else None,
                str(payload.get("error_code") or "SCENE_PLANNER_FAILED"),
                str(payload.get("error_message") or "AI scene planner returned an explicit failure."),
            )
        plan = payload.get("plan")
        if not isinstance(plan, dict) or set(plan) != _PLAN_KEYS:
            return ScenePlanResult("FAILED", None, payload, None, None, "SCENE_PLANNER_INVALID_PLAN", "AI scene planner must return exactly template_regions, instance_regions, and excluded_regions.")
        if not all(isinstance(plan.get(key), list) for key in _PLAN_KEYS):
            return ScenePlanResult("FAILED", None, payload, None, None, "SCENE_PLANNER_INVALID_PLAN", "AI scene planner regions must be arrays.")
        return ScenePlanResult(
            "SUCCESS", plan, payload,
            payload.get("planner_model") if isinstance(payload.get("planner_model"), str) else None,
            payload.get("prompt_version") if isinstance(payload.get("prompt_version"), str) else None,
            None, None,
        )


class DisabledScenePlanner:
    def provenance_config(self) -> dict[str, object]:
        return {"model_name": "ai-scene-planner", "status": "NOT_CONFIGURED", "contract": "ai-scene-plan-geometry-only-v1"}

    def plan_scene(self, request: dict[str, Any]) -> ScenePlanResult:
        del request
        return ScenePlanResult("NOT_CONFIGURED", None, None, None, None, "SCENE_PLANNER_NOT_CONFIGURED", "No AI scene-planner command was configured.")
