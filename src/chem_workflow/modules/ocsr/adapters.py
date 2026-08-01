"""Independent, candidate-only OCSR model adapters.

The adapters deliberately know nothing about reaction roles, labels, or later
SMILES validation.  They submit exactly one prepared structure crop and return
the model's raw string (or an explicit failure) with bounded diagnostics.
"""

from __future__ import annotations

import base64
import hashlib
import json
import queue
import subprocess
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from chem_workflow.io import sha256_file, sha256_value
from chem_workflow.subprocess_utils import UTF8_ENCODING, utf8_subprocess_env


@dataclass(frozen=True)
class OcsrModelResult:
    status: str
    raw_smiles: str | None
    confidence: float | None
    runtime_seconds: float
    error_code: str | None
    error_message: str | None
    model_version: str | None
    runtime_metadata: dict[str, object] | None = None


class OcsrAdapter(Protocol):
    model_name: str

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult: ...

    def provenance_config(self) -> dict[str, object]: ...


class DecimerTransformerBackend:
    """One-model-per-run DECIMER Image Transformer service client.

    The backend starts a local HTTP worker only when an explicit command is
    configured.  It never falls back to the segmentation model, and it never
    performs model downloads.  The worker owns TensorFlow/DECIMER state, so
    all requested crops share one model load.
    """

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        command: tuple[str, ...] = (),
        port: int = 18102,
        timeout_seconds: int = 180,
        startup_timeout_seconds: int = 360,
        device: str = "cpu",
        checkpoint_path: Path | None = None,
        handdrawn_checkpoint_path: Path | None = None,
    ) -> None:
        if endpoint and command:
            raise ValueError("Configure either a DECIMER backend endpoint or command, not both.")
        self.endpoint = endpoint.rstrip("/") if endpoint else None
        self.command = tuple(command)
        self.port = port
        self.timeout_seconds = timeout_seconds
        self.startup_timeout_seconds = startup_timeout_seconds
        self.device = device
        self.checkpoint_path = checkpoint_path.resolve() if checkpoint_path else None
        self.checkpoint_hash = _checkpoint_hash(self.checkpoint_path)
        self.handdrawn_checkpoint_path = handdrawn_checkpoint_path.resolve() if handdrawn_checkpoint_path else None
        self.handdrawn_checkpoint_hash = _checkpoint_hash(self.handdrawn_checkpoint_path)
        self.model_weight_hash = sha256_value(
            {
                "standard": self.checkpoint_hash,
                "handdrawn": self.handdrawn_checkpoint_hash,
            }
        ) if self.checkpoint_hash and self.handdrawn_checkpoint_hash else self.checkpoint_hash
        self._process: subprocess.Popen[bytes] | None = None
        self._started = False
        self._lock = threading.Lock()
        self.model_load_count = 0

    def provenance_config(self) -> dict[str, object]:
        return {
            "name": "DECIMER_IMAGE_TRANSFORMER_BACKEND",
            "endpoint": self.endpoint or f"http://127.0.0.1:{self.port}",
            "command": list(self.command),
            "device": self.device,
            "startup_timeout_seconds": self.startup_timeout_seconds,
            "checkpoint_path": str(self.checkpoint_path) if self.checkpoint_path else None,
            "checkpoint_hash": self.model_weight_hash,
            "standard_checkpoint_hash": self.checkpoint_hash,
            "handdrawn_checkpoint_path": str(self.handdrawn_checkpoint_path) if self.handdrawn_checkpoint_path else None,
            "handdrawn_checkpoint_hash": self.handdrawn_checkpoint_hash,
            "model_load_count": self.model_load_count,
        }

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            if self.endpoint is None and not self.command:
                raise RuntimeError("DECIMER transformer backend is not configured.")
            if self.command:
                if not self._port_available(self.port):
                    raise RuntimeError(f"DECIMER transformer backend port {self.port} is already in use.")
                command = [*self.command, "--host", "127.0.0.1", "--port", str(self.port), "--device", self.device]
                if self.checkpoint_path is not None:
                    command.extend(["--model-root", str(self.checkpoint_path)])
                if self.handdrawn_checkpoint_path is not None:
                    command.extend(["--handdrawn-model-root", str(self.handdrawn_checkpoint_path)])
                self._process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=utf8_subprocess_env())
                self.endpoint = f"http://127.0.0.1:{self.port}"
            assert self.endpoint is not None
            # TensorFlow must materialise both immutable SavedModels before
            # the health endpoint exists.  Give startup the declared bounded
            # timeout rather than silently treating a legitimate cold load as
            # an unavailable executor.
            deadline = time.monotonic() + self.startup_timeout_seconds
            while time.monotonic() < deadline:
                try:
                    with urlopen(f"{self.endpoint}/health", timeout=2) as response:
                        payload = json.loads(response.read().decode("utf-8"))
                    if isinstance(payload, dict) and payload.get("status") == "AVAILABLE":
                        self._started = True
                        self.model_load_count = max(1, int(payload.get("model_load_count", 1)))
                        return
                except Exception:
                    if self._process is not None and self._process.poll() is not None:
                        stderr = self._process.stderr.read().decode("utf-8", errors="replace") if self._process.stderr else ""
                        raise RuntimeError(f"DECIMER transformer worker exited during startup: {stderr[:500]}")
                    time.sleep(0.25)
            raise TimeoutError("DECIMER transformer worker did not become healthy.")

    def close(self) -> None:
        with self._lock:
            if self._process is not None:
                self._process.terminate()
                try:
                    self._process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=3)
            self._process = None
            self._started = False

    def predict(self, image_path: Path, *, request_id: str) -> dict[str, Any]:
        self.start()
        assert self.endpoint is not None
        image_hash = sha256_file(image_path)
        body = {"request_id": request_id, "image": {"base64": base64.b64encode(image_path.read_bytes()).decode("ascii"), "sha256": image_hash}}
        request = Request(f"{self.endpoint}/predict", data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"DECIMER transformer HTTP {exc.code}: {detail}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("DECIMER transformer worker returned invalid JSON.")
        payload.setdefault("model_load_count", self.model_load_count)
        payload.setdefault("device", self.device)
        return payload

    def predict_batch(self, image_paths: list[Path], *, request_prefix: str) -> list[dict[str, Any]]:
        self.start()
        return [self.predict(path, request_id=f"{request_prefix}:{index:04d}") for index, path in enumerate(image_paths, 1)]

    @staticmethod
    def _port_available(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.2)
            return probe.connect_ex(("127.0.0.1", port)) != 0


class _BaseOcsrAdapter:
    """Shared transport and provenance plumbing; subclasses supply model identity."""

    model_name: str

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        command: tuple[str, ...] = (),
        timeout_seconds: int = 180,
        model_version: str | None = None,
        checkpoint_path: Path | None = None,
    ) -> None:
        if endpoint and command:
            raise ValueError("Configure either an OCSR endpoint or command, not both.")
        self.endpoint = endpoint.rstrip("/") if endpoint else None
        self.command = tuple(command)
        self.timeout_seconds = timeout_seconds
        self.model_version = model_version
        self.checkpoint_path = checkpoint_path.resolve() if checkpoint_path is not None else None
        self.checkpoint_hash = _checkpoint_hash(self.checkpoint_path)

    def provenance_config(self) -> dict[str, object]:
        return {
            "model_name": self.model_name,
            "model_version": self.model_version,
            "checkpoint_path": str(self.checkpoint_path) if self.checkpoint_path else None,
            "checkpoint_hash": self.checkpoint_hash,
            "endpoint": self.endpoint,
            "command": list(self.command),
            "timeout_seconds": self.timeout_seconds,
        }

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult:
        started = time.perf_counter()
        if not self.endpoint and not self.command:
            return self._failure(
                "FAILED",
                started,
                "MODEL_EXECUTOR_NOT_CONFIGURED",
                f"{self.model_name} has no configured endpoint or local command.",
            )
        try:
            image_hash = sha256_file(image_path)
            payload = {
                "request_id": str(context.get("request_id") or "ocsr-request"),
                "model_name": self.model_name,
                "preprocess_variant": preprocess_variant,
                "image_path": str(image_path.resolve()),
                "image_sha256": image_hash,
            }
            if self.endpoint:
                response = self._run_http(image_path, image_hash, payload)
            else:
                response = self._run_command(payload)
        except TimeoutError:
            return self._failure("TIMEOUT", started, "OCSR_TIMEOUT", f"{self.model_name} exceeded {self.timeout_seconds} seconds.")
        except Exception as exc:  # transport/model boundary; preserve a compact explicit failure
            return self._failure("FAILED", started, "MODEL_INFERENCE_FAILED", f"{type(exc).__name__}: {exc}")

        status = str(response.get("status") or "SUCCESS")
        if status not in {"SUCCESS", "CANDIDATES_AVAILABLE"}:
            return self._failure(
                "FAILED",
                started,
                str(response.get("error_code") or "MODEL_INFERENCE_FAILED"),
                str(response.get("error_message") or response.get("message") or "OCSR runner returned a non-success status.")[:500],
                response.get("model_version") if isinstance(response.get("model_version"), str) else None,
            )
        smiles = response.get("raw_smiles", response.get("smiles"))
        if not isinstance(smiles, str) or not smiles.strip():
            return self._failure("FAILED", started, "MODEL_EMPTY_OUTPUT", f"{self.model_name} reported success without a raw SMILES string.")
        confidence = response.get("model_confidence", response.get("confidence"))
        safe_confidence = float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and 0 <= float(confidence) <= 1 else None
        returned_version = response.get("model_version", response.get("engine_version"))
        return OcsrModelResult(
            status="SUCCESS",
            raw_smiles=smiles,
            confidence=safe_confidence,
            runtime_seconds=round(time.perf_counter() - started, 6),
            error_code=None,
            error_message=None,
            model_version=returned_version if isinstance(returned_version, str) else self.model_version,
        )

    def _run_http(self, image_path: Path, image_hash: str, payload: dict[str, object]) -> dict[str, Any]:
        body = {
            "request_id": payload["request_id"],
            "image": {
                "base64": base64.b64encode(image_path.read_bytes()).decode("ascii"),
                "sha256": image_hash,
            },
        }
        endpoint = self.endpoint if self.endpoint and self.endpoint.endswith("/predict") else f"{self.endpoint}/predict"
        request = Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read()
        except HTTPError as exc:
            raw = exc.read()
            try:
                diagnostic = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                diagnostic = {}
            raise RuntimeError(str(diagnostic.get("message") or diagnostic.get("error") or f"HTTP {exc.code}")) from exc
        except URLError as exc:
            raise RuntimeError(f"HTTP transport failed: {exc.reason}") from exc
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("OCSR endpoint returned invalid JSON.") from exc
        if not isinstance(value, dict):
            raise RuntimeError("OCSR endpoint did not return a JSON object.")
        return value

    def _run_command(self, payload: dict[str, object]) -> dict[str, Any]:
        # A subprocess can run under a Python environment with a different
        # Windows console code page.  Send image bytes as ASCII base64 as well
        # as the provenance path so non-ASCII workspace paths never become a
        # false IMAGE_PATH_NOT_FOUND failure across environments.
        request_payload = dict(payload)
        image_path = Path(str(payload["image_path"]))
        request_payload["image_base64"] = base64.b64encode(image_path.read_bytes()).decode("ascii")
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request_payload, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                text=False,
                check=False,
                timeout=self.timeout_seconds,
                env=utf8_subprocess_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError from exc
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"OCSR command failed.").decode("utf-8", errors="replace").strip()[:500]
            raise RuntimeError(f"runner exit {completed.returncode}: {message}")
        try:
            value = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("OCSR command returned invalid JSON.") from exc
        if not isinstance(value, dict):
            raise RuntimeError("OCSR command did not return a JSON object.")
        return value

    def _failure(
        self,
        status: str,
        started: float,
        code: str,
        message: str,
        model_version: str | None = None,
    ) -> OcsrModelResult:
        return OcsrModelResult(
            status=status,
            raw_smiles=None,
            confidence=None,
            runtime_seconds=round(time.perf_counter() - started, 6),
            error_code=code,
            error_message=message[:500],
            model_version=model_version or self.model_version,
        )


class MolScribeAdapter(_BaseOcsrAdapter):
    """Adapter for MolScribe only; no DECIMER fallback is permitted here."""

    model_name = "MolScribe"


class PersistentMolScribeWorkerAdapter:
    """A single UTF-8 JSONL MolScribe worker shared by a complete OCSR run.

    This is deliberately an OCSR transport adapter only: it cannot repair a
    model result, replay a cached result, or fall back to a mock.  A dead
    worker receives at most one fresh-process retry for the whole adapter.
    """

    model_name = "MolScribe"

    def __init__(
        self,
        *,
        command: tuple[str, ...],
        checkpoint_path: Path,
        inference_timeout_seconds: int = 180,
        startup_timeout_seconds: int = 180,
        model_version: str | None = None,
    ) -> None:
        if not command:
            raise ValueError("MolScribe worker command must not be empty.")
        if not checkpoint_path.is_file():
            raise ValueError(f"MolScribe checkpoint does not exist: {checkpoint_path}")
        if inference_timeout_seconds < 1 or startup_timeout_seconds < 1:
            raise ValueError("MolScribe worker timeouts must be positive.")
        self.command = tuple(command)
        self.checkpoint_path = checkpoint_path.resolve()
        self.checkpoint_hash = _checkpoint_hash(self.checkpoint_path)
        self.inference_timeout_seconds = inference_timeout_seconds
        self.startup_timeout_seconds = startup_timeout_seconds
        self.model_version = model_version
        self._process: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._restart_count = 0
        self._startup_runtime: dict[str, object] = {}
        self._request_count = 0

    def provenance_config(self) -> dict[str, object]:
        return {
            "model_name": self.model_name,
            "model_version": self.model_version,
            "checkpoint_path": str(self.checkpoint_path),
            "checkpoint_hash": self.checkpoint_hash,
            "command": list(self.command),
            "worker_mode": "JSONL_PERSISTENT",
            "startup_timeout_seconds": self.startup_timeout_seconds,
            "inference_timeout_seconds": self.inference_timeout_seconds,
            "worker_restart_count": self._restart_count,
            "worker_request_count": self._request_count,
            "runtime": dict(self._startup_runtime),
        }

    def start(self) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return
            self._start_locked()

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult:
        started = time.perf_counter()
        request_id = str(context.get("request_id") or "molscribe-request")
        try:
            image_hash = sha256_file(image_path)
            image_bytes = image_path.read_bytes()
        except OSError as exc:
            return self._failure(started, "MODEL_INFERENCE_FAILED", f"MolScribe input is unavailable: {exc}")
        request = {
            "request_id": request_id,
            "image_path": str(image_path.resolve()),
            "image_sha256": image_hash,
            "image_base64": base64.b64encode(image_bytes).decode("ascii"),
            "preprocess_variant": preprocess_variant,
        }
        with self._lock:
            for attempt in range(2):
                try:
                    if self._process is None or self._process.poll() is not None:
                        self._start_locked()
                    assert self._process is not None and self._process.stdin is not None
                    self._process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                    self._process.stdin.flush()
                    response = self._next_locked(self.inference_timeout_seconds)
                    if response is None:
                        raise TimeoutError("MolScribe JSONL worker did not return a response.")
                    if str(response.get("request_id") or "") != request_id:
                        raise RuntimeError("MOLSCRIBE_WORKER_REQUEST_ID_MISMATCH")
                    self._request_count += 1
                    return self._result_from_response(response, started)
                except (BrokenPipeError, OSError, UnicodeError, TimeoutError, RuntimeError) as exc:
                    if attempt == 0 and self._restart_locked():
                        continue
                    code = "MOLSCRIBE_WORKER_UNAVAILABLE"
                    if isinstance(exc, TimeoutError):
                        code = "MOLSCRIBE_WORKER_TIMEOUT"
                    return self._failure(started, code, f"MolScribe worker is unavailable after bounded restart: {type(exc).__name__}: {exc}")
                except Exception as exc:
                    return self._failure(started, "MOLSCRIBE_WORKER_UNAVAILABLE", f"MolScribe worker transport failed: {type(exc).__name__}: {exc}")
        return self._failure(started, "MOLSCRIBE_WORKER_UNAVAILABLE", "MolScribe worker did not produce a result.")

    def close(self) -> None:
        with self._lock:
            self._stop_locked()

    def _start_locked(self) -> None:
        self._stop_locked()
        command = list(self.command)
        if "--checkpoint" not in command:
            command.extend(["--checkpoint", str(self.checkpoint_path)])
        try:
            self._process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding=UTF8_ENCODING, errors="strict", bufsize=1, env=utf8_subprocess_env(),
            )
        except OSError as exc:
            raise RuntimeError(f"MOLSCRIBE_WORKER_START_FAILED: {exc}") from exc
        assert self._process.stdout is not None

        def collect() -> None:
            try:
                for line in self._process.stdout:
                    self._lines.put(line)
            finally:
                self._lines.put(None)

        self._reader = threading.Thread(target=collect, name="molscribe-jsonl-stdout", daemon=True)
        self._reader.start()
        ready = self._next_locked(self.startup_timeout_seconds)
        if ready is None or ready.get("status") != "READY":
            detail = ready if ready is not None else {"status": "NO_READY_RESPONSE"}
            self._stop_locked()
            raise RuntimeError(f"MOLSCRIBE_WORKER_START_FAILED: {detail}")
        self._startup_runtime = ready.get("runtime") if isinstance(ready.get("runtime"), dict) else {}

    def _restart_locked(self) -> bool:
        if self._restart_count >= 1:
            return False
        self._restart_count += 1
        try:
            self._start_locked()
            return True
        except Exception:
            return False

    def _stop_locked(self) -> None:
        process, self._process = self._process, None
        self._lines = queue.Queue()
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

    def _next_locked(self, timeout_seconds: int) -> dict[str, object] | None:
        try:
            line = self._lines.get(timeout=timeout_seconds)
        except queue.Empty:
            return None
        if line is None:
            return None
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            return {"status": "INVALID_OUTPUT", "raw": line[:500]}
        return value if isinstance(value, dict) else {"status": "INVALID_OUTPUT"}

    def _result_from_response(self, response: dict[str, object], started: float) -> OcsrModelResult:
        runtime = response.get("runtime") if isinstance(response.get("runtime"), dict) else {}
        status = str(response.get("status") or "INVALID_OUTPUT")
        if status not in {"SUCCESS", "CANDIDATES_AVAILABLE"}:
            return self._failure(started, str(response.get("error_code") or "MODEL_INFERENCE_FAILED"), str(response.get("error_message") or "MolScribe worker returned no candidate."), runtime=runtime)
        smiles = response.get("raw_smiles", response.get("smiles"))
        if not isinstance(smiles, str) or not smiles.strip():
            return self._failure(started, "MODEL_EMPTY_OUTPUT", "MolScribe worker returned success without a raw SMILES string.", runtime=runtime)
        confidence = response.get("model_confidence", response.get("confidence"))
        value = float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and 0 <= float(confidence) <= 1 else None
        return OcsrModelResult("SUCCESS", smiles.strip(), value, round(time.perf_counter() - started, 6), None, None, str(response.get("model_version") or self.model_version) if (response.get("model_version") or self.model_version) else None, runtime)

    def _failure(self, started: float, code: str, message: str, *, runtime: dict[str, object] | None = None) -> OcsrModelResult:
        return OcsrModelResult("TIMEOUT" if code == "MOLSCRIBE_WORKER_TIMEOUT" else "FAILED", None, None, round(time.perf_counter() - started, 6), code, message[:500], self.model_version, runtime or dict(self._startup_runtime))


class DecimerImageTransformerAdapter(_BaseOcsrAdapter):
    """Adapter for the DECIMER Image Transformer, never the segmentation model."""

    model_name = "DECIMER_IMAGE_TRANSFORMER"

    def __init__(self, *, backend: DecimerTransformerBackend | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.backend = backend
        self._startup_error: str | None = None

    def provenance_config(self) -> dict[str, object]:
        value = super().provenance_config()
        if self.backend is not None:
            value["backend"] = self.backend.provenance_config()
            value["checkpoint_path"] = value["checkpoint_path"] or self.backend.provenance_config().get("checkpoint_path")
            value["checkpoint_hash"] = value["checkpoint_hash"] or self.backend.provenance_config().get("checkpoint_hash")
        return value

    def start(self) -> None:
        if self.backend is not None:
            try:
                self.backend.start()
                self._startup_error = None
            except Exception as exc:
                self._startup_error = f"{type(exc).__name__}: {exc}"

    def close(self) -> None:
        if self.backend is not None:
            self.backend.close()

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult:
        if self.backend is None:
            return super().run(image_path, preprocess_variant, context)
        started = time.perf_counter()
        if self._startup_error is not None:
            return self._failure("FAILED", started, "MODEL_EXECUTOR_START_FAILED", self._startup_error)
        try:
            response = self.backend.predict(image_path, request_id=str(context.get("request_id") or "decimer-request"))
        except TimeoutError:
            return self._failure("TIMEOUT", started, "OCSR_TIMEOUT", "DECIMER_IMAGE_TRANSFORMER exceeded its configured timeout.")
        except Exception as exc:
            return self._failure("FAILED", started, "MODEL_INFERENCE_FAILED", f"{type(exc).__name__}: {exc}")
        status = str(response.get("status") or "SUCCESS")
        smiles = response.get("raw_smiles", response.get("smiles"))
        if status not in {"SUCCESS", "CANDIDATES_AVAILABLE"} or not isinstance(smiles, str) or not smiles.strip():
            return self._failure("FAILED", started, str(response.get("error_code") or "MODEL_INFERENCE_FAILED"), str(response.get("error_message") or response.get("message") or "DECIMER transformer returned no SMILES.")[:500], response.get("model_version") if isinstance(response.get("model_version"), str) else None)
        confidence = response.get("model_confidence", response.get("confidence"))
        return OcsrModelResult("SUCCESS", smiles.strip(), float(confidence) if isinstance(confidence, (int, float)) and 0 <= float(confidence) <= 1 else None, round(time.perf_counter() - started, 6), None, None, str(response.get("model_version") or response.get("engine_version") or self.model_version) if (response.get("model_version") or response.get("engine_version") or self.model_version) else None)


class DisabledOcsrAdapter(_BaseOcsrAdapter):
    """Testable explicit failure adapter used when a model is intentionally absent."""

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        super().__init__()


def _checkpoint_hash(path: Path | None) -> str | None:
    if path is None or not path.exists():
        return None
    if path.is_file():
        return sha256_file(path)
    if not path.is_dir():
        return None
    digest = hashlib.sha256()
    for item in sorted((candidate for candidate in path.rglob("*") if candidate.is_file()), key=lambda candidate: candidate.relative_to(path).as_posix()):
        digest.update(item.relative_to(path).as_posix().encode("utf-8"))
        with item.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def adapter_fingerprint(adapter: OcsrAdapter) -> str:
    """Stable invalidation key excluding run-local temporary paths."""

    return sha256_value(adapter.provenance_config())
