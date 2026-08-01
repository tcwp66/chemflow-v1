"""Separated formal and partial CSV exits for Scope Reaction Instance v2."""

from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value, write_jsonl
from chem_workflow.modules.reaction_instances_v2.preflight import CONTRACT_MISMATCH, validate_v2_artifact
from chem_workflow.schemas.scope_instances_v2 import (
    REACTION_INSTANCES_V2_SCHEMA_NAME,
    SCOPE_CSV_EXPORT_V2_SCHEMA,
    SCOPE_CSV_EXPORT_V2_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


FORMAL_HEADERS = ["reaction_instance_id", "reactant_participant_id", "product_participant_id", "Reactant SMILES", "Product SMILES", "result_line_id", "yield", "ee", "dr", "er", "reaction_type", "confirmed_conditions"]
PARTIAL_HEADERS = ["reaction_instance_id", "product_participant_id", "Product SMILES", "result_line_id", "yield", "ee", "dr", "er", "reaction_type", "confirmed_conditions", "condition_field_statuses", "blocking_reasons"]
AUDIT_HEADERS = ["reaction_instance_id", "instance_status", "release_to_graph", "release_to_csv", "reactant_label", "product_label", "blocking_reasons"]
EXPORTER_VERSION = "scope-csv-exporter-v2.3.0"
DELIVERY_MANIFEST_VERSION = "scope-v2-delivery-manifest-1.0.0"
DELIVERY_ROW_VERSION = "scope-v2-delivery-row-1.0.0"


@dataclass(frozen=True)
class ScopeCsvExportV2Settings:
    reaction_instances_v2_path: Path


def _write(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\r\n").writerows([headers, *rows])
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


class ScopeCsvExporterV2(BaseModule):
    stage_id = "scope_csv_exporter_v2"
    schema_name = SCOPE_CSV_EXPORT_V2_SCHEMA_NAME
    output_schema = SCOPE_CSV_EXPORT_V2_SCHEMA
    public_artifact_filename = "scope_csv_export_v2_payload.json"
    public_envelope_filename = "scope_csv_export_v2.json"

    def __init__(self, settings: ScopeCsvExportV2Settings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "exporter_version": EXPORTER_VERSION,
            "formal_reaction_results_csv": "unavailable",
            "partial_reaction_results_csv": "unavailable",
            "audit_csv": "unavailable",
            "delivery_rows_jsonl": "unavailable",
            "delivery_manifest_json": "unavailable",
            "input_instance_count": 0,
            "formal_row_count": 0,
            "partial_row_count": 0,
            "audit_only_count": 0,
            "false_release_count": 0,
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        source_path = self.settings.reaction_instances_v2_path.resolve()
        preflight = validate_v2_artifact(source_path, REACTION_INSTANCES_V2_SCHEMA_NAME)
        if preflight["status"] != "PASS":
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{"code": CONTRACT_MISMATCH, "message": "Formal Scope CSV accepts only a validated reaction_instances_v2 artifact.", "severity": "ERROR", "details": preflight}])
        envelope = load_json(source_path)
        rows = envelope["data"]["reaction_instances"]
        context.prepare()
        output_dir = context.artifact_dir / self.stage_id
        formal_path = output_dir / "formal_reaction_results.csv"
        partial_path = output_dir / "partial_reaction_results.csv"
        audit_path = output_dir / "scope_reaction_instances_v2_audit.csv"
        delivery_rows_path = output_dir / "scope_delivery_rows.jsonl"
        delivery_manifest_path = output_dir / "scope_delivery_manifest.json"
        output_paths = {
            "formal_reaction_results_csv": formal_path,
            "partial_reaction_results_csv": partial_path,
            "audit_csv": audit_path,
            "delivery_rows_jsonl": delivery_rows_path,
            "delivery_manifest_json": delivery_manifest_path,
        }
        formal: list[list[str]] = []
        partial: list[list[str]] = []
        audit: list[list[str]] = []
        delivery_rows: list[dict[str, Any]] = []
        false_releases = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            status = str(row.get("instance_status") or "")
            release_graph, release_csv = row.get("release_to_graph") is True, row.get("release_to_csv") is True
            reactant = row.get("reactant_participant") if isinstance(row.get("reactant_participant"), dict) else {}
            product = row.get("product_participant") if isinstance(row.get("product_participant"), dict) else {}
            binding = row.get("result_line_binding") if isinstance(row.get("result_line_binding"), dict) else {}
            audit.append([str(row.get("reaction_instance_id") or ""), status, str(release_graph).lower(), str(release_csv).lower(), str(row.get("reactant_label") or ""), str(row.get("product_label") or ""), ";".join(str(value) for value in row.get("blocking_reasons", []) if isinstance(value, str))])
            result_fields = row.get("result_fields") if isinstance(row.get("result_fields"), dict) else {}
            results = [self._field(result_fields, name) for name in ("yield", "ee", "dr", "er", "reaction_type")]
            conditions = self._conditions(row)
            if status == "FORMAL_REACTION_READY" and release_graph and release_csv:
                delivery_exit = "FORMAL_CSV"
                formal.append([str(row.get("reaction_instance_id") or ""), str(reactant.get("participant_id") or ""), str(product.get("participant_id") or ""), str(reactant.get("canonical_smiles") or ""), str(product.get("canonical_smiles") or ""), str(binding.get("result_line_id") or ""), *results, conditions])
            elif status == "PARTIAL_REACTION_VERIFIED":
                # Partial results are deliberately routed only here; neither a
                # release flag nor a graph edge is fabricated for this branch.
                delivery_exit = "PARTIAL_CSV"
                partial.append([str(row.get("reaction_instance_id") or ""), str(product.get("participant_id") or ""), str(product.get("canonical_smiles") or ""), str(binding.get("result_line_id") or ""), *results, conditions, self._condition_field_statuses(row), ";".join(str(value) for value in row.get("blocking_reasons", []) if isinstance(value, str))])
            else:
                delivery_exit = "AUDIT_ONLY"
            delivery_rows.append(self._delivery_row(row, delivery_exit))
            if (release_graph or release_csv) and status != "FORMAL_REACTION_READY":
                false_releases += 1
        if false_releases:
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{"code": "FALSE_SCOPE_INSTANCE_RELEASE", "message": "A non-formal v2 instance asserted a formal release flag.", "severity": "ERROR", "details": {"count": false_releases}}])
        duplicate_ids = self._duplicate_ids(delivery_rows)
        if duplicate_ids:
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{
                "code": "SCOPE_DELIVERY_ID_DUPLICATE",
                "message": "A sealed Scope V2 delivery requires unique reaction_instance_id values.",
                "severity": "ERROR",
                "details": {"reaction_instance_ids": duplicate_ids},
            }])
        existing_paths = [str(path) for path in output_paths.values() if path.exists()]
        if existing_paths:
            return ModuleExecution(status=ModuleStatus.FAILED, data=self.empty_data(), issues=[{
                "code": "DELIVERY_OUTPUT_EXISTS",
                "message": "Refusing to replace an existing Scope V2 delivery; use a new run_id for a corrected export.",
                "severity": "ERROR",
                "details": {"existing_paths": existing_paths},
            }])
        _write(formal_path, FORMAL_HEADERS, formal)
        _write(partial_path, PARTIAL_HEADERS, partial)
        _write(audit_path, AUDIT_HEADERS, audit)
        write_jsonl(delivery_rows_path, delivery_rows)
        manifest = self._delivery_manifest(
            source_path=source_path,
            source_envelope=envelope,
            output_paths=output_paths,
            delivery_rows=delivery_rows,
            formal_row_count=len(formal),
            partial_row_count=len(partial),
            audit_row_count=len(audit),
        )
        atomic_write_json(delivery_manifest_path, manifest)
        audit_only_count = sum(record["delivery_exit"] == "AUDIT_ONLY" for record in delivery_rows)
        data = {
            "exporter_version": EXPORTER_VERSION,
            **{name: str(path) for name, path in output_paths.items()},
            "input_instance_count": len(delivery_rows),
            "formal_row_count": len(formal),
            "partial_row_count": len(partial),
            "audit_only_count": audit_only_count,
            "false_release_count": 0,
        }
        return ModuleExecution(status=ModuleStatus.SUCCESS, data=data, metrics={"input_instance_count": len(delivery_rows), "formal_row_count": len(formal), "partial_row_count": len(partial), "audit_only_count": audit_only_count, "false_release_count": 0})

    @staticmethod
    def _field(fields: dict[str, Any], name: str) -> str:
        field = fields.get(name)
        if not isinstance(field, dict) or field.get("status") not in {"VERIFIED", "INHERITED"}:
            return ""
        value = field.get("value")
        return "" if value is None else str(value)

    @staticmethod
    def _conditions(row: dict[str, Any]) -> str:
        confirmed: dict[str, Any] = {}
        for layer in [*row.get("condition_layers", []), *row.get("footnote_overrides", [])]:
            if not isinstance(layer, dict):
                continue
            for name, field in (layer.get("fields") or {}).items():
                if isinstance(field, dict) and field.get("status") in {"VERIFIED", "INHERITED"} and field.get("value") is not None:
                    confirmed[name] = field["value"]
        return json.dumps(confirmed, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _condition_field_statuses(row: dict[str, Any]) -> str:
        """Retain every extracted condition field, including unresolved ones.

        The partial CSV must be useful without implying that omitted source
        text was a negative observation.  ``confirmed_conditions`` is a
        convenient flattened view; this companion column is the authoritative
        field-level status, reason, and provenance trail.
        """

        fields: list[dict[str, Any]] = []
        for layer in [*row.get("condition_layers", []), *row.get("footnote_overrides", [])]:
            if not isinstance(layer, dict):
                continue
            layer_fields = layer.get("fields") if isinstance(layer.get("fields"), dict) else {}
            for name, field in sorted(layer_fields.items()):
                if not isinstance(field, dict):
                    continue
                fields.append({
                    "layer_id": layer.get("layer_id"),
                    "layer_type": layer.get("layer_type"),
                    "field": name,
                    "value": field.get("value"),
                    "status": field.get("status"),
                    "reason": field.get("reason"),
                    "provenance_ids": [value for value in field.get("provenance_ids", []) if isinstance(value, str)],
                })
        return json.dumps(fields, ensure_ascii=False, sort_keys=True)

    @staticmethod
    def _duplicate_ids(rows: list[dict[str, Any]]) -> list[str]:
        seen: set[str] = set()
        duplicate: list[str] = []
        for row in rows:
            identifier = str(row.get("reaction_instance_id") or "")
            if identifier in seen and identifier not in duplicate:
                duplicate.append(identifier)
            seen.add(identifier)
        return sorted(duplicate)

    @classmethod
    def _delivery_row(cls, row: dict[str, Any], delivery_exit: str) -> dict[str, Any]:
        """Serialize one existing V2 instance for an immutable delivery handoff.

        This is intentionally a projection, not a new chemical interpretation.
        Formal and partial SMILES mirror their respective frozen CSV exits;
        audit-only rows retain identity/provenance but withhold unexported
        structure strings.
        """
        reactant = row.get("reactant_participant") if isinstance(row.get("reactant_participant"), dict) else {}
        product = row.get("product_participant") if isinstance(row.get("product_participant"), dict) else {}
        binding = row.get("result_line_binding") if isinstance(row.get("result_line_binding"), dict) else {}
        membership = row.get("template_membership") if isinstance(row.get("template_membership"), dict) else {}
        transformation = row.get("transformation_provenance") if isinstance(row.get("transformation_provenance"), dict) else {}
        result_fields = row.get("result_fields") if isinstance(row.get("result_fields"), dict) else {}
        include_reactant_smiles = delivery_exit == "FORMAL_CSV"
        include_product_smiles = delivery_exit in {"FORMAL_CSV", "PARTIAL_CSV"}
        record = {
            "delivery_row_version": DELIVERY_ROW_VERSION,
            "delivery_row_id": f"scope-delivery:{str(row.get('reaction_instance_id') or '')}",
            "reaction_instance_id": str(row.get("reaction_instance_id") or ""),
            "delivery_exit": delivery_exit,
            "identity": {
                name: row.get(name)
                for name in ("pair_task_id", "document_id", "figure_id", "template_id", "reactant_label", "product_label")
            },
            "scope_card": row.get("scope_card") if isinstance(row.get("scope_card"), dict) else {},
            "participants": {
                "reactant": cls._delivery_participant(reactant, include_smiles=include_reactant_smiles),
                "product": cls._delivery_participant(product, include_smiles=include_product_smiles),
            },
            "result_line_binding": {
                name: binding.get(name)
                for name in ("scope_card_id", "result_line_id", "status", "evidence_refs")
            },
            "result_fields": {
                name: cls._delivery_field(result_fields.get(name))
                for name in ("yield", "ee", "dr", "er", "reaction_type")
            },
            "condition_layers": cls._delivery_condition_layers(row),
            "template_membership": {
                name: membership.get(name)
                for name in ("membership_id", "status", "role", "evidence_refs", "source_relation_id")
            },
            "transformation_provenance": {
                name: transformation.get(name)
                for name in ("method", "status", "rule_id", "atom_mapping", "rdkit_validation", "provenance_ids")
            },
            "instance_status": row.get("instance_status"),
            "release_to_graph": row.get("release_to_graph") is True,
            "release_to_csv": row.get("release_to_csv") is True,
            "blocking_reasons": [value for value in row.get("blocking_reasons", []) if isinstance(value, str)],
            "evidence_refs": [value for value in row.get("evidence_refs", []) if isinstance(value, str)],
            "provenance_ids": [value for value in row.get("provenance", []) if isinstance(value, str)],
            "source_instance_sha256": sha256_value(row),
        }
        record["delivery_row_sha256"] = sha256_value(record)
        return record

    @staticmethod
    def _delivery_participant(participant: dict[str, Any], *, include_smiles: bool) -> dict[str, Any]:
        return {
            **{
                name: participant.get(name)
                for name in (
                    "participant_id", "document_id", "figure_id", "template_id", "scope_card_id",
                    "structure_object_id", "structure_confirmation_fingerprint", "selected_crop_sha256",
                    "label", "structure_status", "structure_identity_status", "stereo_status", "provenance_ids",
                )
            },
            "canonical_smiles": participant.get("canonical_smiles") if include_smiles else None,
            "canonical_smiles_visibility": "EXPORTED_IN_FROZEN_CSV" if include_smiles else "WITHHELD_FOR_NONFORMAL_DELIVERY",
        }

    @staticmethod
    def _delivery_field(field: Any) -> dict[str, Any]:
        if not isinstance(field, dict):
            return {"value": None, "status": "UNRESOLVED", "provenance_ids": [], "source": None, "reason": "FIELD_NOT_DECLARED"}
        status = field.get("status")
        return {
            "value": field.get("value") if status in {"VERIFIED", "INHERITED"} else None,
            "status": status,
            "provenance_ids": [value for value in field.get("provenance_ids", []) if isinstance(value, str)],
            "source": field.get("source"),
            "reason": field.get("reason"),
        }

    @classmethod
    def _delivery_condition_layers(cls, row: dict[str, Any]) -> list[dict[str, Any]]:
        layers: list[dict[str, Any]] = []
        for layer in [*row.get("condition_layers", []), *row.get("footnote_overrides", [])]:
            if not isinstance(layer, dict):
                continue
            fields = layer.get("fields") if isinstance(layer.get("fields"), dict) else {}
            layers.append({
                "layer_id": layer.get("layer_id"),
                "layer_type": layer.get("layer_type"),
                "provenance_ids": [value for value in layer.get("provenance_ids", []) if isinstance(value, str)],
                "fields": {name: cls._delivery_field(field) for name, field in sorted(fields.items())},
            })
        return layers

    @staticmethod
    def _delivery_manifest(
        *,
        source_path: Path,
        source_envelope: dict[str, Any],
        output_paths: dict[str, Path],
        delivery_rows: list[dict[str, Any]],
        formal_row_count: int,
        partial_row_count: int,
        audit_row_count: int,
    ) -> dict[str, Any]:
        status_counts: dict[str, int] = {}
        exit_counts = {"FORMAL_CSV": 0, "PARTIAL_CSV": 0, "AUDIT_ONLY": 0}
        blocking_reason_counts: dict[str, int] = {}
        scene_coverage: dict[str, dict[str, Any]] = {}
        for row in delivery_rows:
            status = str(row.get("instance_status") or "UNDECLARED")
            status_counts[status] = status_counts.get(status, 0) + 1
            exit_name = str(row["delivery_exit"])
            exit_counts[exit_name] = exit_counts.get(exit_name, 0) + 1
            identity = row.get("identity") if isinstance(row.get("identity"), dict) else {}
            figure_id = str(identity.get("figure_id") or "UNDECLARED_FIGURE")
            scene = scene_coverage.setdefault(figure_id, {"input_instance_count": 0, "delivery_exit_counts": {"FORMAL_CSV": 0, "PARTIAL_CSV": 0, "AUDIT_ONLY": 0}, "template_ids": [], "scope_card_ids": [], "reaction_instance_ids": []})
            scene["input_instance_count"] += 1
            scene["delivery_exit_counts"][exit_name] += 1
            if isinstance(identity.get("template_id"), str) and identity["template_id"] not in scene["template_ids"]:
                scene["template_ids"].append(identity["template_id"])
            scope_card = row.get("scope_card") if isinstance(row.get("scope_card"), dict) else {}
            scope_card_id = scope_card.get("scope_card_id")
            if isinstance(scope_card_id, str) and scope_card_id not in scene["scope_card_ids"]:
                scene["scope_card_ids"].append(scope_card_id)
            scene["reaction_instance_ids"].append(row["reaction_instance_id"])
            for reason in row.get("blocking_reasons", []):
                if isinstance(reason, str):
                    blocking_reason_counts[reason] = blocking_reason_counts.get(reason, 0) + 1
        manifest = {
            "manifest_version": DELIVERY_MANIFEST_VERSION,
            "producer": {"module": "scope_csv_exporter_v2", "version": EXPORTER_VERSION},
            "input": {
                "reaction_instances_v2": {
                    "path": str(source_path),
                    "sha256": sha256_file(source_path),
                    "artifact_id": source_envelope.get("artifact_id"),
                    "schema_name": source_envelope.get("schema_name"),
                    "producer_module": source_envelope.get("producer_module"),
                    "producer_version": source_envelope.get("producer_version"),
                },
            },
            "output_contract": {
                "schema_name": SCOPE_CSV_EXPORT_V2_SCHEMA_NAME,
                "formal_headers_sha256": sha256_value(FORMAL_HEADERS),
                "partial_headers_sha256": sha256_value(PARTIAL_HEADERS),
                "audit_headers_sha256": sha256_value(AUDIT_HEADERS),
            },
            "outputs": {
                name: {"path": str(path), "sha256": sha256_file(path), "bytes": path.stat().st_size}
                for name, path in sorted(output_paths.items())
                if name != "delivery_manifest_json"
            },
            "row_lineage": {
                "record_count": len(delivery_rows),
                "delivery_row_ids": [row["delivery_row_id"] for row in delivery_rows],
                "source_instance_sha256": [row["source_instance_sha256"] for row in delivery_rows],
                "all_delivery_row_ids_unique": len({row["delivery_row_id"] for row in delivery_rows}) == len(delivery_rows),
            },
            "coverage": {
                "coverage_scope": "BUILT_REACTION_INSTANCES_V2_ONLY",
                "input_instance_count": len(delivery_rows),
                "formal_csv_row_count": formal_row_count,
                "partial_csv_row_count": partial_row_count,
                "audit_csv_row_count": audit_row_count,
                "delivery_exit_counts": exit_counts,
                "instance_status_counts": status_counts,
                "blocking_reason_counts": blocking_reason_counts,
                "all_input_instances_accounted": sum(exit_counts.values()) == len(delivery_rows),
                "scene_coverage": scene_coverage,
            },
            "delivery_status": "SEALED_SCOPE_V2_DELIVERY",
            "overwrite_policy": "REFUSE_EXISTING_DELIVERY_OUTPUTS",
        }
        manifest["manifest_sha256"] = sha256_value(manifest)
        return manifest
