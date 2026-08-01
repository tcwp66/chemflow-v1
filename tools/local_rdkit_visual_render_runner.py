"""Pinned RDKit 2D renderer for the visual-review stage.

The process is deliberately narrow: it renders an already-selected canonical
SMILES and returns PNG bytes.  It never changes the molecular graph or makes a
release decision.
"""

from __future__ import annotations

import base64
import io
import json
import sys
from typing import Any

from rdkit import Chem, rdBase
from rdkit.Chem import Draw, rdDepictor


def _bond_kind(bond: Chem.Bond) -> str:
    if bond.GetIsAromatic():
        return "AROMATIC"
    return str(bond.GetBondType())


def _audit_summary(mol: Chem.Mol) -> dict[str, object]:
    """Return deterministic graph facts for review; never alter the molecule."""
    ring_info = mol.GetRingInfo()
    atom_rings = list(ring_info.AtomRings())
    bond_rings = list(ring_info.BondRings())
    rings: list[dict[str, object]] = []
    substitution_positions: list[dict[str, object]] = []
    for index, atom_indices in enumerate(atom_rings):
        bond_indices = bond_rings[index] if index < len(bond_rings) else ()
        atoms = [mol.GetAtomWithIdx(atom_index) for atom_index in atom_indices]
        bonds = [mol.GetBondWithIdx(bond_index) for bond_index in bond_indices]
        is_aromatic = bool(atoms) and all(atom.GetIsAromatic() for atom in atoms) and all(bond.GetIsAromatic() for bond in bonds)
        rings.append(
            {
                "ring_id": f"ring_{index + 1}",
                "size": len(atom_indices),
                "atom_indices": list(atom_indices),
                "is_aromatic": is_aromatic,
                "explicit_double_bond_count": sum(1 for bond in bonds if not bond.GetIsAromatic() and bond.GetBondType() == Chem.BondType.DOUBLE),
                "aromatic_bond_count": sum(1 for bond in bonds if bond.GetIsAromatic()),
                "bond_types": [_bond_kind(bond) for bond in bonds],
            }
        )
        ring_atom_set = set(atom_indices)
        for position, atom_index in enumerate(atom_indices, start=1):
            atom = mol.GetAtomWithIdx(atom_index)
            external = []
            for bond in atom.GetBonds():
                other_index = bond.GetOtherAtomIdx(atom_index)
                if other_index not in ring_atom_set:
                    other = mol.GetAtomWithIdx(other_index)
                    external.append({"atom_index": other_index, "element": other.GetSymbol(), "bond_type": _bond_kind(bond)})
            if external:
                substitution_positions.append({"ring_id": f"ring_{index + 1}", "ring_position": position, "atom_index": atom_index, "ring_atom_element": atom.GetSymbol(), "external_neighbors": external})
    element_counts: dict[str, int] = {}
    for atom in mol.GetAtoms():
        element_counts[atom.GetSymbol()] = element_counts.get(atom.GetSymbol(), 0) + 1
    stereo_atoms = [atom.GetIdx() for atom in mol.GetAtoms() if atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED]
    stereo_bonds = [bond.GetIdx() for bond in mol.GetBonds() if bond.GetStereo() != Chem.BondStereo.STEREONONE]
    return {
        "atom_count": mol.GetNumAtoms(),
        "bond_count": mol.GetNumBonds(),
        "ring_count": len(atom_rings),
        "ring_sizes": [len(item) for item in atom_rings],
        "aromatic_ring_count": sum(1 for ring in rings if ring["is_aromatic"]),
        "rings": rings,
        "explicit_double_bond_count": sum(1 for bond in mol.GetBonds() if not bond.GetIsAromatic() and bond.GetBondType() == Chem.BondType.DOUBLE),
        "aromatic_bond_count": sum(1 for bond in mol.GetBonds() if bond.GetIsAromatic()),
        "elements": dict(sorted(element_counts.items())),
        "substitution_positions": substitution_positions,
        "stereo": {"atom_indices": stereo_atoms, "bond_indices": stereo_bonds, "has_stereo_marking": bool(stereo_atoms or stereo_bonds)},
    }


def render_structure(request: dict[str, Any]) -> dict[str, object]:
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
        rdDepictor.Compute2DCoords(mol)
        image = Draw.MolToImage(mol, size=(int(request.get("width", 900)), int(request.get("height", 650))), kekulize=True)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return {
            "status": "SUCCESS",
            "png_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
            "width": image.width,
            "height": image.height,
            "audit_summary": _audit_summary(mol),
        }
    except Exception as exc:
        return {"status": "FAILED", "error_code": "RDKIT_RENDER_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]}


def main() -> int:
    try:
        request = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_JSON", "error_message": str(exc)}))
        return 0
    if not isinstance(request, dict) or request.get("operation") != "render_structure":
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_REQUEST", "error_message": "operation must be render_structure."}))
        return 0
    response = render_structure(request)
    response["rdkit_version"] = rdBase.rdkitVersion
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
