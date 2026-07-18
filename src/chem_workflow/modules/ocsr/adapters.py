"""Independent, candidate-only OCSR model adapters.

The adapters deliberately know nothing about reaction roles, labels, or later
SMILES validation.  They submit exactly one prepared structure crop and return
the model's raw string (or an explicit failure) with bounded diagnostics.
"""

from __future__ import annotations

import base64
import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from chem_workflow.io import sha256_file, sha256_value


@dataclass(frozen=True)
class OcsrModelResult:
    status: str
    raw_smiles: str | None
    confidence: float | None
    runtime_seconds: float
    error_code: str | None
    error_message: str | None
    model_version: str | None


class OcsrAdapter(Protocol):
    model_name: str

    def run(self, image_path: Path, preprocess_variant: str, context: dict[str, object]) -> OcsrModelResult: ...

    def provenance_config(self) -> dict[str, object]: ...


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


class DecimerImageTransformerAdapter(_BaseOcsrAdapter):
    """Adapter for the DECIMER Image Transformer, never the segmentation model."""

    model_name = "DECIMER_IMAGE_TRANSFORMER"


class DisabledOcsrAdapter(_BaseOcsrAdapter):
    """Testable explicit failure adapter used when a model is intentionally absent."""

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        super().__init__()


def _checkpoint_hash(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    return sha256_file(path)


def adapter_fingerprint(adapter: OcsrAdapter) -> str:
    """Stable invalidation key excluding run-local temporary paths."""

    return sha256_value(adapter.provenance_config())
