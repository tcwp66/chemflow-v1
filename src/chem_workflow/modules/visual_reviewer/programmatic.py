"""Conservative source-crop versus RDKit-depiction audit.

This is a deterministic *evidence producer*, not an OCSR engine.  It compares
only crop ink geometry after scale, rotation and mirror normalisation.  A pass
is deliberately rare; every low score remains eligible for the blinded visual
reviewer instead of being treated as a mismatch.
"""

from __future__ import annotations

import json
import re
import unicodedata
from hashlib import sha256
from functools import lru_cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np


AUDITOR_VERSION = "programmatic-depiction-audit-1.1.1"


_PROJECT_ROOT = Path(__file__).resolve().parents[4]
_DEFAULT_ABBREVIATION_CONFIG = _PROJECT_ROOT / "config" / "structure_abbreviation_registry.json"


def _decode_local_image(path: Path | str | None) -> np.ndarray | None:
    """Decode a local image without OpenCV's Windows Unicode-path limitation."""
    if path is None:
        return None
    try:
        encoded = np.frombuffer(Path(path).read_bytes(), dtype=np.uint8)
    except OSError:
        return None
    return cv2.imdecode(encoded, cv2.IMREAD_COLOR)


def _normalise_abbreviation(value: str) -> str:
    """Normalise display-only glyph variations without guessing chemistry."""
    value = unicodedata.normalize("NFKC", value).strip().strip("[]")
    value = value.replace("−", "-").replace("–", "-").replace("—", "-")
    return re.sub(r"[\s\-()]", "", value).casefold()


@lru_cache(maxsize=4)
def _load_abbreviation_registry(config_path_text: str) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Load a versioned user registry and derive fragment graph summaries.

    The registry is evidence for a *display abbreviation*, never permission to
    generate or alter a candidate SMILES.  RDKit only reads the registry's
    attachment fragment to calculate its expected atom/bond inventory.
    """
    config_path = Path(config_path_text).resolve()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    registry_value = config.get("registry_path") if isinstance(config, dict) else None
    if not isinstance(registry_value, str) or not registry_value:
        raise ValueError("abbreviation registry config requires registry_path")
    registry_path = Path(registry_value)
    if not registry_path.is_absolute():
        registry_path = (config_path.parent / registry_path).resolve()
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    fixed = registry.get("fixed_abbreviations") if isinstance(registry, dict) else None
    if not isinstance(fixed, list):
        raise ValueError("abbreviation registry requires fixed_abbreviations")
    from rdkit import Chem

    result: dict[str, dict[str, Any]] = {}
    for entry in fixed:
        if not isinstance(entry, dict) or entry.get("rdkit_valid") is not True:
            continue
        smiles = entry.get("attachment_smiles")
        canonical = entry.get("canonical_abbr")
        molecule = Chem.MolFromSmiles(smiles) if isinstance(smiles, str) else None
        if not isinstance(canonical, str) or molecule is None:
            continue
        dummy = [atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetAtomicNum() == 0]
        if len(dummy) != 1:
            continue
        atoms = [atom for atom in molecule.GetAtoms() if atom.GetAtomicNum() != 0]
        counts: dict[str, int] = {}
        for atom in atoms:
            symbol = atom.GetSymbol()
            counts[symbol] = counts.get(symbol, 0) + 1
        internal_bonds = sum(1 for bond in molecule.GetBonds() if bond.GetBeginAtomIdx() not in dummy and bond.GetEndAtomIdx() not in dummy)
        summary = {"canonical": canonical, "elements": counts, "atom_count": len(atoms), "internal_bonds": internal_bonds}
        variants = [canonical] + str(entry.get("display_variants") or "").split(";")
        for variant in variants:
            key = _normalise_abbreviation(str(variant))
            if key:
                result.setdefault(key, summary)
    metadata = {
        "registry_version": registry.get("registry_version"),
        "registry_path": str(registry_path),
        "registry_sha256": sha256(registry_path.read_bytes()).hexdigest(),
        "config_path": str(config_path),
        "config_sha256": sha256(config_path.read_bytes()).hexdigest(),
    }
    return result, metadata


def _source_graph_summary(atoms: list[dict[str, Any]], *, registry_config_path: Path | None) -> tuple[dict[str, int], bool, int, int, list[str], list[str], dict[str, Any] | None]:
    """Normalize MolScribe coordinate-graph atom labels for an audit only.

    MolScribe retains a few one-atom drawing abbreviations such as ``[Me]`` in
    its coordinate graph, while its SMILES output (and therefore the frozen
    RDKit candidate) expands that label to carbon.  This is not a SMILES
    repair: it is a representation-level normalization solely for comparing
    the two observations.  Multi-atom abbreviations deliberately remain
    unsupported, so they still request independent review.
    """
    counts: dict[str, int] = {}
    coordinates_ok = True
    expanded_atoms, added_bonds, abbreviations, unresolved = 0, 0, [], []
    registry: dict[str, dict[str, Any]] = {}
    metadata: dict[str, Any] | None = None
    if registry_config_path is not None:
        try:
            registry, metadata = _load_abbreviation_registry(str(registry_config_path.resolve()))
        except (OSError, ValueError, json.JSONDecodeError, ImportError):
            coordinates_ok = False
    for atom in atoms:
        if not isinstance(atom, dict) or not isinstance(atom.get("atom_symbol"), str) or not atom["atom_symbol"]:
            coordinates_ok = False
            continue
        raw_symbol = atom["atom_symbol"].strip("[]")
        symbol = raw_symbol.strip("@+-0123456789H")
        if not symbol:
            coordinates_ok = False
            continue
        fragment = registry.get(_normalise_abbreviation(raw_symbol)) or registry.get(_normalise_abbreviation(symbol))
        if fragment:
            elements, internal_bonds = fragment["elements"], int(fragment["internal_bonds"])
            abbreviations.append(str(fragment["canonical"])); expanded_atoms += int(fragment["atom_count"]); added_bonds += internal_bonds
            for element, amount in elements.items(): counts[element] = counts.get(element, 0) + amount
        else:
            # A normal element is valid as-is.  Anything else is an observed
            # but undefined drawing token and must not be guessed.
            if re.fullmatch(r"[A-Z][a-z]?", symbol):
                expanded_atoms += 1; counts[symbol] = counts.get(symbol, 0) + 1
            else:
                unresolved.append(raw_symbol)
                coordinates_ok = False
        coordinates_ok = coordinates_ok and isinstance(atom.get("x"), (int, float)) and isinstance(atom.get("y"), (int, float))
    return counts, coordinates_ok, expanded_atoms, added_bonds, abbreviations, unresolved, metadata


def _source_graph_stereo_observations(
    *,
    candidate: dict[str, Any] | None,
    atoms: list[dict[str, Any]],
    bonds: list[dict[str, Any]],
    source_crop_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return source-image-localized wedge/hash observations without a CIP claim.

    MolScribe's coordinate graph is an observation of the crop, not a
    replacement SMILES.  Retaining the bond endpoints and their image-space
    region prevents a later stereo gate from silently discarding the visual
    mark that the OCSR stage actually observed.  Absolute R/S remains the
    responsibility of the frozen RDKit graph after this image evidence has
    been accepted; this routine never assigns it from pixels.
    """
    if not isinstance(candidate, dict):
        return []
    source_path = candidate.get("input_image_path") or candidate.get("selected_crop_path")
    image = _decode_local_image(source_path) if isinstance(source_path, str) and source_path else None
    # OCSR preprocessing directories can be garbage-collected after a run.
    # The visual stage already pins the original StructureSegmenter crop, so
    # use it solely to map normalised source-graph coordinates back to a
    # durable image region when the transient model input is unavailable.
    if image is None and source_crop_path is not None:
        image = _decode_local_image(source_crop_path)
    if image is None or image.shape[0] < 2 or image.shape[1] < 2:
        return []
    height, width = int(image.shape[0]), int(image.shape[1])
    stereo_indices = {
        index
        for index, atom in enumerate(atoms)
        if isinstance(atom, dict) and "@" in str(atom.get("atom_symbol") or "")
    }
    mark_by_bond_type = {
        "solid wedge": "SOLID_WEDGE",
        "dashed wedge": "HASHED_WEDGE",
        "hashed wedge": "HASHED_WEDGE",
    }
    observations: list[dict[str, Any]] = []
    for bond_index, bond in enumerate(bonds):
        if not isinstance(bond, dict):
            continue
        source_mark = mark_by_bond_type.get(str(bond.get("bond_type") or "").casefold())
        endpoints = bond.get("endpoint_atoms")
        if source_mark is None or not isinstance(endpoints, list) or len(endpoints) != 2:
            continue
        if not all(isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(atoms) for index in endpoints):
            continue
        if not stereo_indices.intersection(endpoints):
            continue
        endpoint_atoms = [atoms[index] for index in endpoints]
        if not all(isinstance(atom, dict) and isinstance(atom.get("x"), (int, float)) and isinstance(atom.get("y"), (int, float)) for atom in endpoint_atoms):
            continue
        atom_confidences = [float(atom.get("confidence")) for atom in endpoint_atoms if isinstance(atom.get("confidence"), (int, float)) and not isinstance(atom.get("confidence"), bool)]
        bond_confidence = bond.get("confidence")
        if len(atom_confidences) != 2 or not isinstance(bond_confidence, (int, float)) or isinstance(bond_confidence, bool):
            continue
        # The input graph uses normalised coordinates.  Preserve an actual
        # crop-pixel bbox, rather than an invented page location.
        xs = [max(0.0, min(1.0, float(atom["x"]))) * (width - 1) for atom in endpoint_atoms]
        ys = [max(0.0, min(1.0, float(atom["y"]))) * (height - 1) for atom in endpoint_atoms]
        margin = max(4.0, min(width, height) * 0.035)
        left, right = max(0.0, min(xs) - margin), min(float(width), max(xs) + margin)
        top, bottom = max(0.0, min(ys) - margin), min(float(height), max(ys) + margin)
        if left >= right or top >= bottom:
            continue
        observations.append(
            {
                "source_region": [round(left, 3), round(top, 3), round(right, 3), round(bottom, 3)],
                "source_mark": source_mark,
                "source_atom_indices": list(endpoints),
                "source_atom_symbols": [str(atom.get("atom_symbol")) for atom in endpoint_atoms],
                "bond_index": bond_index,
                "confidence": round(min(float(bond_confidence), *atom_confidences), 6),
            }
        )
    return observations


def audit_model_source_graph(*, candidate: dict[str, Any] | None, rdkit_audit: dict[str, Any] | None, minimum_confidence: float = 0.65, abbreviation_registry_config_path: Path | None = _DEFAULT_ABBREVIATION_CONFIG, source_crop_path: Path | None = None) -> dict[str, Any]:
    """Compare MolScribe's source-coordinate graph with the frozen RDKit graph.

    The coordinates make this an image-bound model observation rather than a
    comparison of two arbitrary SMILES strings.  It remains conservative: any
    absent coordinate graph, low confidence or graph-count disagreement falls
    through to the external visual reviewer.
    """
    runtime = candidate.get("worker_runtime") if isinstance(candidate, dict) and isinstance(candidate.get("worker_runtime"), dict) else {}
    graph = runtime.get("source_graph") if isinstance(runtime.get("source_graph"), dict) else {}
    atoms = graph.get("atoms") if isinstance(graph.get("atoms"), list) else []
    bonds = graph.get("bonds") if isinstance(graph.get("bonds"), list) else []
    confidence = candidate.get("model_confidence") if isinstance(candidate, dict) else None
    confidence_ok = isinstance(confidence, (int, float)) and not isinstance(confidence, bool) and float(confidence) >= minimum_confidence
    audit = rdkit_audit if isinstance(rdkit_audit, dict) else {}
    element_counts, coordinates_ok, expanded_atoms, added_bonds, abbreviations, unresolved, registry_metadata = _source_graph_summary(atoms, registry_config_path=abbreviation_registry_config_path)
    checks = {
        "input_quality_not_review_only": not bool(runtime.get("input_quality_review_required")),
        "source_coordinate_graph_available": bool(atoms) and bool(bonds) and coordinates_ok,
        "model_confidence": confidence_ok,
        "atom_count": expanded_atoms == audit.get("atom_count"),
        "bond_count": len(bonds) + added_bonds == audit.get("bond_count"),
        "element_counts": element_counts == audit.get("elements"),
    }
    passed = all(checks.values())
    stereo_atoms = [item for item in atoms if isinstance(item, dict) and "@" in str(item.get("atom_symbol") or "")]
    wedge_bonds = [item for item in bonds if isinstance(item, dict) and str(item.get("bond_type") or "").casefold() in {"solid wedge", "dashed wedge", "hashed wedge"}]
    source_stereo_observations = _source_graph_stereo_observations(candidate=candidate, atoms=atoms, bonds=bonds, source_crop_path=source_crop_path)
    wedge_confidence = bool(source_stereo_observations) and all(float(item["confidence"]) >= 0.80 for item in source_stereo_observations)
    stereo_checks = {
        "source_stereo_atom": bool(stereo_atoms),
        "source_wedge_or_hash": bool(wedge_bonds) and wedge_confidence,
        "rdkit_stereo_marking": bool((audit.get("stereo") or {}).get("has_stereo_marking")),
    }
    return {
        "status": "PROGRAMMATIC_SOURCE_GRAPH_PASS" if passed else "PROGRAMMATIC_SOURCE_GRAPH_REVIEW_REQUIRED",
        "auditor_version": AUDITOR_VERSION,
        "checks": [{"id": name, "passed": value} for name, value in checks.items()],
        "source_image_comparison": "MOLSCRIBE_SOURCE_COORDINATE_GRAPH",
        "model_confidence": float(confidence) if isinstance(confidence, (int, float)) and not isinstance(confidence, bool) else None,
        "controlled_abbreviations": abbreviations,
        "unresolved_abbreviation_tokens": unresolved,
        "abbreviation_registry": registry_metadata,
        "stereo_model_pass": passed and all(stereo_checks.values()),
        "stereo_checks": [{"id": name, "passed": value} for name, value in stereo_checks.items()],
        "source_stereo_observations": source_stereo_observations,
        "release_to_graph": False,
    }


def _ink(path: Path, canvas: int = 384) -> np.ndarray | None:
    encoded = np.frombuffer(path.read_bytes(), dtype=np.uint8)
    colour = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if colour is None:
        return None
    image = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY)
    # Publication crops are not always white: segmented PDFs can have a pale
    # grey panel background.  Estimate that background from the border rather
    # than treating every grey pixel as molecular ink.
    border = np.concatenate((image[0, :], image[-1, :], image[:, 0], image[:, -1]))
    background = float(np.median(border))
    delta = max(28.0, min(70.0, float(np.std(border)) * 3.0 + 24.0))
    mask = (np.abs(image.astype(np.float32) - background) >= delta).astype(np.uint8)
    ys, xs = np.where(mask > 0)
    if xs.size < 40:
        return None
    margin = max(2, int(max(xs.max() - xs.min() + 1, ys.max() - ys.min() + 1) * 0.03))
    left, right = max(0, int(xs.min()) - margin), min(mask.shape[1], int(xs.max()) + margin + 1)
    top, bottom = max(0, int(ys.min()) - margin), min(mask.shape[0], int(ys.max()) + margin + 1)
    clipped = mask[top:bottom, left:right]
    if clipped.size == 0:
        return None
    scale = min((canvas - 24) / clipped.shape[1], (canvas - 24) / clipped.shape[0])
    width, height = max(1, round(clipped.shape[1] * scale)), max(1, round(clipped.shape[0] * scale))
    resized = cv2.resize(clipped, (width, height), interpolation=cv2.INTER_NEAREST)
    result = np.zeros((canvas, canvas), dtype=np.uint8)
    y, x = (canvas - height) // 2, (canvas - width) // 2
    result[y : y + height, x : x + width] = resized
    return result


def _dice(left: np.ndarray, right: np.ndarray) -> float:
    overlap = int(np.logical_and(left, right).sum())
    total = int(left.sum()) + int(right.sum())
    return (2.0 * overlap / total) if total else 0.0


def _largest_difference_fraction(left: np.ndarray, right: np.ndarray) -> float:
    """Return the largest unmatched blob relative to molecular ink size.

    A single wrong substituent is often a modest part of the full molecule and
    can evade a global Dice threshold.  It nevertheless creates a spatially
    coherent unmatched component, which is a safe reason to request review.
    """
    difference = np.logical_xor(left > 0, right > 0).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(difference, connectivity=8)
    largest = max((int(stats[index, cv2.CC_STAT_AREA]) for index in range(1, count)), default=0)
    molecular_ink = max(1, int(np.logical_or(left > 0, right > 0).sum()))
    return largest / molecular_ink


def _contamination_fraction(mask: np.ndarray) -> float:
    """Detect large filled blocks; thin coloured atom glyphs remain allowed."""
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    canvas_area = mask.shape[0] * mask.shape[1]
    suspicious = 0
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        width, height = int(stats[index, cv2.CC_STAT_WIDTH]), int(stats[index, cv2.CC_STAT_HEIGHT])
        box_area = max(1, width * height)
        if area / canvas_area >= 0.025 and area / box_area >= 0.55:
            suspicious += area
    return suspicious / max(1, int(mask.sum()))


def audit_depiction(*, source_crop: Path, rdkit_render: Path, threshold: float = 0.72, max_local_difference: float = 0.04, max_contamination: float = 0.08) -> dict[str, Any]:
    """Return pass/review evidence without asserting a chemical graph claim."""
    source = _ink(source_crop)
    render = _ink(rdkit_render)
    if source is None or render is None:
        return {"status": "PROGRAMMATIC_AUDIT_UNAVAILABLE", "auditor_version": AUDITOR_VERSION, "checks": [], "source_image_comparison": "UNAVAILABLE", "release_to_graph": False}
    best_score, best_difference, best_angle, mirrored = -1.0, 1.0, 0, False
    center = (render.shape[1] / 2.0, render.shape[0] / 2.0)
    for mirror in (False, True):
        candidate = cv2.flip(render, 1) if mirror else render
        for angle in range(0, 360, 15):
            transform = cv2.getRotationMatrix2D(center, angle, 1.0)
            rotated = cv2.warpAffine(candidate, transform, (candidate.shape[1], candidate.shape[0]), flags=cv2.INTER_NEAREST, borderValue=0)
            score = _dice(source, rotated)
            difference = _largest_difference_fraction(source, rotated)
            if score > best_score or (score == best_score and difference < best_difference):
                best_score, best_difference, best_angle, mirrored = score, difference, angle, mirror
    contamination = _contamination_fraction(source)
    passed = best_score >= threshold and best_difference <= max_local_difference and contamination <= max_contamination
    return {
        "status": "PROGRAMMATIC_VISUAL_PASS" if passed else "PROGRAMMATIC_VISUAL_REVIEW_REQUIRED",
        "auditor_version": AUDITOR_VERSION,
        "checks": [
            {"id": "source_crop_decoded", "passed": True},
            {"id": "rdkit_render_decoded", "passed": True},
            {"id": "normalized_ink_dice", "passed": best_score >= threshold, "score": round(best_score, 6), "threshold": threshold},
            {"id": "largest_local_difference", "passed": best_difference <= max_local_difference, "fraction": round(best_difference, 6), "maximum": max_local_difference},
            {"id": "source_contamination", "passed": contamination <= max_contamination, "fraction": round(contamination, 6), "maximum": max_contamination},
        ],
        "source_image_comparison": "NORMALIZED_INK_GEOMETRY",
        "best_rotation_degrees": best_angle,
        "mirror_normalization_used": mirrored,
        "release_to_graph": False,
    }
