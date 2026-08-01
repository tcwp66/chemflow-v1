#!/usr/bin/env python3
"""Run the project's deterministic Reviewer preflight with a safe staging root."""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from check_environment import discover_project_root


def choose_staging_root(request_dir: Path, explicit: str | None) -> Path:
    if explicit:
        root = Path(explicit).resolve()
        if not str(root).isascii():
            raise ValueError(f"--staging-root must resolve to an ASCII-only path: {root}")
        return root
    digest = hashlib.sha256(str(request_dir.resolve()).encode("utf-8")).hexdigest()[:20]
    candidates = [
        Path(tempfile.gettempdir()) / "chemflow-reviewer-staging" / digest,
    ]
    if os.name == "nt":
        candidates.append(Path("C:/Users/Public/ChemFlowReviewerStaging") / digest)
    for candidate in candidates:
        resolved = candidate.resolve()
        if str(resolved).isascii():
            return resolved
    raise ValueError("No ASCII-only staging root was found; pass --staging-root explicitly.")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", default=None)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--request-dir", type=Path, required=True)
    parser.add_argument("--staging-root", default=None)
    parser.add_argument("--output-manifest", type=Path, required=True)
    args = parser.parse_args()

    project_root = discover_project_root(args.project_root)
    if project_root is None:
        raise SystemExit(
            "ChemFlow project root was not found. Pass --project-root or set CHEM_WORKFLOW_ROOT."
        )
    request_dir = args.request_dir.resolve()
    staging_root = choose_staging_root(request_dir, args.staging_root)
    command = [
        args.python,
        "-X",
        "utf8",
        "-m",
        "chem_workflow",
        "reviewer-request-preflight",
        "--request-dir",
        str(request_dir),
        "--staging-root",
        str(staging_root),
        "--output-manifest",
        str(args.output_manifest.resolve()),
    ]
    environment = os.environ.copy()
    source_root = str((project_root / "src").resolve())
    environment["PYTHONPATH"] = source_root + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    completed = subprocess.run(
        command,
        cwd=project_root,
        env=environment,
        text=True,
        encoding="utf-8",
        errors="strict",
        check=False,
    )
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
