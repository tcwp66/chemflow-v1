"""Import one program-materialized Reviewer repair into normal validation."""

from __future__ import annotations

import base64
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.modules.quality_control.generator_import import (
    _INVALID_ANOMALIES,
    _data,
    _load_requests,
    _resolved_defaults,
    _safe,
)
from chem_workflow.modules.structure_resolver.rdkit_adapter import (
    RdkitCandidateComparator,
)
from chem_workflow.schemas.quality_control import (
    GENERATOR_CANDIDATE_IMPORT_SCHEMA,
    GENERATOR_IMPORT_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


IMPORTER_VERSION = "local-repair-candidate-import-1.0.0"


@dataclass(frozen=True)
class LocalRepairCandidateImportSettings:
    resolved_structures_path: Path
    state_machine_path: Path
    reviewer_requests_path: Path


class LocalRepairCandidateImporter(BaseModule):
    """Archive Reviewer repairs as raw LOCAL_REPAIR candidates.

    The state machine has already hash-validated the Reviewer receipt and, for
    ``STEREO_CIP_TARGETS``, has already asked RDKit to materialize the
    isomeric SMILES.  This importer grants no release authority; it only
    creates a normal resolved-structures input for complete revalidation.
    """

    stage_id = "generator_candidate_import"
    schema_name = GENERATOR_IMPORT_SCHEMA_NAME
    output_schema = GENERATOR_CANDIDATE_IMPORT_SCHEMA
    producer_version = IMPORTER_VERSION

    def __init__(
        self,
        settings: LocalRepairCandidateImportSettings,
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
            "reviewer_requests": self.settings.reviewer_requests_path.resolve(),
        }
        for name, path in paths.items():
            if not path.exists():
                raise FileNotFoundError(f"{name} does not exist: {path}")
        resolved_data = _data(paths["resolved_structures"])
        state_data = _data(paths["state_machine"])
        requests = {
            str(row["structure_id"]): row
            for row in _load_requests(paths["reviewer_requests"])
            if isinstance(row.get("structure_id"), str)
        }
        document_ids = {
            str(value.get("document_id"))
            for value in (resolved_data, state_data)
            if isinstance(value.get("document_id"), str)
            and value.get("document_id")
        }
        if len(document_ids) != 1:
            raise ValueError(
                "Local-repair import inputs must share exactly one document_id."
            )
        document_id = document_ids.pop()
        original_rows = [
            row
            for row in resolved_data.get("structures", [])
            if isinstance(row, dict)
            and isinstance(row.get("structure_id"), str)
        ]
        resolved_by_structure = {
            str(row["structure_id"]): dict(row) for row in original_rows
        }

        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        render_dir = artifact_dir / "candidate_backrenders"
        output_paths = {
            "candidate_store": artifact_dir / "local_repair_candidate_store.json",
            "resolved_structures": artifact_dir / "resolved_structures.json",
            "import_report": artifact_dir / "local_repair_candidate_import_report.json",
        }
        store: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []

        for state in state_data.get("records", []):
            if (
                not isinstance(state, dict)
                or state.get("state") != "LOCAL_REPAIR_REQUIRED"
                or not isinstance(state.get("structure_id"), str)
            ):
                continue
            structure_id = str(state["structure_id"])
            history = state.get("history")
            repair = next(
                (
                    item
                    for item in reversed(history if isinstance(history, list) else [])
                    if isinstance(item, dict)
                    and item.get("state") == "LOCAL_REPAIR_REQUIRED"
                    and isinstance(item.get("repaired_smiles_candidate"), str)
                    and item["repaired_smiles_candidate"].strip()
                    and isinstance(item.get("reviewer_receipt_sha256"), str)
                ),
                None,
            )
            request = requests.get(structure_id)
            if repair is None or request is None:
                issues.append({
                    "code": "LOCAL_REPAIR_IMPORT_REJECTED",
                    "message": "A local repair lacks its materialized candidate or current Reviewer request.",
                    "severity": "ERROR",
                    "details": {"structure_id": structure_id},
                })
                continue
            smiles = str(repair["repaired_smiles_candidate"]).strip()
            candidate_id = (
                f"{structure_id}:LOCAL_REPAIR:"
                f"{sha256_value(smiles)[:16]}"
            )
            comparison = self.rdkit_comparator.compare([{
                "candidate_id": candidate_id,
                "raw_smiles": smiles,
            }])
            analysis = next(
                (
                    row
                    for row in comparison.candidates
                    if isinstance(row, dict)
                    and row.get("candidate_id") == candidate_id
                ),
                {},
            )
            anomalies = {
                str(value)
                for value in analysis.get("anomaly_codes", [])
                if isinstance(value, str)
            }
            valid = (
                comparison.status == "SUCCESS"
                and analysis.get("parse_pass") is True
                and not anomalies.intersection(_INVALID_ANOMALIES)
            )
            archived = {
                "candidate_id": candidate_id,
                "candidate_origin": "LOCAL_REPAIR",
                "raw_smiles": smiles,
                "raw_smiles_sha256": sha256_value(smiles),
                "rdkit_analysis": {
                    key: value
                    for key, value in analysis.items()
                    if key != "backrender_png_base64"
                },
                "candidate_status": "RDKIT_VALID" if valid else "RDKIT_INVALID",
                "release_authority": "NONE",
            }
            png = analysis.get("backrender_png_base64")
            if isinstance(png, str) and png:
                try:
                    render_dir.mkdir(parents=True, exist_ok=True)
                    (render_dir / f"{_safe(candidate_id)}.png").write_bytes(
                        base64.b64decode(png)
                    )
                except (ValueError, OSError):
                    issues.append({
                        "code": "LOCAL_REPAIR_BACKRENDER_WRITE_FAILED",
                        "message": "The local repair remained archived, but its backrender could not be written.",
                        "severity": "WARNING",
                        "details": {"structure_id": structure_id},
                    })
            source_crop = request.get("source_crop")
            source_crop_sha256 = request.get("source_crop_sha256")
            if not isinstance(source_crop, str) or not isinstance(
                source_crop_sha256, str
            ):
                valid = False
            entry = {
                "structure_id": structure_id,
                "segment_id": str(state.get("segment_id") or structure_id),
                "request_sha256": sha256_value(request),
                "receipt_sha256": str(repair["reviewer_receipt_sha256"]),
                "source_crop": str(source_crop or "unavailable"),
                "source_crop_sha256": str(source_crop_sha256 or "0" * 64),
                "candidates": [archived],
                "resolution_status": (
                    "SINGLE_VALID_CANDIDATE" if valid else "NO_VALID_CANDIDATE"
                ),
                "selected_candidate_id": candidate_id if valid else None,
            }
            store.append(entry)
            base = _resolved_defaults(
                resolved_by_structure.get(structure_id, {}),
                structure_id,
                entry["segment_id"],
            )
            evidence_id = f"local-repair-import:{sha256_value(entry)[:16]}"
            base["evidence_refs"] = list(dict.fromkeys([
                *base["evidence_refs"],
                evidence_id,
            ]))
            if valid:
                base.update({
                    "candidate_a_id": candidate_id,
                    "candidate_b_id": None,
                    "comparison_status": "SINGLE_VALID_CANDIDATE",
                    "candidate_graph_status": "SINGLE_CANDIDATE_AVAILABLE",
                    "selected_candidate_id": candidate_id,
                    "selected_smiles": smiles,
                    "canonical_smiles": analysis.get("canonical_smiles"),
                    "selection_source": "LOCAL_REPAIR",
                    "rdkit_parse_pass": True,
                    "connectivity_pass": True,
                    "stereo_status": "UNRESOLVED",
                    "ai_review_status": "AI_PROPOSED_CANDIDATE",
                    "backrender_review_status": "NOT_REQUESTED",
                    "human_review_status": "NOT_REVIEWED",
                    "release_to_final": False,
                    "decision_reasons": [
                        *base["decision_reasons"],
                        "LOCAL_REPAIR_CANDIDATE_IMPORTED",
                        "COMPLETE_REVALIDATION_REQUIRED",
                    ],
                    **({
                        "stereo_cip_targets": repair["stereo_cip_targets"]
                    } if isinstance(repair.get("stereo_cip_targets"), list) else {}),
                })
            else:
                base.update({
                    "comparison_status": "REVIEW_REQUIRED",
                    "candidate_graph_status": "NO_VALID_CANDIDATE",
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
                    "decision_reasons": [
                        *base["decision_reasons"],
                        "LOCAL_REPAIR_RDKIT_INVALID",
                    ],
                })
            resolved_by_structure[structure_id] = base
            provenance.append({
                "evidence_id": evidence_id,
                "producer": self.stage_id,
                "source_type": "HASH_BOUND_UNIVERSAL_REVIEWER_LOCAL_REPAIR",
                "source_ref": str(paths["state_machine"]),
                "source_hash": str(repair["reviewer_receipt_sha256"]),
                "page": None,
                "bbox": None,
                "field_paths": [f"data.candidate_store[{structure_id}]"],
                "notes": "Candidate-only import; release authority is NONE and complete revalidation is required.",
            })

        summary = Counter(item["resolution_status"] for item in store)
        if not store:
            document_status, status = "NO_RECEIPTS", ModuleStatus.NO_DATA
        elif issues or any(
            item["resolution_status"] != "SINGLE_VALID_CANDIDATE"
            for item in store
        ):
            document_status, status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, status = "IMPORT_COMPLETE", ModuleStatus.SUCCESS
        resolved_rows = [
            resolved_by_structure[key] for key in sorted(resolved_by_structure)
        ]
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
            "outputs": {
                name: str(path.resolve()) for name, path in output_paths.items()
            },
        }
        return ModuleExecution(
            status=status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "imported_structure_count": len(store),
                "selected_structure_count": sum(
                    item["selected_candidate_id"] is not None for item in store
                ),
            },
        )
