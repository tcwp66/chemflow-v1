"""Strict local preflight and reproducible environment manifest generation."""

from __future__ import annotations

import ctypes
import hashlib
import importlib.metadata
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from chem_workflow.io import atomic_write_json, sha256_file
from chem_workflow.modules.entity_registry import EntityRegistry


PREFLIGHT_VERSION = "release-preflight-1.0.0"
MODULE_VERSIONS = {
    "document_parser": "mineru-layout-normalizer-1.0.1",
    "semantic_parser": "openchemie-text-adapter-1.1.0",
    "symbol_definition_resolver": "symbol-definition-resolver-1.0.0",
    "topology_parser": "openchemie-topology-adapter-1.0.0",
    "multimodal_mapper": "reaction-multimodal-mapper-1.0.0",
    "structure_segmenter": "decimer-image-segmentation-adapter-1.0.0",
    "crop_qc": "crop-quality-gate-1.0.0",
    "ocsr": "dual-ocsr-candidate-adapter-1.0.2",
    "structure_resolver": "candidate-arbitration-1.0.0",
    "validator": "rdkit-validation-1.0.0",
    "visual_structure_reviewer": "visual-review-v1-blinded",
    "reaction_graph": "reaction-graph-builder-1.0.0",
    "aho_csv_exporter": "aho-csv-exporter-1.0.0",
}


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle) or {}
    if not isinstance(value, dict):
        raise ValueError(f"Expected YAML object: {path}")
    return value


def _sha256_tree(path: Path) -> str:
    """Hash a checkpoint directory deterministically without ignoring its files."""
    if path.is_file():
        return sha256_file(path)
    digest = hashlib.sha256()
    for child in sorted((item for item in path.rglob("*") if item.is_file()), key=lambda item: item.relative_to(path).as_posix()):
        digest.update(child.relative_to(path).as_posix().encode("utf-8"))
        digest.update(sha256_file(child).encode("ascii"))
    return digest.hexdigest()


def _package_version(package: str) -> str | None:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def _memory_gb() -> float | None:
    if os.name != "nt":
        return None
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return round(status.ullAvailPhys / 1024**3, 2)


def _gpu_information() -> dict[str, Any]:
    try:
        completed = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader"], capture_output=True, text=True, timeout=10, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {"available": False, "devices": []}
    devices = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    return {"available": completed.returncode == 0 and bool(devices), "devices": devices, "error": completed.stderr.strip() or None}


def _git_commit(root: Path) -> str | None:
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=10, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


class ReleasePreflight:
    """Fail closed: no unavailable runtime can be replaced by a mock or fallback."""

    def __init__(self, config_path: Path, input_path: Path, output_root: Path) -> None:
        self.config_path = config_path.resolve()
        self.input_path = input_path.resolve()
        self.output_root = output_root.resolve()
        self.root = Path(__file__).resolve().parents[4]

    def run(self) -> tuple[dict[str, Any], dict[str, Any]]:
        if not self.config_path.is_file():
            raise FileNotFoundError(f"Release gate config does not exist: {self.config_path}")
        config = _load_yaml(self.config_path).get("release_gate")
        if not isinstance(config, dict):
            raise ValueError("release_gate YAML section is required")
        checks: list[dict[str, Any]] = []
        add = lambda name, passed, *, required=True, detail=None: checks.append({"name": name, "passed": bool(passed), "required": required, "detail": detail})
        add("CONFIG_EXISTS", True, detail=str(self.config_path))
        add("INPUT_EXISTS", self.input_path.exists(), detail=str(self.input_path))
        input_is_pdf = self.input_path.is_file() and self.input_path.suffix.casefold() == ".pdf"
        if config.get("require_pdf_input", True):
            add("INPUT_IS_PDF", input_is_pdf, detail=str(self.input_path))
        fixture_input = "fixture" in self.input_path.as_posix().casefold() or "mock" in self.input_path.as_posix().casefold()
        if config.get("reject_fixture_input_for_real_test", True):
            add("INPUT_IS_NOT_FIXTURE", not fixture_input, detail="fixture/mock inputs are invalid for formal real-test preflight")
        self._check_runtimes(config, checks)
        models = self._check_models(config, checks)
        self._check_files(config, checks)
        self._check_controlled_resources(config, checks)
        self._check_entity_registry(config, checks)
        self._check_resources(config, checks)
        self._check_output(checks)
        reviewer = config.get("reviewer", {}) if isinstance(config.get("reviewer"), dict) else {}
        add("CODEX_MULTIMODAL_REVIEWER_CONFIGURED", reviewer.get("configured") is True, required=reviewer.get("required") is True, detail=reviewer.get("kind"))
        failures = [item["name"] for item in checks if item["required"] and not item["passed"]]
        manifest = self._manifest(config, models, checks)
        report = {"preflight_version": PREFLIGHT_VERSION, "config_path": str(self.config_path), "input_path": str(self.input_path), "preflight_pass": not failures, "status": "PREFLIGHT_PASS" if not failures else "PREFLIGHT_FAILED", "checks": checks, "blocking_issues": failures, "created_at": datetime.now(UTC).isoformat()}
        return report, manifest

    def _check_runtimes(self, config: dict[str, Any], checks: list[dict[str, Any]]) -> None:
        for runtime in config.get("runtimes", []):
            if not isinstance(runtime, dict):
                continue
            identifier = str(runtime.get("id") or "unknown")
            interpreter = Path(str(runtime.get("python") or ""))
            checks.append({"name": f"RUNTIME_{identifier}_PYTHON", "passed": interpreter.is_file(), "required": True, "detail": str(interpreter)})
            executable = runtime.get("executable")
            if executable:
                checks.append({"name": f"RUNTIME_{identifier}_EXECUTABLE", "passed": Path(str(executable)).is_file(), "required": True, "detail": str(executable)})
            if not interpreter.is_file():
                continue
            probe = "import importlib.util,json,sys; print(json.dumps({'python':sys.version.split()[0],'modules':{name.replace('-','_'):importlib.util.find_spec(name.replace('-','_')) is not None for name in sys.argv[1:]}},sort_keys=True))"
            try:
                completed = subprocess.run([str(interpreter), "-c", probe, *[str(item) for item in runtime.get("packages", [])]], capture_output=True, text=True, timeout=30, check=False)
                payload = json.loads(completed.stdout) if completed.returncode == 0 else {}
                modules = payload.get("modules", {}) if isinstance(payload, dict) else {}
            except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
                modules = {}
            for package in runtime.get("packages", []):
                normalized = str(package).replace("-", "_")
                checks.append({"name": f"RUNTIME_{identifier}_PACKAGE_{normalized}", "passed": modules.get(normalized) is True, "required": True, "detail": str(interpreter)})

    def _check_models(self, config: dict[str, Any], checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        models: list[dict[str, Any]] = []
        for model in config.get("models", []):
            if not isinstance(model, dict):
                continue
            path = Path(str(model.get("path") or ""))
            required = model.get("required") is True
            exists = path.exists() and (path.is_file() or any(path.iterdir()))
            checks.append({"name": f"MODEL_{model.get('id', 'unknown')}_READABLE", "passed": exists and os.access(path, os.R_OK), "required": required, "detail": str(path)})
            digest = _sha256_tree(path) if exists else None
            models.append({"id": model.get("id"), "name": model.get("name"), "checkpoint_path": str(path), "checkpoint_sha256": digest, "exists": exists})
        return models

    def _check_files(self, config: dict[str, Any], checks: list[dict[str, Any]]) -> None:
        for relative in config.get("required_files", []):
            path = self.root / str(relative)
            checks.append({"name": f"REQUIRED_FILE_{Path(str(relative)).name}", "passed": path.is_file() and os.access(path, os.R_OK), "required": True, "detail": str(path)})

    def _check_controlled_resources(self, config: dict[str, Any], checks: list[dict[str, Any]]) -> None:
        for resource in config.get("controlled_resources", []):
            if not isinstance(resource, dict):
                continue
            path = self.root / str(resource.get("path") or "")
            required_keys = [str(key) for key in resource.get("required_keys", [])]
            try:
                content = _load_yaml(path)
                passed = all(key in content for key in required_keys)
            except (OSError, ValueError, yaml.YAMLError):
                passed = False
            checks.append({"name": f"CONTROLLED_RESOURCE_{path.name}", "passed": passed, "required": True, "detail": {"path": str(path), "required_keys": required_keys}})

    def _check_entity_registry(self, config: dict[str, Any], checks: list[dict[str, Any]]) -> None:
        relative = config.get("entity_registry_config")
        if not isinstance(relative, str):
            return
        config_path = self.root / relative
        try:
            registry_config = _load_yaml(config_path).get("entity_registry")
            if not isinstance(registry_config, dict):
                raise ValueError("entity_registry section is missing")
            entities = [self.root / str(registry_config[key]) for key in ("ligand_registry", "catalyst_registry")]
            bindings = self.root / str(registry_config["doi_bindings"])
            result = EntityRegistry(entities, bindings).validate()
            passed = result.valid
            detail = {"entities": result.entity_count, "bindings": result.binding_count, "errors": result.errors, "warnings": result.warnings}
        except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
            passed = False
            detail = f"{type(exc).__name__}: {exc}"
        checks.append({"name": "ENTITY_REGISTRY_VALID", "passed": passed, "required": True, "detail": detail})

    def _check_resources(self, config: dict[str, Any], checks: list[dict[str, Any]]) -> None:
        disk = shutil.disk_usage(self.output_root if self.output_root.exists() else self.root).free / 1024**3
        memory = _memory_gb()
        checks.append({"name": "FREE_DISK_SPACE", "passed": disk >= float(config.get("minimum_free_disk_gb", 1)), "required": True, "detail": {"free_gb": round(disk, 2)}})
        checks.append({"name": "AVAILABLE_MEMORY", "passed": memory is None or memory >= float(config.get("minimum_memory_gb", 1)), "required": True, "detail": {"available_gb": memory}})

    def _check_output(self, checks: list[dict[str, Any]]) -> None:
        try:
            self.output_root.mkdir(parents=True, exist_ok=True)
            probe = self.output_root / ".preflight-write-probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            passed = True
        except OSError:
            passed = False
        checks.append({"name": "OUTPUT_DIRECTORY_WRITABLE", "passed": passed, "required": True, "detail": str(self.output_root)})

    def _manifest(self, config: dict[str, Any], models: list[dict[str, Any]], checks: list[dict[str, Any]]) -> dict[str, Any]:
        runtime_versions = {"current": sys.version, "configured": []}
        for item in config.get("runtimes", []):
            if isinstance(item, dict):
                runtime_versions["configured"].append({"id": item.get("id"), "python": item.get("python")})
        packages = {name: _package_version(name) for name in ("jsonschema", "PyYAML", "numpy", "Pillow")}
        return {"manifest_version": "1.0.0", "git_commit": _git_commit(self.root), "python_versions": runtime_versions, "package_versions": packages, "module_versions": MODULE_VERSIONS, "model_names": [item["name"] for item in models], "checkpoint_paths": {str(item["id"]): item["checkpoint_path"] for item in models}, "checkpoint_sha256": {str(item["id"]): item["checkpoint_sha256"] for item in models}, "config_path": str(self.config_path), "config_sha256": sha256_file(self.config_path), "operating_system": {"platform": platform.platform(), "machine": platform.machine(), "processor": platform.processor()}, "gpu_information": _gpu_information(), "preflight_checks": checks, "created_at": datetime.now(UTC).isoformat()}

    def write(self, destination: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        report, manifest = self.run()
        destination.mkdir(parents=True, exist_ok=True)
        atomic_write_json(destination / "preflight_report.json", report)
        atomic_write_json(destination / "environment_manifest.json", manifest)
        return report, manifest
