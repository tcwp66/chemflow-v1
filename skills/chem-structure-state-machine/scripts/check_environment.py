#!/usr/bin/env python3
"""Check whether a recipient can run the portable ChemFlow skill."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def discover_project_root(explicit: str | None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    environment_root = os.environ.get("CHEM_WORKFLOW_ROOT")
    if environment_root:
        candidates.append(Path(environment_root))
    current = Path.cwd().resolve()
    candidates.extend([current, *current.parents])
    candidates.extend(parent / "chem-literature-workflow" for parent in [current, *current.parents])
    for candidate in candidates:
        resolved = candidate.resolve()
        if (resolved / "src" / "chem_workflow" / "cli.py").is_file():
            return resolved
    return None


def check_environment(*, project_root: Path | None, python_executable: str) -> dict[str, Any]:
    checks: dict[str, Any] = {
        "python_3_11_or_newer": sys.version_info >= (3, 11),
        "project_root_found": project_root is not None,
        "project_rules_present": False,
        "reviewer_preflight_module_present": False,
        "reviewer_preflight_cli_available": False,
        "accuracy_control_clis_available": False,
        "source_evidence_recovery_available": False,
        "accuracy_smoke_script_present": False,
        "structure_delta_validator_1_1_or_newer": False,
        "accuracy_regression_smoke_pass": False,
        "embedded_reviewer_contract_present": (
            Path(__file__).resolve().parents[1]
            / "references"
            / "embedded-universal-reviewer-contract.md"
        ).is_file(),
        "source_evidence_recovery_contract_present": (
            Path(__file__).resolve().parents[1]
            / "references"
            / "source-evidence-recovery-contract.md"
        ).is_file(),
    }
    command: list[str] | None = None
    cli_stderr = ""
    accuracy_smoke_report: dict[str, Any] | None = None
    if project_root is not None:
        checks["project_rules_present"] = all(
            (project_root / relative).is_file()
            for relative in (
                "AGENTS.md",
                "PROJECT_CONTEXT.md",
                "config/schema_freeze.yaml",
                "config/release_policy.yaml",
            )
        )
        checks["reviewer_preflight_module_present"] = (
            project_root
            / "src"
            / "chem_workflow"
            / "modules"
            / "structure_state_machine"
            / "preflight.py"
        ).is_file()
        accuracy_smoke_script = (
            Path(__file__).resolve().parent / "run_accuracy_smoke.py"
        )
        checks["accuracy_smoke_script_present"] = accuracy_smoke_script.is_file()
        command = [
            python_executable,
            "-X",
            "utf8",
            "-m",
            "chem_workflow",
            "reviewer-request-preflight",
            "--help",
        ]
        environment = os.environ.copy()
        source_root = str((project_root / "src").resolve())
        environment["PYTHONPATH"] = source_root + (
            os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
        )
        try:
            completed = subprocess.run(
                command,
                cwd=project_root,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="strict",
                timeout=30,
                check=False,
            )
            checks["reviewer_preflight_cli_available"] = completed.returncode == 0
            cli_stderr = completed.stderr.strip()
            accuracy_commands = (
                "generator-candidate-import",
                "structure-delta-validate",
                "reaction-atom-mapping-validate",
                "coverage-audit",
            )
            checks["accuracy_control_clis_available"] = all(
                subprocess.run(
                    [
                        python_executable,
                        "-X",
                        "utf8",
                        "-m",
                        "chem_workflow",
                        command_name,
                        "--help",
                    ],
                    cwd=project_root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="strict",
                    timeout=30,
                    check=False,
                ).returncode == 0
                for command_name in accuracy_commands
            )
            checks["source_evidence_recovery_available"] = all(
                subprocess.run(
                    [
                        python_executable,
                        "-X",
                        "utf8",
                        "-m",
                        "chem_workflow",
                        command_name,
                        "--help",
                    ],
                    cwd=project_root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="strict",
                    timeout=30,
                    check=False,
                ).returncode == 0
                for command_name in (
                    "source-evidence-recovery-plan",
                    "source-evidence-recovery-receipt-bundle",
                )
            )
            if checks["accuracy_smoke_script_present"]:
                smoke_completed = subprocess.run(
                    [
                        python_executable,
                        "-X",
                        "utf8",
                        str(accuracy_smoke_script),
                        "--project-root",
                        str(project_root),
                    ],
                    cwd=project_root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="strict",
                    timeout=30,
                    check=False,
                )
                accuracy_smoke_report = json.loads(smoke_completed.stdout)
                smoke_checks = accuracy_smoke_report.get("checks", {})
                checks["structure_delta_validator_1_1_or_newer"] = (
                    smoke_checks.get("structure_delta_validator_1_1_or_newer")
                    is True
                )
                checks["accuracy_regression_smoke_pass"] = (
                    smoke_completed.returncode == 0
                    and accuracy_smoke_report.get("status") == "PASS"
                )
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            cli_stderr = f"{type(exc).__name__}: {exc}"
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            cli_stderr = f"ACCURACY_SMOKE_INVALID: {type(exc).__name__}: {exc}"

    blockers = [name for name, passed in checks.items() if passed is not True]
    return {
        "status": "READY" if not blockers else "BLOCKED",
        "project_root": str(project_root) if project_root is not None else None,
        "python_executable": python_executable,
        "checks": checks,
        "blockers": blockers,
        "cli_probe_command": command,
        "cli_probe_stderr": cli_stderr or None,
        "accuracy_smoke_report": accuracy_smoke_report,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", default=None)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    project_root = discover_project_root(args.project_root)
    report = check_environment(project_root=project_root, python_executable=args.python)
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    print(serialized)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
    return 0 if report["status"] == "READY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
