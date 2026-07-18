"""Pinned RDKit validator used by the public validation adapter.

The runner parses and reports; it never edits, repairs, deletes, expands, or
selects a SMILES string.  It is intentionally a JSON stdin/stdout process so
the workflow can keep its RDKit version and environment explicit.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from typing import Any

from rdkit import Chem, rdBase
from rdkit.Chem import inchi, rdFMCS, rdMolDescriptors


METAL_ATOMIC_NUMBERS = {
    3, 4, 11, 12, 13, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30,
    31, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 55, 56,
    57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69, 70, 71, 72, 73,
    74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84, 87, 88, 89, 90, 91, 92,
}

SANITIZE_PHASES = (
    ("SANITIZE_PROPERTIES", Chem.SanitizeFlags.SANITIZE_PROPERTIES),
    ("SANITIZE_SYMMRINGS", Chem.SanitizeFlags.SANITIZE_SYMMRINGS),
    ("SANITIZE_KEKULIZE", Chem.SanitizeFlags.SANITIZE_KEKULIZE),
    ("SANITIZE_FINDRADICALS", Chem.SanitizeFlags.SANITIZE_FINDRADICALS),
    ("SANITIZE_SETAROMATICITY", Chem.SanitizeFlags.SANITIZE_SETAROMATICITY),
    ("SANITIZE_SETCONJUGATION", Chem.SanitizeFlags.SANITIZE_SETCONJUGATION),
    ("SANITIZE_SETHYBRIDIZATION", Chem.SanitizeFlags.SANITIZE_SETHYBRIDIZATION),
    ("SANITIZE_CLEANUPCHIRALITY", Chem.SanitizeFlags.SANITIZE_CLEANUPCHIRALITY),
    ("SANITIZE_ADJUSTHS", Chem.SanitizeFlags.SANITIZE_ADJUSTHS),
)


def _message(code: str, message: str, severity: str = "WARNING", **details: object) -> dict[str, object]:
    return {"code": code, "message": message, "severity": severity, "details": details}


def _sanitize_steps(mol: Chem.Mol) -> tuple[list[dict[str, object]], bool]:
    rows: list[dict[str, object]] = []
    passed = True
    for name, flag in SANITIZE_PHASES:
        try:
            failed_flag = Chem.SanitizeMol(mol, sanitizeOps=flag, catchErrors=True)
            failed = int(failed_flag) != int(Chem.SanitizeFlags.SANITIZE_NONE)
            rows.append(
                {
                    "step": name,
                    "status": "FAILED" if failed else "PASS",
                    "error_code": str(failed_flag) if failed else None,
                    "message": "RDKit reported a sanitize failure for this phase." if failed else None,
                }
            )
            passed = passed and not failed
        except Exception as exc:  # A diagnostic only; no retry or repair follows.
            rows.append(
                {
                    "step": name,
                    "status": "FAILED",
                    "error_code": type(exc).__name__,
                    "message": str(exc)[:500],
                }
            )
            passed = False
    return rows, passed


def _component_details(mol: Chem.Mol) -> tuple[list[dict[str, object]], list[tuple[int, ...]]]:
    fragments = list(Chem.GetMolFrags(mol, asMols=False, sanitizeFrags=False))
    details: list[dict[str, object]] = []
    for indices in fragments:
        atoms = [mol.GetAtomWithIdx(index) for index in indices]
        details.append(
            {
                "atom_count": len(indices),
                "heavy_atom_count": sum(atom.GetAtomicNum() > 1 for atom in atoms),
                "formal_charge": sum(atom.GetFormalCharge() for atom in atoms),
                "elements": dict(sorted(Counter(atom.GetSymbol() for atom in atoms).items())),
            }
        )
    return details, fragments


def _potential_stereo(mol: Chem.Mol) -> dict[str, object]:
    rows: list[dict[str, str]] = []
    try:
        for item in Chem.FindPotentialStereo(mol):
            rows.append(
                {
                    "type": str(getattr(item, "type", "UNKNOWN")),
                    "specified": str(getattr(item, "specified", "UNKNOWN")),
                    "descriptor": str(getattr(item, "descriptor", "UNKNOWN")),
                }
            )
    except Exception:
        rows = []
    centers: list[tuple[int, str]] = []
    try:
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        centers = sorted((int(index), str(label)) for index, label in Chem.FindMolChiralCenters(mol, includeUnassigned=True, includeCIP=True))
    except Exception:
        pass
    double_bonds = sorted(
        (bond.GetBeginAtomIdx(), bond.GetEndAtomIdx(), str(bond.GetStereo()))
        for bond in mol.GetBonds()
        if bond.GetBondType() == Chem.BondType.DOUBLE
    )
    return {"potential": rows, "chiral_centers": centers, "double_bonds": double_bonds}


def _safe_formula(mol: Chem.Mol) -> str | None:
    try:
        return rdMolDescriptors.CalcMolFormula(mol)
    except Exception:
        return None


def _safe_inchi(mol: Chem.Mol, enabled: bool) -> tuple[str | None, str | None]:
    if not enabled:
        return None, None
    try:
        value = inchi.MolToInchi(mol)
        return value, inchi.InchiToInchiKey(value)
    except Exception:
        return None, None


def validate_structure(request: dict[str, Any]) -> dict[str, object]:
    raw_smiles = request.get("original_smiles")
    if not isinstance(raw_smiles, str) or not raw_smiles.strip():
        return {
            "status": "SUCCESS",
            "parse_pass": False,
            "parse_error": "RAW_SMILES_MISSING",
            "sanitize_pass": False,
            "sanitize_steps": [],
            "canonical_smiles_isomeric": None,
            "canonical_smiles_connectivity": None,
            "molecular_formula": None,
            "inchi": None,
            "inchikey": None,
            "formal_charge": None,
            "heavy_atom_count": None,
            "fragment_count": None,
            "element_counts": {},
            "components": [],
            "dummy_atom_count": 0,
            "radical_electron_count": 0,
            "metal_elements": [],
            "stereo": {"potential": [], "chiral_centers": [], "double_bonds": []},
            "messages": [_message("RAW_SMILES_MISSING", "No selected raw SMILES was supplied.", "ERROR")],
        }
    try:
        mol = Chem.MolFromSmiles(raw_smiles, sanitize=False)
    except Exception as exc:
        mol = None
        parse_error = f"{type(exc).__name__}: {exc}"
    else:
        parse_error = "RDKit_PARSE_FAILED" if mol is None else None
    if mol is None:
        return {
            "status": "SUCCESS",
            "parse_pass": False,
            "parse_error": parse_error,
            "sanitize_pass": False,
            "sanitize_steps": [],
            "canonical_smiles_isomeric": None,
            "canonical_smiles_connectivity": None,
            "molecular_formula": None,
            "inchi": None,
            "inchikey": None,
            "formal_charge": None,
            "heavy_atom_count": None,
            "fragment_count": None,
            "element_counts": {},
            "components": [],
            "dummy_atom_count": 0,
            "radical_electron_count": 0,
            "metal_elements": [],
            "stereo": {"potential": [], "chiral_centers": [], "double_bonds": []},
            "messages": [_message("RDKit_PARSE_FAILED", "RDKit could not parse the supplied raw SMILES.", "ERROR", parse_error=parse_error)],
        }
    sanitize_steps, sanitize_pass = _sanitize_steps(mol)
    elements = Counter(atom.GetSymbol() for atom in mol.GetAtoms())
    components, _ = _component_details(mol)
    dummy_atoms = sum(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms())
    radicals = sum(atom.GetNumRadicalElectrons() for atom in mol.GetAtoms())
    metals = sorted({atom.GetSymbol() for atom in mol.GetAtoms() if atom.GetAtomicNum() in METAL_ATOMIC_NUMBERS})
    messages: list[dict[str, object]] = []
    if dummy_atoms:
        messages.append(_message("WILDCARD_ATOM_PRESENT", "RDKit parsed one or more dummy atoms; the graph was not rewritten.", "WARNING", count=dummy_atoms))
    if radicals:
        messages.append(_message("RADICAL_ELECTRONS_PRESENT", "RDKit reports radical electrons.", "WARNING", count=radicals))
    if metals:
        messages.append(_message("METAL_ELEMENTS_PRESENT", "RDKit reports metal element(s); complete sanitization may not be applicable.", "WARNING", elements=metals))
    canonical_isomeric: str | None
    canonical_connectivity: str | None
    try:
        canonical_isomeric = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
        canonical_connectivity = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=False)
    except Exception as exc:
        canonical_isomeric = None
        canonical_connectivity = None
        messages.append(_message("NORMALIZATION_FAILED", "RDKit could not serialize a canonical SMILES.", "WARNING", error=f"{type(exc).__name__}: {exc}"))
    formula = _safe_formula(mol)
    inchi_value, inchikey = _safe_inchi(mol, bool(request.get("emit_inchi", True)) and sanitize_pass)
    return {
        "status": "SUCCESS",
        "parse_pass": True,
        "parse_error": None,
        "sanitize_pass": sanitize_pass,
        "sanitize_steps": sanitize_steps,
        "canonical_smiles_isomeric": canonical_isomeric,
        "canonical_smiles_connectivity": canonical_connectivity,
        "molecular_formula": formula,
        "inchi": inchi_value,
        "inchikey": inchikey,
        "formal_charge": sum(atom.GetFormalCharge() for atom in mol.GetAtoms()),
        "heavy_atom_count": sum(atom.GetAtomicNum() > 1 for atom in mol.GetAtoms()),
        "fragment_count": len(components),
        "element_counts": dict(sorted(elements.items())),
        "components": components,
        "dummy_atom_count": dummy_atoms,
        "radical_electron_count": radicals,
        "metal_elements": metals,
        "stereo": _potential_stereo(mol),
        "messages": messages,
    }


def _bond_record(mol: Chem.Mol, left: int, right: int, bond: Chem.Bond) -> dict[str, object]:
    return {
        "atoms": [left, right],
        "elements": [mol.GetAtomWithIdx(left).GetSymbol(), mol.GetAtomWithIdx(right).GetSymbol()],
        "bond_type": str(bond.GetBondType()),
        "is_aromatic": bool(bond.GetIsAromatic()),
    }


def _combined_mol(smiles: str) -> Chem.Mol | None:
    try:
        return Chem.MolFromSmiles(smiles, sanitize=True)
    except Exception:
        return None


def validate_reaction(request: dict[str, Any]) -> dict[str, object]:
    reactant_smiles = request.get("reactant_smiles")
    product_smiles = request.get("product_smiles")
    if not isinstance(reactant_smiles, str) or not isinstance(product_smiles, str):
        return {"status": "FAILED", "error_code": "REACTION_SMILES_MISSING", "error_message": "Reactant or product canonical SMILES is missing."}
    reactant = _combined_mol(reactant_smiles)
    product = _combined_mol(product_smiles)
    if reactant is None or product is None:
        return {"status": "FAILED", "error_code": "REACTION_PARSE_FAILED", "error_message": "RDKit could not parse a canonical reaction-side SMILES."}
    timeout = max(1, int(request.get("mcs_timeout_seconds", 15)))
    try:
        mcs = rdFMCS.FindMCS(
            [reactant, product],
            timeout=timeout,
            atomCompare=rdFMCS.AtomCompare.CompareElements,
            # Bond-order-insensitive MCS makes redox/hydrogenation changes
            # visible as a mapped C=C -> C-C order change.  The individual
            # bonds are compared again below; this does not assert identity.
            bondCompare=rdFMCS.BondCompare.CompareAny,
            ringMatchesRingOnly=True,
            completeRingsOnly=False,
            matchValences=False,
        )
        pattern = Chem.MolFromSmarts(mcs.smartsString) if mcs.smartsString else None
        reactant_matches = reactant.GetSubstructMatches(pattern, uniquify=True, maxMatches=2) if pattern is not None else ()
        product_matches = product.GetSubstructMatches(pattern, uniquify=True, maxMatches=2) if pattern is not None else ()
        reactant_match = reactant_matches[0] if reactant_matches else ()
        product_match = product_matches[0] if product_matches else ()
    except Exception as exc:
        return {"status": "FAILED", "error_code": "MCS_FAILED", "error_message": f"{type(exc).__name__}: {exc}"[:500]}
    if len(reactant_match) != len(product_match):
        return {"status": "FAILED", "error_code": "MAPPING_FAILED", "error_message": "MCS did not produce equal reactant/product match lengths."}
    atom_map = {int(left): int(right) for left, right in zip(reactant_match, product_match, strict=True)}
    inverse_map = {value: key for key, value in atom_map.items()}
    reactant_bonds: dict[tuple[int, int], Chem.Bond] = {}
    for bond in reactant.GetBonds():
        left, right = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if left in atom_map and right in atom_map:
            reactant_bonds[tuple(sorted((left, right)))] = bond
    product_bonds: dict[tuple[int, int], Chem.Bond] = {}
    for bond in product.GetBonds():
        left, right = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if left in inverse_map and right in inverse_map:
            product_bonds[tuple(sorted((inverse_map[left], inverse_map[right])))] = bond
    broken: list[dict[str, object]] = []
    formed: list[dict[str, object]] = []
    order_changes: list[dict[str, object]] = []
    for key, bond in reactant_bonds.items():
        other = product_bonds.get(key)
        if other is None:
            broken.append(_bond_record(reactant, key[0], key[1], bond))
        elif str(bond.GetBondType()) != str(other.GetBondType()) or bool(bond.GetIsAromatic()) != bool(other.GetIsAromatic()):
            order_changes.append(
                {
                    "reactant_atoms": list(key),
                    "product_atoms": [atom_map[key[0]], atom_map[key[1]]],
                    "reactant_bond_type": str(bond.GetBondType()),
                    "product_bond_type": str(other.GetBondType()),
                    "reactant_aromatic": bool(bond.GetIsAromatic()),
                    "product_aromatic": bool(other.GetIsAromatic()),
                }
            )
    for key, bond in product_bonds.items():
        if key not in reactant_bonds:
            product_left, product_right = atom_map[key[0]], atom_map[key[1]]
            formed.append(_bond_record(product, product_left, product_right, bond))
    reactant_unmapped = [atom for atom in reactant.GetAtoms() if atom.GetIdx() not in atom_map and atom.GetAtomicNum() > 1]
    product_unmapped = [atom for atom in product.GetAtoms() if atom.GetIdx() not in inverse_map and atom.GetAtomicNum() > 1]
    added = Counter(atom.GetSymbol() for atom in product_unmapped)
    removed = Counter(atom.GetSymbol() for atom in reactant_unmapped)
    total_heavy = max(
        sum(atom.GetAtomicNum() > 1 for atom in reactant.GetAtoms()),
        sum(atom.GetAtomicNum() > 1 for atom in product.GetAtoms()),
        1,
    )
    mapped_heavy = sum(reactant.GetAtomWithIdx(index).GetAtomicNum() > 1 for index in atom_map)
    reactant_elements = Counter(atom.GetSymbol() for atom in reactant.GetAtoms() if atom.GetAtomicNum() > 1)
    product_elements = Counter(atom.GetSymbol() for atom in product.GetAtoms() if atom.GetAtomicNum() > 1)
    element_delta = {element: product_elements.get(element, 0) - reactant_elements.get(element, 0) for element in sorted(set(reactant_elements) | set(product_elements))}
    return {
        "status": "SUCCESS",
        "mcs_atom_count": len(atom_map),
        "mapped_atom_fraction": round(mapped_heavy / total_heavy, 6),
        "bonds_broken": broken,
        "bonds_formed": formed,
        "bond_order_changes": order_changes,
        "atoms_added": dict(sorted(added.items())),
        "atoms_removed": dict(sorted(removed.items())),
        "heavy_atom_delta": element_delta,
        "reaction_center_count": len({atom for row in broken for atom in row["atoms"]} | {atom for row in formed for atom in row["atoms"]} | {atom for row in order_changes for atom in row["reactant_atoms"]}),
        "atom_mapping": [{"reactant_atom": left, "product_atom": right} for left, right in sorted(atom_map.items())],
        "mapping_ambiguous": len(reactant_matches) > 1 or len(product_matches) > 1,
    }


def main() -> int:
    try:
        request = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_JSON", "error_message": str(exc)}))
        return 0
    if not isinstance(request, dict):
        print(json.dumps({"status": "FAILED", "error_code": "INVALID_REQUEST", "error_message": "Request must be an object."}))
        return 0
    operation = request.get("operation")
    if operation == "validate_structure":
        result = validate_structure(request)
    elif operation == "validate_reaction":
        result = validate_reaction(request)
    else:
        result = {"status": "FAILED", "error_code": "UNSUPPORTED_OPERATION", "error_message": "operation must be validate_structure or validate_reaction."}
    result["rdkit_version"] = rdBase.rdkitVersion
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
