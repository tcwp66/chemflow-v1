"""Import a compact reviewed condition manifest into the frozen observation artifact."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import load_json, sha256_file, sha256_value
from chem_workflow.schemas.condition_structuring import (
    CONDITION_OBSERVATIONS_SCHEMA,
    CONDITION_OBSERVATIONS_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


OBSERVER_VERSION = "semantic-condition-observer-1.0.0"


@dataclass(frozen=True)
class ConditionObservationImportSettings:
    manifest_path: Path
    reaction_records_path: Path
    source_pdf_path: Path


def _records(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, dict):
        return []
    data = value.get("data", value)
    if not isinstance(data, dict):
        return []
    for key in ("records", "reactions", "reaction_instances"):
        rows = data.get(key)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


class ConditionObservationImporter(BaseModule):
    stage_id = "semantic_condition_observer"
    schema_name = CONDITION_OBSERVATIONS_SCHEMA_NAME
    output_schema = CONDITION_OBSERVATIONS_SCHEMA
    producer_version = OBSERVER_VERSION
    public_artifact_filename = "condition_observations.json"
    public_envelope_filename = "condition_observations.artifact.json"

    def __init__(self, settings: ConditionObservationImportSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "contract_version": "condition-observations-1.0.0",
            "reaction_inventory_sha256": sha256_value([]),
            "reaction_inventory": [],
            "observations": [],
            "release_authority": "NONE",
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        manifest_path = self.settings.manifest_path.resolve()
        records_path = self.settings.reaction_records_path.resolve()
        source_pdf_path = self.settings.source_pdf_path.resolve()
        for name, path in (
            ("manifest", manifest_path),
            ("reaction records", records_path),
            ("source PDF", source_pdf_path),
        ):
            if not path.is_file():
                raise FileNotFoundError(f"{name} does not exist: {path}")
        manifest = load_json(manifest_path)
        records_source = load_json(records_path)
        if not isinstance(manifest, dict):
            raise ValueError("Condition observation manifest must be a JSON object.")
        source_data = (
            records_source.get("data", records_source)
            if isinstance(records_source, dict)
            else {}
        )
        if not isinstance(source_data, dict):
            raise ValueError("Reaction-record source must contain a JSON object.")
        document_id = manifest.get("document_id")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError("Condition observation manifest requires document_id.")
        source_document_id = source_data.get("document_id")
        if isinstance(source_document_id, str) and source_document_id != document_id:
            raise ValueError("Manifest and reaction-record document_id values differ.")
        source_rows = _records(records_source)
        source_by_id: dict[str, dict[str, Any]] = {}
        for row in source_rows:
            reaction_id = row.get("reaction_id") or row.get("reaction_instance_id")
            if (
                not isinstance(reaction_id, str)
                or not reaction_id
                or reaction_id in source_by_id
            ):
                raise ValueError(
                    "Reaction records require unique reaction_id/reaction_instance_id values."
                )
            source_by_id[reaction_id] = row
        declarations = manifest.get("records")
        if not isinstance(declarations, list):
            raise ValueError("Manifest records must be an array.")
        declared_by_id: dict[str, dict[str, Any]] = {}
        for declaration in declarations:
            if not isinstance(declaration, dict):
                raise ValueError("Every manifest record declaration must be an object.")
            reaction_id = declaration.get("reaction_id")
            record_class = declaration.get("record_class")
            if (
                not isinstance(reaction_id, str)
                or not reaction_id
                or reaction_id in declared_by_id
            ):
                raise ValueError(
                    "Manifest record declarations require unique reaction_id values."
                )
            if not isinstance(record_class, str) or not record_class:
                raise ValueError(
                    f"Manifest record {reaction_id} requires record_class."
                )
            if reaction_id not in source_by_id:
                raise ValueError(
                    f"Manifest reaction_id is absent from reaction records: {reaction_id}"
                )
            declared_by_id[reaction_id] = declaration
        if set(declared_by_id) != set(source_by_id):
            missing = sorted(set(source_by_id) - set(declared_by_id))
            raise ValueError(
                "Manifest must classify every reaction record; missing: "
                + ", ".join(missing)
            )
        inventory: list[dict[str, Any]] = []
        for reaction_id, source_row in source_by_id.items():
            declaration = declared_by_id[reaction_id]
            inventory.append(
                {
                    "reaction_id": reaction_id,
                    "record_class": declaration["record_class"],
                    "source_figure_id": source_row.get("source_figure_id"),
                    "product_label": source_row.get("product_label"),
                    "scheme": source_row.get("scheme"),
                    "source_record_sha256": sha256_value(source_row),
                }
            )
        additional = manifest.get("additional_records", [])
        if not isinstance(additional, list):
            raise ValueError("additional_records must be an array.")
        for row in additional:
            if not isinstance(row, dict):
                raise ValueError("Every additional record must be an object.")
            reaction_id = row.get("reaction_id")
            if (
                not isinstance(reaction_id, str)
                or not reaction_id
                or reaction_id in {item["reaction_id"] for item in inventory}
            ):
                raise ValueError(
                    "Additional records require a unique reaction_id."
                )
            record_class = row.get("record_class")
            if not isinstance(record_class, str) or not record_class:
                raise ValueError(
                    f"Additional record {reaction_id} requires record_class."
                )
            inventory.append(
                {
                    "reaction_id": reaction_id,
                    "record_class": record_class,
                    "source_figure_id": row.get("source_figure_id"),
                    "product_label": row.get("product_label"),
                    "scheme": row.get("scheme"),
                    "source_record_sha256": sha256_value(row),
                }
            )
        raw_observations = manifest.get("observations")
        if not isinstance(raw_observations, list):
            raise ValueError("Manifest observations must be an array.")
        pdf_sha256 = sha256_file(source_pdf_path)
        observations: list[dict[str, Any]] = []
        for raw in raw_observations:
            if not isinstance(raw, dict):
                raise ValueError("Every condition observation must be an object.")
            normalized = dict(raw)
            sources = raw.get("sources")
            if not isinstance(sources, list):
                raise ValueError(
                    f"Observation {raw.get('observation_id')} sources must be an array."
                )
            normalized_sources: list[dict[str, Any]] = []
            for source in sources:
                if not isinstance(source, dict):
                    raise ValueError("Every observation source must be an object.")
                source_row = dict(source)
                if not source_row.get("source_image_sha256") and not source_row.get(
                    "source_pdf_sha256"
                ):
                    source_row["source_pdf_sha256"] = pdf_sha256
                normalized_sources.append(source_row)
            normalized["sources"] = normalized_sources
            normalized.setdefault("raw_text", "")
            normalized.setdefault("note", "")
            normalized.setdefault("calculation", None)
            normalized.setdefault(
                "excludes",
                {
                    "all_records": False,
                    "reaction_ids": [],
                    "product_labels": [],
                    "figure_ids": [],
                    "record_classes": [],
                },
            )
            observations.append(normalized)
        data = {
            "document_id": document_id,
            "contract_version": "condition-observations-1.0.0",
            "reaction_inventory_sha256": sha256_value(inventory),
            "reaction_inventory": inventory,
            "observations": observations,
            "release_authority": "NONE",
        }
        provenance = [
            {
                "evidence_id": "condition-observer-source-pdf",
                "producer": self.stage_id,
                "source_type": "PDF",
                "source_ref": str(source_pdf_path),
                "source_hash": pdf_sha256,
                "page": None,
                "bbox": None,
                "field_paths": ["data.observations"],
                "notes": "Default source hash for textual observations that do not bind a separate source image.",
            },
            {
                "evidence_id": "condition-observer-reaction-records",
                "producer": self.stage_id,
                "source_type": "REACTION_RECORD_INVENTORY",
                "source_ref": str(records_path),
                "source_hash": sha256_file(records_path),
                "page": None,
                "bbox": None,
                "field_paths": [
                    "data.reaction_inventory",
                    "data.reaction_inventory_sha256",
                ],
                "notes": "Reaction IDs and source-record hashes are copied without changing structure or release fields.",
            },
        ]
        return ModuleExecution(
            status=ModuleStatus.SUCCESS if inventory else ModuleStatus.NO_DATA,
            data=data,
            provenance=provenance,
            metrics={
                "reaction_record_count": len(source_by_id),
                "additional_record_count": len(additional),
                "observation_count": len(observations),
                "source_pdf_sha256": pdf_sha256,
            },
        )
