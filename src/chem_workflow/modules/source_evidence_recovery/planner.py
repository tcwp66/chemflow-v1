"""Build source-only Codex recovery requests for evidence-blocked structures."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file
from chem_workflow.modules.event_role_identity import (
    build_event_role_identity,
    valid_event_role_identity,
)
from chem_workflow.schemas.source_evidence_recovery import (
    REQUESTS_SCHEMA_NAME,
    REQUESTS_VERSION,
    SOURCE_EVIDENCE_RECOVERY_REQUESTS_SCHEMA,
)
from chem_workflow.statuses.common import ModuleStatus


_SEMANTIC_CHECKS = (
    "formula_hrms",
    "name_scaffold_substitution",
    "protecting_group_lifecycle",
    "stereochemistry",
    "cross_page_identity",
)
_RECOVERABLE_BLOCKER_CATEGORIES = {
    "COMPOUND_LABEL": "compound_label",
    "FORMULA": "formula_hrms",
    "HRMS": "formula_hrms",
    "SEMANTIC_CONTEXT": "reaction_context",
    "CONTEXT_BUNDLE": "reaction_context",
    "STEREO": "stereochemistry",
    "IDENTITY": "cross_page_identity",
    "ABBREVIATION": "abbreviation_definitions",
}
_AUDIT_RECOVERY_CATEGORIES = {
    "scaffold": "name_scaffold_substitution",
    "ring_connectivity": "name_scaffold_substitution",
    "functional_groups_and_bond_orders": "name_scaffold_substitution",
    "substituents_and_positions": "name_scaffold_substitution",
    "elements_abbreviations_protecting_groups": "abbreviation_definitions",
    "reaction_pairing": "reaction_context",
    "bond_changes_atom_sources_reaction_type": "reaction_context",
    "condition_roles": "reaction_context",
    "stereochemistry": "stereochemistry",
    "stereo_lifecycle": "stereochemistry",
}


@dataclass(frozen=True)
class SourceEvidenceRecoveryPlannerSettings:
    structure_state_machine_path: Path
    source_documents: tuple[tuple[str, Path], ...]


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    result = value.get("data", value)
    if not isinstance(result, dict):
        raise ValueError(f"Expected public data object: {path}")
    return result


def _safe_file_name(value: str) -> str:
    return "".join(character if character.isalnum() or character in {"-", "_"} else "_" for character in value)


class SourceEvidenceRecoveryPlanner(BaseModule):
    stage_id = "source_evidence_recovery_planner"
    schema_name = REQUESTS_SCHEMA_NAME
    output_schema = SOURCE_EVIDENCE_RECOVERY_REQUESTS_SCHEMA
    producer_version = REQUESTS_VERSION

    def __init__(self, settings: SourceEvidenceRecoveryPlannerSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "planner_version": REQUESTS_VERSION,
            "source_paths": {},
            "source_documents": [],
            "requests": [],
            "status_summary": {"NO_REQUESTS": 1},
            "document_status": "SOURCE_UNAVAILABLE",
            "release_authority": "NONE",
            "outputs": {
                "request_bundle": "unavailable",
                "request_dir": "unavailable",
                "planning_report": "unavailable",
            },
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        state_path = self.settings.structure_state_machine_path.resolve()
        if not state_path.is_file():
            raise FileNotFoundError(f"structure_state_machine does not exist: {state_path}")
        state = _data(state_path)
        document_id = state.get("document_id")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError("The state-machine artifact has no document_id.")

        source_documents: list[dict[str, str]] = []
        for role, path_value in self.settings.source_documents:
            path = path_value.resolve()
            if role not in {"MAIN_ARTICLE", "SUPPORTING_INFORMATION", "SOURCE_CONTEXT"}:
                raise ValueError(f"Unsupported source document role: {role}")
            if not path.is_file():
                raise FileNotFoundError(f"Source document does not exist: {path}")
            source_documents.append({"role": role, "path": str(path), "sha256": sha256_file(path)})

        crop_by_segment: dict[str, dict[str, Any]] = {}
        crop_path_value = state.get("source_paths", {}).get("crop_qc")
        if isinstance(crop_path_value, str) and Path(crop_path_value).is_file():
            crop_data = _data(Path(crop_path_value))
            crop_by_segment = {
                str(row["segment_id"]): row
                for row in crop_data.get("crops", [])
                if isinstance(row, dict) and isinstance(row.get("segment_id"), str)
            }
        ocsr_by_segment: dict[str, dict[str, Any]] = {}
        ocsr_path_value = state.get("source_paths", {}).get("ocsr_candidates")
        if isinstance(ocsr_path_value, str) and Path(ocsr_path_value).is_file():
            ocsr_data = _data(Path(ocsr_path_value))
            ocsr_by_segment = {
                str(row["segment_id"]): row
                for row in ocsr_data.get("targets", [])
                if isinstance(row, dict) and isinstance(row.get("segment_id"), str)
            }

        requests: list[dict[str, Any]] = []
        blocked_without_source: list[str] = []
        for record in state.get("records", []):
            if not isinstance(record, dict) or record.get("state") != "INSUFFICIENT_EVIDENCE":
                continue
            structure_id = record.get("structure_id")
            segment_id = record.get("segment_id")
            if not isinstance(structure_id, str) or not isinstance(segment_id, str):
                continue
            categories = {
                check
                for check in _SEMANTIC_CHECKS
                if record.get("program_checks", {}).get(check) in {
                    "NOT_EVALUATED", "INSUFFICIENT_EVIDENCE", "CONFLICT",
                }
            }
            for blocker in record.get("blocking_reasons", []):
                if not isinstance(blocker, str):
                    continue
                for token, category in _RECOVERABLE_BLOCKER_CATEGORIES.items():
                    if token in blocker:
                        categories.add(category)
            if any(
                isinstance(item, dict)
                and item.get("state") == "INSUFFICIENT_EVIDENCE"
                and isinstance(item.get("reviewer_semantic_checks"), dict)
                for item in record.get("history", [])
            ):
                for item in record["history"]:
                    checks = item.get("reviewer_semantic_checks") if isinstance(item, dict) else None
                    if not isinstance(checks, dict):
                        continue
                    categories.update(
                        name for name, result in checks.items()
                        if name in _SEMANTIC_CHECKS
                        and isinstance(result, dict)
                        and result.get("status") == "INSUFFICIENT_EVIDENCE"
                    )
                    audits = item.get("reviewer_audits")
                    if isinstance(audits, dict):
                        categories.update(
                            _AUDIT_RECOVERY_CATEGORIES[name]
                            for name, result in audits.items()
                            if name in _AUDIT_RECOVERY_CATEGORIES
                            and isinstance(result, dict)
                            and result.get("status") == "INSUFFICIENT_EVIDENCE"
                        )
            crop = crop_by_segment.get(segment_id, {})
            target = ocsr_by_segment.get(segment_id, {})
            crop_hash_value = crop.get("selected_crop_sha256")
            event_identity = build_event_role_identity(
                structure_id=structure_id,
                segment_id=segment_id,
                source_crop_sha256=(
                    crop_hash_value if isinstance(crop_hash_value, str) else None
                ),
                sources=(target, crop),
            )
            has_event_role_identity = valid_event_role_identity(
                event_identity,
                source_crop_sha256=(
                    crop_hash_value if isinstance(crop_hash_value, str) else None
                ),
            )
            # A printed compound label is optional when the current source
            # already binds the crop to a unique reaction event and role.
            # This avoids asking source recovery to invent labels for
            # unnumbered transformation schemes.
            if has_event_role_identity:
                categories.discard("compound_label")
            elif categories:
                categories.add("compound_label")
            if not categories:
                continue

            source_files = list(source_documents)
            crop_path_value = crop.get("selected_crop_path")
            if isinstance(crop_path_value, str) and Path(crop_path_value).is_file():
                crop_path = Path(crop_path_value).resolve()
                crop_hash = sha256_file(crop_path)
                if not isinstance(crop_hash_value, str) or crop_hash_value == crop_hash:
                    source_files.insert(0, {"role": "SOURCE_CROP", "path": str(crop_path), "sha256": crop_hash})
            if not source_files:
                blocked_without_source.append(structure_id)
                continue

            requests.append({
                "request_contract": "chem_workflow.ai_source_evidence_recovery_request/v1",
                "document_id": document_id,
                "structure_id": structure_id,
                "segment_id": segment_id,
                "missing_evidence_categories": sorted(categories),
                "source_files": source_files,
                "required_response_contract": "chem_workflow.ai_source_evidence_recovery_response/v1",
                "source_only_rules": {
                    "candidate_structures_withheld": True,
                    "ocsr_outputs_withheld": True,
                    "prior_reviews_withheld": True,
                    "release_state_withheld": True,
                    "exact_source_locations_required": True,
                },
                "release_authority": "NONE",
            })

        context.prepare()
        output_dir = context.artifact_dir / self.stage_id
        request_dir = output_dir / "requests"
        bundle_path = output_dir / "source_evidence_recovery_requests.json"
        report_path = output_dir / "source_evidence_recovery_planning_report.json"
        request_dir.mkdir(parents=True, exist_ok=True)
        for request in requests:
            atomic_write_json(request_dir / f"{_safe_file_name(request['structure_id'])}.json", request)
        atomic_write_json(bundle_path, {
            "document_id": document_id,
            "planner_version": REQUESTS_VERSION,
            "requests": requests,
            "release_authority": "NONE",
        })
        atomic_write_json(report_path, {
            "document_id": document_id,
            "request_count": len(requests),
            "blocked_without_source": blocked_without_source,
            "release_authority": "NONE",
        })
        if requests:
            document_status, status = "REQUESTS_READY", ModuleStatus.REVIEW_REQUIRED
        elif blocked_without_source:
            document_status, status = "SOURCE_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, status = "NO_RECOVERY_REQUIRED", ModuleStatus.SUCCESS
        summary = Counter({"REQUESTS_READY": len(requests), "SOURCE_UNAVAILABLE": len(blocked_without_source)})
        data = {
            "document_id": document_id,
            "planner_version": REQUESTS_VERSION,
            "source_paths": {"structure_state_machine": str(state_path)},
            "source_documents": source_documents,
            "requests": requests,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
            "release_authority": "NONE",
            "outputs": {
                "request_bundle": str(bundle_path.resolve()),
                "request_dir": str(request_dir.resolve()),
                "planning_report": str(report_path.resolve()),
            },
        }
        provenance = [{
            "evidence_id": f"source-recovery-plan-{sha256_file(state_path)[:16]}",
            "producer": self.stage_id,
            "source_type": "STATE_MACHINE_RECOVERY_ROUTE",
            "source_ref": str(state_path),
            "source_hash": sha256_file(state_path),
            "page": None,
            "bbox": None,
            "field_paths": ["data.requests"],
            "notes": "Requests contain source files and missing categories only; candidate structures and prior decisions are withheld.",
        }]
        return ModuleExecution(
            status=status,
            data=data,
            provenance=provenance,
            issues=[] if not blocked_without_source else [{
                "code": "SOURCE_EVIDENCE_RECOVERY_SOURCE_UNAVAILABLE",
                "message": "One or more evidence-blocked structures have no readable source file.",
                "severity": "WARNING",
                "details": {"structure_ids": blocked_without_source},
            }],
            metrics={"request_count": len(requests), "source_unavailable_count": len(blocked_without_source)},
        )
