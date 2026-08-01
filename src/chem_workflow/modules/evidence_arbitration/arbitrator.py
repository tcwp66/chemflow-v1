"""Deterministic evidence arbitration with separate absence and contradiction."""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, write_jsonl
from chem_workflow.modules.evidence_arbitration.contract import EvidenceArbitrationModule
from chem_workflow.statuses.common import ModuleStatus


ARBITRATOR_VERSION = "evidence-arbitrator-1.0.0"
_CSV_HEADERS = [
    "compound_entity_id", "selected_candidate_id", "release_tier", "crop_status", "identity_status",
    "connectivity_status", "stereo_status", "evidence_status", "formal_release_eligible",
    "missing_evidence", "contradicting_evidence_ids", "evidence_bundle_path",
]


@dataclass(frozen=True)
class EvidenceArbitratorSettings:
    candidate_evidence_path: Path


class EvidenceArbitrator(EvidenceArbitrationModule):
    """Ranks archived candidates; it has no authority to create SMILES or release flags."""

    public_artifact_filename = "evidence_arbitration.json"

    def __init__(self, settings: EvidenceArbitratorSettings) -> None:
        self.settings = settings

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        source_path = self.settings.candidate_evidence_path.resolve()
        source = _data(source_path)
        document_id = source.get("document_id")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError("candidate evidence artifact must contain document_id")
        candidates_by_entity: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for candidate in source.get("structure_candidate_store", []):
            if isinstance(candidate, dict) and isinstance(candidate.get("compound_entity_id"), str):
                candidates_by_entity[candidate["compound_entity_id"]].append(candidate)

        decisions = [
            _decide(bundle, candidates_by_entity.get(str(bundle.get("compound_entity_id")), []))
            for bundle in source.get("bundles", []) if isinstance(bundle, dict) and isinstance(bundle.get("compound_entity_id"), str)
        ]
        decisions.sort(key=lambda row: row["compound_entity_id"])
        context.prepare()
        directory = context.artifact_dir / self.stage_id
        outputs = {
            "final_validated_dataset_csv": directory / "final_validated_dataset.csv",
            "supported_candidate_dataset_csv": directory / "supported_candidate_dataset.csv",
            "unresolved_review_queue_csv": directory / "unresolved_review_queue.csv",
            "contradicted_records_jsonl": directory / "contradicted_records.jsonl",
            "compound_candidates_jsonl": directory / "compound_candidates.jsonl",
        }
        _write_csv(outputs["final_validated_dataset_csv"], [row for row in decisions if row["release_tier"] == "VALIDATED"])
        _write_csv(outputs["supported_candidate_dataset_csv"], [row for row in decisions if row["release_tier"] == "SUPPORTED_CANDIDATE"])
        _write_csv(outputs["unresolved_review_queue_csv"], [row for row in decisions if row["release_tier"] == "UNRESOLVED"])
        write_jsonl(outputs["contradicted_records_jsonl"], [row for row in decisions if row["release_tier"] == "CONTRADICTED"])
        write_jsonl(outputs["compound_candidates_jsonl"], sorted(
            [candidate for rows in candidates_by_entity.values() for candidate in rows], key=lambda row: row["candidate_id"]
        ))
        summary = Counter(row["release_tier"] for row in decisions)
        data = {
            "document_id": document_id, "source_candidate_evidence_path": str(source_path),
            "arbitrator_version": ARBITRATOR_VERSION, "decisions": decisions,
            "outputs": {name: str(path.resolve()) for name, path in outputs.items()},
            "status_summary": dict(sorted(summary.items())),
            "document_status": "ARBITRATION_COMPLETE" if decisions else "NO_CANDIDATES",
        }
        issues = [
            {
                "code": row["release_tier"], "message": "; ".join(row["reasons"]), "severity": "WARNING",
                "details": {"compound_entity_id": row["compound_entity_id"], "evidence_bundle_path": row["evidence_bundle_path"]},
            }
            for row in decisions if row["release_tier"] in {"UNRESOLVED", "CONTRADICTED"}
        ]
        provenance = [
            {
                "evidence_id": f"evidence-arbitration:{row['compound_entity_id']}", "producer": self.producer_module,
                "source_type": "DETERMINISTIC_CANDIDATE_EVIDENCE_ARBITRATION", "source_ref": row["evidence_bundle_path"],
                "source_hash": sha256_file(Path(row["evidence_bundle_path"])), "page": None, "bbox": None,
                "field_paths": ["data.decisions"],
                "notes": "Absence of evidence was retained separately from explicit contradicting evidence; no release flag was written.",
            }
            for row in decisions
        ]
        module_status = ModuleStatus.NO_DATA if not decisions else (ModuleStatus.REVIEW_REQUIRED if issues else ModuleStatus.SUCCESS)
        return ModuleExecution(status=module_status, data=data, provenance=provenance, issues=issues, metrics={
            "decision_count": len(decisions), "validated_count": summary["VALIDATED"],
            "supported_count": summary["SUPPORTED_CANDIDATE"], "unresolved_count": summary["UNRESOLVED"],
            "contradicted_count": summary["CONTRADICTED"], "model_invocation_count": 0,
        })


def _data(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Candidate evidence artifact does not exist: {path}")
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError("Candidate evidence artifact must be an object")
    return value["data"] if isinstance(value.get("schema_name"), str) and isinstance(value.get("data"), dict) else value


def _decide(bundle: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    entity_id = str(bundle["compound_entity_id"])
    crop_status = _crop_status(bundle.get("target_crop"))
    identity_status = _identity_status(bundle)
    valid = [row for row in candidates if row.get("rdkit_status") == "VALID" and not row.get("contradicting_evidence_ids")]
    contradicted = [row for row in candidates if row.get("contradicting_evidence_ids")]
    raw_candidates = [row for row in candidates if isinstance(row.get("raw_smiles"), str) and row.get("raw_smiles")]
    valid_by_structure: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in valid:
        valid_by_structure[str(row.get("normalized_smiles") or row.get("raw_smiles"))].append(row)
    tie = len(valid_by_structure) > 1
    selected = min(next(iter(valid_by_structure.values())), key=lambda row: str(row.get("candidate_id"))) if len(valid_by_structure) == 1 else None
    support_ids = sorted({value for row in candidates for value in row.get("supporting_evidence_ids", []) if isinstance(value, str)})
    conflict_ids = sorted({value for row in contradicted for value in row.get("contradicting_evidence_ids", []) if isinstance(value, str)})
    missing = _missing_evidence(bundle, selected)
    if candidates and len(contradicted) == len(candidates):
        tier, selected, connectivity, stereo, evidence_status = "CONTRADICTED", None, "CONNECTIVITY_CONTRADICTED", "STEREO_CONTRADICTED" if any(row.get("stereo_status") == "STEREO_CONTRADICTED" for row in candidates) else "STEREO_UNSPECIFIED", "EVIDENCE_CONTRADICTED"
        reasons = ["EXPLICIT_CONTRADICTING_EVIDENCE"]
    elif tie:
        tier, connectivity, stereo, evidence_status = "UNRESOLVED", "CONNECTIVITY_CANDIDATE", "STEREO_CANDIDATE", "EVIDENCE_PARTIAL"
        reasons = ["MULTIPLE_RDKIT_VALID_CANDIDATES"]
    elif selected is None:
        connectivity = "CONNECTIVITY_CANDIDATE" if raw_candidates else "CONNECTIVITY_CANDIDATE"
        stereo = "STEREO_UNSPECIFIED"
        evidence_status = "EVIDENCE_SPARSE" if not support_ids else "EVIDENCE_PARTIAL"
        tier, reasons = "UNRESOLVED", ["NO_UNCONTRADICTED_RDKIT_VALID_CANDIDATE"] if raw_candidates else ["NO_OCSR_CANDIDATE"]
    else:
        connectivity = "CONNECTIVITY_VALIDATED"
        stereo = str(selected.get("stereo_status"))
        strong = selected.get("visual_status") == "SUPPORTED" and stereo in {"STEREO_VALIDATED", "STEREO_NOT_APPLICABLE"}
        evidence_status = "EVIDENCE_STRONG" if strong else ("EVIDENCE_SUPPORTED" if selected.get("visual_status") == "SUPPORTED" else "EVIDENCE_PARTIAL")
        tier = "VALIDATED" if strong else "SUPPORTED_CANDIDATE"
        reasons = ["RDKIT_AND_INDEPENDENT_VISUAL_STEREO_EVIDENCE"] if strong else ["RDKIT_VALID_WITHOUT_INDEPENDENT_STRONG_EVIDENCE"]
    ranking = _ranking(candidates, selected, missing)
    formal_eligible = bool(selected and selected.get("release_to_graph") is True and tier == "VALIDATED")
    return {
        "compound_entity_id": entity_id, "selected_candidate_id": selected.get("candidate_id") if selected else None,
        "crop_status": crop_status, "identity_status": identity_status, "connectivity_status": connectivity,
        "stereo_status": stereo, "evidence_status": evidence_status, "release_tier": tier,
        "supporting_evidence_ids": support_ids, "missing_evidence": missing, "contradicting_evidence_ids": conflict_ids,
        "candidate_ranking": ranking, "tie_or_unresolved": tie or tier == "UNRESOLVED",
        "formal_release_eligible": formal_eligible, "evidence_bundle_path": str(bundle["evidence_bundle_path"]), "reasons": reasons,
    }


def _crop_status(crop: object) -> str:
    if not isinstance(crop, dict): return "CROP_TARGET_UNRESOLVED"
    value = str(crop.get("crop_status") or "")
    if value == "CROP_PASS": return "CROP_PASS"
    if "RESOLUTION" in value: return "CROP_LOW_RESOLUTION"
    if "CONTAM" in value or "MERGED" in value or "SPLIT" in value: return "CROP_CONTAMINATED"
    return "CROP_TARGET_UNRESOLVED"


def _identity_status(bundle: dict[str, Any]) -> str:
    labels = bundle.get("ocr_labels", [])
    text = bundle.get("text_evidence", [])
    si = bundle.get("si_evidence", [])
    if si: return "SI_DEFINED"
    if labels and text: return "IMAGE_TEXT_LINKED"
    if labels: return "LABEL_ONLY"
    return "IMAGE_ONLY"


def _missing_evidence(bundle: dict[str, Any], selected: dict[str, Any] | None) -> list[str]:
    missing: list[str] = []
    if not bundle.get("ocr_labels"): missing.append("COMPOUND_LABEL")
    if not bundle.get("text_evidence") and not bundle.get("si_evidence"): missing.append("TEXT_OR_SI_IDENTITY_EVIDENCE")
    if selected is None: missing.append("RDKIT_VALID_CANDIDATE")
    elif selected.get("visual_status") != "SUPPORTED": missing.append("INDEPENDENT_VISUAL_EVIDENCE")
    if selected is not None and selected.get("stereo_status") not in {"STEREO_VALIDATED", "STEREO_NOT_APPLICABLE"}: missing.append("STEREO_EVIDENCE")
    return missing


def _ranking(candidates: list[dict[str, Any]], selected: dict[str, Any] | None, missing: list[str]) -> list[dict[str, Any]]:
    ranked: list[dict[str, Any]] = []
    for index, row in enumerate(sorted(candidates, key=lambda item: (bool(item.get("contradicting_evidence_ids")), item.get("candidate_id", ""))), start=1):
        contradicted = bool(row.get("contradicting_evidence_ids"))
        valid = row.get("rdkit_status") == "VALID"
        status = "ELIMINATED" if contradicted else ("VALIDATED" if selected is row and row.get("visual_status") == "SUPPORTED" and row.get("stereo_status") in {"STEREO_VALIDATED", "STEREO_NOT_APPLICABLE"} else ("SUPPORTED" if valid else "CANDIDATE"))
        ranked.append({
            "candidate_id": str(row["candidate_id"]), "rank": index, "status": status,
            "supporting_evidence_ids": list(row.get("supporting_evidence_ids", [])),
            "missing_evidence": [] if valid else list(missing),
            "contradicting_evidence_ids": list(row.get("contradicting_evidence_ids", [])),
            "elimination_reason": "EXPLICIT_CONTRADICTION" if contradicted else (None if valid else "RDKIT_NOT_VALIDATED"),
        })
    return ranked


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CSV_HEADERS, lineterminator="\r\n")
        writer.writeheader()
        for row in rows:
            values = dict(row)
            for key in ("missing_evidence", "contradicting_evidence_ids"):
                values[key] = ";".join(str(value) for value in row.get(key, []))
            writer.writerow({key: values.get(key, "") for key in _CSV_HEADERS})
        handle.flush()
    temporary.replace(path)
