"""RDKit-only template-delta and inverse-transform worker.

It receives already selected, already validated SMILES.  It never calls OCR or
an LLM and returns an explicit ambiguity instead of choosing a reaction centre.
"""

from __future__ import annotations

import json
import sys
from itertools import product
from typing import Any

from rdkit import Chem, rdBase
from rdkit.Chem import rdFMCS


def _mol(smiles: object) -> Chem.Mol | None:
    return Chem.MolFromSmiles(smiles, sanitize=True) if isinstance(smiles, str) and smiles else None


def _bond_type(bond: Chem.Bond | None) -> str | None:
    return str(bond.GetBondType()) if bond is not None else None


def _derive(request: dict[str, Any]) -> dict[str, object]:
    reactant, product_mol = _mol(request.get("reactant_smiles")), _mol(request.get("product_smiles"))
    if reactant is None or product_mol is None:
        return {"status": "INPUT_PARSE_FAILED", "rdkit_version": rdBase.rdkitVersion}
    if reactant.GetNumHeavyAtoms() != product_mol.GetNumHeavyAtoms():
        return {"status": "HEAVY_ATOM_COUNT_CHANGED", "rdkit_version": rdBase.rdkitVersion}
    mcs = rdFMCS.FindMCS([reactant, product_mol], bondCompare=rdFMCS.BondCompare.CompareAny, atomCompare=rdFMCS.AtomCompare.CompareElements, timeout=20, ringMatchesRingOnly=True, completeRingsOnly=True)
    if mcs.canceled or not mcs.smartsString:
        return {"status": "MCS_FAILED", "rdkit_version": rdBase.rdkitVersion}
    query = Chem.MolFromSmarts(mcs.smartsString)
    if query is None:
        return {"status": "MCS_FAILED", "rdkit_version": rdBase.rdkitVersion}
    reactant_matches, product_matches = reactant.GetSubstructMatches(query, uniquify=True), product_mol.GetSubstructMatches(query, uniquify=True)
    if len(reactant_matches) != 1 or len(product_matches) != 1 or len(reactant_matches[0]) != reactant.GetNumHeavyAtoms() or len(product_matches[0]) != product_mol.GetNumHeavyAtoms():
        return {"status": "MCS_MAPPING_AMBIGUOUS", "rdkit_version": rdBase.rdkitVersion, "reactant_match_count": len(reactant_matches), "product_match_count": len(product_matches), "mcs_atom_count": mcs.numAtoms}
    mapping = dict(zip(reactant_matches[0], product_matches[0], strict=True))
    changes: list[dict[str, object]] = []
    for reactant_bond in reactant.GetBonds():
        left, right = mapping[reactant_bond.GetBeginAtomIdx()], mapping[reactant_bond.GetEndAtomIdx()]
        product_bond = product_mol.GetBondBetweenAtoms(left, right)
        if product_bond is None:
            return {"status": "CONNECTIVITY_CHANGED", "rdkit_version": rdBase.rdkitVersion}
        if reactant_bond.GetBondType() != product_bond.GetBondType():
            changes.append({"reactant_atom_indices": [reactant_bond.GetBeginAtomIdx(), reactant_bond.GetEndAtomIdx()], "product_atom_indices": [left, right], "reactant_bond_type": _bond_type(reactant_bond), "product_bond_type": _bond_type(product_bond), "reactant_elements": [reactant.GetAtomWithIdx(reactant_bond.GetBeginAtomIdx()).GetSymbol(), reactant.GetAtomWithIdx(reactant_bond.GetEndAtomIdx()).GetSymbol()]})
    if len(changes) != 1:
        return {"status": "DELTA_NOT_UNIQUE", "rdkit_version": rdBase.rdkitVersion, "bond_order_changes": changes}
    change = changes[0]
    if set(change["reactant_elements"]) != {"C", "O"} or change["reactant_bond_type"] != "DOUBLE" or change["product_bond_type"] != "SINGLE":
        return {"status": "DELTA_NOT_CARBONYL_REDUCTION", "rdkit_version": rdBase.rdkitVersion, "bond_order_changes": changes}
    return {"status": "DELTA_CONFIRMED", "rdkit_version": rdBase.rdkitVersion, "mapped_atom_fraction": 1.0, "mcs_atom_count": mcs.numAtoms, "bond_order_changes": changes, "reaction_delta": {"kind": "C_O_DOUBLE_TO_SINGLE", "inverse_kind": "C_O_SINGLE_TO_DOUBLE", "template_product_center": change["product_atom_indices"], "template_reactant_center": change["reactant_atom_indices"], "heavy_atom_count_preserved": True, "connectivity_preserved": True}}


def _infer_inverse(request: dict[str, Any]) -> dict[str, object]:
    mol = _mol(request.get("product_smiles"))
    delta = request.get("reaction_delta")
    if mol is None or not isinstance(delta, dict) or delta.get("inverse_kind") != "C_O_SINGLE_TO_DOUBLE":
        return {"status": "INPUT_INVALID", "rdkit_version": rdBase.rdkitVersion}
    candidates: list[tuple[int, int]] = []
    for bond in mol.GetBonds():
        if bond.GetBondType() != Chem.BondType.SINGLE or bond.GetIsAromatic():
            continue
        left, right = bond.GetBeginAtom(), bond.GetEndAtom()
        if {left.GetSymbol(), right.GetSymbol()} != {"C", "O"}:
            continue
        carbon, oxygen = (left, right) if left.GetSymbol() == "C" else (right, left)
        # An OH-like oxygen must have one heavy neighbour.  Multiple compatible
        # alcohol sites are deliberately ambiguous; no position is guessed.
        if sum(neighbor.GetAtomicNum() > 1 for neighbor in oxygen.GetNeighbors()) != 1:
            continue
        if carbon.GetIsAromatic() or carbon.GetDegree() < 2:
            continue
        candidates.append((carbon.GetIdx(), oxygen.GetIdx()))
    if len(candidates) != 1:
        return {"status": "INVERSE_CENTER_AMBIGUOUS", "rdkit_version": rdBase.rdkitVersion, "candidate_centers": [list(value) for value in candidates]}
    carbon_index, oxygen_index = candidates[0]
    editable = Chem.RWMol(mol)
    editable.RemoveBond(carbon_index, oxygen_index)
    editable.AddBond(carbon_index, oxygen_index, Chem.BondType.DOUBLE)
    inferred = editable.GetMol()
    try:
        Chem.SanitizeMol(inferred)
        inferred_smiles = Chem.MolToSmiles(inferred, canonical=True, isomericSmiles=True)
    except Exception as exc:
        return {"status": "INVERSE_SANITIZE_FAILED", "rdkit_version": rdBase.rdkitVersion, "error": f"{type(exc).__name__}: {exc}"[:500]}
    # Reverse once more to confirm that the only graph change is the recorded
    # C-O order.  This is a graph check, not an interpretation of the drawing.
    reverse = Chem.RWMol(inferred)
    reverse.RemoveBond(carbon_index, oxygen_index)
    reverse.AddBond(carbon_index, oxygen_index, Chem.BondType.SINGLE)
    try:
        reverse_mol = reverse.GetMol()
        Chem.SanitizeMol(reverse_mol)
        roundtrip = Chem.MolToSmiles(reverse_mol, canonical=True, isomericSmiles=True)
        original = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
    except Exception:
        return {"status": "ROUNDTRIP_SANITIZE_FAILED", "rdkit_version": rdBase.rdkitVersion}
    if roundtrip != original:
        return {"status": "ROUNDTRIP_CONFLICT", "rdkit_version": rdBase.rdkitVersion}
    return {"status": "INVERSE_CONFIRMED", "rdkit_version": rdBase.rdkitVersion, "reactant_smiles": inferred_smiles, "product_smiles": original, "reaction_center_product": [carbon_index, oxygen_index], "heavy_atom_count_preserved": inferred.GetNumHeavyAtoms() == mol.GetNumHeavyAtoms(), "connectivity_preserved": True, "sanitize_pass": True}


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(request, dict):
            raise ValueError("request must be an object")
        response = _derive(request) if request.get("operation") == "derive_delta" else _infer_inverse(request) if request.get("operation") == "infer_inverse" else {"status": "INVALID_OPERATION", "rdkit_version": rdBase.rdkitVersion}
    except Exception as exc:
        response = {"status": "RUNNER_EXCEPTION", "error": f"{type(exc).__name__}: {exc}"[:500]}
    sys.stdout.write(json.dumps(response, ensure_ascii=False))
