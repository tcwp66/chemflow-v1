"""Pinned RDKit stereochemistry audit and stereochemical 2D renderer.

The worker accepts a frozen selected SMILES and returns computed diagnostics.
It never writes a normalized SMILES, changes a graph, or decides release.
"""

from __future__ import annotations

import base64
import io
import json
import sys
from typing import Any

from rdkit import Chem, rdBase
from rdkit.Chem import Draw, rdDepictor


def _stereo_type(mol: Chem.Mol, centers: list[dict[str, object]], bonds: list[dict[str, object]]) -> str:
    if centers:
        return "TETRAHEDRAL"
    if bonds:
        return "DOUBLE_BOND"
    return "NONE"


def audit_stereo(request: dict[str, Any]) -> dict[str, object]:
    smiles = request.get("canonical_smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        return {"status": "FAILED", "error_code": "CANONICAL_SMILES_MISSING", "error_message": "canonical_smiles must be a non-empty string."}
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception as exc:
        return {"status": "FAILED", "error_code": "RDKIT_PARSE_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]}
    if mol is None:
        return {"status": "FAILED", "error_code": "RDKIT_PARSE_FAILED", "error_message": "RDKit could not parse canonical_smiles."}
    try:
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        potential = Chem.FindMolChiralCenters(mol, includeUnassigned=True, includeCIP=True)
        assigned: list[dict[str, object]] = []
        unassigned: list[dict[str, object]] = []
        for atom_index, descriptor in potential:
            entry = {"atom_index": int(atom_index), "descriptor": str(descriptor)}
            (unassigned if descriptor == "?" else assigned).append(entry)
        double_bonds: list[dict[str, object]] = []
        potential_double_bonds: list[dict[str, object]] = []
        for bond in mol.GetBonds():
            if bond.GetBondType() != Chem.BondType.DOUBLE:
                continue
            stereo = str(bond.GetStereo())
            descriptor = "E" if stereo == "STEREOE" else "Z" if stereo == "STEREOZ" else None
            if descriptor is not None:
                double_bonds.append({"bond_index": int(bond.GetIdx()), "begin_atom_index": int(bond.GetBeginAtomIdx()), "end_atom_index": int(bond.GetEndAtomIdx()), "descriptor": descriptor})
            # RDKit's configured stereo is separate from whether a double
            # bond could carry E/Z. This is a read-only risk signal for the
            # evidence gate; it never adds stereochemistry to a molecule.
            begin = bond.GetBeginAtom()
            end = bond.GetEndAtom()
            begin_neighbors = [atom.GetIdx() for atom in begin.GetNeighbors() if atom.GetIdx() != end.GetIdx()]
            end_neighbors = [atom.GetIdx() for atom in end.GetNeighbors() if atom.GetIdx() != begin.GetIdx()]
            if begin_neighbors and end_neighbors:
                potential_double_bonds.append({"bond_index": int(bond.GetIdx()), "begin_atom_index": int(begin.GetIdx()), "end_atom_index": int(end.GetIdx()), "descriptor": descriptor})
        rdDepictor.Compute2DCoords(mol)
        options = Draw.MolDrawOptions()
        options.addStereoAnnotation = True
        options.addAtomIndices = True
        image = Draw.MolToImage(mol, size=(int(request.get("width", 900)), int(request.get("height", 650))), kekulize=True, options=options)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return {
            "status": "SUCCESS", "rdkit_version": rdBase.rdkitVersion, "potential_stereocenters": [{"atom_index": int(index), "descriptor": str(descriptor)} for index, descriptor in potential],
            "assigned_stereocenters": assigned, "unassigned_stereocenters": unassigned, "double_bonds": double_bonds,
            "potential_double_bonds": potential_double_bonds,
            "stereo_type": _stereo_type(mol, assigned + unassigned, double_bonds), "png_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
        }
    except Exception as exc:
        return {"status": "FAILED", "error_code": "RDKIT_STEREO_AUDIT_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]}


def main() -> int:
    try:
        request = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_JSON", "error_message": str(exc)}))
        return 0
    if not isinstance(request, dict) or request.get("operation") != "audit_stereo":
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_REQUEST", "error_message": "operation must be audit_stereo."}))
        return 0
    result = audit_stereo(request)
    result.setdefault("rdkit_version", rdBase.rdkitVersion)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
