"""Audited adapters for result-line-anchored structure re-detection.

The adapters deliberately expose candidate geometry only.  They do not invent
segments, run OCSR, reuse a former result, or promote a returned box through
crop QC.  The persistent local variant uses strict UTF-8 JSONL so one loaded
detector can safely serve many independent card-region requests.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol

from chem_workflow.subprocess_utils import UTF8_ENCODING, utf8_subprocess_env
from chem_workflow.modules.topology_parser.openchemie_adapter import OpenChemIEImageCandidateProvider, OpenChemIEImageCandidateResult, OpenChemIEMolDetectHttpAdapter


@dataclass(frozen=True)
class StructureDetectorResult:
    status: str
    backend: dict[str, Any]
    structure_regions: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    raw_response: dict[str, Any] | None = None
    inference_seconds: float | None = None


class StructureDetectorAdapter(Protocol):
    def preflight(self) -> dict[str, Any]: ...
    def detect(self, request: dict[str, Any]) -> StructureDetectorResult: ...
    def close(self) -> None: ...


class DisabledStructureDetector:
    def preflight(self) -> dict[str, Any]:
        return {"selected_backend": "unavailable", "endpoint_status": "NOT_CONFIGURED", "detector_version": None, "model_load_seconds": 0.0, "worker_start_count": 0, "worker_reuse_count": 0, "mock_invocation_count": 0}

    def detect(self, request: dict[str, Any]) -> StructureDetectorResult:
        del request
        return StructureDetectorResult("STRUCTURE_DETECTOR_UNAVAILABLE", self.preflight(), [], [{"code": "STRUCTURE_DETECTOR_UNAVAILABLE", "message": "No persistent-local worker or remote structure-detector endpoint was configured.", "severity": "WARNING", "details": {}}])

    def close(self) -> None:
        return None


class RemoteStructureDetector:
    """Adapter around the existing audited MolDetect /locate endpoint."""

    def __init__(self, endpoint: str, timeout_seconds: int) -> None:
        self.endpoint = endpoint
        self.provider: OpenChemIEImageCandidateProvider = OpenChemIEMolDetectHttpAdapter(endpoint, timeout_seconds=timeout_seconds)
        self._calls = 0
        self._last_backend: dict[str, Any] = {}

    def preflight(self) -> dict[str, Any]:
        return {"selected_backend": "remote_endpoint", "endpoint_status": "CONFIGURED", "endpoint": self.endpoint, "detector_version": self._last_backend.get("engine_version"), "model_load_seconds": 0.0, "worker_start_count": 0, "worker_reuse_count": max(0, self._calls - 1), "mock_invocation_count": 0}

    def detect(self, request: dict[str, Any]) -> StructureDetectorResult:
        result: OpenChemIEImageCandidateResult = self.provider.extract(request)
        self._calls += 1
        self._last_backend = dict(result.backend)
        return StructureDetectorResult(str(result.status), dict(result.backend), [dict(item) for item in result.structure_regions], [dict(item) for item in result.issues], raw_response={"backend": dict(result.backend), "structure_regions": [dict(item) for item in result.structure_regions]}, inference_seconds=None)

    def close(self) -> None:
        return None


class JsonlPersistentLocalStructureDetector:
    """One strict-UTF-8 JSONL worker for many crop-local detector requests."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int) -> None:
        if not command:
            raise ValueError("Persistent local structure-detector command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds
        self._process: subprocess.Popen[bytes] | None = None
        self._output: queue.Queue[bytes | None] | None = None
        self._load_seconds: float | None = None
        self._request_count = 0
        self._detector_version: str | None = None
        self._worker_start_count = 0
        self._restart_count = 0

    @staticmethod
    def _reader(stream: Any, output: queue.Queue[bytes | None]) -> None:
        try:
            for line in iter(stream.readline, b""):
                output.put(line)
        finally:
            output.put(None)

    def _start(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        if self._worker_start_count and self._restart_count >= 1:
            raise RuntimeError("Persistent local structure detector already used its one permitted restart.")
        if self._worker_start_count:
            self._restart_count += 1
        started = time.monotonic()
        env = utf8_subprocess_env()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        self._process = subprocess.Popen(list(self.command), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        if self._process.stdout is None:
            raise RuntimeError("Structure detector worker has no stdout pipe.")
        self._output = queue.Queue()
        threading.Thread(target=self._reader, args=(self._process.stdout, self._output), daemon=True).start()
        self._load_seconds = time.monotonic() - started
        self._worker_start_count += 1

    def preflight(self) -> dict[str, Any]:
        return {"selected_backend": "persistent_local_worker", "endpoint_status": "NOT_APPLICABLE", "command": list(self.command), "detector_version": self._detector_version, "model_load_seconds": self._load_seconds or 0.0, "worker_start_count": self._worker_start_count, "worker_reuse_count": max(0, self._request_count - 1), "worker_restart_count": self._restart_count, "mock_invocation_count": 0}

    def _failure(self, code: str, message: str) -> StructureDetectorResult:
        return StructureDetectorResult("STRUCTURE_DETECTOR_UNAVAILABLE", self.preflight(), [], [{"code": code, "message": message, "severity": "WARNING", "details": {}}])

    def detect(self, request: dict[str, Any], *, _allow_restart: bool = True) -> StructureDetectorResult:
        request_id = str(request.get("request_id") or "")
        if not request_id:
            return self._failure("STRUCTURE_DETECTOR_INVALID_REQUEST", "Structure detector request_id is required for JSONL correlation.")
        try:
            self._start()
            if self._process is None or self._process.stdin is None or self._output is None:
                return self._failure("STRUCTURE_DETECTOR_UNAVAILABLE", "Structure detector worker could not be started.")
            payload = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode(UTF8_ENCODING) + b"\n"
            self._process.stdin.write(payload)
            self._process.stdin.flush()
            deadline = time.monotonic() + self.timeout_seconds
            while time.monotonic() < deadline:
                try:
                    raw = self._output.get(timeout=max(0.01, deadline - time.monotonic()))
                except queue.Empty:
                    break
                if raw is None:
                    self._process = None
                    self._output = None
                    if _allow_restart:
                        return self.detect(request, _allow_restart=False)
                    return self._failure("STRUCTURE_DETECTOR_WORKER_EXITED", "Persistent local structure detector exited before replying after its permitted restart.")
                try:
                    response = json.loads(raw.decode(UTF8_ENCODING, errors="strict"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return self._failure("STRUCTURE_DETECTOR_INVALID_OUTPUT", "Persistent local structure detector emitted non-UTF-8 or invalid JSONL.")
                if not isinstance(response, dict) or str(response.get("request_id") or "") != request_id:
                    return self._failure("STRUCTURE_DETECTOR_RESPONSE_MISMATCH", "Persistent local structure detector response_id did not match the request.")
                status = str(response.get("status") or "INVALID_OUTPUT")
                regions = [dict(item) for item in response.get("structure_regions", response.get("regions", [])) if isinstance(item, dict)] if isinstance(response.get("structure_regions", response.get("regions", [])), list) else []
                runtime = dict(response.get("runtime")) if isinstance(response.get("runtime"), dict) else {}
                self._detector_version = str(response.get("detector_version") or runtime.get("detector_version") or self._detector_version or "") or None
                load_value = runtime.get("model_load_seconds")
                if isinstance(load_value, (int, float)):
                    self._load_seconds = float(load_value)
                if status not in {"CANDIDATES_AVAILABLE", "CANDIDATES_PARTIAL"}:
                    return StructureDetectorResult(status, {**self.preflight(), "runtime": runtime}, [], [{"code": "STRUCTURE_DETECTOR_NON_SUCCESS", "message": "Detector returned an explicit non-success status.", "severity": "WARNING", "details": {"status": status}}], raw_response=response, inference_seconds=float(runtime["inference_seconds"]) if isinstance(runtime.get("inference_seconds"), (int, float)) else None)
                self._request_count += 1
                return StructureDetectorResult(status, {**self.preflight(), "runtime": runtime}, regions, [], raw_response=response, inference_seconds=float(runtime["inference_seconds"]) if isinstance(runtime.get("inference_seconds"), (int, float)) else None)
            return StructureDetectorResult("STRUCTURE_DETECTOR_TIMEOUT", self.preflight(), [], [{"code": "STRUCTURE_DETECTOR_TIMEOUT", "message": "Persistent local structure detector did not respond before the bounded request timeout.", "severity": "WARNING", "details": {}}])
        except (OSError, RuntimeError) as exc:
            return self._failure("STRUCTURE_DETECTOR_WORKER_UNAVAILABLE", f"Persistent local structure detector unavailable: {type(exc).__name__}: {exc}")

    def close(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
        self._process = None
        self._output = None
