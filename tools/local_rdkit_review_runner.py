"""Pinned-RDKit candidate analysis and 2D backrender runner.

The runner accepts only candidate strings.  It parses and compares them but
never repairs a string or chooses a candidate.
"""

from __future__ import annotations

import base64
import io
import json
import sys
from collections import Counter
from typing import Any

from rdkit import Chem, rdBase
from rdkit.Chem import Draw, rdMolDescriptors


def _bond_signature(mol: Chem.Mol) -> list[tuple[str, str, str, bool]]:
    rows = []
    for bond in mol.GetBonds():
        left = bond.GetBeginAtom().GetSymbol()
        right = bond.GetEndAtom().GetSymbol()
        rows.append(tuple(sorted((left, right))) + (str(bond.GetBondType()), bool(bond.GetIsAromatic())))
    return sorted(rows)


def _stereo_signature(mol: Chem.Mol) -> dict[str, Any]:
    centers = sorted((int(index), str(label)) for index, label in Chem.FindMolChiralCenters(mol, includeUnassigned=True, includeCIP=True))
    double_bonds = sorted((bond.GetBeginAtomIdx(), bond.GetEndAtomIdx(), str(bond.GetStereo())) for bond in mol.GetBonds() if bond.GetBondType() == Chem.BondType.DOUBLE and bond.GetStereo() != Chem.BondStereo.STEREONONE)
    return {"chiral_centers": centers, "double_bonds": double_bonds}


def _render_png(mol: Chem.Mol) -> str:
    image = Draw.MolToImage(mol, size=(420, 300), kekulize=False)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _analyze(candidate: dict[str, Any]) -> dict[str, Any]:
    candidate_id = str(candidate.get("candidate_id") or "unknown")
    raw_smiles = candidate.get("raw_smiles")
    if not isinstance(raw_smiles, str) or not raw_smiles.strip():
        return {"candidate_id": candidate_id, "raw_smiles": raw_smiles if isinstance(raw_smiles, str) else None, "parse_pass": False, "parse_error": "RAW_SMILES_MISSING", "canonical_smiles": None, "canonical_no_stereo": None, "molecular_formula": None, "heavy_atom_count": None, "component_count": None, "formal_charge": None, "bond_signature": [], "aromatic_atom_count": None, "isotopes": [], "stereo_signature": {"chiral_centers": [], "double_bonds": []}, "anomaly_codes": [], "backrender_png_base64": None}
    try:
        mol = Chem.MolFromSmiles(raw_smiles, sanitize=True)
    except Exception as exc:
        mol = None
        parse_error = f"{type(exc).__name__}: {exc}"
    else:
        parse_error = "RDKit_PARSE_FAILED" if mol is None else None
    if mol is None:
        return {"candidate_id": candidate_id, "raw_smiles": raw_smiles, "parse_pass": False, "parse_error": parse_error, "canonical_smiles": None, "canonical_no_stereo": None, "molecular_formula": None, "heavy_atom_count": None, "component_count": None, "formal_charge": None, "bond_signature": [], "aromatic_atom_count": None, "isotopes": [], "stereo_signature": {"chiral_centers": [], "double_bonds": []}, "anomaly_codes": _anomalies(raw_smiles, None), "backrender_png_base64": None}
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return {
        "candidate_id": candidate_id,
        "raw_smiles": raw_smiles,
        "parse_pass": True,
        "parse_error": None,
        "canonical_smiles": Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True),
        "canonical_no_stereo": Chem.MolToSmiles(mol, canonical=True, isomericSmiles=False),
        "molecular_formula": rdMolDescriptors.CalcMolFormula(mol),
        "heavy_atom_count": int(mol.GetNumHeavyAtoms()),
        "component_count": len(Chem.GetMolFrags(mol)),
        "formal_charge": sum(atom.GetFormalCharge() for atom in mol.GetAtoms()),
        "atom_elements": sorted(Counter(atom.GetSymbol() for atom in mol.GetAtoms()).items()),
        "bond_signature": _bond_signature(mol),
        "aromatic_atom_count": sum(atom.GetIsAromatic() for atom in mol.GetAtoms()),
        "isotopes": sorted((atom.GetSymbol(), atom.GetIsotope()) for atom in mol.GetAtoms() if atom.GetIsotope()),
        "stereo_signature": _stereo_signature(mol),
        "anomaly_codes": _anomalies(raw_smiles, mol),
        "backrender_png_base64": _render_png(mol),
    }


def _anomalies(raw_smiles: str, mol: Chem.Mol | None) -> list[str]:
    values: list[str] = []
    if "[Pb]" in raw_smiles or (mol is not None and any(atom.GetSymbol() == "Pb" for atom in mol.GetAtoms())):
        values.append("ABNORMAL_ELEMENT_PB_POSSIBLE_PH")
    if mol is not None and any(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms()):
        values.append("WILDCARD_ATOM_PRESENT")
    if any(token in raw_smiles for token in ("Ph", "Me", "OMe", "CF3", "Boc", "Mes")):
        values.append("UNEXPANDED_ABBREVIATION_TOKEN")
    return values


def _pair(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    if not left["parse_pass"] or not right["parse_pass"]:
        return {"both_parse": False, "strict_equal": False, "connectivity_equal": False, "stereo_equal": False, "formal_charge_equal": False, "bond_signature_equal": False, "aromaticity_equal": False, "isotope_equal": False, "component_count_equal": False}
    strict = left["canonical_smiles"] == right["canonical_smiles"]
    connectivity = left["canonical_no_stereo"] == right["canonical_no_stereo"]
    return {
        "both_parse": True,
        "strict_equal": strict,
        "connectivity_equal": connectivity,
        "stereo_equal": left["stereo_signature"] == right["stereo_signature"],
        "formal_charge_equal": left["formal_charge"] == right["formal_charge"],
        "bond_signature_equal": left["bond_signature"] == right["bond_signature"],
        "aromaticity_equal": left["aromatic_atom_count"] == right["aromatic_atom_count"],
        "isotope_equal": left["isotopes"] == right["isotopes"],
        "component_count_equal": left["component_count"] == right["component_count"],
    }


def main() -> int:
    payload = json.loads(sys.stdin.read())
    candidates = payload.get("candidates")
    if not isinstance(candidates, list):
        raise SystemExit("candidates must be an array")
    analyzed = [_analyze(item) for item in candidates if isinstance(item, dict)]
    pair = _pair(analyzed[0], analyzed[1]) if len(analyzed) >= 2 else None
    print(json.dumps({"status": "SUCCESS", "rdkit_version": rdBase.rdkitVersion, "candidates": analyzed, "pair_comparison": pair}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
