"""Evidence-bound coverage accounting independent of compound-number continuity."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.schemas.quality_control import COVERAGE_AUDIT_SCHEMA, COVERAGE_AUDIT_SCHEMA_NAME
from chem_workflow.statuses.common import ModuleStatus


AUDITOR_VERSION = "coverage-auditor-1.0.0"


@dataclass(frozen=True)
class CoverageAuditSettings:
    target_inventory_path: Path
    extraction_records_path: Path
    structure_state_machine_path: Path | None = None


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected public data object: {path}")
    return data


def _rows(data: dict[str, Any], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    for key in keys:
        rows = data.get(key)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


def _identifier(row: dict[str, Any]) -> str | None:
    for key in ("target_id", "reaction_id", "reaction_instance_id", "structure_id", "record_id"):
        value = row.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _validated(row: dict[str, Any]) -> bool:
    if row.get("validated") is True:
        return True
    if row.get("validation_status") in {"PASS", "VALIDATED", "STRUCTURE_VALID", "REACTION_VALID"}:
        return True
    state = row.get("state")
    return state in {"UNIVERSAL_REVIEW_REQUIRED", "FORMAL_RELEASE_ELIGIBLE"}


class CoverageAuditor(BaseModule):
    stage_id = "coverage_auditor"
    schema_name = COVERAGE_AUDIT_SCHEMA_NAME
    output_schema = COVERAGE_AUDIT_SCHEMA
    producer_version = AUDITOR_VERSION

    def __init__(self, settings: CoverageAuditSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "auditor_version": AUDITOR_VERSION,
            "source_paths": {},
            "classes": [],
            "totals": {},
            "unaccounted_target_ids": [],
            "unexpected_record_ids": [],
            "status_summary": {"NO_TARGETS": 1},
            "document_status": "NO_TARGETS",
            "outputs": {"coverage_audit": "unavailable", "coverage_gaps": "unavailable"},
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "target_inventory": self.settings.target_inventory_path.resolve(),
            "extraction_records": self.settings.extraction_records_path.resolve(),
        }
        if self.settings.structure_state_machine_path is not None:
            paths["structure_state_machine"] = self.settings.structure_state_machine_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} does not exist: {path}")
        inventory = _data(paths["target_inventory"])
        extraction = _data(paths["extraction_records"])
        state = _data(paths["structure_state_machine"]) if "structure_state_machine" in paths else {}
        document_ids = {
            str(value.get("document_id"))
            for value in (inventory, extraction, state)
            if isinstance(value.get("document_id"), str) and value.get("document_id")
        }
        if len(document_ids) != 1:
            raise ValueError("Coverage inputs must share exactly one document_id.")
        document_id = document_ids.pop()
        targets = _rows(inventory, ("targets", "records"))
        target_by_id: dict[str, dict[str, Any]] = {}
        for row in targets:
            target_id = _identifier(row)
            record_class = row.get("record_class")
            evidence_refs = row.get("evidence_refs")
            if not target_id or not isinstance(record_class, str) or not record_class:
                raise ValueError("Every coverage target requires target_id, record_class and evidence_refs.")
            if not isinstance(evidence_refs, list) or not any(isinstance(value, str) and value for value in evidence_refs):
                raise ValueError(f"Coverage target {target_id} lacks evidence-bound provenance.")
            if target_id in target_by_id:
                raise ValueError(f"Duplicate coverage target_id: {target_id}")
            target_by_id[target_id] = row
        extraction_rows = _rows(extraction, ("records", "reactions", "reaction_instances", "structures"))
        state_rows = _rows(state, ("records",))
        record_by_id = {
            identifier: row
            for row in extraction_rows
            if (identifier := _identifier(row)) is not None
        }
        state_by_id = {
            identifier: row
            for row in state_rows
            if (identifier := _identifier(row)) is not None
        }
        # A target may bind its structure state explicitly without relying on
        # numerical label continuity.
        for target_id, target in target_by_id.items():
            structure_id = target.get("structure_id")
            if isinstance(structure_id, str) and structure_id in state_by_id:
                state_by_id[target_id] = state_by_id[structure_id]
        by_class: dict[str, list[str]] = defaultdict(list)
        for target_id, target in target_by_id.items():
            by_class[str(target["record_class"])].append(target_id)
        classes: list[dict[str, Any]] = []
        unaccounted: list[str] = []
        for record_class in sorted(by_class):
            identifiers = sorted(by_class[record_class])
            extracted_ids = [target_id for target_id in identifiers if target_id in record_by_id]
            validated_ids = [
                target_id
                for target_id in extracted_ids
                if _validated(record_by_id[target_id]) or _validated(state_by_id.get(target_id, {}))
            ]
            released_ids = [
                target_id
                for target_id in identifiers
                if state_by_id.get(target_id, {}).get("formal_release_eligible") is True
                or record_by_id.get(target_id, {}).get("formal_release_eligible") is True
            ]
            missing_ids = sorted(set(identifiers) - set(extracted_ids))
            unaccounted.extend(missing_ids)
            classes.append({
                "record_class": record_class,
                "discovered_count": len(identifiers),
                "extracted_count": len(extracted_ids),
                "validated_count": len(validated_ids),
                "formal_release_count": len(released_ids),
                "target_ids": identifiers,
                "missing_target_ids": missing_ids,
                "validated_target_ids": validated_ids,
                "formal_release_target_ids": released_ids,
            })
        unexpected = sorted(set(record_by_id) - set(target_by_id))
        totals = {
            "discovered_count": len(target_by_id),
            "extracted_count": sum(row["extracted_count"] for row in classes),
            "validated_count": sum(row["validated_count"] for row in classes),
            "formal_release_count": sum(row["formal_release_count"] for row in classes),
            "all_discovered_targets_accounted": not unaccounted,
        }
        summary = Counter({
            "DISCOVERED": totals["discovered_count"],
            "EXTRACTED": totals["extracted_count"],
            "VALIDATED": totals["validated_count"],
            "FORMAL_RELEASED": totals["formal_release_count"],
            "UNACCOUNTED": len(unaccounted),
            "UNEXPECTED": len(unexpected),
        })
        if not target_by_id:
            document_status, status = "NO_TARGETS", ModuleStatus.NO_DATA
        elif unaccounted:
            document_status, status = "COVERAGE_INCOMPLETE", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, status = "COVERAGE_COMPLETE", ModuleStatus.SUCCESS
        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        output_paths = {
            "coverage_audit": artifact_dir / "coverage_audit.json",
            "coverage_gaps": artifact_dir / "coverage_gaps.json",
        }
        atomic_write_json(output_paths["coverage_audit"], {
            "document_id": document_id,
            "auditor_version": AUDITOR_VERSION,
            "classes": classes,
            "totals": totals,
            "document_status": document_status,
        })
        atomic_write_json(output_paths["coverage_gaps"], {
            "document_id": document_id,
            "auditor_version": AUDITOR_VERSION,
            "unaccounted_target_ids": sorted(unaccounted),
            "unexpected_record_ids": unexpected,
        })
        data = {
            "document_id": document_id,
            "auditor_version": AUDITOR_VERSION,
            "source_paths": {name: str(path) for name, path in paths.items()},
            "classes": classes,
            "totals": totals,
            "unaccounted_target_ids": sorted(unaccounted),
            "unexpected_record_ids": unexpected,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
            "outputs": {name: str(path.resolve()) for name, path in output_paths.items()},
        }
        provenance = [{
            "evidence_id": f"coverage-audit:{sha256_value(data)[:16]}",
            "producer": self.stage_id,
            "source_type": "EVIDENCE_BOUND_TARGET_INVENTORY",
            "source_ref": str(paths["target_inventory"]),
            "source_hash": sha256_value(targets),
            "page": None,
            "bbox": None,
            "field_paths": ["data.classes", "data.totals"],
            "notes": "Coverage denominator comes only from explicit evidence-bound target records; numbering continuity is not used.",
        }]
        return ModuleExecution(
            status=status,
            data=data,
            provenance=provenance,
            metrics={
                **totals,
                "unaccounted_count": len(unaccounted),
                "unexpected_record_count": len(unexpected),
            },
        )
