"""Objective structure features compared with source-bound textual constraints."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.modules.quality_control.provider import JsonCommandQualityProvider
from chem_workflow.schemas.quality_control import (
    STRUCTURE_DELTA_SCHEMA_NAME,
    STRUCTURE_DELTA_VALIDATION_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus


VALIDATOR_VERSION = "structure-delta-validator-1.1.0"
_FORMULA = re.compile(r"(?<![A-Za-z0-9])C\d*H\d+(?:[A-Z][a-z]?\d*)*(?![A-Za-z0-9])")
_FORMULA_TOKEN = re.compile(r"([A-Z][a-z]?)(\d*)")
_HRMS_ADDUCT = re.compile(r"\[M(?P<sign>[+-])(?P<species>H|Na|K)\]", re.IGNORECASE)
_LOCANTS = re.compile(
    r"(?i)\b(\d+(?:,\d+)*)-(di|tri|tetra)?(methyl|ethyl|fluoro|chloro|bromo|iodo|methoxy|hydroxy|oxo)"
)
_ATTACHMENT = re.compile(r"(?i)\b(naphthalen|phenanthren)-(\d+)-yl\b")
_OXO_LOCANT = re.compile(r"(?i)\b(\d+)-oxo(?:-\d+-|)(?:[a-z]*?)(prop|but|pent|hex|hept|oct|non|dec)an(?:oate|one|amide|oic acid)\b")
_RING_STEMS = {
    "cycloprop": 3,
    "cyclobut": 4,
    "cyclopent": 5,
    "cyclohex": 6,
    "cyclohept": 7,
    "cyclooct": 8,
}
_CHAIN_STEMS = {"prop": 3, "but": 4, "pent": 5, "hex": 6, "hept": 7, "oct": 8, "non": 9, "dec": 10}
_TEXT_KEYS = {
    "systematic_name", "compound_name", "name", "title", "evidence_text",
    "source_excerpt", "formula", "molecular_formula", "hrms_formula",
}

_ELEMENT_SUBSTITUENTS = {
    "fluoro": "F",
    "chloro": "Cl",
    "bromo": "Br",
    "iodo": "I",
}


@dataclass(frozen=True)
class StructureDeltaSettings:
    resolved_structures_path: Path
    candidate_evidence_path: Path | None = None


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected public data object: {path}")
    return data


def _walk_text(value: Any, *, path: str = "") -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            if isinstance(item, str) and str(key).casefold() in _TEXT_KEYS:
                rows.append((child, item))
            elif isinstance(item, (dict, list)):
                rows.extend(_walk_text(item, path=child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            rows.extend(_walk_text(item, path=f"{path}[{index}]"))
    return rows


def _formula_counts(formula: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for element, raw_count in _FORMULA_TOKEN.findall(formula):
        counts[element] += int(raw_count or "1")
    return counts


def _format_formula(counts: Counter[str]) -> str:
    ordered = []
    if counts.get("C", 0):
        ordered.append("C")
    if counts.get("H", 0):
        ordered.append("H")
    ordered.extend(sorted(element for element, count in counts.items() if count > 0 and element not in {"C", "H"}))
    return "".join(
        f"{element}{counts[element] if counts[element] != 1 else ''}"
        for element in ordered
        if counts[element] > 0
    )


def _neutralize_hrms_formula(raw_formula: str, trailing_text: str) -> tuple[str, str | None]:
    counts = _formula_counts(raw_formula)
    match = _HRMS_ADDUCT.search(trailing_text[:100])
    if match is None:
        return _format_formula(counts), None
    species = match.group("species")
    species = "Na" if species.casefold() == "na" else species.upper()
    sign = match.group("sign")
    if sign == "+":
        counts[species] -= 1
    else:
        counts[species] += 1
    if counts[species] < 0:
        return _format_formula(_formula_counts(raw_formula)), "ADDUCT_NORMALIZATION_INVALID"
    return _format_formula(counts), f"{match.group(0)}_TO_NEUTRAL"


def _constraints(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for field_path, text in _walk_text(bundle):
        source_ref = str(bundle.get("evidence_bundle_path") or field_path)
        for match in _FORMULA.finditer(text):
            raw_formula = match.group(0)
            neutral_formula, normalization = _neutralize_hrms_formula(raw_formula, text[match.end():])
            result.append({
                "constraint_type": "MOLECULAR_FORMULA",
                "expected_value": neutral_formula,
                "raw_value": raw_formula,
                "normalization": normalization,
                "source_ref": source_ref,
                "source_field": field_path,
                "source_excerpt": text[:500],
                "extraction_status": "TEXT_DIRECT",
            })
        for match in _LOCANTS.finditer(text):
            substituent = match.group(3).casefold()
            result.append({
                "constraint_type": "SUBSTITUTION_LOCANTS",
                "expected_value": {
                    "locants": [int(value) for value in match.group(1).split(",")],
                    "multiplier": (match.group(2) or "").casefold() or None,
                    "substituent": substituent,
                },
                "source_ref": source_ref,
                "source_field": field_path,
                "source_excerpt": text[:500],
                "extraction_status": "TEXT_DIRECT",
            })
            if substituent in _ELEMENT_SUBSTITUENTS:
                result.append({
                    "constraint_type": "KEY_FRAGMENT",
                    "expected_value": {
                        "fragment": substituent,
                        "element": _ELEMENT_SUBSTITUENTS[substituent],
                        "minimum_count": len(match.group(1).split(",")),
                    },
                    "source_ref": source_ref,
                    "source_field": field_path,
                    "source_excerpt": text[:500],
                    "extraction_status": "TEXT_DIRECT",
                })
        for match in _ATTACHMENT.finditer(text):
            result.append({
                "constraint_type": "AROMATIC_ATTACHMENT_POINT",
                "expected_value": f"{match.group(1).casefold()}-{match.group(2)}-yl",
                "source_ref": source_ref,
                "source_field": field_path,
                "source_excerpt": text[:500],
                "extraction_status": "TEXT_DIRECT",
            })
        lower = text.casefold()
        for stem, size in _RING_STEMS.items():
            if stem in lower:
                result.append({
                    "constraint_type": "RING_SIZE",
                    "expected_value": size,
                    "source_ref": source_ref,
                    "source_field": field_path,
                    "source_excerpt": text[:500],
                    "extraction_status": "TEXT_DIRECT",
                })
        for match in _OXO_LOCANT.finditer(text):
            chain_length = _CHAIN_STEMS[match.group(2).casefold()]
            oxo_locant = int(match.group(1))
            if 1 < oxo_locant <= chain_length:
                result.append({
                    "constraint_type": "CARBONYL_DISTANCE",
                    "expected_value": oxo_locant - 1,
                    "source_ref": source_ref,
                    "source_field": field_path,
                    "source_excerpt": text[:500],
                    "extraction_status": "TEXT_DIRECT",
                })
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in result:
        digest = sha256_value({"type": row["constraint_type"], "expected": row["expected_value"], "source": row["source_ref"]})
        if digest not in seen:
            seen.add(digest)
            unique.append(row)
    return unique


def _compare(features: dict[str, Any], constraints: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str], str]:
    comparisons: dict[str, Any] = {}
    issues: list[str] = []
    evaluated = 0
    insufficient = 0
    formulas = sorted({
        str(row["expected_value"]) for row in constraints if row["constraint_type"] == "MOLECULAR_FORMULA"
    })
    if formulas:
        evaluated += 1
        actual = features.get("molecular_formula")
        status = "PASS" if actual in formulas else "FAIL"
        comparisons["formula_status"] = {"status": status, "expected": formulas, "actual": actual}
        if status == "FAIL":
            issues.append("FORMULA_MISMATCH")
    else:
        comparisons["formula_status"] = {"status": "INSUFFICIENT_EVIDENCE", "expected": [], "actual": features.get("molecular_formula")}
        insufficient += 1
    ring_sizes = sorted({
        int(row["expected_value"]) for row in constraints if row["constraint_type"] == "RING_SIZE"
    })
    if ring_sizes:
        evaluated += 1
        actual_rings = list(features.get("ring_size_multiset", []))
        missing = [size for size in ring_sizes if size not in actual_rings]
        status = "FAIL" if missing else "PASS"
        comparisons["ring_size_status"] = {"status": status, "expected": ring_sizes, "actual": actual_rings}
        if status == "FAIL":
            issues.append("RING_SIZE_MISMATCH")
    else:
        comparisons["ring_size_status"] = {"status": "NOT_APPLICABLE", "expected": [], "actual": features.get("ring_size_multiset", [])}
    attachments = sorted({
        str(row["expected_value"]) for row in constraints if row["constraint_type"] == "AROMATIC_ATTACHMENT_POINT"
    })
    actual_attachments = sorted({
        str(row.get("attachment_class"))
        for row in features.get("fused_ring_attachment_atoms", [])
        if isinstance(row, dict) and isinstance(row.get("attachment_class"), str)
    })
    if attachments:
        evaluated += 1
        missing = [value for value in attachments if value not in actual_attachments]
        status = "FAIL" if missing else "PASS"
        comparisons["attachment_status"] = {"status": status, "expected": attachments, "actual": actual_attachments}
        if status == "FAIL":
            issues.append("AROMATIC_ATTACHMENT_POINT_MISMATCH")
    else:
        comparisons["attachment_status"] = {"status": "NOT_APPLICABLE", "expected": [], "actual": actual_attachments}
    distances = sorted({
        int(row["expected_value"]) for row in constraints if row["constraint_type"] == "CARBONYL_DISTANCE"
    })
    actual_distances = list(features.get("carbonyl_to_carbonyl_graph_distances", []))
    if distances:
        evaluated += 1
        missing = [value for value in distances if value not in actual_distances]
        status = "FAIL" if missing else "PASS"
        comparisons["carbonyl_distance_status"] = {"status": status, "expected": distances, "actual": actual_distances}
        if status == "FAIL":
            issues.append("CARBONYL_DISTANCE_MISMATCH")
    else:
        comparisons["carbonyl_distance_status"] = {"status": "NOT_APPLICABLE", "expected": [], "actual": actual_distances}
    locants = [row for row in constraints if row["constraint_type"] == "SUBSTITUTION_LOCANTS"]
    key_fragments = [row for row in constraints if row["constraint_type"] == "KEY_FRAGMENT"]
    if key_fragments:
        evaluated += 1
        element_counts = features.get("element_counts", {})
        expected_fragments = [row["expected_value"] for row in key_fragments]
        missing = [
            row for row in expected_fragments
            if int(element_counts.get(str(row["element"]), 0)) < int(row["minimum_count"])
        ]
        status = "FAIL" if missing else "PASS"
        comparisons["key_fragment_status"] = {
            "status": status,
            "expected": expected_fragments,
            "actual": element_counts,
        }
        if status == "FAIL":
            issues.append("KEY_FRAGMENT_MISSING")
    else:
        comparisons["key_fragment_status"] = {
            "status": "NOT_APPLICABLE",
            "expected": [],
            "actual": features.get("element_counts", {}),
        }
    if locants:
        comparisons["substitution_status"] = {
            "status": "INSUFFICIENT_EVIDENCE",
            "expected": [row["expected_value"] for row in locants],
            "actual": features.get("aromatic_ring_substituent_map", []),
            "reason": "GENERAL_IUPAC_NUMBERING_REQUIRES_A_SOURCE_BOUND_NUMBERING_TEMPLATE",
        }
        insufficient += 1
    else:
        comparisons["substitution_status"] = {
            "status": "NOT_APPLICABLE",
            "expected": [],
            "actual": features.get("aromatic_ring_substituent_map", []),
        }
    if issues:
        overall = "FAIL"
    elif evaluated:
        overall = "INSUFFICIENT_EVIDENCE" if insufficient else "PASS"
    else:
        overall = "INSUFFICIENT_EVIDENCE"
    return comparisons, sorted(set(issues)), overall


class StructureDeltaValidator(BaseModule):
    stage_id = "structure_delta_validator"
    schema_name = STRUCTURE_DELTA_SCHEMA_NAME
    output_schema = STRUCTURE_DELTA_VALIDATION_SCHEMA
    producer_version = VALIDATOR_VERSION

    def __init__(self, settings: StructureDeltaSettings, *, provider: JsonCommandQualityProvider) -> None:
        self.settings = settings
        self.provider = provider

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "validator_version": VALIDATOR_VERSION,
            "source_paths": {},
            "rdkit_backend": self.provider.provenance_config(),
            "records": [],
            "status_summary": {"NO_STRUCTURES": 1},
            "document_status": "NO_STRUCTURES",
            "outputs": {
                "structure_delta_validation": "unavailable",
                "review_queue": "unavailable",
            },
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {"resolved_structures": self.settings.resolved_structures_path.resolve()}
        if self.settings.candidate_evidence_path is not None:
            paths["candidate_evidence"] = self.settings.candidate_evidence_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} does not exist: {path}")
        resolved = _data(paths["resolved_structures"])
        evidence = _data(paths["candidate_evidence"]) if "candidate_evidence" in paths else {}
        document_ids = {
            str(value.get("document_id"))
            for value in (resolved, evidence)
            if isinstance(value.get("document_id"), str) and value.get("document_id")
        }
        if len(document_ids) != 1:
            raise ValueError("Structure-delta inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        bundles = {}
        for bundle in evidence.get("bundles", []):
            if not isinstance(bundle, dict):
                continue
            crop = bundle.get("target_crop")
            segment = crop.get("segment_id") if isinstance(crop, dict) else None
            if isinstance(segment, str):
                bundles[segment] = bundle
        records: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for row in sorted(resolved.get("structures", []), key=lambda item: str(item.get("structure_id"))) if isinstance(resolved.get("structures"), list) else []:
            if not isinstance(row, dict) or not isinstance(row.get("structure_id"), str):
                continue
            structure_id = str(row["structure_id"])
            segment_id = str(row.get("segment_id") or structure_id)
            smiles = row.get("selected_smiles")
            constraints = _constraints(bundles.get(segment_id, {}))
            if not isinstance(smiles, str) or not smiles:
                feature_result = {}
                comparisons, issue_codes, overall = {}, ["KEY_FRAGMENT_MISSING"], "INSUFFICIENT_EVIDENCE"
            else:
                result = self.provider.run({"operation": "structure_features", "smiles": smiles})
                if result.get("status") != "SUCCESS":
                    feature_result = {}
                    comparisons, issue_codes, overall = {}, ["RDKIT_STRUCTURE_FEATURES_UNAVAILABLE"], "INSUFFICIENT_EVIDENCE"
                    issues.append({
                        "code": str(result.get("error_code") or "RDKIT_STRUCTURE_FEATURES_UNAVAILABLE"),
                        "message": str(result.get("error_message") or "RDKit structure feature calculation failed."),
                        "severity": "ERROR",
                        "details": {"structure_id": structure_id},
                    })
                else:
                    feature_result = {key: value for key, value in result.items() if key not in {"status", "rdkit_version"}}
                    comparisons, issue_codes, overall = _compare(feature_result, constraints)
            evidence_refs = list(row.get("evidence_refs", [])) if isinstance(row.get("evidence_refs"), list) else []
            record = {
                "structure_id": structure_id,
                "segment_id": segment_id,
                "compound_label": row.get("compound_label"),
                "candidate_smiles": smiles if isinstance(smiles, str) else None,
                "computed_features": feature_result,
                "text_constraints": constraints,
                "comparisons": comparisons,
                "issue_codes": issue_codes,
                "overall_status": overall,
                "evidence_refs": evidence_refs,
            }
            records.append(record)
            provenance.append({
                "evidence_id": f"structure-delta:{sha256_value(record)[:16]}",
                "producer": self.stage_id,
                "source_type": "RDKIT_OBJECTIVE_FEATURES_AND_SOURCE_TEXT_CONSTRAINTS",
                "source_ref": f"{paths['resolved_structures']}|{paths.get('candidate_evidence', '')}",
                "source_hash": sha256_value({"smiles": smiles, "constraints": constraints}),
                "page": None,
                "bbox": None,
                "field_paths": [f"data.records[{structure_id}]"],
                "notes": "Facts and comparisons are separate; this stage does not repair or release a structure.",
            })
        summary = Counter(row["overall_status"] for row in records)
        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        output_paths = {
            "structure_delta_validation": artifact_dir / "structure_delta_validation.json",
            "review_queue": artifact_dir / "structure_delta_review_queue.json",
        }
        queue = [row for row in records if row["overall_status"] != "PASS"]
        if not records:
            document_status, status = "NO_STRUCTURES", ModuleStatus.NO_DATA
        elif any(issue["code"].startswith("RDKIT_") for issue in issues):
            document_status, status = "RDKIT_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif queue:
            document_status, status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, status = "VALIDATION_COMPLETE", ModuleStatus.SUCCESS
        atomic_write_json(output_paths["structure_delta_validation"], {
            "document_id": document_id,
            "validator_version": VALIDATOR_VERSION,
            "records": records,
            "status_summary": dict(sorted(summary.items())),
        })
        atomic_write_json(output_paths["review_queue"], {
            "document_id": document_id,
            "validator_version": VALIDATOR_VERSION,
            "records": queue,
        })
        data = {
            "document_id": document_id,
            "validator_version": VALIDATOR_VERSION,
            "source_paths": {name: str(path) for name, path in paths.items()},
            "rdkit_backend": self.provider.provenance_config(),
            "records": records,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
            "outputs": {name: str(path.resolve()) for name, path in output_paths.items()},
        }
        return ModuleExecution(
            status=status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "structure_count": len(records),
                "pass_count": sum(row["overall_status"] == "PASS" for row in records),
                "fail_count": sum(row["overall_status"] == "FAIL" for row in records),
                "insufficient_evidence_count": sum(row["overall_status"] == "INSUFFICIENT_EVIDENCE" for row in records),
            },
        )
