"""Strict, source-bound structure review contract for direct delivery.

Direct delivery is non-formal, but a syntactically valid SMILES is not a
source-confirmed structure.  This module keeps the visual review conclusion
separate from RDKit parseability and verifies the graph, substitution and
stereo claims that the reviewer records from the source crop.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.io import sha256_file
from chem_workflow.modules.codex_direct_delivery.reaction_audit import canonical_smiles


STRUCTURE_AUDIT_VERSION = "1.0.0"
_SHA256_LENGTH = 64
_VISUAL_CHECKS = {
    "scaffold",
    "bond_orders",
    "ring_closures",
    "components",
    "substitution_positions",
    "stereo_depiction",
}
_PASS = "PASS"


class StructureAuditError(ValueError):
    """Raised when a direct record has no complete source-to-graph audit."""


def _string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise StructureAuditError(f"{field} must be a non-empty string")
    return value


def _sha256(value: Any, field: str) -> str:
    text = _string(value, field)
    if len(text) != _SHA256_LENGTH or any(character not in "0123456789abcdef" for character in text):
        raise StructureAuditError(f"{field} must be a lowercase SHA-256")
    return text


def _canonical_components(values: list[str], field: str) -> list[str]:
    if not isinstance(values, list) or not values:
        raise StructureAuditError(f"{field} must be a non-empty SMILES list")
    try:
        return sorted(canonical_smiles(value) for value in values)
    except Exception as exc:  # canonical_smiles preserves the RDKit diagnostic.
        raise StructureAuditError(f"{field} contains an invalid molecular graph: {exc}") from exc


def _cip_codes(smiles: str, field: str) -> list[str]:
    try:
        from rdkit import Chem
    except ImportError as exc:  # pragma: no cover - project runtime pins RDKit.
        raise StructureAuditError("RDKit is required for direct-delivery stereo audit") from exc
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise StructureAuditError(f"{field} is not RDKit-parseable")
    Chem.AssignStereochemistry(molecule, force=True, cleanIt=True)
    return sorted(
        atom.GetProp("_CIPCode")
        for atom in molecule.GetAtoms()
        if atom.HasProp("_CIPCode")
    )


def _cip_assignments(smiles: str, field: str) -> dict[int, str]:
    try:
        from rdkit import Chem
    except ImportError as exc:  # pragma: no cover - project runtime pins RDKit.
        raise StructureAuditError("RDKit is required for direct-delivery stereo audit") from exc
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise StructureAuditError(f"{field} is not RDKit-parseable")
    Chem.AssignStereochemistry(molecule, force=True, cleanIt=True)
    return {
        atom.GetIdx(): atom.GetProp("_CIPCode")
        for atom in molecule.GetAtoms()
        if atom.HasProp("_CIPCode")
    }


def validate_stereo_audit(*, record: dict[str, Any], position: int) -> None:
    """Validate product stereo independently from condition completeness.

    Multi-center products must bind every document locant to one RDKit atom
    index.  A multiset such as ``R,R,S`` is not enough because it cannot
    detect descriptors attached to the wrong centers.
    """

    prefix = f"record {position}.structure_audit"
    audit = record.get("structure_audit")
    if not isinstance(audit, dict):
        raise StructureAuditError(f"{prefix} must be an object")
    _require_pass(audit, "stereo_status", prefix)
    source_product = _string(
        audit.get("source_product_smiles"),
        f"{prefix}.source_product_smiles",
    )
    actual_product = _string(
        record.get("product_smiles"),
        f"record {position}.product_smiles",
    )
    if canonical_smiles(source_product) != canonical_smiles(actual_product):
        raise StructureAuditError(
            f"{prefix}.source_product_smiles is not graph-isomorphic to the emitted product_smiles"
        )
    expected_cip = audit.get("stereo_cip_codes")
    if not isinstance(expected_cip, list) or any(
        value not in {"R", "S"} for value in expected_cip
    ):
        raise StructureAuditError(
            f"{prefix}.stereo_cip_codes must be a list containing only R/S"
        )
    actual_assignments = _cip_assignments(
        actual_product,
        f"record {position}.product_smiles",
    )
    if sorted(expected_cip) != sorted(actual_assignments.values()):
        raise StructureAuditError(
            f"{prefix}.stereo_cip_codes {sorted(expected_cip)} does not match "
            f"RDKit CIP {sorted(actual_assignments.values())}"
        )
    if len(actual_assignments) > 1:
        assignments = audit.get("stereo_cip_assignments")
        if not isinstance(assignments, list) or len(assignments) != len(actual_assignments):
            raise StructureAuditError(
                f"{prefix}.stereo_cip_assignments must bind every multi-center "
                "document locant to one RDKit atom index"
            )
        seen_atoms: set[int] = set()
        seen_locants: set[str] = set()
        for index, assignment in enumerate(assignments, start=1):
            item = f"{prefix}.stereo_cip_assignments[{index}]"
            if not isinstance(assignment, dict) or set(assignment) != {
                "source_locant",
                "atom_index",
                "descriptor",
                "evidence_refs",
            }:
                raise StructureAuditError(f"{item} is malformed")
            atom_index = assignment.get("atom_index")
            locant = assignment.get("source_locant")
            refs = assignment.get("evidence_refs")
            if (
                not isinstance(atom_index, int)
                or isinstance(atom_index, bool)
                or atom_index in seen_atoms
                or not isinstance(locant, str)
                or not locant.strip()
                or locant in seen_locants
                or assignment.get("descriptor") not in {"R", "S"}
                or not isinstance(refs, list)
                or not refs
                or not all(isinstance(ref, str) and ref.strip() for ref in refs)
            ):
                raise StructureAuditError(f"{item} is malformed")
            if actual_assignments.get(atom_index) != assignment["descriptor"]:
                raise StructureAuditError(
                    f"{item} does not match RDKit CIP at atom {atom_index}"
                )
            seen_atoms.add(atom_index)
            seen_locants.add(locant)

    comparison = audit.get("visual_comparison")
    if not isinstance(comparison, dict):
        raise StructureAuditError(f"{prefix}.visual_comparison must be an object")
    if _sha256(
        comparison.get("source_crop_sha256"),
        f"{prefix}.visual_comparison.source_crop_sha256",
    ) != record.get("source_crop_sha256"):
        raise StructureAuditError(
            f"{prefix}.visual_comparison.source_crop_sha256 must match the record source crop"
        )
    backrender_path = Path(
        _string(
            comparison.get("backrender_path"),
            f"{prefix}.visual_comparison.backrender_path",
        )
    )
    if not backrender_path.is_file():
        raise StructureAuditError(
            f"{prefix}.visual_comparison.backrender_path does not exist"
        )
    if sha256_file(backrender_path) != _sha256(
        comparison.get("backrender_sha256"),
        f"{prefix}.visual_comparison.backrender_sha256",
    ):
        raise StructureAuditError(
            f"{prefix}.visual_comparison.backrender_sha256 does not match the archived file"
        )
    checks = comparison.get("checks")
    if not isinstance(checks, dict) or checks.get("stereo_depiction") != _PASS:
        raise StructureAuditError(
            f"{prefix}.visual_comparison.checks.stereo_depiction must be PASS"
        )


def _require_pass(audit: dict[str, Any], field: str, prefix: str) -> None:
    if audit.get(field) != _PASS:
        raise StructureAuditError(f"{prefix}.{field} must be PASS for direct CSV delivery")


def validate_structure_audit(*, record: dict[str, Any], position: int) -> None:
    """Validate source-to-backrender, graph, substitution and stereo gates.

    The reviewer provides independently transcribed source graphs and a
    structured source-vs-backrender check table.  The exporter verifies that
    these source graphs are isomorphic to the emitted molecules, that the
    backrender really is archived, and that any declared CIP assignment is
    what RDKit computes from the emitted graph.
    """

    prefix = f"record {position}.structure_audit"
    audit = record.get("structure_audit")
    if not isinstance(audit, dict):
        raise StructureAuditError(f"{prefix} must be an object")
    required = {
        "audit_version",
        "parse_status",
        "connectivity_status",
        "substitution_position_status",
        "stereo_status",
        "reaction_consistency_status",
        "condition_status",
        "source_mapping_status",
        "release_status",
        "source_product_smiles",
        "source_reactant_smiles",
        "substitution_position_observations",
        "stereo_cip_codes",
        "visual_comparison",
    }
    missing = sorted(required - set(audit))
    if missing:
        raise StructureAuditError(f"{prefix} is missing: {', '.join(missing)}")
    if audit["audit_version"] != STRUCTURE_AUDIT_VERSION:
        raise StructureAuditError(f"{prefix}.audit_version must be {STRUCTURE_AUDIT_VERSION}")
    for field in (
        "parse_status",
        "connectivity_status",
        "substitution_position_status",
        "stereo_status",
        "reaction_consistency_status",
        "source_mapping_status",
    ):
        _require_pass(audit, field, prefix)
    if audit["condition_status"] not in {_PASS, "SOURCE_PARTIAL"}:
        raise StructureAuditError(f"{prefix}.condition_status must be PASS or SOURCE_PARTIAL")
    if audit["release_status"] != "CODEX_DIRECT_AUDIT_PASS":
        raise StructureAuditError(f"{prefix}.release_status must be CODEX_DIRECT_AUDIT_PASS")

    source_product = _string(audit["source_product_smiles"], f"{prefix}.source_product_smiles")
    actual_product = _string(record.get("product_smiles"), f"record {position}.product_smiles")
    if canonical_smiles(source_product) != canonical_smiles(actual_product):
        raise StructureAuditError(
            f"{prefix}.source_product_smiles is not graph-isomorphic to the emitted product_smiles"
        )
    source_reactants = audit["source_reactant_smiles"]
    actual_reactants = record.get("reactant_smiles")
    if _canonical_components(source_reactants, f"{prefix}.source_reactant_smiles") != _canonical_components(
        actual_reactants, f"record {position}.reactant_smiles"
    ):
        raise StructureAuditError(
            f"{prefix}.source_reactant_smiles is not graph-isomorphic to the emitted reactant_smiles"
        )

    observations = audit["substitution_position_observations"]
    if not isinstance(observations, list) or not observations:
        raise StructureAuditError(f"{prefix}.substitution_position_observations must be non-empty")
    for index, observation in enumerate(observations, start=1):
        item = f"{prefix}.substitution_position_observations[{index}]"
        if not isinstance(observation, dict):
            raise StructureAuditError(f"{item} must be an object")
        for field in ("ring_anchor", "source_positions", "status"):
            if field not in observation:
                raise StructureAuditError(f"{item} is missing {field}")
        _string(observation["ring_anchor"], f"{item}.ring_anchor")
        if not isinstance(observation["source_positions"], dict) or not observation["source_positions"]:
            raise StructureAuditError(f"{item}.source_positions must be a non-empty object")
        if observation["status"] != _PASS:
            raise StructureAuditError(f"{item}.status must be PASS")

    expected_cip = audit["stereo_cip_codes"]
    if not isinstance(expected_cip, list) or any(value not in {"R", "S"} for value in expected_cip):
        raise StructureAuditError(f"{prefix}.stereo_cip_codes must be a list containing only R/S")
    actual_cip = _cip_codes(actual_product, f"record {position}.product_smiles")
    if sorted(expected_cip) != actual_cip:
        raise StructureAuditError(
            f"{prefix}.stereo_cip_codes {sorted(expected_cip)} does not match RDKit CIP {actual_cip}"
        )
    validate_stereo_audit(record=record, position=position)

    comparison = audit["visual_comparison"]
    if not isinstance(comparison, dict):
        raise StructureAuditError(f"{prefix}.visual_comparison must be an object")
    for field in ("source_crop_sha256", "backrender_path", "backrender_sha256", "review_method", "checks"):
        if field not in comparison:
            raise StructureAuditError(f"{prefix}.visual_comparison is missing {field}")
    if _sha256(comparison["source_crop_sha256"], f"{prefix}.visual_comparison.source_crop_sha256") != record.get("source_crop_sha256"):
        raise StructureAuditError(f"{prefix}.visual_comparison.source_crop_sha256 must match the record source crop")
    backrender_path = Path(_string(comparison["backrender_path"], f"{prefix}.visual_comparison.backrender_path"))
    if not backrender_path.is_file():
        raise StructureAuditError(f"{prefix}.visual_comparison.backrender_path does not exist")
    if sha256_file(backrender_path) != _sha256(comparison["backrender_sha256"], f"{prefix}.visual_comparison.backrender_sha256"):
        raise StructureAuditError(f"{prefix}.visual_comparison.backrender_sha256 does not match the archived file")
    _string(comparison["review_method"], f"{prefix}.visual_comparison.review_method")
    checks = comparison["checks"]
    if not isinstance(checks, dict) or set(checks) != _VISUAL_CHECKS:
        raise StructureAuditError(f"{prefix}.visual_comparison.checks must contain exactly {sorted(_VISUAL_CHECKS)}")
    invalid = {name: value for name, value in checks.items() if value not in {_PASS, "NOT_APPLICABLE"}}
    if invalid:
        raise StructureAuditError(f"{prefix}.visual_comparison.checks has unresolved values: {invalid}")
    if checks["stereo_depiction"] != _PASS:
        raise StructureAuditError(f"{prefix}.visual_comparison.checks.stereo_depiction must be PASS for an isomeric direct record")
    if any(value != _PASS for name, value in checks.items() if name != "stereo_depiction"):
        raise StructureAuditError(f"{prefix}.visual_comparison has an unresolved source-to-backrender comparison")
