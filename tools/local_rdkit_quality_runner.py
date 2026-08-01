"""Pinned RDKit runner for objective structure deltas, reaction mapping and CIP assignment."""

from __future__ import annotations

from collections import Counter, deque
import hashlib
import json
import sys
from typing import Any

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import AllChem, Descriptors, rdFMCS, rdMolDescriptors
from rdkit.Chem.Scaffolds import MurckoScaffold


_FUNCTIONAL_GROUPS = {
    "carbonyl": "[CX3]=[OX1]",
    "aldehyde": "[CX3H1](=O)[#6,H]",
    "ketone": "[#6][CX3](=O)[#6]",
    "carboxylic_acid": "[CX3](=O)[OX2H1]",
    "ester": "[CX3](=O)[OX2][#6]",
    "amide": "[CX3](=O)[NX3]",
    "alcohol": "[OX2H][#6]",
    "ether": "[OD2]([#6])[#6]",
    "alkene": "[CX3]=[CX3]",
    "alkyne": "[CX2]#[CX2]",
    "halide": "[F,Cl,Br,I]",
    "boron": "[B]",
    "silicon": "[Si]",
}
_PROTECTING_GROUPS = {
    "Boc": "CC(C)(C)OC(=O)N",
    "Cbz": "O=C(OCc1ccccc1)N",
    "benzyl_ether": "[OX2]Cc1ccccc1",
    "PMB_ether": "[OX2]Cc1ccc(OC)cc1",
    "TBS_or_TBDMS": "[OX2][Si](C)(C)C(C)(C)C",
    "TMS": "[OX2][Si](C)(C)C",
}
_ATTACHMENT_PATTERNS = {
    "naphthalen-1-yl": "[!a]-c1cccc2ccccc12",
    "naphthalen-2-yl": "[!a]-c1ccc2ccccc2c1",
    "phenanthren-9-yl": "[!a]-c1c2ccccc2cc2ccccc12",
}


def _mol(smiles: str) -> Chem.Mol:
    mol = Chem.MolFromSmiles(smiles, sanitize=True)
    if mol is None:
        raise ValueError("RDKIT_PARSE_FAILED")
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return mol


def _longest_acyclic_carbon_chain(mol: Chem.Mol) -> int:
    carbon = {atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 6}
    adjacency = {index: [] for index in carbon}
    for bond in mol.GetBonds():
        left, right = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if left in carbon and right in carbon and not bond.IsInRing():
            adjacency[left].append(right)
            adjacency[right].append(left)
    longest = 1 if carbon else 0
    seen: set[int] = set()
    for root in sorted(carbon):
        if root in seen:
            continue
        component: list[int] = []
        queue = [root]
        seen.add(root)
        while queue:
            node = queue.pop()
            component.append(node)
            for neighbor in adjacency[node]:
                if neighbor not in seen:
                    seen.add(neighbor)
                    queue.append(neighbor)
        for start in component:
            distances = {start: 0}
            pending = deque([start])
            while pending:
                node = pending.popleft()
                for neighbor in adjacency[node]:
                    if neighbor not in distances:
                        distances[neighbor] = distances[node] + 1
                        pending.append(neighbor)
            longest = max(longest, max(distances.values(), default=0) + 1)
    return longest


def _counts(mol: Chem.Mol, patterns: dict[str, str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for name, smarts in patterns.items():
        query = Chem.MolFromSmarts(smarts)
        result[name] = len(mol.GetSubstructMatches(query, uniquify=True)) if query is not None else 0
    return result


def _attachment_classes(mol: Chem.Mol) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, smarts in _ATTACHMENT_PATTERNS.items():
        query = Chem.MolFromSmarts(smarts)
        if query is None:
            continue
        for match in mol.GetSubstructMatches(query, uniquify=True):
            row = {
                "attachment_class": name,
                "external_atom_index": int(match[0]),
                "aromatic_attachment_atom_index": int(match[1]),
            }
            if row not in rows:
                rows.append(row)
    phenanthrene_external = {
        row["external_atom_index"] for row in rows if row["attachment_class"].startswith("phenanthren-")
    }
    rows = [
        row
        for row in rows
        if not (
            row["attachment_class"].startswith("naphthalen-")
            and row["external_atom_index"] in phenanthrene_external
        )
    ]
    return sorted(rows, key=lambda row: (row["attachment_class"], row["external_atom_index"], row["aromatic_attachment_atom_index"]))


def _structure_features(smiles: str) -> dict[str, Any]:
    mol = _mol(smiles)
    ring_sizes = sorted(len(ring) for ring in mol.GetRingInfo().AtomRings())
    carbonyl_carbons: list[int] = []
    carbonyl_query = Chem.MolFromSmarts("[CX3]=[OX1]")
    if carbonyl_query is not None:
        carbonyl_carbons = sorted({int(match[0]) for match in mol.GetSubstructMatches(carbonyl_query)})
    carbonyl_distances: list[int] = []
    for index, left in enumerate(carbonyl_carbons):
        for right in carbonyl_carbons[index + 1:]:
            carbonyl_distances.append(len(Chem.GetShortestPath(mol, left, right)) - 1)
    aromatic_map: list[dict[str, Any]] = []
    ring_membership = Counter(atom for ring in mol.GetRingInfo().AtomRings() for atom in ring)
    for atom in mol.GetAtoms():
        if not atom.GetIsAromatic():
            continue
        for neighbor in atom.GetNeighbors():
            if neighbor.GetIsAromatic():
                continue
            aromatic_map.append({
                "aromatic_atom_index": atom.GetIdx(),
                "external_atom_index": neighbor.GetIdx(),
                "external_element": neighbor.GetSymbol(),
                "fused_ring_atom": ring_membership[atom.GetIdx()] > 1,
            })
    scaffold = MurckoScaffold.GetScaffoldForMol(mol)
    scaffold_smiles = Chem.MolToSmiles(scaffold, canonical=True, isomericSmiles=False) if scaffold.GetNumAtoms() else ""
    fingerprint = AllChem.GetMorganFingerprintAsBitVect(mol, 2, nBits=2048)
    fingerprint_bytes = DataStructs.BitVectToBinaryText(fingerprint)
    return {
        "canonical_smiles": Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True),
        "canonical_smiles_no_stereo": Chem.MolToSmiles(mol, canonical=True, isomericSmiles=False),
        "molecular_formula": rdMolDescriptors.CalcMolFormula(mol),
        "element_counts": dict(sorted(Counter(atom.GetSymbol() for atom in mol.GetAtoms()).items())),
        "exact_mass": Descriptors.ExactMolWt(mol),
        "heavy_atom_count": mol.GetNumHeavyAtoms(),
        "ring_count": len(ring_sizes),
        "ring_size_multiset": ring_sizes,
        "longest_acyclic_carbon_chain": _longest_acyclic_carbon_chain(mol),
        "carbonyl_count": len(carbonyl_carbons),
        "carbonyl_atom_indices": carbonyl_carbons,
        "carbonyl_to_carbonyl_graph_distances": sorted(carbonyl_distances),
        "aromatic_ring_substituent_map": sorted(aromatic_map, key=lambda row: (row["aromatic_atom_index"], row["external_atom_index"])),
        "fused_ring_attachment_atoms": _attachment_classes(mol),
        "key_functional_groups": _counts(mol, _FUNCTIONAL_GROUPS),
        "protecting_groups": _counts(mol, _PROTECTING_GROUPS),
        "murcko_scaffold_smiles": scaffold_smiles,
        "scaffold_fingerprint_sha256": hashlib.sha256(fingerprint_bytes).hexdigest(),
        "chiral_centers": [
            {"atom_index": int(index), "descriptor": str(descriptor)}
            for index, descriptor in Chem.FindMolChiralCenters(mol, includeUnassigned=True, includeCIP=True)
        ],
    }


def _bond_type(mol: Chem.Mol, left: int, right: int) -> str | None:
    bond = mol.GetBondBetweenAtoms(left, right)
    return str(bond.GetBondType()) if bond is not None else None


def _reaction_mapping(payload: dict[str, Any]) -> dict[str, Any]:
    reactant_smiles = payload.get("reactant_smiles")
    product_smiles = payload.get("product_smiles")
    roles = payload.get("reactant_roles")
    if not isinstance(reactant_smiles, list) or not reactant_smiles or not isinstance(product_smiles, list) or not product_smiles:
        raise ValueError("REACTION_SMILES_MISSING")
    roles = roles if isinstance(roles, list) else []
    excluded_roles = {"catalyst", "photocatalyst", "ligand", "base", "solvent", "additive"}
    parsed_reactants: list[tuple[int, str, Chem.Mol]] = []
    for index, smiles in enumerate(reactant_smiles):
        if not isinstance(smiles, str) or not smiles:
            continue
        role = str(roles[index]).casefold() if index < len(roles) else "unknown"
        if role in excluded_roles:
            continue
        parsed_reactants.append((index, role, _mol(smiles)))
    parsed_products = [(index, _mol(smiles)) for index, smiles in enumerate(product_smiles) if isinstance(smiles, str) and smiles]
    if not parsed_reactants or not parsed_products:
        raise ValueError("REACTION_MAIN_PARTICIPANTS_MISSING")
    explicit_substrates = [row for row in parsed_reactants if row[1] in {"substrate", "reactant", "main_reactant"}]
    substrate_index, substrate_role, substrate = max(explicit_substrates or parsed_reactants, key=lambda row: row[2].GetNumHeavyAtoms())
    product_index, product = max(parsed_products, key=lambda row: row[1].GetNumHeavyAtoms())
    mcs = rdFMCS.FindMCS(
        [substrate, product],
        atomCompare=rdFMCS.AtomCompare.CompareElements,
        bondCompare=rdFMCS.BondCompare.CompareOrderExact,
        ringMatchesRingOnly=True,
        completeRingsOnly=False,
        matchValences=True,
        timeout=int(payload.get("mcs_timeout_seconds") or 15),
    )
    query = Chem.MolFromSmarts(mcs.smartsString) if mcs.smartsString else None
    if query is None or mcs.canceled:
        return {
            "mapping_status": "MAPPING_FAILED",
            "role_assignment_status": "PASS" if explicit_substrates else "INSUFFICIENT_EVIDENCE",
            "substrate_reactant_index": substrate_index,
            "product_index": product_index,
            "mapped_atom_ratio": 0.0,
            "mapping_ambiguity_count": 0,
        }
    substrate_matches = substrate.GetSubstructMatches(query, uniquify=True)
    product_matches = product.GetSubstructMatches(query, uniquify=True)
    ambiguity = len(substrate_matches) * len(product_matches)
    if not substrate_matches or not product_matches:
        raise ValueError("MCS_MATCH_MISSING")
    left_match, right_match = substrate_matches[0], product_matches[0]
    mapping = {int(left): int(right) for left, right in zip(left_match, right_match)}
    reverse = {right: left for left, right in mapping.items()}
    formed: list[dict[str, Any]] = []
    broken: list[dict[str, Any]] = []
    order_changes: list[dict[str, Any]] = []
    mapped_left = sorted(mapping)
    for offset, left_a in enumerate(mapped_left):
        for left_b in mapped_left[offset + 1:]:
            right_a, right_b = mapping[left_a], mapping[left_b]
            before = _bond_type(substrate, left_a, left_b)
            after = _bond_type(product, right_a, right_b)
            if before is None and after is not None:
                formed.append({"product_atoms": [right_a, right_b], "bond_type": after})
            elif before is not None and after is None:
                broken.append({"reactant_atoms": [left_a, left_b], "bond_type": before})
            elif before != after:
                order_changes.append({
                    "reactant_atoms": [left_a, left_b],
                    "product_atoms": [right_a, right_b],
                    "before": before,
                    "after": after,
                })
    unmapped_product = sorted(set(range(product.GetNumAtoms())) - set(reverse))
    unmapped_reactant = sorted(set(range(substrate.GetNumAtoms())) - set(mapping))
    Chem.AssignStereochemistry(substrate, cleanIt=True, force=True)
    Chem.AssignStereochemistry(product, cleanIt=True, force=True)
    left_cip = dict(Chem.FindMolChiralCenters(substrate, includeUnassigned=True, includeCIP=True))
    right_cip = dict(Chem.FindMolChiralCenters(product, includeUnassigned=True, includeCIP=True))
    created = [
        {"product_atom": atom, "descriptor": str(right_cip[atom])}
        for atom in sorted(right_cip)
        if atom not in reverse or reverse[atom] not in left_cip
    ]
    destroyed = [
        {"reactant_atom": atom, "descriptor": str(left_cip[atom])}
        for atom in sorted(left_cip)
        if atom not in mapping or mapping[atom] not in right_cip
    ]
    changed = [
        {
            "reactant_atom": left,
            "product_atom": right,
            "before": str(left_cip[left]),
            "after": str(right_cip[right]),
        }
        for left, right in sorted(mapping.items())
        if left in left_cip and right in right_cip and left_cip[left] != right_cip[right]
    ]
    mapped_ratio = len(mapping) / max(1, product.GetNumHeavyAtoms())
    return {
        "mapping_status": "MAPPING_AMBIGUOUS" if ambiguity > 1 else "MAPPING_CONFIRMED",
        "role_assignment_status": "PASS" if explicit_substrates else "INSUFFICIENT_EVIDENCE",
        "substrate_reactant_index": substrate_index,
        "substrate_role": substrate_role,
        "product_index": product_index,
        "mapped_atom_ratio": mapped_ratio,
        "mapped_atom_count": len(mapping),
        "mapping_ambiguity_count": ambiguity,
        "atom_map": [{"reactant_atom": left, "product_atom": right} for left, right in sorted(mapping.items())],
        "formed_bonds": formed,
        "broken_bonds": broken,
        "bond_order_changes": order_changes,
        "unmapped_product_atoms": [
            {"atom_index": index, "element": product.GetAtomWithIdx(index).GetSymbol()} for index in unmapped_product
        ],
        "removed_reactant_atoms": [
            {"atom_index": index, "element": substrate.GetAtomWithIdx(index).GetSymbol()} for index in unmapped_reactant
        ],
        "added_fragment_element_counts": dict(Counter(product.GetAtomWithIdx(index).GetSymbol() for index in unmapped_product)),
        "removed_fragment_element_counts": dict(Counter(substrate.GetAtomWithIdx(index).GetSymbol() for index in unmapped_reactant)),
        "created_stereo_centers": created,
        "destroyed_stereo_centers": destroyed,
        "changed_stereo_centers": changed,
        "reactant_features": _structure_features(Chem.MolToSmiles(substrate, isomericSmiles=True)),
        "product_features": _structure_features(Chem.MolToSmiles(product, isomericSmiles=True)),
    }


def _set_stereo_from_cip(payload: dict[str, Any]) -> dict[str, Any]:
    smiles = payload.get("smiles")
    targets = payload.get("cip_targets")
    if not isinstance(smiles, str) or not isinstance(targets, list):
        raise ValueError("CIP_ASSIGNMENT_INPUT_INVALID")
    mol = _mol(smiles)
    for target in targets:
        if not isinstance(target, dict) or not isinstance(target.get("atom_index"), int) or target.get("descriptor") not in {"R", "S"}:
            raise ValueError("CIP_TARGET_INVALID")
        index = int(target["atom_index"])
        if index < 0 or index >= mol.GetNumAtoms():
            raise ValueError("CIP_TARGET_ATOM_OUT_OF_RANGE")
        atom = mol.GetAtomWithIdx(index)
        matched = False
        for tag in (Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW):
            atom.SetChiralTag(tag)
            # Clear the CIP property from the previous trial tag before
            # recomputing. Otherwise a failed first orientation can make the
            # opposite, correct orientation appear unassignable.
            for candidate_atom in mol.GetAtoms():
                if candidate_atom.HasProp("_CIPCode"):
                    candidate_atom.ClearProp("_CIPCode")
            Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
            if atom.HasProp("_CIPCode") and atom.GetProp("_CIPCode") == target["descriptor"]:
                matched = True
                break
        if not matched:
            atom.SetChiralTag(Chem.ChiralType.CHI_UNSPECIFIED)
            raise ValueError("CIP_TARGET_NOT_ASSIGNABLE")
    output = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
    check = _mol(output)
    centers = dict(Chem.FindMolChiralCenters(check, includeUnassigned=True, includeCIP=True))
    return {
        "isomeric_smiles": output,
        "assigned_centers": [{"atom_index": index, "descriptor": descriptor} for index, descriptor in sorted(centers.items())],
        "assignment_authority": "RDKIT_FROM_DOCUMENT_CIP_TARGET",
    }


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
        operation = payload.get("operation")
        if operation == "structure_features":
            result = _structure_features(str(payload.get("smiles") or ""))
        elif operation == "reaction_mapping":
            result = _reaction_mapping(payload)
        elif operation == "set_stereo_from_cip":
            result = _set_stereo_from_cip(payload)
        else:
            raise ValueError("UNSUPPORTED_OPERATION")
        print(json.dumps({"status": "SUCCESS", "rdkit_version": rdBase.rdkitVersion, **result}, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({
            "status": "FAILED",
            "error_code": str(exc) if str(exc).isupper() else type(exc).__name__,
            "error_message": str(exc),
            "rdkit_version": rdBase.rdkitVersion,
        }, ensure_ascii=False))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
