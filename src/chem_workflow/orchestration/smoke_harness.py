"""Stage-registry driven real-smoke planning and matrix reporting.

This module deliberately plans only public CLI stages.  It never adds release
flags, writes SMILES, or treats a missing CLI surface as a model failure.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.orchestration.dependency_graph import DEPENDENCIES, STAGE_ORDER


SMOKE_STAGE_PLANS: dict[str, tuple[str, ...]] = {
    "semantic-real-smoke": ("document_parser", "semantic_parser"),
    "scope-topology-real-smoke": ("document_parser", "semantic_parser", "topology_parser", "figure_labels", "scope_semantics", "scope_series_expander"),
    # Structural identity is deliberately independent of labels, roles and
    # topology.  Stereo/graph release remains in the later formal merge.
    "production-structure-real-smoke": ("structure_segmenter", "crop_qc", "ocsr", "structure_resolver", "validator", "visual_structure_reviewer", "structure_identity"),
    "single-reaction-real-smoke": ("reaction_graph", "exporter"),
}

CLI_SURFACES = {
    "document_parser": "document-layout", "semantic_parser": "chemical-semantics", "topology_parser": "reaction-topology",
    "figure_labels": "figure-labels", "scope_semantics": "scope-semantics", "scope_series_expander": "scope-expand",
    "structure_segmenter": "structure-segments", "crop_qc": "crop-qc", "ocsr": "ocsr-candidates", "structure_resolver": "structure-arbitrate",
    "validator": "rdkit-validate", "visual_structure_reviewer": "visual-structure-review", "structure_identity": "structure-identity", "stereo_evidence": "stereo-evidence",
    "reaction_graph": "reaction-graph", "exporter": "aho-export",
}

FIXTURE_MANIFEST_GENERATION_VERSION = "smoke-fixture-manifest-2.0.0"


def canonical_smoke_config_sha256(config_path: Path) -> str:
    """Hash parsed UTF-8 YAML rather than whitespace or key-order formatting."""

    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(loaded, dict):
        raise ValueError("Smoke configuration must decode to a mapping.")
    return sha256_value(loaded)


def _manifest_hash_without_self(manifest: dict[str, Any]) -> str:
    value = dict(manifest)
    value.pop("new_manifest_sha256", None)
    return sha256_value(value)


def validate_fixture_manifest(package_root: Path) -> dict[str, Any]:
    """Check a package against its actual canonical smoke configuration."""

    package_root = package_root.resolve()
    manifest_path = package_root / "manifest.json"
    config_path = package_root / "config" / "smoke_test.yaml"
    issues: list[dict[str, object]] = []
    manifest: dict[str, Any] = {}
    config: dict[str, Any] = {}
    if not config_path.is_file():
        issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Smoke configuration is missing.", "severity": "ERROR", "details": {"path": str(config_path)}})
        canonical_hash = None
    else:
        try:
            config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            if not isinstance(config, dict):
                raise ValueError("root is not a mapping")
            canonical_hash = sha256_value(config)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            canonical_hash = None
            issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Smoke configuration cannot be canonically decoded as UTF-8 YAML.", "severity": "ERROR", "details": {"error": str(exc)}})
    if not manifest_path.is_file():
        issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Package manifest is missing.", "severity": "ERROR", "details": {"path": str(manifest_path)}})
    else:
        try:
            manifest = load_json(manifest_path)
            if not isinstance(manifest, dict):
                raise ValueError("root is not a mapping")
        except (OSError, ValueError) as exc:
            issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Package manifest is not valid UTF-8 JSON.", "severity": "ERROR", "details": {"error": str(exc)}})
    if manifest:
        if manifest.get("config_sha256") != canonical_hash:
            issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "manifest.config_sha256 does not equal sha256(canonicalized_actual_smoke_config).", "severity": "ERROR", "details": {"expected": canonical_hash, "actual": manifest.get("config_sha256")}})
        if manifest.get("canonical_config_path") != "config/smoke_test.yaml":
            issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Manifest canonical_config_path is missing or does not identify the actual smoke config.", "severity": "ERROR", "details": {"actual": manifest.get("canonical_config_path")}})
        if manifest.get("manifest_generation_version") != FIXTURE_MANIFEST_GENERATION_VERSION:
            issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Manifest was not generated by the current deterministic manifest builder.", "severity": "ERROR", "details": {"actual": manifest.get("manifest_generation_version")}})
        if manifest.get("new_manifest_sha256") != _manifest_hash_without_self(manifest):
            issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Manifest self-hash does not match its canonical contents.", "severity": "ERROR", "details": {}})
        entry = next((item for item in manifest.get("files", []) if isinstance(item, dict) and item.get("path") == "config/smoke_test.yaml"), None)
        if not isinstance(entry, dict) or not config_path.is_file() or entry.get("sha256") != sha256_file(config_path):
            issues.append({"code": "FIXTURE_MANIFEST_STALE", "message": "Manifest file inventory does not match config/smoke_test.yaml bytes.", "severity": "ERROR", "details": {}})
    return {
        "package_root": str(package_root), "manifest_path": str(manifest_path), "canonical_config_path": str(config_path),
        "canonical_config_sha256": canonical_hash, "manifest_config_sha256": manifest.get("config_sha256") if manifest else None,
        "validation_status": "PASS" if not issues else "FIXTURE_MANIFEST_STALE" if any(item["code"] == "FIXTURE_MANIFEST_STALE" for item in issues) else "HARNESS_INTERFACE_MISMATCH",
        "issues": issues,
    }


def rebuild_fixture_manifest(package_root: Path) -> dict[str, Any]:
    """Deterministically rebuild only manifest metadata from the actual package."""

    package_root = package_root.resolve()
    manifest_path = package_root / "manifest.json"
    config_path = package_root / "config" / "smoke_test.yaml"
    if not manifest_path.is_file() or not config_path.is_file():
        raise ValueError("Fixture package requires manifest.json and config/smoke_test.yaml.")
    original = load_json(manifest_path)
    if not isinstance(original, dict):
        raise ValueError("manifest.json root must be a mapping.")
    previous_sha = sha256_file(manifest_path)
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(config, dict):
        raise ValueError("Smoke configuration root must be a mapping.")
    files = [dict(item) for item in original.get("files", []) if isinstance(item, dict)]
    config_entry = next((item for item in files if item.get("path") == "config/smoke_test.yaml"), None)
    if config_entry is None:
        config_entry = {"path": "config/smoke_test.yaml"}; files.append(config_entry)
    config_entry["size_bytes"] = config_path.stat().st_size
    config_entry["sha256"] = sha256_file(config_path)
    rebuilt = dict(original)
    rebuilt["files"] = files
    rebuilt["canonical_config_path"] = "config/smoke_test.yaml"
    rebuilt["config_sha256"] = sha256_value(config)
    rebuilt["manifest_generation_version"] = FIXTURE_MANIFEST_GENERATION_VERSION
    rebuilt["previous_manifest_sha256"] = previous_sha
    rebuilt["included_config_sections"] = sorted(str(key) for key in config)
    rebuilt["new_manifest_sha256"] = _manifest_hash_without_self(rebuilt)
    atomic_write_json(manifest_path, rebuilt)
    validation = validate_fixture_manifest(package_root)
    validation.update({"previous_manifest_sha256": previous_sha, "new_manifest_sha256": rebuilt["new_manifest_sha256"], "included_config_sections": rebuilt["included_config_sections"]})
    return validation


def production_structure_dependency_conflict(available_artifacts: set[str]) -> dict[str, object] | None:
    """Fail before execution when a production structural smoke lacks inputs.

    This is a harness-only preflight.  It reads the authoritative production
    graph and does not alter it.
    """
    required = {"structure_segments", "crop_qc"}
    missing = sorted(required - available_artifacts)
    if not missing:
        return None
    return {
        "code": "HARNESS_DEPENDENCY_CONFLICT",
        "missing_upstream_stages": missing,
        "available_component_smoke": "structure-crop-real-smoke",
        "recommended_formal_order": ["semantic-real-smoke", "scope-topology-real-smoke", "production-structure-real-smoke", "single-reaction-real-smoke", "smoke-test-matrix"],
    }


def build_smoke_matrix(package_root: Path, *, report_path: Path, observed: dict[str, str] | None = None) -> dict[str, Any]:
    """Write a traceable four-smoke plan and status matrix.

    ``observed`` accepts terminal execution states supplied by independent
    harness calls.  No supplied state can upgrade a failed dependency.
    """

    package_root = package_root.resolve()
    observed = observed or {}
    config_path = package_root / "config" / "smoke_test.yaml"
    issues: list[dict[str, object]] = []
    config: dict[str, Any] = {}
    if not config_path.is_file():
        issues.append({"code": "HARNESS_INTERFACE_MISMATCH", "message": "Smoke package has no config/smoke_test.yaml.", "severity": "ERROR", "details": {"path": str(config_path)}})
    else:
        try:
            loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            config = loaded if isinstance(loaded, dict) else {}
        except yaml.YAMLError as exc:
            issues.append({"code": "HARNESS_INTERFACE_MISMATCH", "message": "Smoke package configuration is not valid UTF-8 YAML.", "severity": "ERROR", "details": {"error": str(exc)}})
    manifest_validation = validate_fixture_manifest(package_root)
    issues.extend(manifest_validation["issues"])
    input_pdf = package_root / str((config.get("input") or {}).get("main_pdf") or "input/paper.pdf")
    if not input_pdf.is_file():
        issues.append({"code": "HARNESS_INTERFACE_MISMATCH", "message": "Smoke package main PDF is unavailable.", "severity": "ERROR", "details": {"path": str(input_pdf)}})
    rows: list[dict[str, object]] = []
    earlier_passed = True
    for smoke_name, stages in SMOKE_STAGE_PLANS.items():
        missing = [stage for stage in stages if stage not in CLI_SURFACES]
        plan_issues = list(issues)
        if missing:
            plan_issues.append({"code": "HARNESS_INTERFACE_MISMATCH", "message": "Current stage registry has no public CLI mapping for a required smoke stage.", "severity": "ERROR", "details": {"missing_stages": missing}})
        requested = str(observed.get(smoke_name, "NOT_RUN"))
        if not earlier_passed and requested == "PASS":
            requested = "BLOCKED_DEPENDENCY"
            plan_issues.append({"code": "SMOKE_DEPENDENCY_NOT_PASSED", "message": "A formal smoke cannot pass until the preceding dependency-ordered smoke stages pass.", "severity": "ERROR", "details": {}})
        status = "BLOCKED_DEPENDENCY" if any(issue.get("code") == "SMOKE_DEPENDENCY_NOT_PASSED" for issue in plan_issues) else "FIXTURE_MANIFEST_STALE" if any(issue.get("code") == "FIXTURE_MANIFEST_STALE" for issue in plan_issues) else "HARNESS_INTERFACE_MISMATCH" if plan_issues else requested
        earlier_passed = earlier_passed and status == "PASS"
        rows.append({"smoke": smoke_name, "status": status, "stages": list(stages), "cli_commands": [CLI_SURFACES[stage] for stage in stages if stage in CLI_SURFACES], "core_dependencies": {stage: list(DEPENDENCIES.get(stage, ())) for stage in stages if stage in DEPENDENCIES}, "issues": plan_issues, "formal_smiles_written": False, "reaction_graph_nodes_written": False, "csv_rows_written": 0})
    by_name = {str(row["smoke"]): str(row["status"]) for row in rows}
    report = {
        "schema_name": "chem_workflow.smoke_test_matrix_report", "schema_version": "1.1.0",
        "package_root": str(package_root), "package_config_sha256": sha256_file(config_path) if config_path.is_file() else None,
        "fixture_manifest_validation": manifest_validation,
        "input_pdf_sha256": sha256_file(input_pdf) if input_pdf.is_file() else None, "stage_registry": list(STAGE_ORDER),
        "component_structure_smoke": str(observed.get("component-structure-real-smoke", "NOT_RUN")),
        "semantic_real_smoke": by_name["semantic-real-smoke"],
        "scope_topology_real_smoke": by_name["scope-topology-real-smoke"],
        "production_structure_real_smoke": by_name["production-structure-real-smoke"],
        "single_reaction_real_smoke": by_name["single-reaction-real-smoke"],
        "matrix": rows,
        "overall_status": "PASS" if rows and all(row["status"] == "PASS" for row in rows) and observed.get("component-structure-real-smoke", "NOT_RUN") in {"NOT_RUN", "PASS"} else "REVIEW_REQUIRED",
        "release_policy": "UNCHANGED_NO_SMOKE_RELEASE_OVERRIDE",
    }
    atomic_write_json(report_path, report)
    return report
