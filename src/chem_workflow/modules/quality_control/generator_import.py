"""Hash-bound insertion of Generator candidates into the normal validation path."""

from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.structure_resolver.rdkit_adapter import RdkitCandidateComparator
from chem_workflow.schemas.quality_control import (
    GENERATOR_CANDIDATE_IMPORT_SCHEMA,
    GENERATOR_IMPORT_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


IMPORTER_VERSION = "generator-candidate-import-1.0.0"
GENERATOR_REQUEST_CONTRACT = "chem_workflow.ai_structure_generator_request/v1"
GENERATOR_RESPONSE_CONTRACT = "chem_workflow.ai_structure_generator_response/v1"
_GENERATOR_FIELDS = (
    "smiles_candidates",
    "core_scaffold",
    "functional_groups",
    "substituents_and_positions",
    "stereo_claim",
    "expected_reaction_change",
    "uncertainties",
)
_INVALID_ANOMALIES = {
    "WILDCARD_ATOM_PRESENT",
    "DUMMY_ATOM_PRESENT",
    "UNEXPANDED_ABBREVIATION_TOKEN",
}


@dataclass(frozen=True)
class GeneratorCandidateImportSettings:
    resolved_structures_path: Path
    state_machine_path: Path
    generator_requests_path: Path
    generator_receipts_path: Path


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected public data object: {path}")
    return data


def _rows(value: dict[str, Any], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    for key in keys:
        rows = value.get(key)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


def _load_requests(path: Path) -> list[dict[str, Any]]:
    if path.is_file():
        return _rows(_data(path), ("requests", "records"))
    if not path.is_dir():
        raise FileNotFoundError(f"Generator requests path does not exist: {path}")
    requests: list[dict[str, Any]] = []
    for request_path in sorted(path.glob("*.json")):
        value = load_json(request_path)
        if isinstance(value, dict):
            requests.append(value.get("data", value) if isinstance(value.get("data", value), dict) else value)
    return requests


def _safe(value: str) -> str:
    return "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in value)


def _resolved_defaults(row: dict[str, Any], structure_id: str, segment_id: str) -> dict[str, Any]:
    return {
        "structure_id": structure_id,
        "segment_id": segment_id,
        "compound_label": row.get("compound_label"),
        "reaction_role": row.get("reaction_role") if row.get("reaction_role") in {"reactant", "product", "unknown"} else "unknown",
        "candidate_a_id": row.get("candidate_a_id"),
        "candidate_b_id": row.get("candidate_b_id"),
        "comparison_status": row.get("comparison_status") if isinstance(row.get("comparison_status"), str) else "REVIEW_REQUIRED",
        "candidate_graph_status": row.get("candidate_graph_status") if isinstance(row.get("candidate_graph_status"), str) else "NOT_EVALUATED",
        "selected_candidate_id": row.get("selected_candidate_id"),
        "selected_smiles": row.get("selected_smiles"),
        "canonical_smiles": row.get("canonical_smiles"),
        "selection_source": row.get("selection_source") if isinstance(row.get("selection_source"), str) else "NONE",
        "rdkit_parse_pass": row.get("rdkit_parse_pass") is True,
        "connectivity_pass": row.get("connectivity_pass") is True,
        "stereo_status": row.get("stereo_status") if row.get("stereo_status") in {"MATCH", "CONFLICT", "UNRESOLVED", "NOT_EVALUATED"} else "NOT_EVALUATED",
        "ai_review_status": row.get("ai_review_status") if isinstance(row.get("ai_review_status"), str) else "NOT_REQUESTED",
        "backrender_review_status": row.get("backrender_review_status") if isinstance(row.get("backrender_review_status"), str) else "NOT_REQUESTED",
        "human_review_status": row.get("human_review_status") if isinstance(row.get("human_review_status"), str) else "NOT_REVIEWED",
        "release_to_final": False,
        "evidence_refs": list(row.get("evidence_refs", [])) if isinstance(row.get("evidence_refs"), list) and row.get("evidence_refs") else [f"generator-import:{structure_id}"],
        "decision_reasons": list(row.get("decision_reasons", [])) if isinstance(row.get("decision_reasons"), list) else [],
        "secondary_escalation_required": row.get("secondary_escalation_required") is True,
        "secondary_escalation_reasons": list(row.get("secondary_escalation_reasons", [])) if isinstance(row.get("secondary_escalation_reasons"), list) else [],
        "secondary_model_status": row.get("secondary_model_status") if isinstance(row.get("secondary_model_status"), str) else "NOT_REQUESTED",
    }


class GeneratorCandidateImporter(BaseModule):
    """Validate Generator receipts and insert candidates without release authority."""

    stage_id = "generator_candidate_import"
    schema_name = GENERATOR_IMPORT_SCHEMA_NAME
    output_schema = GENERATOR_CANDIDATE_IMPORT_SCHEMA
    producer_version = IMPORTER_VERSION

    def __init__(
        self,
        settings: GeneratorCandidateImportSettings,
        *,
        rdkit_comparator: RdkitCandidateComparator,
    ) -> None:
        self.settings = settings
        self.rdkit_comparator = rdkit_comparator

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "importer_version": IMPORTER_VERSION,
            "source_paths": {},
            "rdkit_backend": self.rdkit_comparator.provenance_config(),
            "candidate_store": [],
            "resolved_structures": [],
            "status_summary": {"NO_RECEIPTS": 1},
            "document_status": "NO_RECEIPTS",
            "release_authority": "NONE",
            "outputs": {
                "candidate_store": "unavailable",
                "resolved_structures": "unavailable",
                "import_report": "unavailable",
            },
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "resolved_structures": self.settings.resolved_structures_path.resolve(),
            "state_machine": self.settings.state_machine_path.resolve(),
            "generator_requests": self.settings.generator_requests_path.resolve(),
            "generator_receipts": self.settings.generator_receipts_path.resolve(),
        }
        for name, path in paths.items():
            if not path.exists():
                raise FileNotFoundError(f"{name} does not exist: {path}")
        resolved_data = _data(paths["resolved_structures"])
        state_data = _data(paths["state_machine"])
        receipts_data = _data(paths["generator_receipts"])
        requests = _load_requests(paths["generator_requests"])
        document_ids = {
            str(value.get("document_id"))
            for value in (resolved_data, state_data)
            if isinstance(value.get("document_id"), str) and value.get("document_id")
        }
        if len(document_ids) != 1:
            raise ValueError("Generator import inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        requests_by_structure = {
            str(row["structure_id"]): row
            for row in requests
            if row.get("request_contract") == GENERATOR_REQUEST_CONTRACT
            and isinstance(row.get("structure_id"), str)
        }
        receipts = _rows(receipts_data, ("responses", "receipts"))
        state_by_structure = {
            str(row["structure_id"]): row
            for row in state_data.get("records", [])
            if isinstance(row, dict) and isinstance(row.get("structure_id"), str)
        }
        original_rows = [
            row for row in resolved_data.get("structures", []) if isinstance(row, dict) and isinstance(row.get("structure_id"), str)
        ]
        resolved_by_structure = {str(row["structure_id"]): dict(row) for row in original_rows}

        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        render_dir = artifact_dir / "candidate_backrenders"
        output_paths = {
            "candidate_store": artifact_dir / "generator_candidate_store.json",
            "resolved_structures": artifact_dir / "resolved_structures.json",
            "import_report": artifact_dir / "generator_candidate_import_report.json",
        }
        store: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for receipt in receipts:
            structure_id = str(receipt.get("structure_id") or "")
            request = requests_by_structure.get(structure_id)
            state = state_by_structure.get(structure_id)
            blockers = self._receipt_blockers(receipt, request, state)
            if blockers:
                issues.append({
                    "code": "GENERATOR_RECEIPT_IMPORT_REJECTED",
                    "message": "Generator receipt failed the deterministic import contract.",
                    "severity": "ERROR",
                    "details": {"structure_id": structure_id or None, "blockers": blockers},
                })
                continue
            assert request is not None and state is not None
            segment_id = str(state.get("segment_id") or request.get("segment_id") or structure_id)
            candidates = [
                {
                    "candidate_id": f"{structure_id}:AI_STRUCTURE_GENERATOR:{index}:{sha256_value(smiles)[:16]}",
                    "raw_smiles": smiles,
                }
                for index, smiles in enumerate(receipt["smiles_candidates"], start=1)
            ]
            comparison = self.rdkit_comparator.compare(candidates)
            analyses = {
                str(row.get("candidate_id")): row
                for row in comparison.candidates
                if isinstance(row, dict) and isinstance(row.get("candidate_id"), str)
            }
            archived: list[dict[str, Any]] = []
            for candidate in candidates:
                analysis = analyses.get(candidate["candidate_id"], {})
                anomalies = set(str(value) for value in analysis.get("anomaly_codes", []) if isinstance(value, str))
                valid = comparison.status == "SUCCESS" and analysis.get("parse_pass") is True and not anomalies.intersection(_INVALID_ANOMALIES)
                archived.append({
                    "candidate_id": candidate["candidate_id"],
                    "candidate_origin": "AI_STRUCTURE_GENERATOR",
                    "raw_smiles": candidate["raw_smiles"],
                    "raw_smiles_sha256": sha256_value(candidate["raw_smiles"]),
                    "rdkit_analysis": {key: value for key, value in analysis.items() if key != "backrender_png_base64"},
                    "candidate_status": "RDKIT_VALID" if valid else "RDKIT_INVALID",
                    "release_authority": "NONE",
                })
                png = analysis.get("backrender_png_base64")
                if isinstance(png, str) and png:
                    try:
                        render_dir.mkdir(parents=True, exist_ok=True)
                        (render_dir / f"{_safe(candidate['candidate_id'])}.png").write_bytes(base64.b64decode(png))
                    except (ValueError, OSError):
                        issues.append({
                            "code": "GENERATOR_CANDIDATE_BACKRENDER_WRITE_FAILED",
                            "message": "A candidate remained archived, but its RDKit backrender could not be written.",
                            "severity": "WARNING",
                            "details": {"candidate_id": candidate["candidate_id"]},
                        })
            resolution_status, selected_id = self._resolve(archived)
            entry = {
                "structure_id": structure_id,
                "segment_id": segment_id,
                "request_sha256": sha256_value(request),
                "receipt_sha256": sha256_value(receipt),
                "source_crop": str(request["source_crop"]),
                "source_crop_sha256": str(request["source_crop_sha256"]),
                "candidates": archived,
                "resolution_status": resolution_status,
                "selected_candidate_id": selected_id,
            }
            store.append(entry)
            base = _resolved_defaults(resolved_by_structure.get(structure_id, {}), structure_id, segment_id)
            evidence_id = f"generator-candidate-import:{sha256_value(entry)[:16]}"
            base["evidence_refs"] = list(dict.fromkeys([*base["evidence_refs"], evidence_id]))
            if selected_id is not None:
                selected = next(item for item in archived if item["candidate_id"] == selected_id)
                analysis = selected["rdkit_analysis"]
                base.update({
                    "candidate_a_id": archived[0]["candidate_id"] if archived else None,
                    "candidate_b_id": archived[1]["candidate_id"] if len(archived) > 1 else None,
                    "comparison_status": "SINGLE_VALID_CANDIDATE" if resolution_status == "SINGLE_VALID_CANDIDATE" else "DUAL_OCSR_ISOMORPHIC_PASS",
                    "candidate_graph_status": "SINGLE_CANDIDATE_AVAILABLE" if resolution_status == "SINGLE_VALID_CANDIDATE" else "DUAL_CANDIDATE_GRAPH_AGREEMENT",
                    "selected_candidate_id": selected_id,
                    "selected_smiles": selected["raw_smiles"],
                    "canonical_smiles": analysis.get("canonical_smiles"),
                    "selection_source": "AI_STRUCTURE_GENERATOR",
                    "rdkit_parse_pass": True,
                    "connectivity_pass": True,
                    "stereo_status": "UNRESOLVED",
                    "ai_review_status": "AI_PROPOSED_CANDIDATE",
                    "backrender_review_status": "NOT_REQUESTED",
                    "human_review_status": "NOT_REVIEWED",
                    "release_to_final": False,
                    "decision_reasons": [*base["decision_reasons"], "AI_GENERATOR_CANDIDATE_IMPORTED", resolution_status],
                })
            else:
                base.update({
                    "candidate_a_id": archived[0]["candidate_id"] if archived else None,
                    "candidate_b_id": archived[1]["candidate_id"] if len(archived) > 1 else None,
                    "comparison_status": "REVIEW_REQUIRED",
                    "candidate_graph_status": "DUAL_CANDIDATE_GRAPH_CONFLICT" if resolution_status == "CANDIDATE_GRAPH_CONFLICT" else "NO_VALID_CANDIDATE",
                    "selected_candidate_id": None,
                    "selected_smiles": None,
                    "canonical_smiles": None,
                    "selection_source": "NONE",
                    "rdkit_parse_pass": False,
                    "connectivity_pass": False,
                    "stereo_status": "NOT_EVALUATED",
                    "ai_review_status": "AI_EVIDENCE_INSUFFICIENT",
                    "backrender_review_status": "NOT_REQUESTED",
                    "human_review_status": "HUMAN_REVIEW_REQUIRED",
                    "release_to_final": False,
                    "decision_reasons": [*base["decision_reasons"], resolution_status],
                })
            resolved_by_structure[structure_id] = base
            provenance.append({
                "evidence_id": evidence_id,
                "producer": self.stage_id,
                "source_type": "HASH_BOUND_AI_STRUCTURE_GENERATOR_RECEIPT",
                "source_ref": str(paths["generator_receipts"]),
                "source_hash": sha256_value(receipt),
                "page": None,
                "bbox": None,
                "field_paths": [f"data.candidate_store[{structure_id}]"],
                "notes": "Candidate-only import; release authority is NONE.",
            })
        resolved_rows = [resolved_by_structure[key] for key in sorted(resolved_by_structure)]
        summary = Counter(item["resolution_status"] for item in store)
        summary["IMPORT_REJECTED"] = sum(
            issue["code"] == "GENERATOR_RECEIPT_IMPORT_REJECTED" for issue in issues
        )
        if not receipts:
            document_status, status = "NO_RECEIPTS", ModuleStatus.NO_DATA
        elif any(item["resolution_status"] in {"CANDIDATE_GRAPH_CONFLICT", "NO_VALID_CANDIDATE"} for item in store) or issues:
            document_status, status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, status = "IMPORT_COMPLETE", ModuleStatus.SUCCESS
        atomic_write_json(output_paths["candidate_store"], {
            "document_id": document_id,
            "importer_version": IMPORTER_VERSION,
            "candidate_store": store,
            "release_authority": "NONE",
        })
        atomic_write_json(output_paths["resolved_structures"], {
            "document_id": document_id,
            "arbitration_version": IMPORTER_VERSION,
            "structures": resolved_rows,
            "status_summary": dict(sorted(summary.items())),
        })
        atomic_write_json(output_paths["import_report"], {
            "document_id": document_id,
            "importer_version": IMPORTER_VERSION,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
            "release_authority": "NONE",
        })
        data = {
            "document_id": document_id,
            "importer_version": IMPORTER_VERSION,
            "source_paths": {name: str(path) for name, path in paths.items()},
            "rdkit_backend": self.rdkit_comparator.provenance_config(),
            "candidate_store": store,
            "resolved_structures": resolved_rows,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
            "release_authority": "NONE",
            "outputs": {name: str(path.resolve()) for name, path in output_paths.items()},
        }
        return ModuleExecution(
            status=status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "receipt_count": len(receipts),
                "imported_structure_count": len(store),
                "selected_structure_count": sum(item["selected_candidate_id"] is not None for item in store),
                "candidate_count": sum(len(item["candidates"]) for item in store),
            },
        )

    @staticmethod
    def _resolve(candidates: list[dict[str, Any]]) -> tuple[str, str | None]:
        valid = [item for item in candidates if item["candidate_status"] == "RDKIT_VALID"]
        if not valid:
            return "NO_VALID_CANDIDATE", None
        if len(valid) == 1:
            return "SINGLE_VALID_CANDIDATE", str(valid[0]["candidate_id"])
        canonicals = {
            str(item["rdkit_analysis"].get("canonical_smiles"))
            for item in valid
            if isinstance(item["rdkit_analysis"].get("canonical_smiles"), str)
        }
        if len(canonicals) == 1:
            selected = min(valid, key=lambda item: str(item["candidate_id"]))
            return "EQUIVALENT_VALID_CANDIDATES", str(selected["candidate_id"])
        return "CANDIDATE_GRAPH_CONFLICT", None

    @staticmethod
    def _receipt_blockers(
        receipt: dict[str, Any],
        request: dict[str, Any] | None,
        state: dict[str, Any] | None,
    ) -> list[str]:
        blockers: list[str] = []
        if receipt.get("response_contract") != GENERATOR_RESPONSE_CONTRACT:
            blockers.append("GENERATOR_RESPONSE_CONTRACT_MISMATCH")
        if request is None:
            blockers.append("GENERATOR_REQUEST_MISSING")
            return blockers
        if request.get("request_contract") != GENERATOR_REQUEST_CONTRACT:
            blockers.append("GENERATOR_REQUEST_CONTRACT_MISMATCH")
        if receipt.get("request_sha256") != sha256_value(request):
            blockers.append("GENERATOR_REQUEST_SHA256_MISMATCH")
        if receipt.get("structure_id") != request.get("structure_id"):
            blockers.append("GENERATOR_STRUCTURE_ID_MISMATCH")
        if state is None or state.get("state") != "AI_GENERATION_VALIDATION_PENDING":
            blockers.append("STATE_MACHINE_NOT_GENERATION_VALIDATION_PENDING")
        candidates = receipt.get("smiles_candidates")
        if not isinstance(candidates, list) or not 1 <= len(candidates) <= 3 or any(
            not isinstance(value, str) or not value.strip() for value in candidates
        ):
            blockers.append("GENERATOR_SMILES_CANDIDATES_INVALID")
        for field in _GENERATOR_FIELDS:
            if field not in receipt:
                blockers.append(f"GENERATOR_RESPONSE_{field.upper()}_MISSING")
        crop = request.get("source_crop")
        crop_sha = request.get("source_crop_sha256")
        if not isinstance(crop, str) or not Path(crop).is_file():
            blockers.append("GENERATOR_SOURCE_CROP_MISSING")
        elif not isinstance(crop_sha, str) or sha256_file(Path(crop)) != crop_sha:
            blockers.append("GENERATOR_SOURCE_CROP_SHA256_MISMATCH")
        return sorted(set(blockers))
