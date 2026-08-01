"""Controlled RDKit worker for the isolated Scope Reaction Instance v2 inverse.

This worker receives a frozen product structure and may apply exactly one
declared graph operation: convert one uniquely identifiable terminal C--O
single bond to C=O.  It never reads labels, OCR, conditions, or a release
flag, and it returns ambiguity instead of selecting among multiple centres.
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any

from rdkit import Chem, rdBase


RULE_ID = "rdkit_scope_v2_unique_terminal_c_o_single_to_double_v1"


def _digest(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _mol(value: object) -> Chem.Mol | None:
    return Chem.MolFromSmiles(value, sanitize=True) if isinstance(value, str) and value else None


def _centres(mol: Chem.Mol) -> list[tuple[int, int]]:
    """Return only explicitly permitted terminal-alcohol C--O centres."""

    centres: list[tuple[int, int]] = []
    for bond in mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.SINGLE or bond.GetIsAromatic():
            continue
        first, second = bond.GetBeginAtom(), bond.GetEndAtom()
        if {first.GetSymbol(), second.GetSymbol()} != {"C", "O"}:
            continue
        carbon, oxygen = (first, second) if first.GetSymbol() == "C" else (second, first)
        if carbon.GetIsAromatic() or carbon.GetDegree() < 2:
            continue
        if sum(atom.GetAtomicNum() > 1 for atom in oxygen.GetNeighbors()) != 1:
            continue
        centres.append((carbon.GetIdx(), oxygen.GetIdx()))
    return centres


def _single_to_double(mol: Chem.Mol, carbon_index: int, oxygen_index: int) -> Chem.Mol | None:
    editable = Chem.RWMol(mol)
    editable.RemoveBond(carbon_index, oxygen_index)
    editable.AddBond(carbon_index, oxygen_index, Chem.BondType.DOUBLE)
    # The product alcohol's explicit stereochemical hydrogen and hydroxyl
    # hydrogen cannot remain on an sp2 carbonyl.  Clearing them is the
    # declared C--O bond-order operation; no atom or substituent is added.
    carbon = editable.GetAtomWithIdx(carbon_index)
    oxygen = editable.GetAtomWithIdx(oxygen_index)
    carbon.SetNumExplicitHs(0)
    carbon.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
    oxygen.SetNumExplicitHs(0)
    oxygen.SetNoImplicit(True)
    result = editable.GetMol()
    try:
        Chem.SanitizeMol(result)
    except Exception:
        return None
    return result


def _double_to_single(mol: Chem.Mol, carbon_index: int, oxygen_index: int) -> Chem.Mol | None:
    editable = Chem.RWMol(mol)
    editable.RemoveBond(carbon_index, oxygen_index)
    editable.AddBond(carbon_index, oxygen_index, Chem.BondType.SINGLE)
    # This graph-only reverse restores ordinary implicit hydrogens for the
    # connectivity round-trip check.  It intentionally does not recreate an
    # isomeric marker, because the inverse reactant is achiral at this centre.
    editable.GetAtomWithIdx(carbon_index).SetNoImplicit(False)
    editable.GetAtomWithIdx(oxygen_index).SetNoImplicit(False)
    result = editable.GetMol()
    try:
        Chem.SanitizeMol(result)
    except Exception:
        return None
    return result


def _inverse(request: dict[str, Any]) -> dict[str, object]:
    product = _mol(request.get("product_smiles"))
    if product is None:
        return {"status": "TEMPLATE_INVERSE_FAILED", "reason": "PRODUCT_PARSE_FAILED", "rdkit_version": rdBase.rdkitVersion}
    centres = _centres(product)
    if len(centres) != 1:
        return {
            "status": "REACTION_CENTER_AMBIGUOUS",
            "reason": "UNIQUE_TERMINAL_C_O_CENTER_REQUIRED",
            "candidate_centers": [{"carbon_atom_index": carbon, "oxygen_atom_index": oxygen} for carbon, oxygen in centres],
            "rdkit_version": rdBase.rdkitVersion,
        }
    carbon_index, oxygen_index = centres[0]
    reactant = _single_to_double(product, carbon_index, oxygen_index)
    if reactant is None:
        return {"status": "TEMPLATE_INVERSE_FAILED", "reason": "INVERSE_SANITIZE_FAILED", "rdkit_version": rdBase.rdkitVersion}
    roundtrip = _double_to_single(reactant, carbon_index, oxygen_index)
    if roundtrip is None:
        return {"status": "TEMPLATE_INVERSE_FAILED", "reason": "ROUNDTRIP_SANITIZE_FAILED", "rdkit_version": rdBase.rdkitVersion}
    # A carbonyl inverse legitimately removes the product's tetrahedral mark.
    # Compare the restored graph without isomeric markers, and report the
    # reactant as stereo-not-applicable rather than recreating a stereocentre.
    source_connectivity = Chem.MolToSmiles(product, canonical=True, isomericSmiles=False)
    roundtrip_connectivity = Chem.MolToSmiles(roundtrip, canonical=True, isomericSmiles=False)
    if source_connectivity != roundtrip_connectivity:
        return {"status": "TEMPLATE_INVERSE_FAILED", "reason": "ROUNDTRIP_CONNECTIVITY_CONFLICT", "rdkit_version": rdBase.rdkitVersion}
    reactant_smiles = Chem.MolToSmiles(reactant, canonical=True, isomericSmiles=True)
    atom_mapping = {
        "reactant_to_product": [
            {"reactant_atom_index": index, "product_atom_index": index}
            for index in range(reactant.GetNumAtoms())
        ],
        "reaction_center": {"reactant_atoms": [carbon_index, oxygen_index], "product_atoms": [carbon_index, oxygen_index]},
    }
    validation = {
        "sanitize_pass": True,
        "reaction_center_unique": True,
        "inverse_roundtrip_pass": True,
        "roundtrip_connectivity_pass": True,
        "heavy_atom_count_preserved": reactant.GetNumHeavyAtoms() == product.GetNumHeavyAtoms(),
        "product_stereo_removed_by_carbonyl_inverse": True,
    }
    provenance_id = "rdkit-scope-v2-inverse-" + _digest(
        {"rule_id": RULE_ID, "template_id": request.get("template_id"), "product": Chem.MolToSmiles(product, canonical=True, isomericSmiles=True), "centre": [carbon_index, oxygen_index]}
    )[:24]
    return {
        "status": "TEMPLATE_INVERSE_CONFIRMED",
        "rule_id": RULE_ID,
        "reactant_smiles": reactant_smiles,
        "atom_mapping": atom_mapping,
        "rdkit_validation": validation,
        "stereo_status": "NOT_APPLICABLE",
        "provenance_id": provenance_id,
        "rdkit_version": rdBase.rdkitVersion,
    }


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(request, dict):
            raise ValueError("request must be an object")
        response = _inverse(request) if request.get("operation") == "scope_template_inverse_v2" else {
            "status": "TEMPLATE_INVERSE_FAILED",
            "reason": "INVALID_OPERATION",
            "rdkit_version": rdBase.rdkitVersion,
        }
    except Exception as exc:
        response = {
            "status": "TEMPLATE_INVERSE_FAILED",
            "reason": "RUNNER_EXCEPTION",
            "error": f"{type(exc).__name__}: {exc}"[:500],
        }
    sys.stdout.write(json.dumps(response, ensure_ascii=False))
