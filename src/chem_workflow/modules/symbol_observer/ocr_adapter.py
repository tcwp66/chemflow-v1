"""Bounded OCR adapter for visual symbol observations.

The OCR process returns words and bboxes only.  It is deliberately incapable
of emitting a molecule, SMILES, definition, or geometry classification.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
from dataclasses import dataclass
from typing import Any, Protocol

from chem_workflow.subprocess_utils import utf8_subprocess_env


@dataclass(frozen=True)
class SymbolOcrResult:
    status: str
    backend: dict[str, object]
    words: list[dict[str, object]]
    issues: list[dict[str, object]]


class SymbolOcrProvider(Protocol):
    def detect(self, request: dict[str, object]) -> SymbolOcrResult: ...


class DisabledSymbolOcrAdapter:
    def detect(self, request: dict[str, object]) -> SymbolOcrResult:
        del request
        return SymbolOcrResult(
            status="NOT_CONFIGURED",
            backend={"name": "OCR", "status": "NOT_CONFIGURED"},
            words=[],
            issues=[
                {
                    "code": "SYMBOL_OCR_NOT_CONFIGURED",
                    "message": "No local OCR adapter was configured; no text or symbol candidate was fabricated.",
                    "severity": "WARNING",
                    "details": {},
                }
            ],
        )


class JsonCommandSymbolOcrAdapter:
    """Call a pinned JSON stdin/stdout local OCR worker once per crop."""

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("OCR command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds

    def detect(self, request: dict[str, object]) -> SymbolOcrResult:
        try:
            completed = subprocess.run(
                list(self.command),
                input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                timeout=self.timeout_seconds,
                env=utf8_subprocess_env(),
            )
        except subprocess.TimeoutExpired:
            return self._failure("OCR_TIMEOUT", "SYMBOL_OCR_TIMEOUT", "OCR worker timed out.")
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or b"OCR worker failed.").decode("utf-8", errors="replace").strip()[:500]
            return self._failure("OCR_FAILED", "SYMBOL_OCR_RUNNER_FAILED", message, {"returncode": completed.returncode})
        try:
            payload = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if not isinstance(payload, dict):
            return self._failure("INVALID_OUTPUT", "SYMBOL_OCR_INVALID_OUTPUT", "OCR worker did not return a JSON object.")
        status = str(payload.get("status") or "CANDIDATES_AVAILABLE")
        if status not in {"CANDIDATES_AVAILABLE", "NO_TEXT"}:
            return self._failure(status, "SYMBOL_OCR_NO_RESULT", "OCR worker returned an explicit non-success status.", {"runtime": payload.get("runtime")})
        raw_words = payload.get("words", [])
        words = [dict(item) for item in raw_words if isinstance(item, dict)] if isinstance(raw_words, list) else []
        if status == "CANDIDATES_AVAILABLE" and not words:
            return self._failure("INVALID_OUTPUT", "SYMBOL_OCR_EMPTY_SUCCESS", "OCR worker reported candidates but returned no words.")
        return SymbolOcrResult(
            status=status,
            backend={"name": str(payload.get("engine") or "OCR"), "status": status, "command": list(self.command), "runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}},
            words=words,
            issues=[],
        )

    def _failure(self, status: str, code: str, message: str, details: dict[str, object] | None = None) -> SymbolOcrResult:
        return SymbolOcrResult(
            status=status,
            backend={"name": "OCR", "status": status, "command": list(self.command)},
            words=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": details or {}}],
        )


class PersistentJsonlSymbolOcrAdapter:
    """Share one strict UTF-8 JSONL OCR worker across symbol observations.

    Symbol observation uses already-bounded context crops.  Reloading EasyOCR
    for every crop is not an independent evidence source and needlessly makes
    a full-paper run impractical.  This adapter only changes transport: the
    worker still returns text boxes and confidence, while geometry and symbol
    binding stay in the public SymbolVisualObserver module.
    """

    def __init__(self, command: tuple[str, ...], timeout_seconds: int = 60) -> None:
        if not command:
            raise ValueError("OCR command must not be empty.")
        self.command = command
        self.timeout_seconds = timeout_seconds
        self._process: subprocess.Popen[bytes] | None = None
        self._output: queue.Queue[bytes | None] | None = None

    def _failure(self, status: str, code: str, message: str, details: dict[str, object] | None = None) -> SymbolOcrResult:
        return SymbolOcrResult(
            status=status,
            backend={"name": "OCR", "status": status, "command": list(self.command), "worker_mode": "JSONL_PERSISTENT"},
            words=[],
            issues=[{"code": code, "message": message, "severity": "WARNING", "details": details or {}}],
        )

    def _parse(self, payload: object) -> SymbolOcrResult:
        if not isinstance(payload, dict):
            return self._failure("INVALID_OUTPUT", "SYMBOL_OCR_INVALID_OUTPUT", "Persistent OCR worker did not return a JSON object.")
        status = str(payload.get("status") or "INVALID_OUTPUT")
        if status not in {"CANDIDATES_AVAILABLE", "NO_TEXT"}:
            return self._failure(status, "SYMBOL_OCR_NO_RESULT", "Persistent OCR worker returned an explicit non-success status.", {"runtime": payload.get("runtime")})
        raw_words = payload.get("words", [])
        words = [dict(item) for item in raw_words if isinstance(item, dict)] if isinstance(raw_words, list) else []
        if status == "CANDIDATES_AVAILABLE" and not words:
            return self._failure("INVALID_OUTPUT", "SYMBOL_OCR_EMPTY_SUCCESS", "Persistent OCR worker reported candidates but returned no words.")
        return SymbolOcrResult(
            status=status,
            backend={"name": str(payload.get("engine") or "OCR"), "status": status, "command": list(self.command), "worker_mode": "JSONL_PERSISTENT", "runtime": payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}},
            words=words,
            issues=[],
        )

    def _start(self) -> tuple[subprocess.Popen[bytes], queue.Queue[bytes | None]]:
        if self._process is not None and self._process.poll() is None and self._output is not None:
            return self._process, self._output
        command = list(self.command)
        if "--serve" not in command:
            command.append("--serve")
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            )
        except OSError as exc:
            raise RuntimeError(f"Unable to start persistent symbol OCR worker: {exc}") from exc
        assert process.stdin is not None and process.stdout is not None
        output: queue.Queue[bytes | None] = queue.Queue()

        def collect() -> None:
            try:
                for line in iter(process.stdout.readline, b""):
                    output.put(line)
            finally:
                output.put(None)

        threading.Thread(target=collect, name="symbol-ocr-jsonl-reader", daemon=True).start()
        self._process, self._output = process, output
        return process, output

    def detect(self, request: dict[str, object]) -> SymbolOcrResult:
        request_id = request.get("request_id")
        if not isinstance(request_id, str) or not request_id:
            return self._failure("INVALID_REQUEST", "SYMBOL_OCR_REQUEST_ID_REQUIRED", "Persistent OCR requires a request_id for response correlation.")
        try:
            process, output = self._start()
            assert process.stdin is not None
            process.stdin.write(json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n")
            process.stdin.flush()
            raw = output.get(timeout=self.timeout_seconds)
            payload = json.loads(raw.decode("utf-8", errors="strict")) if raw is not None else None
        except queue.Empty:
            return self._failure("OCR_TIMEOUT", "SYMBOL_OCR_TIMEOUT", "Persistent symbol OCR worker timed out.")
        except (OSError, UnicodeError, json.JSONDecodeError, RuntimeError) as exc:
            return self._failure("OCR_FAILED", "SYMBOL_OCR_RUNNER_FAILED", f"Persistent symbol OCR communication failed: {type(exc).__name__}: {exc}")
        if not isinstance(payload, dict) or payload.get("request_id") != request_id:
            return self._failure("INVALID_OUTPUT", "SYMBOL_OCR_REQUEST_ID_MISMATCH", "Persistent OCR worker response ID did not match the request.")
        return self._parse(payload)

    def close(self) -> None:
        process, self._process = self._process, None
        self._output = None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.write(b'{"command":"shutdown"}\n')
                process.stdin.flush()
        except OSError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()
