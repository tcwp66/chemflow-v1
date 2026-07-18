"""Bounded OCR adapter for visual symbol observations.

The OCR process returns words and bboxes only.  It is deliberately incapable
of emitting a molecule, SMILES, definition, or geometry classification.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Protocol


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
