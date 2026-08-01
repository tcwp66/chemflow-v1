"""Narrow, non-authoritative boundary for OpenChemIE text candidates.

OpenChemIE output is retained as auditable candidate material.  The deterministic
parser never accepts a model relation or role without independently matching text
rules and evidence blocks.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Protocol

from chem_workflow.subprocess_utils import UTF8_ENCODING, utf8_subprocess_env


@dataclass(frozen=True)
class OpenChemIECandidateResult:
    status: str
    backend: dict[str, object]
    candidates: list[dict[str, object]]
    issues: list[dict[str, object]]


class OpenChemIETextCandidateProvider(Protocol):
    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult: ...


class DisabledOpenChemIETextAdapter:
    """Default adapter until a pinned OpenChemIE runner is supplied."""

    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult:
        del block_id, text
        return OpenChemIECandidateResult(
            status="NOT_CONFIGURED",
            backend={"name": "OpenChemIE", "status": "NOT_CONFIGURED"},
            candidates=[],
            issues=[],
        )


class JsonCommandOpenChemIETextAdapter:
    """Adapter for a pinned local OpenChemIE runner using a JSON stdin/stdout contract.

    Input is ``{"block_id": ..., "text": ...}``.  Output must be one JSON object
    with optional ``entities`` and ``relations`` arrays.  This adapter deliberately
    does not know any model-specific Python API, which keeps the workflow stable
    across OpenChemIE package releases and isolates the candidate-only boundary.
    """

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 120) -> None:
        if not command:
            raise ValueError("OpenChemIE candidate command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult:
        request = json.dumps({"block_id": block_id, "text": text}, ensure_ascii=False)
        try:
            completed = subprocess.run(
                list(self.command),
                input=request,
                capture_output=True,
                text=True,
                encoding=UTF8_ENCODING,
                errors="strict",
                env=utf8_subprocess_env(),
                check=False,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return OpenChemIECandidateResult(
                status="TEXT_MODEL_TIMEOUT",
                backend={"name": "OpenChemIE", "status": "TEXT_MODEL_TIMEOUT", "command": list(self.command)},
                candidates=[],
                issues=[{"code": "TEXT_MODEL_TIMEOUT", "message": "OpenChemIE candidate runner timed out without a result.", "severity": "WARNING", "details": {}}],
            )
        if completed.returncode != 0:
            return OpenChemIECandidateResult(
                status="FAILED",
                backend={"name": "OpenChemIE", "status": "FAILED", "command": list(self.command)},
                candidates=[],
                issues=[
                    {
                        "code": "OPENCHEMIE_CANDIDATE_FAILED",
                        "message": (completed.stderr or completed.stdout or "OpenChemIE runner failed.").strip()[:500],
                        "severity": "WARNING",
                        "details": {"returncode": completed.returncode},
                    }
                ],
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            payload = None
        if not isinstance(payload, dict):
            return OpenChemIECandidateResult(
                status="INVALID_OUTPUT",
                backend={"name": "OpenChemIE", "status": "INVALID_OUTPUT", "command": list(self.command)},
                candidates=[],
                issues=[{"code": "OPENCHEMIE_CANDIDATE_INVALID", "message": "OpenChemIE runner did not return a JSON object.", "severity": "WARNING", "details": {}}],
            )
        runner_status = payload.get("status", "CANDIDATES_AVAILABLE")
        if runner_status != "CANDIDATES_AVAILABLE":
            runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
            return OpenChemIECandidateResult(
                status=str(runner_status),
                backend={"name": "OpenChemIE", "status": str(runner_status), "command": list(self.command)},
                candidates=[],
                issues=[
                    {
                        "code": "OPENCHEMIE_CANDIDATE_NO_RESULT",
                        "message": "OpenChemIE runner returned an explicit non-success status.",
                        "severity": "WARNING",
                        "details": {"runtime": runtime},
                    }
                ],
            )
        candidates: list[dict[str, object]] = []
        for key in ("entities", "relations"):
            values = payload.get(key, [])
            if isinstance(values, list):
                candidate_type = "entity" if key == "entities" else "relation"
                candidates.extend({"candidate_type": candidate_type, "value": item, "source_block_id": block_id} for item in values)
        return OpenChemIECandidateResult(
            status="CANDIDATES_AVAILABLE",
            backend={"name": "OpenChemIE", "status": "CANDIDATES_AVAILABLE", "command": list(self.command)},
            candidates=candidates,
            issues=[],
        )


class PersistentJsonOpenChemIETextAdapter:
    """One UTF-8 JSONL worker per semantic stage, with split cold/warm limits."""

    def __init__(self, command: tuple[str, ...], *, startup_timeout_seconds: int = 360, inference_timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("OpenChemIE text worker command must not be empty.")
        self.command = command
        self.startup_timeout_seconds = startup_timeout_seconds
        self.inference_timeout_seconds = inference_timeout_seconds
        self._process: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._startup_runtime: dict[str, object] = {}

    def _failure(self, status: str, code: str, message: str, details: dict[str, object] | None = None) -> OpenChemIECandidateResult:
        return OpenChemIECandidateResult(status=status, backend={"name": "OpenChemIE", "status": status, "command": list(self.command), "runtime": self._startup_runtime}, candidates=[], issues=[{"code": code, "message": message, "severity": "WARNING", "details": details or {}}])

    def _start(self) -> OpenChemIECandidateResult | None:
        if self._process is not None:
            return None
        try:
            self._process = subprocess.Popen(list(self.command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding=UTF8_ENCODING, errors="strict", env=utf8_subprocess_env(), bufsize=1)
        except OSError as exc:
            return self._failure("WORKER_START_FAILED", "TEXT_WORKER_START_FAILED", f"Could not start OpenChemIE text worker: {exc}")
        assert self._process.stdout is not None
        def collect() -> None:
            try:
                for line in self._process.stdout:
                    self._lines.put(line)
            finally:
                self._lines.put(None)
        self._reader = threading.Thread(target=collect, name="openchemie-text-stdout", daemon=True)
        self._reader.start()
        response = self._next(self.startup_timeout_seconds)
        if response is None:
            self.close()
            return self._failure("WORKER_START_TIMEOUT", "TEXT_WORKER_START_TIMEOUT", "OpenChemIE text worker did not become ready before the cold-start timeout.")
        if response.get("status") != "READY":
            self.close()
            return self._failure("WORKER_START_FAILED", "TEXT_WORKER_START_FAILED", "OpenChemIE text worker returned a non-ready startup response.", {"response": response})
        self._startup_runtime = response.get("runtime") if isinstance(response.get("runtime"), dict) else {}
        return None

    def _next(self, timeout: int) -> dict[str, object] | None:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            return None
        if line is None:
            return None
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            return {"status": "INVALID_OUTPUT", "raw": line[:500]}
        return value if isinstance(value, dict) else {"status": "INVALID_OUTPUT"}

    def extract(self, *, block_id: str, text: str) -> OpenChemIECandidateResult:
        startup_failure = self._start()
        if startup_failure is not None:
            return startup_failure
        assert self._process is not None and self._process.stdin is not None
        request = {"block_id": block_id, "text": text}
        try:
            self._process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            self._process.stdin.flush()
        except (BrokenPipeError, OSError, UnicodeError) as exc:
            return self._failure("WORKER_TRANSPORT_FAILED", "TEXT_WORKER_TRANSPORT_FAILED", f"OpenChemIE text worker transport failed: {exc}")
        payload = self._next(self.inference_timeout_seconds)
        if payload is None:
            self.close()
            return self._failure("TEXT_MODEL_TIMEOUT", "TEXT_MODEL_TIMEOUT", "OpenChemIE text worker exceeded the warm inference timeout.", {"block_id": block_id, "timeout_seconds": self.inference_timeout_seconds})
        status = str(payload.get("status") or "INVALID_OUTPUT")
        runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        backend = {"name": "OpenChemIE", "status": status, "command": list(self.command), "runtime": {**self._startup_runtime, **runtime}}
        if status != "CANDIDATES_AVAILABLE":
            return OpenChemIECandidateResult(
                status=status,
                backend=backend,
                candidates=[],
                issues=[
                    {
                        "code": "MODEL_WINDOW_FAILED",
                        "message": "OpenChemIE worker returned an explicit non-success status for one bounded text window.",
                        "severity": "WARNING",
                        "details": {"block_id": block_id, "input_window": text, "runtime": runtime},
                    }
                ],
            )
        candidates: list[dict[str, object]] = []
        for key, kind in (("entities", "entity"), ("relations", "relation")):
            values = payload.get(key)
            if isinstance(values, list):
                candidates.extend({"candidate_type": kind, "value": item, "source_block_id": block_id} for item in values)
        return OpenChemIECandidateResult(status=status, backend=backend, candidates=candidates, issues=[])

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
