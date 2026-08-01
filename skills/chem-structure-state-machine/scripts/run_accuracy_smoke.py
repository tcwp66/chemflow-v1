#!/usr/bin/env python3
"""Run portable regressions required by the ChemFlow structure Skill."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any


MINIMUM_STRUCTURE_DELTA_VERSION = (1, 1, 0)


def _version_at_least(value: str, minimum: tuple[int, int, int]) -> bool:
    match = re.fullmatch(
        r"structure-delta-validator-(\d+)\.(\d+)\.(\d+)",
        value,
    )
    return bool(match and tuple(int(part) for part in match.groups()) >= minimum)


def run(project_root: Path) -> dict[str, Any]:
    source_root = project_root / "src"
    runner = project_root / "tools" / "local_rdkit_quality_runner.py"
    if not source_root.is_dir() or not runner.is_file():
        return {
            "status": "BLOCKED",
            "checks": {
                "project_source_present": source_root.is_dir(),
                "rdkit_quality_runner_present": runner.is_file(),
            },
            "details": {},
        }
    sys.path.insert(0, str(source_root.resolve()))

    from chem_workflow.modules.quality_control.provider import (  # noqa: PLC0415
        JsonCommandQualityProvider,
    )
    from chem_workflow.modules.quality_control.structure_delta import (  # noqa: PLC0415
        VALIDATOR_VERSION,
        _compare,
        _constraints,
    )
    from chem_workflow.modules.structure_state_machine.machine import (  # noqa: PLC0415
        StructureStateMachine,
    )

    provider = JsonCommandQualityProvider(
        (sys.executable, "-X", "utf8", str(runner.resolve()))
    )
    constraints = _constraints(
        {
            "evidence_bundle_path": "portable-regression:guan-2024-2s",
            "systematic_name": (
                "(S)-(2-Bromo-4-fluorophenyl)(phenyl)methanol (2s)"
            ),
            "source_excerpt": (
                "19F NMR delta -112.74; HRMS (ESI): m/z calcd for "
                "C13H10BrFNaO [M+Na]+ = 302.9797, found 302.9798."
            ),
        }
    )
    old_smiles = "Cc1ccc([C@@H](O)c2ccccc2)c(Br)c1"
    corrected_smiles = "O[C@@H](c1ccccc1)c1ccc(F)cc1Br"
    old_features = provider.run(
        {"operation": "structure_features", "smiles": old_smiles}
    )
    corrected_features = provider.run(
        {"operation": "structure_features", "smiles": corrected_smiles}
    )
    old_comparisons, old_issues, old_status = _compare(
        old_features, constraints
    )
    corrected_comparisons, corrected_issues, corrected_status = _compare(
        corrected_features, constraints
    )
    crop_fields = StructureStateMachine._field_statuses(
        checks={
            "rdkit_chemistry": "PASS",
            "formula_hrms": "PASS",
            "name_scaffold_substitution": "PASS",
            "reaction_continuity": "PASS",
            "stereochemistry": "PASS",
            "cross_page_identity": "PASS",
        },
        crop={
            "status": "CROP_PASS",
            "release_to_ocsr": True,
            "margin_status": "INSUFFICIENT_MARGIN",
            "native_resolution_status": "LOW_RESOLUTION",
            "ocsr_input_preflight": {"status": "RECROP_REQUIRED"},
        },
        evidence={},
        evidence_refs=[],
        structure_delta=None,
        reaction_mapping=None,
        structure_delta_supplied=False,
        reaction_mapping_supplied=False,
    )
    checks = {
        "structure_delta_validator_1_1_or_newer": _version_at_least(
            VALIDATOR_VERSION, MINIMUM_STRUCTURE_DELTA_VERSION
        ),
        "hrms_sodium_adduct_normalized_to_neutral": (
            corrected_comparisons["formula_status"]["expected"]
            == ["C13H10BrFO"]
        ),
        "old_methyl_candidate_rejected": (
            old_status == "FAIL"
            and old_comparisons["formula_status"]["status"] == "FAIL"
            and old_comparisons["key_fragment_status"]["status"] == "FAIL"
            and {"FORMULA_MISMATCH", "KEY_FRAGMENT_MISSING"}
            <= set(old_issues)
        ),
        "corrected_fluoro_candidate_objective_checks_pass": (
            corrected_features.get("molecular_formula") == "C13H10BrFO"
            and corrected_comparisons["formula_status"]["status"] == "PASS"
            and corrected_comparisons["key_fragment_status"]["status"] == "PASS"
            and corrected_issues == []
        ),
        "unresolved_locant_still_requires_semantic_review": (
            corrected_status == "INSUFFICIENT_EVIDENCE"
            and corrected_comparisons["substitution_status"]["status"]
            == "INSUFFICIENT_EVIDENCE"
        ),
        "recrop_required_overrides_stale_crop_pass": (
            crop_fields["crop_status"] == "FAIL"
        ),
    }
    return {
        "status": "PASS" if all(checks.values()) else "BLOCKED",
        "checks": checks,
        "details": {
            "validator_version": VALIDATOR_VERSION,
            "old_candidate": {
                "smiles": old_smiles,
                "formula": old_features.get("molecular_formula"),
                "issue_codes": old_issues,
                "overall_status": old_status,
            },
            "corrected_candidate": {
                "smiles": corrected_smiles,
                "formula": corrected_features.get("molecular_formula"),
                "chiral_centers": corrected_features.get("chiral_centers"),
                "overall_status_before_reviewer": corrected_status,
            },
            "crop_status": crop_fields["crop_status"],
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    report = run(args.project_root.resolve())
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    print(serialized)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
