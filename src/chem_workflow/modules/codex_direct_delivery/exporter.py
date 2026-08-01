"""Emit a hash-scoped, user-authorized Codex direct-delivery CSV.

This module is deliberately separate from formal Graph/AHO delivery.  It has
no release flags to grant and does not mutate legacy artifacts; it preserves
the raw OCSR candidate and the Codex repair decision alongside the CSV.
"""

from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

from chem_workflow.config import load_config
from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value, write_jsonl
from chem_workflow.modules.codex_direct_delivery.authorization import (
    resolve_direct_delivery_authorization,
)
from chem_workflow.modules.codex_direct_delivery.condition_bundle import (
    CONDITION_CSV_HEADERS,
    condition_csv_values,
    condition_field_summary,
    merge_condition_bundles,
    normalize_condition_bundle,
)
from chem_workflow.schemas.codex_direct_delivery import (
    CODEX_DIRECT_DELIVERY_MODE,
    CODEX_DIRECT_DELIVERY_SCHEMA,
    CODEX_DIRECT_DELIVERY_SCHEMA_NAME,
)
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.schemas.condition_structuring import CONDITION_STRUCTURING_SCHEMA
from chem_workflow.statuses.common import ModuleStatus
from chem_workflow.modules.codex_direct_delivery.reaction_audit import (
    CODEX_CONFIDENCE_STATUS,
    REACTION_AUDIT_VERSION,
    ReactionAuditError,
    canonical_smiles,
    validate_reaction_audit,
    validate_template_audits,
)
from chem_workflow.modules.codex_direct_delivery.structure_audit import (
    STRUCTURE_AUDIT_VERSION,
    StructureAuditError,
    validate_structure_audit,
    validate_stereo_audit,
)


EXPORTER_VERSION = "codex-direct-delivery-2.10.0"
LEGACY_DECISION_SCHEMA = "chem_workflow.codex_direct_decisions/v3"
# Version 4 rejects a purely syntactic/graph-self-consistent review.  It adds
# a source-to-backrender check table, independently transcribed source graphs,
# substitution-position observations, and a CIP assertion.  Earlier decisions
# cannot be replayed as though they received this stronger audit.
DECISION_SCHEMA = "chem_workflow.codex_direct_decisions/v4"
PARTIAL_DECISION_SCHEMA = "chem_workflow.codex_direct_decisions/v5"
CSV_HEADERS = [
    "reaction_id", "scheme", "product_label", "reactant_smiles", "product_smiles", "reaction_smiles",
    "yield", "conversion", "ee", "dr", "er", "conditions", "stereo_status", "codex_action", "codex_confidence",
    "source_figure_id", "source_image_sha256", "source_crop_sha256", "source_candidate_id",
    "source_candidate_smiles", "repair_reason", "codex_review_note",
    *CONDITION_CSV_HEADERS,
    "delivery_mode", "formal_release",
]


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _normalise_formula(value: str) -> str:
    return "".join(value.split()).replace("·", ".")


def _has_likely_mojibake(value: str) -> bool:
    """Reject the recurring UTF-8-as-legacy-codepage damage seen in conditions.

    This intentionally targets impossible-for-an-English-chemistry-condition
    replacement glyphs and the observed mojibake marker characters, rather
    than rejecting legitimate non-ASCII symbols such as `·`, `°`, or `ν`.
    """

    return "\ufffd" in value or any(marker in value for marker in ("璺", "閳", "鎺", "鑴", "璋", "痯"))


def _contains_stereo_encoding(smiles: str) -> bool:
    """Return whether a delivered SMILES claims atom or bond stereochemistry."""

    if "@" in smiles or "/" in smiles or "\\" in smiles:
        return True
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        return False
    return any(
        atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
        for atom in molecule.GetAtoms()
    ) or any(
        bond.GetStereo() != Chem.BondStereo.STEREONONE
        for bond in molecule.GetBonds()
    )


def _connectivity_only_smiles(smiles: str) -> str:
    """Remove all unconfirmed atom/bond stereo while preserving connectivity."""

    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise ValueError("cannot create connectivity-only SMILES from an invalid graph")
    Chem.RemoveStereochemistry(molecule)
    return Chem.MolToSmiles(molecule, canonical=True, isomericSmiles=False)


@dataclass(frozen=True)
class CodexDirectDeliverySettings:
    decisions_path: Path
    source_pdf_path: Path
    release_policy_path: Path
    condition_structuring_path: Path | None = None


def _write_csv(path: Path, rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    # Excel on Chinese Windows often assumes a legacy code page for a plain
    # UTF-8 CSV.  The UTF-8 BOM makes symbols such as Å and ° unambiguous.
    with temporary.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\r\n")
        writer.writerow(CSV_HEADERS)
        writer.writerows(rows)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


class CodexDirectDeliveryExporter(BaseModule):
    stage_id = "codex_direct_delivery"
    schema_name = CODEX_DIRECT_DELIVERY_SCHEMA_NAME
    output_schema = CODEX_DIRECT_DELIVERY_SCHEMA
    public_artifact_filename = "codex_direct_delivery_payload.json"
    public_envelope_filename = "codex_direct_delivery.json"

    def __init__(self, settings: CodexDirectDeliverySettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "exporter_version": EXPORTER_VERSION,
            "delivery_mode": CODEX_DIRECT_DELIVERY_MODE,
            "formal_release": False,
            "document_id": "unavailable",
            "source_pdf_sha256": "0" * 64,
            "csv_path": "unavailable",
            "records_jsonl": "unavailable",
            "manifest_json": "unavailable",
            "record_count": 0,
            "repaired_smiles_count": 0,
            "completion_status": "LEGACY_AUDIT_INCOMPLETE",
            "is_complete": False,
            "incomplete_record_count": 0,
            "completion_blockers": ["delivery did not complete"],
            "review_mode": "CODEX_SELF_REVIEW",
            "manual_review_required": False,
            "reaction_audit_version": REACTION_AUDIT_VERSION,
            "structure_audit_version": STRUCTURE_AUDIT_VERSION,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        decisions_path = self.settings.decisions_path.resolve()
        source_pdf = self.settings.source_pdf_path.resolve()
        policy_path = self.settings.release_policy_path.resolve()
        decision = load_json(decisions_path)
        if not isinstance(decision, dict):
            return self._fail("INVALID_CODEX_DECISIONS", "Decision input must be a JSON object.")
        decision_schema = decision.get("decision_schema")
        if decision_schema not in {LEGACY_DECISION_SCHEMA, DECISION_SCHEMA, PARTIAL_DECISION_SCHEMA}:
            return self._fail(
                "UNSUPPORTED_CODEX_DECISION_SCHEMA",
                f"Decision input must declare {LEGACY_DECISION_SCHEMA}, {DECISION_SCHEMA}, or {PARTIAL_DECISION_SCHEMA}.",
            )
        actual_pdf_sha = sha256_file(source_pdf)
        try:
            override = self._match_override(load_config(policy_path), decision, actual_pdf_sha)
        except ValueError as exc:
            return self._fail("DIRECT_DELIVERY_NOT_AUTHORIZED", str(exc))
        try:
            compiled_conditions = self._load_compiled_conditions(decision)
        except ValueError as exc:
            return self._fail("CONDITION_STRUCTURING_BINDING_FAILED", str(exc))
        records = self._materialize_records(decision, compiled_conditions)
        if not isinstance(records, list) or not records:
            return self._fail("EMPTY_CODEX_DIRECT_DELIVERY", "Decision input must contain at least one record.")
        try:
            if decision_schema == LEGACY_DECISION_SCHEMA:
                templates = {}
                condition_warnings = self._validate_legacy_records(records)
            elif decision_schema == PARTIAL_DECISION_SCHEMA:
                templates = {}
                review_gaps = self._codex_review_coverage_gaps(decision.get("codex_review_coverage"), records)
                if review_gaps:
                    self._downgrade_to_partial_evidence(records, review_gaps)
                condition_warnings = self._validate_partial_records(records)
            else:
                templates = validate_template_audits(decision.get("template_audits"))
                condition_warnings = self._validate_records(records, templates)
        except ReactionAuditError as exc:
            return self._fail("REACTION_AUDIT_FAILED", str(exc))
        except StructureAuditError as exc:
            return self._fail("STRUCTURE_AUDIT_FAILED", str(exc))
        except ValueError as exc:
            return self._fail("INVALID_CODEX_DIRECT_RECORD", str(exc))
        condition_bundle_warnings = self._normalize_condition_records(records)
        for reaction_id, items in condition_bundle_warnings.items():
            condition_warnings.setdefault(reaction_id, []).extend(items)
        identity_conflicts = self._same_structure_different_label_conflicts(records)
        if identity_conflicts:
            return self._fail(
                "SAME_STRUCTURE_DIFFERENT_LABEL_CONFLICT",
                "Distinct product labels resolve to the same canonical product structure. "
                "Recheck source-card binding and visible substituents before delivery.",
                {"conflicts": identity_conflicts},
            )
        context.prepare()
        output_dir = context.artifact_dir / self.stage_id
        csv_path = output_dir / "codex_direct_delivery.csv"
        jsonl_path = output_dir / "codex_direct_delivery_records.jsonl"
        manifest_path = output_dir / "codex_direct_delivery_manifest.json"
        existing = [str(path) for path in (csv_path, jsonl_path, manifest_path) if path.exists()]
        if existing:
            return self._fail("DIRECT_DELIVERY_OUTPUT_EXISTS", "Refusing to replace an existing direct delivery; use a new run_id.", {"paths": existing})
        csv_rows = [self._csv_row(record) for record in records]
        _write_csv(csv_path, csv_rows)
        output_records = [
            self._record_with_delivery_metadata(
                record,
                condition_warnings.get(str(record["reaction_id"]), []),
            )
            for record in records
        ]
        write_jsonl(jsonl_path, output_records)
        repaired = sum(str(record.get("codex_action")).startswith("REPAIRED_") for record in records)
        completion = self._completion_status(decision_schema, records)
        manifest = {
            "manifest_version": "codex-direct-delivery-manifest-2.0.0",
            "delivery_mode": CODEX_DIRECT_DELIVERY_MODE,
            "formal_release": False,
            "document_id": decision["document_id"],
            "source_pdf": str(source_pdf),
            "source_pdf_sha256": actual_pdf_sha,
            "authorization_override_id": override["override_id"],
            "authorization_scope": override["scope"],
            "decision_input": str(decisions_path),
            "decision_input_sha256": sha256_file(decisions_path),
            "decision_schema": decision_schema,
            "release_policy": str(policy_path),
            "release_policy_sha256": sha256_file(policy_path),
            "condition_structuring": (
                {
                    "path": str(self.settings.condition_structuring_path.resolve()),
                    "sha256": sha256_file(
                        self.settings.condition_structuring_path.resolve()
                    ),
                    "binding_status": "REACTION_ID_AND_SOURCE_RECORD_HASH_MATCH",
                }
                if self.settings.condition_structuring_path is not None
                else None
            ),
            "outputs": {
                "csv": {"path": str(csv_path), "sha256": sha256_file(csv_path)},
                "records_jsonl": {"path": str(jsonl_path), "sha256": sha256_file(jsonl_path)},
            },
            "record_count": len(records),
            "repaired_smiles_count": repaired,
            "completion": completion,
            "review_mode": "CODEX_SELF_REVIEW",
            "manual_review_required": False,
            "legacy_topology_and_evidence_gates_required": False,
            "codex_model": str(decision.get("codex_model") or "unspecified"),
            "raw_ocsr_artifacts": self._hash_raw_ocsr_artifacts(decision.get("raw_ocsr_artifacts")),
            "condition_field_summary": condition_field_summary(records),
            "reaction_audit": {
                "version": REACTION_AUDIT_VERSION,
                "status": (
                    "LEGACY_SOURCE_BOUND_CANDIDATES" if decision_schema == LEGACY_DECISION_SCHEMA
                    else "FIELD_LEVEL_DELIVERY" if decision_schema == PARTIAL_DECISION_SCHEMA
                    else "PASSED_FOR_ALL_RECORDS"
                ),
                "template_count": len(templates),
                "record_count": len(records),
                "condition_warning_count": sum(len(items) for items in condition_warnings.values()),
                "condition_warning_record_count": sum(bool(items) for items in condition_warnings.values()),
                "structure_identity_uniqueness": {
                    "status": "PASS",
                    "rule_id": "SAME_STRUCTURE_DIFFERENT_LABEL_CONFLICT",
                    "conflict_count": 0,
                    "note": "Repeated structures are allowed only when every record uses the same product_label.",
                },
                "confidence_semantics": CODEX_CONFIDENCE_STATUS,
                "structure_audit_version": STRUCTURE_AUDIT_VERSION,
                "source_to_backrender_review_status": (
                    "LEGACY_NOT_REQUIRED" if decision_schema == LEGACY_DECISION_SCHEMA
                    else "FIELD_LEVEL_OR_UNRESOLVED" if (
                        decision_schema == PARTIAL_DECISION_SCHEMA
                        and any(record.get("delivery_status") == "PARTIAL_EVIDENCE" for record in records)
                    )
                    else "PASSED_FOR_ALL_RECORDS"
                ),
                **({"partial_record_count": sum(record.get("delivery_status") == "PARTIAL_EVIDENCE" for record in records)} if decision_schema == PARTIAL_DECISION_SCHEMA else {}),
                **({"review_coverage_gaps": review_gaps} if decision_schema == PARTIAL_DECISION_SCHEMA and review_gaps else {}),
            },
        }
        atomic_write_json(manifest_path, manifest)
        data = {
            "exporter_version": EXPORTER_VERSION,
            "delivery_mode": CODEX_DIRECT_DELIVERY_MODE,
            "formal_release": False,
            "document_id": decision["document_id"],
            "source_pdf_sha256": actual_pdf_sha,
            "csv_path": str(csv_path),
            "records_jsonl": str(jsonl_path),
            "manifest_json": str(manifest_path),
            "record_count": len(records),
            "repaired_smiles_count": repaired,
            **completion,
            "review_mode": "CODEX_SELF_REVIEW",
            "manual_review_required": False,
            "reaction_audit_version": REACTION_AUDIT_VERSION,
            "structure_audit_version": STRUCTURE_AUDIT_VERSION,
        }
        provenance = [{
            "evidence_id": "codex_direct_delivery_source_pdf",
            "producer": self.stage_id,
            "source_type": "pdf",
            "source_ref": str(source_pdf),
            "source_hash": actual_pdf_sha,
            "page": None,
            "bbox": None,
            "field_paths": ["/document_id", "/source_pdf_sha256", "/records"],
            "notes": "User-authorized CODEX_DIRECT_DELIVERY with this artifact bound to the source PDF hash; formal release remains false.",
        }]
        return ModuleExecution(
            status=ModuleStatus.SUCCESS if completion["is_complete"] else ModuleStatus.REVIEW_REQUIRED,
            data=data,
            provenance=provenance,
            issues=([] if completion["is_complete"] else [{
                "code": "DIRECT_DELIVERY_INCOMPLETE",
                "message": "Direct delivery contains unresolved evidence and must not be reported as a complete extraction.",
                "severity": "WARNING",
                "details": completion,
            }]),
            metrics={
                "record_count": len(records),
                "repaired_smiles_count": repaired,
                "reaction_audited_record_count": len(records) if decision_schema == DECISION_SCHEMA else 0,
                "reaction_template_count": len(templates),
                "source_to_backrender_audited_record_count": len(records) if decision_schema == DECISION_SCHEMA else 0,
                "condition_warning_count": sum(len(items) for items in condition_warnings.values()),
                "condition_populated_field_count": condition_field_summary(records)["populated_field_count"],
                "condition_source_conflict_field_count": condition_field_summary(records)["source_conflict_field_count"],
                "same_structure_different_label_conflict_count": 0,
                "partial_record_count": sum(record.get("delivery_status") == "PARTIAL_EVIDENCE" for record in records),
                "incomplete_record_count": completion["incomplete_record_count"],
            },
        )

    def _fail(self, code: str, message: str, details: dict[str, Any] | None = None) -> ModuleExecution:
        return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{"code": code, "message": message, "severity": "ERROR", "details": details or {}}])

    def _load_compiled_conditions(
        self, decision: dict[str, Any]
    ) -> dict[str, dict[str, Any]] | None:
        path = self.settings.condition_structuring_path
        if path is None:
            return None
        resolved = path.resolve()
        if not resolved.is_file():
            raise ValueError(f"condition_structuring artifact does not exist: {resolved}")
        artifact = load_json(resolved)
        if not isinstance(artifact, dict):
            raise ValueError("condition_structuring input must be an artifact envelope.")
        validate_artifact(artifact, CONDITION_STRUCTURING_SCHEMA)
        if artifact.get("data") != artifact.get("payload"):
            raise ValueError("condition_structuring data/payload projections differ.")
        data = artifact["data"]
        if data["document_id"] != decision.get("document_id"):
            raise ValueError(
                "condition_structuring document_id does not match the decision input."
            )
        raw_records = decision.get("records")
        if not isinstance(raw_records, list):
            raise ValueError("decision records are unavailable for condition binding.")
        raw_by_id = {
            record.get("reaction_id"): record
            for record in raw_records
            if isinstance(record, dict)
            and isinstance(record.get("reaction_id"), str)
            and record.get("reaction_id")
        }
        compiled_rows = data.get("records")
        if not isinstance(compiled_rows, list):
            raise ValueError("condition_structuring records are unavailable.")
        compiled_by_id: dict[str, dict[str, Any]] = {}
        for row in compiled_rows:
            if not isinstance(row, dict):
                raise ValueError("condition_structuring record is not an object.")
            reaction_id = row.get("reaction_id")
            if (
                not isinstance(reaction_id, str)
                or not reaction_id
                or reaction_id in compiled_by_id
            ):
                raise ValueError(
                    "condition_structuring has an empty or duplicate reaction_id."
                )
            raw_record = raw_by_id.get(reaction_id)
            if raw_record is None:
                raise ValueError(
                    f"condition_structuring reaction_id is absent from decisions: {reaction_id}"
                )
            source_record_sha256 = row.get("source_record_sha256")
            if (
                not isinstance(source_record_sha256, str)
                or source_record_sha256 != sha256_value(raw_record)
            ):
                raise ValueError(
                    f"condition_structuring source_record_sha256 is stale for {reaction_id}"
                )
            compiled_by_id[reaction_id] = row
        if set(compiled_by_id) != set(raw_by_id):
            missing = sorted(set(raw_by_id) - set(compiled_by_id))
            raise ValueError(
                "condition_structuring must account for every decision reaction_id; "
                f"missing: {', '.join(missing)}"
            )
        return compiled_by_id

    @staticmethod
    def _materialize_records(
        decision: dict[str, Any],
        compiled_conditions: dict[str, dict[str, Any]] | None = None,
    ) -> list[Any]:
        raw_records = decision.get("records")
        if not isinstance(raw_records, list):
            return []
        defaults = decision.get("record_defaults")
        sources = decision.get("source_catalog")
        if not isinstance(defaults, dict):
            defaults = {}
        if not isinstance(sources, dict):
            sources = {}
        output: list[Any] = []
        for raw_record in raw_records:
            if not isinstance(raw_record, dict):
                output.append(raw_record)
                continue
            source = sources.get(raw_record.get("source_figure_id"), {})
            source_dict = source if isinstance(source, dict) else {}
            materialized = {**defaults, **source_dict, **raw_record}
            # A single-component reactant can be written compactly as a
            # string in a hand-audited decision input.  Normalize it before
            # the public reaction-audit contract, which always uses a list.
            if isinstance(materialized.get("reactant_smiles"), str):
                materialized["reactant_smiles"] = [materialized["reactant_smiles"]]
            audit = materialized.get("reaction_audit")
            if isinstance(audit, dict) and not audit.get("template_id"):
                # A run-wide audit contract can be shared in record_defaults;
                # the Figure catalog supplies the audited template identity.
                # Copy before enrichment so one materialized row never mutates
                # the defaults used by another Figure/template.
                materialized["reaction_audit"] = {
                    **audit,
                    "template_id": materialized.get("template_id"),
                }
            # Field-level evidence naturally has three layers: run-wide
            # defaults, Figure/template defaults, and card-specific values.
            # Preserve all distinct fields rather than losing template
            # conditions when a card contributes only its yield evidence.
            evidence: dict[str, Any] = {}
            for layer in (defaults, source_dict, raw_record):
                value = layer.get("field_evidence") if isinstance(layer, dict) else None
                if isinstance(value, dict):
                    evidence.update(value)
            if evidence:
                materialized["field_evidence"] = evidence
            compiled = (
                compiled_conditions.get(str(raw_record.get("reaction_id")))
                if compiled_conditions is not None
                else None
            )
            condition_details = (
                compiled.get("condition_details")
                if isinstance(compiled, dict)
                else merge_condition_bundles(defaults, source_dict, raw_record)
            )
            if condition_details is not None:
                materialized["condition_details"] = condition_details
            if isinstance(compiled, dict):
                # Result evidence is retained for audit, but top-level yield,
                # conversion, ee, er and dr values are never silently replaced.
                materialized["result_details"] = compiled.get("result_details", {})
            output.append(materialized)
        return output

    @staticmethod
    def _normalize_condition_records(
        records: list[Any],
    ) -> dict[str, list[dict[str, str]]]:
        """Materialize every supported condition field without gating a row."""

        warnings: dict[str, list[dict[str, str]]] = {}
        for position, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                continue
            reaction_id = str(record.get("reaction_id") or f"record-{position}")
            evidence = record.get("field_evidence")
            condition_sources = (
                evidence.get("conditions", {}).get("sources")
                if isinstance(evidence, dict)
                and isinstance(evidence.get("conditions"), dict)
                else None
            )
            bundle, record_warnings = normalize_condition_bundle(
                record.get("condition_details"),
                legacy_conditions=record.get("conditions"),
                legacy_sources=condition_sources,
            )
            record["condition_details"] = bundle
            warnings[reaction_id] = record_warnings
        return warnings

    @staticmethod
    def _hash_raw_ocsr_artifacts(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []
        rows: list[dict[str, Any]] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            path_value = item.get("path")
            path = Path(path_value) if isinstance(path_value, str) else None
            rows.append({
                **item,
                "sha256": sha256_file(path) if path is not None and path.is_file() else None,
            })
        return rows

    @staticmethod
    def _match_override(policy: dict[str, Any], decision: dict[str, Any], actual_pdf_sha: str) -> dict[str, Any]:
        if decision.get("delivery_mode") != CODEX_DIRECT_DELIVERY_MODE:
            raise ValueError("Decision delivery_mode must be CODEX_DIRECT_DELIVERY.")
        if decision.get("source_pdf_sha256") != actual_pdf_sha:
            raise ValueError("Decision source_pdf_sha256 does not match the supplied PDF.")
        return resolve_direct_delivery_authorization(
            policy,
            document_id=str(decision.get("document_id") or ""),
            source_pdf_sha256=actual_pdf_sha,
        )

    @staticmethod
    def _validate_records(records: list[Any], templates: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
        required = {
            "reaction_id", "scheme", "product_label", "reactant_smiles", "product_smiles", "stereo_status",
            "codex_action", "codex_confidence", "source_figure_id", "source_image_sha256", "source_crop_sha256",
            "source_candidate_id", "source_candidate_smiles", "repair_reason", "codex_review_note",
            "template_id", "reactant_source_candidate_smiles", "reactant_source_image_sha256",
            "reactant_source_crop_sha256", "reactant_repair_reason", "reactant_review_note",
            "reaction_audit", "field_evidence",
            "structure_audit",
        }
        seen: set[str] = set()
        condition_warnings: dict[str, list[dict[str, str]]] = {}
        for position, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                raise ValueError(f"record {position} is not an object")
            missing = sorted(key for key in required if key not in record)
            if missing:
                raise ValueError(f"record {position} is missing: {', '.join(missing)}")
            reaction_id = record["reaction_id"]
            if not isinstance(reaction_id, str) or not reaction_id or reaction_id in seen:
                raise ValueError(f"record {position} has an empty or duplicate reaction_id")
            seen.add(reaction_id)
            reactants = record["reactant_smiles"]
            if not isinstance(reactants, list) or not reactants or any(not isinstance(value, str) or not value for value in reactants):
                raise ValueError(f"record {position} must contain non-empty reactant_smiles")
            for field in (
                "product_smiles", "source_image_sha256", "source_crop_sha256", "source_candidate_smiles",
                "repair_reason", "codex_review_note",
            ):
                if not isinstance(record[field], str) or not record[field]:
                    raise ValueError(f"record {position} has empty {field}")
            if record["codex_confidence"] != CODEX_CONFIDENCE_STATUS:
                raise ValueError(
                    f"record {position} codex_confidence must be {CODEX_CONFIDENCE_STATUS}; "
                    "direct-review scores are not calibrated"
                )
            validate_structure_audit(record=record, position=position)
            condition_warnings[reaction_id] = validate_reaction_audit(
                record=record, position=position, templates=templates
            )
        return condition_warnings

    @staticmethod
    def _validate_legacy_records(records: list[Any]) -> dict[str, list[dict[str, str]]]:
        """Accept pre-V4 source-bound candidates without V4 audit gates."""
        required = {
            "reaction_id", "reactant_smiles", "product_smiles", "codex_action",
            "source_figure_id", "source_image_sha256", "source_crop_sha256",
            "source_candidate_id", "source_candidate_smiles", "repair_reason",
            "codex_review_note",
        }
        seen: set[str] = set()
        warnings: dict[str, list[dict[str, str]]] = {}
        for position, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                raise ValueError(f"record {position} is not an object")
            missing = sorted(required - set(record))
            if missing:
                raise ValueError(f"record {position} is missing: {', '.join(missing)}")
            reaction_id = record.get("reaction_id")
            if not isinstance(reaction_id, str) or not reaction_id or reaction_id in seen:
                raise ValueError(f"record {position} has an empty or duplicate reaction_id")
            seen.add(reaction_id)
            reactants = record.get("reactant_smiles")
            product = record.get("product_smiles")
            if not isinstance(reactants, list) or not reactants or any(not isinstance(item, str) or not item for item in reactants):
                raise ValueError(f"record {position} must contain non-empty reactant_smiles")
            if not isinstance(product, str) or not product:
                raise ValueError(f"record {position} has empty product_smiles")
            for smiles in [*reactants, product]:
                try:
                    canonical_smiles(smiles)
                except ReactionAuditError as exc:
                    raise ValueError(f"record {position} emitted SMILES is not RDKit-readable: {exc}") from exc
            for field in required - {"reaction_id", "reactant_smiles", "product_smiles", "codex_action"}:
                if not isinstance(record.get(field), str) or not str(record[field]).strip():
                    raise ValueError(f"record {position} has empty {field}")
            action = record.get("codex_action")
            if not isinstance(action, str) or not action.startswith(("ACCEPTED_", "REPAIRED_")):
                raise ValueError(f"record {position} codex_action must be an ACCEPTED_* or REPAIRED_* source-bound decision")
            warnings[reaction_id] = []
        return warnings

    @staticmethod
    def _same_structure_different_label_conflicts(records: list[Any]) -> list[dict[str, Any]]:
        """Detect the silent OCSR/card-binding failure where labels collapse.

        The comparison intentionally uses RDKit canonical isomeric SMILES so
        different atom orderings cannot hide the collision.  Reuse of one
        product in multiple reaction events is valid when its product label is
        unchanged (for example a scope result later used at gram scale).
        """

        grouped: dict[str, list[dict[str, Any]]] = {}
        for position, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                continue
            label = record.get("product_label")
            product = record.get("product_smiles")
            reaction_id = record.get("reaction_id")
            if not isinstance(label, str) or not label.strip() or not isinstance(product, str) or not product.strip():
                continue
            try:
                canonical_isomeric = canonical_smiles(product)
                canonical_connectivity = _connectivity_only_smiles(product)
            except ReactionAuditError:
                # The normal per-record validators report invalid SMILES with
                # their more precise diagnostics.  Do not duplicate that
                # failure here.
                continue
            try:
                validate_stereo_audit(record=record, position=position)
                stereo_confirmed = True
            except StructureAuditError:
                stereo_confirmed = False
            grouped.setdefault(canonical_connectivity, []).append({
                "reaction_id": str(reaction_id or ""),
                "product_label": label,
                "source_figure_id": str(record.get("source_figure_id") or ""),
                "source_crop_sha256": str(record.get("source_crop_sha256") or ""),
                "canonical_isomeric_smiles": canonical_isomeric,
                "stereo_confirmed": stereo_confirmed,
            })
        conflicts: list[dict[str, Any]] = []
        for canonical, rows in sorted(grouped.items()):
            labels = sorted({row["product_label"] for row in rows})
            distinct_confirmed_stereoisomers = (
                all(row["stereo_confirmed"] for row in rows)
                and len({row["canonical_isomeric_smiles"] for row in rows}) > 1
            )
            if len(labels) > 1 and not distinct_confirmed_stereoisomers:
                conflicts.append({
                    "canonical_product_smiles": canonical,
                    "product_labels": labels,
                    "records": [
                        {
                            key: value
                            for key, value in row.items()
                            if key not in {"stereo_confirmed"}
                        }
                        for row in rows
                    ],
                })
        return conflicts

    @staticmethod
    def _validate_codex_review_coverage(coverage: Any, records: list[Any]) -> None:
        """Require source/SI-bound, stepwise review for every V5 output.

        A syntactically valid candidate, a generic review note, a route
        number, or a drawn arrow is not evidence that a structure was checked.
        The extraction unit is a Codex-resolved semantic reaction event; a
        Scheme arrow is useful evidence but its absence cannot invalidate an
        independently documented SI or textual transformation.  This contract
        also blocks a recurring OCSR failure mode: an abbreviated protecting
        group is missed once and the wrong fragment is silently propagated
        through several nominally "complete" route rows.
        """

        if not isinstance(coverage, dict):
            raise ValueError("V5 direct delivery requires codex_review_coverage after raw OCSR")
        if coverage.get("status") != "COMPLETE":
            raise ValueError("codex_review_coverage.status must be COMPLETE before V5 delivery")
        if coverage.get("review_level") not in {
            "STEPWISE_SOURCE_SI_AUDITED",
            "STRUCTURE_LEVEL_OR_UNRESOLVED",
        }:
            raise ValueError(
                "codex_review_coverage.review_level must declare STEPWISE_SOURCE_SI_AUDITED "
                "or STRUCTURE_LEVEL_OR_UNRESOLVED"
            )
        reviewed_ids = coverage.get("reviewed_reaction_ids")
        expected_ids = {str(record.get("reaction_id") or "") for record in records if isinstance(record, dict)}
        if not isinstance(reviewed_ids, list) or {str(value) for value in reviewed_ids} != expected_ids:
            raise ValueError("codex_review_coverage must cover every reaction_id exactly")
        reviews = coverage.get("structure_reviews")
        if not isinstance(reviews, list) or not reviews:
            raise ValueError("codex_review_coverage.structure_reviews must be a non-empty list")
        allowed = {"ACCEPTED_MOLSCRIBE", "RECOVERED_FROM_SOURCE", "UNRESOLVED"}
        unresolved_ids: set[str] = set()
        reviewed_structures: dict[tuple[str, str], dict[str, Any]] = {}
        for position, review in enumerate(reviews, start=1):
            if not isinstance(review, dict):
                raise ValueError(f"codex_review_coverage.structure_reviews[{position}] must be an object")
            if not isinstance(review.get("structure_key"), str) or not review["structure_key"].strip():
                raise ValueError(f"codex_review_coverage.structure_reviews[{position}] needs structure_key")
            if review.get("review_status") not in allowed:
                raise ValueError(f"codex_review_coverage.structure_reviews[{position}] has invalid review_status")
            if not isinstance(review.get("review_note"), str) or not review["review_note"].strip():
                raise ValueError(f"codex_review_coverage.structure_reviews[{position}] needs review_note")
            reaction_ids = review.get("reaction_ids")
            if not isinstance(reaction_ids, list) or not reaction_ids or any(str(value) not in expected_ids for value in reaction_ids):
                raise ValueError(f"codex_review_coverage.structure_reviews[{position}] needs known reaction_ids")
            if review["review_status"] == "UNRESOLVED":
                unresolved_ids.update(str(value) for value in reaction_ids)
                continue
            emitted_smiles = review.get("emitted_smiles")
            if not isinstance(emitted_smiles, str) or not emitted_smiles.strip():
                raise ValueError(
                    f"codex_review_coverage.structure_reviews[{position}] needs emitted_smiles "
                    "for an accepted or recovered structure"
                )
            try:
                emitted_smiles = canonical_smiles(emitted_smiles)
            except ReactionAuditError as exc:
                raise ValueError(
                    f"codex_review_coverage.structure_reviews[{position}] emitted_smiles is not RDKit-readable"
                ) from exc
            source_evidence = review.get("source_evidence")
            if not isinstance(source_evidence, dict):
                raise ValueError(f"codex_review_coverage.structure_reviews[{position}] needs source_evidence")
            for field in ("source_crop_sha256", "source_reference", "si_reference", "source_page"):
                value = source_evidence.get(field)
                if field == "source_page":
                    valid = isinstance(value, int) and value >= 1
                elif field == "source_crop_sha256":
                    valid = _is_sha256(value)
                else:
                    valid = isinstance(value, str) and bool(value.strip())
                if not valid:
                    raise ValueError(
                        f"codex_review_coverage.structure_reviews[{position}].source_evidence needs valid {field}"
                    )
            identity = source_evidence.get("si_identity_evidence")
            if not isinstance(identity, dict) or identity.get("kind") not in {
                "SI_SYSTEMATIC_NAME", "SI_FORMULA", "SI_EXPERIMENT_TITLE",
            } or identity.get("status") != "PASS" or not isinstance(identity.get("source_value"), str) or not identity["source_value"].strip():
                raise ValueError(
                    f"codex_review_coverage.structure_reviews[{position}] needs PASS SI name, formula, or experiment-title evidence"
                )
            source_formula = identity.get("source_formula")
            if source_formula is not None:
                if not isinstance(source_formula, str) or not source_formula.strip():
                    raise ValueError(
                        f"codex_review_coverage.structure_reviews[{position}] source_formula must be a non-empty string when supplied"
                    )
                emitted_formula = rdMolDescriptors.CalcMolFormula(Chem.MolFromSmiles(emitted_smiles))
                if _normalise_formula(source_formula) != _normalise_formula(emitted_formula):
                    raise ValueError(
                        f"codex_review_coverage.structure_reviews[{position}] source_formula does not match emitted SMILES formula"
                    )
            if not _is_sha256(review.get("backrender_sha256")):
                raise ValueError(f"codex_review_coverage.structure_reviews[{position}] needs backrender_sha256")
            visual_checks = review.get("visual_checks")
            required_visual_checks = {
                "scaffold", "bond_orders", "ring_closures", "components",
                "visible_protecting_groups", "substitution_positions", "stereo_depiction",
            }
            if not isinstance(visual_checks, dict) or any(visual_checks.get(check) != "PASS" for check in required_visual_checks):
                raise ValueError(
                    f"codex_review_coverage.structure_reviews[{position}] needs PASS for every source-to-backrender visual check"
                )
            inventory = review.get("visible_group_inventory")
            if not isinstance(inventory, dict) or inventory.get("status") not in {
                "ALL_VISIBLE_GROUPS_AUDITED", "NO_ABBREVIATIONS_VISIBLE",
            } or not isinstance(inventory.get("groups"), list):
                raise ValueError(
                    f"codex_review_coverage.structure_reviews[{position}] needs a visible-group inventory"
                )
            for group_position, group in enumerate(inventory["groups"], start=1):
                if not isinstance(group, dict) or not isinstance(group.get("source_token"), str) or not group["source_token"].strip():
                    raise ValueError(
                        f"codex_review_coverage.structure_reviews[{position}].visible_group_inventory.groups[{group_position}] needs source_token"
                    )
                smarts = group.get("expected_smarts")
                pattern = Chem.MolFromSmarts(smarts) if isinstance(smarts, str) and smarts.strip() else None
                molecule = Chem.MolFromSmiles(emitted_smiles)
                if pattern is None or molecule is None or not molecule.HasSubstructMatch(pattern):
                    raise ValueError(
                        f"codex_review_coverage.structure_reviews[{position}] emitted SMILES lacks visible group {group.get('source_token')!r}"
                    )
                if group.get("source_status") != "PASS" or group.get("si_status") != "PASS":
                    raise ValueError(
                        f"codex_review_coverage.structure_reviews[{position}] visible group {group.get('source_token')!r} lacks PASS source/SI confirmation"
                    )
            for reaction_id in reaction_ids:
                key = (str(reaction_id), emitted_smiles)
                if key in reviewed_structures:
                    raise ValueError(
                        f"codex_review_coverage has duplicate accepted/recovered review for reaction {reaction_id} and one emitted structure"
                    )
                reviewed_structures[key] = review
        partial_ids = {
            str(record.get("reaction_id"))
            for record in records
            if isinstance(record, dict) and record.get("delivery_status") == "PARTIAL_EVIDENCE"
        }
        if not partial_ids.issubset(unresolved_ids):
            raise ValueError("every PARTIAL_EVIDENCE reaction requires an UNRESOLVED Codex structure review")
        for record in records:
            if not isinstance(record, dict):
                continue
            reaction_id = str(record.get("reaction_id"))
            emitted = [*(record.get("reactant_smiles") or []), record.get("product_smiles") or ""]
            for smiles in emitted:
                if not isinstance(smiles, str) or not smiles.strip():
                    continue
                key = (reaction_id, canonical_smiles(smiles))
                if key not in reviewed_structures:
                    raise ValueError(
                        f"reaction {reaction_id} emits a structure without its own accepted/recovered source/SI/backrender review"
                    )

        complete_ids = {
            str(record.get("reaction_id"))
            for record in records
            if isinstance(record, dict) and record.get("delivery_status") == "COMPLETE_AUDITED"
        }
        if complete_ids and coverage.get("review_level") != "STEPWISE_SOURCE_SI_AUDITED":
            raise ValueError("COMPLETE_AUDITED V5 delivery requires STEPWISE_SOURCE_SI_AUDITED review_level")
        reaction_reviews = coverage.get("reaction_reviews")
        if complete_ids:
            if not isinstance(reaction_reviews, list):
                raise ValueError("COMPLETE_AUDITED V5 delivery requires reaction_reviews")
            seen_reaction_reviews: set[str] = set()
            for position, review in enumerate(reaction_reviews, start=1):
                if not isinstance(review, dict):
                    raise ValueError(f"codex_review_coverage.reaction_reviews[{position}] must be an object")
                reaction_id = review.get("reaction_id")
                if reaction_id not in complete_ids or reaction_id in seen_reaction_reviews:
                    raise ValueError(f"codex_review_coverage.reaction_reviews[{position}] has unknown or duplicate reaction_id")
                seen_reaction_reviews.add(reaction_id)
                if review.get("review_status") != "PASS" or review.get("record_scope") != "ONE_SEMANTIC_REACTION_EVENT":
                    raise ValueError(f"reaction {reaction_id} must be PASS and represent ONE_SEMANTIC_REACTION_EVENT")
                event_id = review.get("semantic_event_id")
                if not isinstance(event_id, str) or not event_id.strip():
                    raise ValueError(f"reaction {reaction_id} needs semantic_event_id")
                evidence_basis = review.get("event_evidence_basis")
                if not isinstance(evidence_basis, list) or not evidence_basis:
                    raise ValueError(f"reaction {reaction_id} needs non-empty event_evidence_basis")
                allowed_basis = {"SCHEME_ARROW", "SI_PROCEDURE", "BODY_TEXT", "TABLE", "CAPTION"}
                basis_types: set[str] = set()
                for evidence_position, evidence in enumerate(evidence_basis, start=1):
                    if not isinstance(evidence, dict) or evidence.get("source_type") not in allowed_basis:
                        raise ValueError(
                            f"reaction {reaction_id} event_evidence_basis[{evidence_position}] has unsupported source_type"
                        )
                    if not isinstance(evidence.get("source_reference"), str) or not evidence["source_reference"].strip():
                        raise ValueError(
                            f"reaction {reaction_id} event_evidence_basis[{evidence_position}] needs source_reference"
                        )
                    basis_types.add(evidence["source_type"])
                step_ids = review.get("source_step_ids")
                if not isinstance(step_ids, list) or not step_ids or any(not isinstance(step_id, str) or not step_id.strip() for step_id in step_ids):
                    raise ValueError(f"reaction {reaction_id} needs one or more source_step_ids")
                arrow_count = review.get("source_arrow_count")
                if not isinstance(arrow_count, int) or arrow_count < 0:
                    raise ValueError(f"reaction {reaction_id} source_arrow_count must be a non-negative integer")
                if arrow_count == 0 and not (basis_types - {"SCHEME_ARROW"}):
                    raise ValueError(f"reaction {reaction_id} has no arrow and needs SI/text/table/caption event evidence")
                operation_scope = review.get("operation_scope")
                if operation_scope not in {"SINGLE_OPERATION", "EXPLICIT_TELESCOPED_SEQUENCE"}:
                    raise ValueError(f"reaction {reaction_id} needs SINGLE_OPERATION or EXPLICIT_TELESCOPED_SEQUENCE operation_scope")
                if operation_scope == "SINGLE_OPERATION" and len(step_ids) != 1:
                    raise ValueError(f"reaction {reaction_id} SINGLE_OPERATION must name exactly one source_step_id")
                if operation_scope == "EXPLICIT_TELESCOPED_SEQUENCE" and len(step_ids) < 2:
                    raise ValueError(f"reaction {reaction_id} EXPLICIT_TELESCOPED_SEQUENCE needs multiple source_step_ids")
                yield_scope = review.get("yield_scope")
                if yield_scope not in {"STEP_SPECIFIC", "EXPLICIT_TELESCOPED_SPAN", "NOT_REPORTED"}:
                    raise ValueError(f"reaction {reaction_id} has unsupported yield_scope")
                if operation_scope == "SINGLE_OPERATION" and yield_scope == "EXPLICIT_TELESCOPED_SPAN":
                    raise ValueError(f"reaction {reaction_id} SINGLE_OPERATION cannot use EXPLICIT_TELESCOPED_SPAN yield scope")
                if operation_scope == "EXPLICIT_TELESCOPED_SEQUENCE" and yield_scope != "EXPLICIT_TELESCOPED_SPAN":
                    raise ValueError(f"reaction {reaction_id} telescoped sequence must declare EXPLICIT_TELESCOPED_SPAN yield scope")
                if review.get("conditions_encoding_status") != "UTF8_NORMALIZED":
                    raise ValueError(f"reaction {reaction_id} conditions must be UTF8_NORMALIZED")
                if review.get("sequence_continuity_status") != "PASS":
                    raise ValueError(f"reaction {reaction_id} must have PASS sequence continuity review")
                context = review.get("sequence_context")
                if not isinstance(context, dict) or context.get("predecessor_status") not in {"PASS", "NOT_APPLICABLE", "BRANCH_START"} or context.get("successor_status") not in {"PASS", "NOT_APPLICABLE", "BRANCH_END"}:
                    raise ValueError(f"reaction {reaction_id} needs explicit predecessor/successor sequence context")
                record = next(item for item in records if isinstance(item, dict) and item.get("reaction_id") == reaction_id)
                if _has_likely_mojibake(str(record.get("conditions") or "")):
                    raise ValueError(f"reaction {reaction_id} conditions contain likely mojibake and are not safe for complete delivery")
            if seen_reaction_reviews != complete_ids:
                raise ValueError("reaction_reviews must cover every COMPLETE_AUDITED reaction exactly")

    @staticmethod
    def _codex_review_coverage_gaps(coverage: Any, records: list[Any]) -> list[str]:
        """Return audit gaps without treating non-formal delivery as a release gate."""

        try:
            CodexDirectDeliveryExporter._validate_codex_review_coverage(coverage, records)
        except (ValueError, ReactionAuditError, StructureAuditError) as exc:
            return [str(exc)]
        return []

    @staticmethod
    def _downgrade_to_partial_evidence(records: list[Any], gaps: list[str]) -> None:
        """Preserve a source-bound row while making absent review explicit.

        Direct delivery is an evidence-carrying handoff, not a formal release.
        Missing source/SI/backrender review therefore changes the status to
        PARTIAL_EVIDENCE; it must never suppress the row altogether.
        """

        for record in records:
            if not isinstance(record, dict):
                continue
            unresolved = record.get("unresolved_fields")
            if not isinstance(unresolved, list):
                unresolved = []
            for gap in gaps:
                message = f"codex_review_coverage: {gap}"
                if message not in unresolved:
                    unresolved.append(message)
            record["unresolved_fields"] = unresolved
            record["delivery_status"] = "PARTIAL_EVIDENCE"
            audit = record.get("structure_audit")
            if isinstance(audit, dict):
                audit["release_status"] = "PARTIAL_EVIDENCE"

    @staticmethod
    def _mark_partial(record: dict[str, Any], unresolved_field: str) -> None:
        unresolved = record.get("unresolved_fields")
        if not isinstance(unresolved, list):
            unresolved = []
        if unresolved_field not in unresolved:
            unresolved.append(unresolved_field)
        record["unresolved_fields"] = unresolved
        record["delivery_status"] = "PARTIAL_EVIDENCE"
        audit = record.get("structure_audit")
        if isinstance(audit, dict):
            audit["release_status"] = "PARTIAL_EVIDENCE"

    @staticmethod
    def _validate_partial_records(records: list[Any]) -> dict[str, list[dict[str, str]]]:
        """Validate delivery-first records without turning absent evidence into a failure.

        V5 is intentionally separate from V4.  It exports a source-bound
        semantic event even when structural or evidence review is absent;
        such gaps are converted into field-level PARTIAL_EVIDENCE rather than
        preventing the non-formal handoff.  MolScribe is never an authority:
        every invalid raw candidate must be replaced by a Codex-resolved,
        RDKit-readable structure before the reaction row is written.
        """
        required = {"reaction_id", "delivery_status"}
        statuses = {"PASS", "REVIEW", "FAIL", "BLOCKED", "NOT_AVAILABLE", "SOURCE_PARTIAL"}
        seen: set[str] = set()
        warnings: dict[str, list[dict[str, str]]] = {}
        for position, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                raise ValueError(f"record {position} is not an object")
            missing = sorted(required - set(record))
            if missing:
                raise ValueError(f"record {position} is missing: {', '.join(missing)}")
            reaction_id = record["reaction_id"]
            if not isinstance(reaction_id, str) or not reaction_id.strip() or reaction_id in seen:
                raise ValueError(f"record {position} has an empty or duplicate reaction_id")
            seen.add(reaction_id)
            if not isinstance(record.get("source_figure_id"), str) or not record.get("source_figure_id", "").strip():
                CodexDirectDeliveryExporter._mark_partial(record, "source_figure_id: not supplied")
            image_hash = record.get("source_image_sha256")
            if not _is_sha256(image_hash):
                CodexDirectDeliveryExporter._mark_partial(record, "source_image_sha256: not supplied or invalid")
            if record["delivery_status"] not in {"COMPLETE_AUDITED", "PARTIAL_EVIDENCE"}:
                CodexDirectDeliveryExporter._mark_partial(record, "delivery_status: unsupported input status")
            if not isinstance(record.get("field_evidence"), dict):
                record["field_evidence"] = {}
                CodexDirectDeliveryExporter._mark_partial(record, "field_evidence: not supplied")
            if not isinstance(record.get("codex_review_note"), str) or not record.get("codex_review_note", "").strip():
                record["codex_review_note"] = "Codex review note not supplied; delivered as partial evidence."
                CodexDirectDeliveryExporter._mark_partial(record, "codex_review_note: not supplied")
            audit = record.get("structure_audit")
            if not isinstance(audit, dict):
                audit = {}
                record["structure_audit"] = audit
                CodexDirectDeliveryExporter._mark_partial(record, "structure_audit: not supplied")
            for field in ("parse_status", "connectivity_status", "substitution_position_status", "stereo_status", "reaction_consistency_status", "condition_status", "source_mapping_status", "release_status"):
                if field not in audit:
                    audit[field] = "PARTIAL_EVIDENCE" if field == "release_status" else "NOT_AVAILABLE"
                    CodexDirectDeliveryExporter._mark_partial(record, f"structure_audit.{field}: not supplied")
            for field in ("parse_status", "connectivity_status", "substitution_position_status", "stereo_status", "reaction_consistency_status", "condition_status", "source_mapping_status"):
                if audit[field] not in statuses:
                    audit[field] = "NOT_AVAILABLE"
                    CodexDirectDeliveryExporter._mark_partial(record, f"structure_audit.{field}: unsupported input status")
            reactants = record.get("reactant_smiles") or []
            resolved_reactants = record.get("codex_resolved_reactant_smiles")
            if isinstance(resolved_reactants, list):
                reactants = resolved_reactants
                record["reactant_smiles"] = reactants
            if not isinstance(reactants, list) or any(not isinstance(item, str) for item in reactants):
                raise ValueError(
                    f"record {position} needs codex_resolved_reactant_smiles as a writable string list; "
                    "do not blank an invalid MolScribe reactant"
                )
            product = record.get("product_smiles") or ""
            resolved_product = record.get("codex_resolved_product_smiles")
            if isinstance(resolved_product, str) and resolved_product.strip():
                product = resolved_product
                record["product_smiles"] = product
            if not isinstance(product, str):
                raise ValueError(
                    f"record {position} needs codex_resolved_product_smiles as a writable string; "
                    "do not blank an invalid MolScribe product"
                )
            if not reactants or not product.strip():
                raise ValueError(
                    f"record {position} needs non-empty Codex-resolved reactant_smiles and product_smiles; "
                    "a direct reaction row cannot retain a blank structure field"
                )
            for reactant_index, smiles in enumerate(reactants, start=1):
                if not smiles.strip():
                    raise ValueError(f"record {position} has blank reactant_smiles[{reactant_index}]")
                try:
                    canonical_smiles(smiles)
                except ReactionAuditError:
                    raise ValueError(
                        f"record {position} reactant_smiles[{reactant_index}] is not RDKit-readable; "
                        "supply Codex-resolved reactant SMILES instead of the raw MolScribe candidate"
                    )
            try:
                canonical_smiles(product)
            except ReactionAuditError as exc:
                raise ValueError(
                    f"record {position} product_smiles is not RDKit-readable; "
                    "supply Codex-resolved product SMILES instead of the raw MolScribe candidate"
                ) from exc
            stereo_product_confirmed = False
            try:
                validate_stereo_audit(record=record, position=position)
                stereo_product_confirmed = True
            except StructureAuditError as exc:
                if _contains_stereo_encoding(product):
                    CodexDirectDeliveryExporter._mark_partial(
                        record,
                        f"stereo_status: source-bound product stereo audit incomplete ({exc})",
                    )
            unconfirmed: dict[str, Any] = {}
            if _contains_stereo_encoding(product) and not stereo_product_confirmed:
                unconfirmed["product_smiles"] = product
                product = _connectivity_only_smiles(product)
                record["product_smiles"] = product
                audit["stereo_status"] = "NOT_AVAILABLE"
                record["stereo_status"] = "STEREOGENIC_UNASSIGNED"
                CodexDirectDeliveryExporter._mark_partial(
                    record,
                    "stereo_status: unconfirmed product stereochemistry removed from delivered SMILES",
                )
            stripped_reactants: list[str] = []
            reactant_changed = False
            for reactant in reactants:
                # The recurring unsafe precursor failure is an atom-chiral
                # ``@``/``@@`` tag on a prochiral or symmetric substrate.
                # E/Z reactants remain governed by their existing source graph
                # audit until a component-level double-bond evidence contract
                # is introduced.
                if "@" in reactant:
                    stripped_reactants.append(_connectivity_only_smiles(reactant))
                    reactant_changed = True
                else:
                    stripped_reactants.append(reactant)
            if reactant_changed:
                unconfirmed["reactant_smiles"] = list(reactants)
                reactants = stripped_reactants
                record["reactant_smiles"] = reactants
                CodexDirectDeliveryExporter._mark_partial(
                    record,
                    "stereo_status: reactant stereochemistry lacks a component-level source/CIP audit and was removed",
                )
            if unconfirmed:
                record["unconfirmed_isomeric_smiles"] = unconfirmed
            emitted = [*reactants, product]
            if emitted and any(audit[field] != "PASS" for field in ("parse_status", "connectivity_status", "substitution_position_status", "source_mapping_status")):
                CodexDirectDeliveryExporter._mark_partial(record, "emitted_smiles: parse/connectivity/substitution/source mapping evidence incomplete")
            if any("@" in smiles for smiles in emitted) and audit["stereo_status"] != "PASS":
                CodexDirectDeliveryExporter._mark_partial(record, "stereo_status: isomeric SMILES emitted without PASS stereo evidence")
            unresolved = record.get("unresolved_fields", [])
            if not isinstance(unresolved, list) or any(not isinstance(item, str) or not item.strip() for item in unresolved):
                record["unresolved_fields"] = ["unresolved_fields: malformed input replaced"]
                unresolved = record["unresolved_fields"]
                CodexDirectDeliveryExporter._mark_partial(record, "unresolved_fields: malformed input")
            if record["delivery_status"] == "PARTIAL_EVIDENCE" and not unresolved:
                CodexDirectDeliveryExporter._mark_partial(record, "review: partial evidence reason not supplied")
                unresolved = record["unresolved_fields"]
            if record["delivery_status"] == "COMPLETE_AUDITED":
                if unresolved:
                    raise ValueError(f"record {position} COMPLETE_AUDITED must not list unresolved_fields")
                if not reactants or not product.strip():
                    raise ValueError(f"record {position} COMPLETE_AUDITED requires non-empty reactant_smiles and product_smiles")
                required_passes = (
                    "parse_status", "connectivity_status", "substitution_position_status", "stereo_status",
                    "reaction_consistency_status", "condition_status", "source_mapping_status",
                )
                if any(audit[field] != "PASS" for field in required_passes):
                    raise ValueError(f"record {position} COMPLETE_AUDITED requires PASS for every structural and condition audit field")
            # Keep structural gaps on the record's ``unresolved_fields``.
            # ``condition_audit`` and its manifest counters must describe
            # conditions only, not every missing structural field.
            warnings[reaction_id] = [
                {"code": "PARTIAL_EVIDENCE", "message": field}
                for field in unresolved
                if field.startswith("conditions:")
            ]
        return warnings

    @staticmethod
    def _csv_row(record: dict[str, Any]) -> list[str]:
        reactants = ".".join(record.get("reactant_smiles") or [])
        product = str(record.get("product_smiles") or "")
        reaction_smiles = f"{reactants}>>{product}" if reactants and product else ""
        return [
            str(record.get("reaction_id") or ""), str(record.get("scheme") or ""), str(record.get("product_label") or ""),
            reactants, product, reaction_smiles,
            *[str(record.get(key) or "") for key in ("yield", "conversion", "ee", "dr", "er", "conditions", "stereo_status", "codex_action", "codex_confidence", "source_figure_id", "source_image_sha256", "source_crop_sha256", "source_candidate_id", "source_candidate_smiles", "repair_reason", "codex_review_note")],
            *condition_csv_values(record.get("condition_details")),
            CODEX_DIRECT_DELIVERY_MODE, "false",
        ]

    @staticmethod
    def _record_with_delivery_metadata(
        record: dict[str, Any], condition_warnings: list[dict[str, str]]
    ) -> dict[str, Any]:
        bundle = record.get("condition_details")
        overall_status = (
            str(bundle.get("overall_status") or "PARTIAL_EVIDENCE")
            if isinstance(bundle, dict)
            else "PARTIAL_EVIDENCE"
        )
        fields = bundle.get("fields") if isinstance(bundle, dict) else {}
        field_statuses = {
            name: str(item.get("status") or "NOT_FOUND")
            for name, item in fields.items()
            if isinstance(item, dict)
        } if isinstance(fields, dict) else {}
        return {
            **record,
            "condition_audit": {
                "status": (
                    "SOURCE_TERMS_ACCOUNTED_FOR"
                    if overall_status == "COMPLETE" and not condition_warnings
                    else "PARTIAL_OR_SOURCE_VISIBLE"
                ),
                "overall_status": overall_status,
                "field_statuses": field_statuses,
                "warnings": condition_warnings,
            },
            "delivery_mode": CODEX_DIRECT_DELIVERY_MODE,
            "formal_release": False,
        }

    @staticmethod
    def _completion_status(decision_schema: object, records: list[dict[str, Any]]) -> dict[str, Any]:
        """Return a delivery-level state that cannot confuse partial output with completion."""

        if decision_schema == LEGACY_DECISION_SCHEMA:
            return {
                "completion_status": "LEGACY_AUDIT_INCOMPLETE",
                "is_complete": False,
                "incomplete_record_count": len(records),
                "completion_blockers": ["legacy v3 records lack the required v4/v5 source-to-backrender audit contract"],
            }
        partial_records = [record for record in records if record.get("delivery_status") == "PARTIAL_EVIDENCE"]
        if partial_records:
            blockers = sorted({
                field
                for record in partial_records
                for field in record.get("unresolved_fields", [])
                if isinstance(field, str) and field.strip()
            })
            return {
                "completion_status": "PARTIAL_EVIDENCE",
                "is_complete": False,
                "incomplete_record_count": len(partial_records),
                "completion_blockers": blockers or ["one or more records are marked PARTIAL_EVIDENCE"],
            }
        return {
            "completion_status": "COMPLETE_AUDITED",
            "is_complete": True,
            "incomplete_record_count": 0,
            "completion_blockers": [],
        }
