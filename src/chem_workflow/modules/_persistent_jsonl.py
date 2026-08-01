"""Bounded, fingerprinted transport for local persistent JSONL model workers.

The transport owns process lifecycle only.  It never interprets model output,
replays a result, or converts a worker failure into an empty success.  Model
adapters remain responsible for their candidate-only response contracts.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.subprocess_utils import UTF8_ENCODING, utf8_subprocess_env


PERSISTENT_JSONL_PROTOCOL_VERSION = "chemflow-persistent-jsonl-1.0"


class PersistentWorkerTransportError(RuntimeError):
    """A bounded worker transport failure with preserved stderr evidence."""

    def __init__(self, code: str, message: str, *, stderr_tail: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.stderr_tail = stderr_tail


def _path_digest(path: Path) -> str:
    resolved = path.resolve()
    if resolved.is_file():
        return sha256_file(resolved)
    if not resolved.is_dir():
        raise ValueError(f"Fingerprint path does not exist: {resolved}")
    rows = [
        {"path": item.relative_to(resolved).as_posix(), "sha256": sha256_file(item)}
        for item in sorted((candidate for candidate in resolved.rglob("*") if candidate.is_file()), key=lambda item: item.as_posix())
    ]
    if not rows:
        raise ValueError(f"Fingerprint directory contains no files: {resolved}")
    return sha256_value(rows)


def model_path_fingerprints(paths: tuple[Path, ...]) -> dict[str, str]:
    """Hash every explicitly declared model asset without loading a model."""

    result: dict[str, str] = {}
    for path in paths:
        resolved = path.resolve()
        result[str(resolved)] = _path_digest(resolved)
    return dict(sorted(result.items()))


def aggregate_model_fingerprint(fingerprints: dict[str, str]) -> str:
    """Return a path-independent aggregate suitable for worker attestation."""

    return sha256_value(sorted(fingerprints.values()))


def command_fingerprint(command: tuple[str, ...]) -> tuple[str, dict[str, str]]:
    """Bind command tokens and any token that resolves to a local artifact."""

    artifacts: dict[str, str] = {}
    for token in command:
        try:
            path = Path(token)
            if path.exists():
                artifacts[str(path.resolve())] = _path_digest(path)
        except (OSError, ValueError):
            # Non-path command tokens are still bound by the token list.
            continue
    ordered = dict(sorted(artifacts.items()))
    return sha256_value({"tokens": list(command), "artifacts": ordered}), ordered


class PersistentJsonlWorker:
    """One UTF-8 JSONL process with one bounded restart for its lifetime."""

    def __init__(
        self,
        *,
        name: str,
        command: tuple[str, ...],
        model_paths: tuple[Path, ...],
        startup_timeout_seconds: int,
        inference_timeout_seconds: int,
    ) -> None:
        if not command:
            raise ValueError(f"{name} worker command must not be empty.")
        if not model_paths:
            raise ValueError(f"{name} persistent worker requires at least one declared model path.")
        if startup_timeout_seconds < 1 or inference_timeout_seconds < 1:
            raise ValueError(f"{name} worker timeouts must be positive.")
        self.name = name
        self.command = tuple(command)
        self.model_paths = tuple(path.resolve() for path in model_paths)
        self.startup_timeout_seconds = startup_timeout_seconds
        self.inference_timeout_seconds = inference_timeout_seconds
        self.model_path_hashes = model_path_fingerprints(self.model_paths)
        self.model_fingerprint = aggregate_model_fingerprint(self.model_path_hashes)
        self.command_fingerprint, self.command_artifact_hashes = command_fingerprint(self.command)

        self._process: subprocess.Popen[bytes] | None = None
        self._stdout_lines: queue.Queue[bytes | None] = queue.Queue()
        self._stdout_reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._stderr_lines: deque[str] = deque(maxlen=100)
        self._lock = threading.Lock()
        self._start_count = 0
        self._restart_count = 0
        self._request_count = 0
        self._attempt_count = 0
        self._failure_count = 0
        self._total_transport_seconds = 0.0
        self._startup_runtime: dict[str, object] = {}
        self._last_runtime: dict[str, object] = {}
        self._last_error: dict[str, object] | None = None

    def provenance_config(self) -> dict[str, object]:
        return {
            "name": self.name,
            "worker_mode": "JSONL_PERSISTENT",
            "protocol_version": PERSISTENT_JSONL_PROTOCOL_VERSION,
            "command": list(self.command),
            "command_fingerprint": self.command_fingerprint,
            "command_artifact_sha256": dict(self.command_artifact_hashes),
            "transport_source_sha256": sha256_file(Path(__file__).resolve()),
            "model_paths": [str(path) for path in self.model_paths],
            "model_path_sha256": dict(self.model_path_hashes),
            "model_fingerprint": self.model_fingerprint,
            # Cache/envelope code recognizes checkpoint_hash as the declared
            # immutable model identity for an adapter.
            "checkpoint_hash": self.model_fingerprint,
            "startup_timeout_seconds": self.startup_timeout_seconds,
            "inference_timeout_seconds": self.inference_timeout_seconds,
            "worker_start_count": self._start_count,
            "worker_restart_count": self._restart_count,
            "worker_request_count": self._request_count,
            "worker_attempt_count": self._attempt_count,
            "worker_failure_count": self._failure_count,
            "worker_total_transport_seconds": round(self._total_transport_seconds, 6),
            "startup_runtime": dict(self._startup_runtime),
            "last_response_runtime": dict(self._last_runtime),
            "stderr_tail": self.stderr_tail,
            "last_error": dict(self._last_error) if self._last_error else None,
        }

    @property
    def stderr_tail(self) -> str:
        return "".join(self._stderr_lines)[-4000:]

    def start(self) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return
            self._start_locked()

    def request(self, payload: dict[str, object]) -> dict[str, Any]:
        request_id = payload.get("request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError(f"{self.name} request requires a non-empty request_id.")
        with self._lock:
            for attempt in range(2):
                started = time.perf_counter()
                try:
                    if self._process is None or self._process.poll() is not None:
                        self._start_locked()
                    assert self._process is not None and self._process.stdin is not None
                    self._attempt_count += 1
                    self._process.stdin.write(
                        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(UTF8_ENCODING) + b"\n"
                    )
                    self._process.stdin.flush()
                    response = self._next_locked(self.inference_timeout_seconds)
                    if response is None:
                        raise PersistentWorkerTransportError(
                            "WORKER_INFERENCE_TIMEOUT",
                            f"{self.name} worker did not return a response within {self.inference_timeout_seconds} seconds.",
                            stderr_tail=self.stderr_tail,
                        )
                    response_request_id = response.get("request_id")
                    if not isinstance(response_request_id, str) or response_request_id != request_id:
                        raise PersistentWorkerTransportError(
                            "WORKER_REQUEST_ID_MISMATCH",
                            f"{self.name} worker response was not bound to request_id {request_id!r}.",
                            stderr_tail=self.stderr_tail,
                        )
                    elapsed = time.perf_counter() - started
                    self._request_count += 1
                    runtime = response.get("runtime") if isinstance(response.get("runtime"), dict) else {}
                    self._last_runtime = dict(runtime)
                    enriched = dict(response)
                    enriched["runtime"] = {
                        **runtime,
                        "transport_seconds": round(elapsed, 6),
                        "worker_start_count": self._start_count,
                        "worker_restart_count": self._restart_count,
                        "worker_request_count": self._request_count,
                        "command_fingerprint": self.command_fingerprint,
                        "model_fingerprint": self.model_fingerprint,
                    }
                    return enriched
                except PersistentWorkerTransportError as exc:
                    self._failure_count += 1
                    self._last_error = {"code": exc.code, "message": str(exc), "stderr_tail": exc.stderr_tail[-1000:]}
                    if attempt == 0 and self._restart_count < 1:
                        self._restart_count += 1
                        self._stop_locked()
                        continue
                    raise
                except (BrokenPipeError, OSError, UnicodeError) as exc:
                    self._failure_count += 1
                    wrapped = PersistentWorkerTransportError(
                        "WORKER_TRANSPORT_FAILED",
                        f"{self.name} worker transport failed: {type(exc).__name__}: {exc}",
                        stderr_tail=self.stderr_tail,
                    )
                    self._last_error = {"code": wrapped.code, "message": str(wrapped), "stderr_tail": wrapped.stderr_tail[-1000:]}
                    if attempt == 0 and self._restart_count < 1:
                        self._restart_count += 1
                        self._stop_locked()
                        continue
                    raise wrapped from exc
                finally:
                    self._total_transport_seconds += time.perf_counter() - started
        raise PersistentWorkerTransportError("WORKER_UNAVAILABLE", f"{self.name} worker produced no response.", stderr_tail=self.stderr_tail)

    def close(self) -> None:
        with self._lock:
            self._stop_locked()

    def _start_locked(self) -> None:
        self._stop_locked()
        stdout_lines: queue.Queue[bytes | None] = queue.Queue()
        self._stdout_lines = stdout_lines
        try:
            process = subprocess.Popen(
                list(self.command),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
                env=utf8_subprocess_env(),
            )
        except OSError as exc:
            raise PersistentWorkerTransportError(
                "WORKER_START_FAILED", f"{self.name} worker could not start: {exc}", stderr_tail=self.stderr_tail
            ) from exc
        self._process = process
        self._start_count += 1
        assert process.stdout is not None and process.stderr is not None

        def collect_stdout() -> None:
            try:
                for line in process.stdout:
                    stdout_lines.put(line)
            finally:
                stdout_lines.put(None)

        def collect_stderr() -> None:
            for line in process.stderr:
                self._stderr_lines.append(line.decode(UTF8_ENCODING, errors="replace"))

        self._stdout_reader = threading.Thread(target=collect_stdout, name=f"{self.name}-stdout", daemon=True)
        self._stderr_reader = threading.Thread(target=collect_stderr, name=f"{self.name}-stderr", daemon=True)
        self._stdout_reader.start()
        self._stderr_reader.start()
        ready = self._next_locked(self.startup_timeout_seconds)
        if ready is None:
            self._stop_locked()
            raise PersistentWorkerTransportError(
                "WORKER_STARTUP_TIMEOUT",
                f"{self.name} worker did not become ready within {self.startup_timeout_seconds} seconds.",
                stderr_tail=self.stderr_tail,
            )
        if (
            ready.get("status") != "READY"
            or ready.get("protocol_version") != PERSISTENT_JSONL_PROTOCOL_VERSION
            or not isinstance(ready.get("runtime"), dict)
        ):
            self._stop_locked()
            raise PersistentWorkerTransportError(
                "WORKER_READY_INVALID",
                f"{self.name} worker returned an invalid READY record: {str(ready)[:500]}",
                stderr_tail=self.stderr_tail,
            )
        if ready.get("model_fingerprint") != self.model_fingerprint:
            self._stop_locked()
            raise PersistentWorkerTransportError(
                "WORKER_MODEL_FINGERPRINT_MISMATCH",
                f"{self.name} READY record does not match the declared model paths.",
                stderr_tail=self.stderr_tail,
            )
        self._startup_runtime = ready.get("runtime") if isinstance(ready.get("runtime"), dict) else {}

    def _next_locked(self, timeout_seconds: int) -> dict[str, Any] | None:
        try:
            line = self._stdout_lines.get(timeout=timeout_seconds)
        except queue.Empty:
            return None
        if line is None:
            process = self._process
            returncode = process.poll() if process is not None else None
            raise PersistentWorkerTransportError(
                "WORKER_EXITED",
                f"{self.name} worker closed stdout before returning a complete record (returncode={returncode!r}).",
                stderr_tail=self.stderr_tail,
            )
        try:
            decoded = line.decode(UTF8_ENCODING, errors="strict")
        except UnicodeDecodeError as exc:
            raise PersistentWorkerTransportError(
                "WORKER_INVALID_UTF8",
                f"{self.name} worker emitted non-UTF-8 stdout bytes.",
                stderr_tail=self.stderr_tail,
            ) from exc
        try:
            value = json.loads(decoded)
        except json.JSONDecodeError as exc:
            raise PersistentWorkerTransportError(
                "WORKER_INVALID_JSON", f"{self.name} worker emitted invalid JSON: {decoded[:500]}", stderr_tail=self.stderr_tail
            ) from exc
        if not isinstance(value, dict):
            raise PersistentWorkerTransportError(
                "WORKER_INVALID_JSON", f"{self.name} worker emitted a non-object JSON value.", stderr_tail=self.stderr_tail
            )
        return value

    def _stop_locked(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.terminate()
                process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                    process.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass

    def __enter__(self) -> "PersistentJsonlWorker":
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - best effort interpreter cleanup
        try:
            self.close()
        except Exception:
            pass
