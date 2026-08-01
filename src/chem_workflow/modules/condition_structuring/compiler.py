"""Deterministic compilation of source-bound reaction-condition observations.

The compiler does not read chemical structures and has no release authority.
It applies explicit selectors, preserves disagreements, and emits every
supported field even when most fields are unavailable.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.codex_direct_delivery.condition_bundle import (
    CONDITION_VALUE_FIELDS,
    normalize_condition_bundle,
)
from chem_workflow.schemas.common import validate_artifact
from chem_workflow.schemas.condition_structuring import (
    CONDITION_OBSERVATIONS_SCHEMA,
    CONDITION_STRUCTURING_SCHEMA,
    CONDITION_STRUCTURING_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


COMPILER_VERSION = "condition-structuring-1.0.0"
RESULT_VALUE_FIELDS = ("yield", "conversion", "ee", "er", "dr", "selectivity")
ALL_VALUE_FIELDS = frozenset((*CONDITION_VALUE_FIELDS, *RESULT_VALUE_FIELDS))
LAYER_ORDER = {
    "PAPER_DEFAULT": 0,
    "FIGURE_TEMPLATE": 1,
    "RECORD_OVERRIDE": 2,
    "OPTIMIZATION_ROW": 2,
}


@dataclass(frozen=True)
class ConditionStructuringSettings:
    observations_path: Path


def _string_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    if isinstance(value, list):
        return "; ".join(_string_value(item) for item in value if _string_value(item))
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _selector_has_terms(selector: dict[str, Any]) -> bool:
    return bool(selector.get("all_records")) or any(
        selector.get(key)
        for key in ("reaction_ids", "product_labels", "figure_ids", "record_classes")
    )


def _matches(record: dict[str, Any], selector: dict[str, Any]) -> bool:
    if selector.get("all_records"):
        return True
    comparisons = (
        ("reaction_ids", "reaction_id"),
        ("product_labels", "product_label"),
        ("figure_ids", "source_figure_id"),
        ("record_classes", "record_class"),
    )
    selected = False
    for selector_key, record_key in comparisons:
        values = selector.get(selector_key)
        if not values:
            continue
        selected = True
        if record.get(record_key) not in values:
            return False
    return selected


def _source_rows(observation: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for source in observation.get("sources", []):
        if not isinstance(source, dict):
            continue
        output.append(
            {
                "source_ref": source["source_ref"],
                "source_excerpt": source.get("source_excerpt", ""),
                "source_image_sha256": source.get("source_image_sha256", ""),
                "source_pdf_sha256": source.get("source_pdf_sha256", ""),
                "page": source.get("page"),
                "bbox": source.get("bbox"),
            }
        )
    return output


def _field_observation(observation: dict[str, Any]) -> dict[str, Any]:
    return {
        "observation_id": observation["observation_id"],
        "value": _string_value(observation.get("value")),
        "status": observation["evidence_status"],
        "layer": observation["layer"],
        "applies_as_override": bool(observation.get("applies_as_override")),
        "sources": _source_rows(observation),
        "note": _string_value(observation.get("note")),
        "calculation": observation.get("calculation"),
    }


def _deduplicate_sources(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    output: list[dict[str, Any]] = []
    for row in rows:
        signature = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if signature not in seen:
            seen.add(signature)
            output.append(row)
    return output


def _resolved_status(rows: list[dict[str, Any]]) -> str:
    statuses = {row["status"] for row in rows}
    if statuses == {"NOT_APPLICABLE"}:
        return "NOT_APPLICABLE"
    if "PARTIAL_EVIDENCE" in statuses:
        return "PARTIAL_EVIDENCE"
    if "CALCULATED" in statuses:
        return "CALCULATED"
    if any(row["layer"] in {"RECORD_OVERRIDE", "OPTIMIZATION_ROW"} for row in rows):
        return "EXPLICIT"
    return "INHERITED"


def _compile_field(
    rows: list[dict[str, Any]],
    target_sets: dict[str, set[str]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Resolve one field without preferring main text, SI, or input order."""

    if not rows:
        return {
            "value": "",
            "status": "NOT_FOUND",
            "sources": [],
            "observations": [],
            "note": "",
            "observation_ids": [],
            "override_history": [],
        }, []
    ordered = sorted(
        enumerate(rows),
        key=lambda item: (LAYER_ORDER[item[1]["layer"]], item[0]),
    )
    active: list[dict[str, Any]] = []
    override_history: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for _, row in ordered:
        if not active:
            active = [row]
            continue
        active_values = {item["value"] for item in active}
        if row["value"] in active_values:
            active.append(row)
            continue
        prior_targets = set().union(
            *(target_sets[item["observation_id"]] for item in active)
        )
        row_targets = target_sets[row["observation_id"]]
        layer_is_later = LAYER_ORDER[row["layer"]] > max(
            LAYER_ORDER[item["layer"]] for item in active
        )
        selector_is_narrower = bool(row_targets) and row_targets < prior_targets
        exact_record_override = (
            row["layer"] in {"RECORD_OVERRIDE", "OPTIMIZATION_ROW"}
            and len(row_targets) == 1
        )
        legal_override = bool(row["applies_as_override"]) and (
            selector_is_narrower or layer_is_later or exact_record_override
        )
        if legal_override:
            override_history.extend(active)
            active = [row]
            continue
        active.append(row)

    values = {item["value"] for item in active}
    sources = _deduplicate_sources(
        [source for item in active for source in item["sources"]]
    )
    if len(values) > 1:
        observations = [
            {
                "observation_id": item["observation_id"],
                "value": item["value"],
                "sources": item["sources"],
                "note": item["note"],
            }
            for item in active
        ]
        conflicts.append(
            {
                "observation_ids": [item["observation_id"] for item in active],
                "values": sorted(values),
            }
        )
        return {
            "value": "",
            "status": "SOURCE_CONFLICT",
            "sources": sources,
            "observations": observations,
            "note": "Conflicting source-bound values were retained; no source priority was applied.",
            "observation_ids": [item["observation_id"] for item in active],
            "override_history": override_history,
        }, conflicts
    return {
        "value": active[-1]["value"],
        "status": _resolved_status(active),
        "sources": sources,
        "observations": [],
        "note": "; ".join(
            dict.fromkeys(item["note"] for item in active if item["note"])
        ),
        "observation_ids": [item["observation_id"] for item in active],
        "override_history": override_history,
    }, conflicts


def _result_bundle(fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
    statuses = [item["status"] for item in fields.values()]
    overall_status = (
        "SOURCE_CONFLICT"
        if "SOURCE_CONFLICT" in statuses
        else "PARTIAL_EVIDENCE"
        if any(status in {"NOT_FOUND", "PARTIAL_EVIDENCE"} for status in statuses)
        else "COMPLETE"
    )
    return {
        "bundle_version": "result-details-1.0.0",
        "overall_status": overall_status,
        "fields": fields,
    }


class ConditionStructuringCompiler(BaseModule):
    stage_id = "condition_structuring"
    schema_name = CONDITION_STRUCTURING_SCHEMA_NAME
    output_schema = CONDITION_STRUCTURING_SCHEMA
    producer_version = COMPILER_VERSION
    public_artifact_filename = "condition_structuring.json"
    public_envelope_filename = "condition_structuring.artifact.json"

    def __init__(self, settings: ConditionStructuringSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "compiler_version": COMPILER_VERSION,
            "source_paths": {},
            "reaction_inventory_sha256": "0" * 64,
            "records": [],
            "optimization_records": [],
            "conflicts": [],
            "selector_issues": [],
            "status_summary": {"NO_RECORDS": 1},
            "document_status": "NO_RECORDS",
            "missing_conditions_block_nonformal_output": False,
            "release_authority": "NONE",
            "outputs": {
                "condition_structuring": "unavailable",
                "condition_conflicts": "unavailable",
                "condition_coverage": "unavailable",
            },
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        source_path = self.settings.observations_path.resolve()
        if not source_path.is_file():
            raise FileNotFoundError(f"condition observations do not exist: {source_path}")
        artifact = load_json(source_path)
        if not isinstance(artifact, dict):
            raise ValueError("Condition observations must be a canonical artifact envelope.")
        validate_artifact(artifact, CONDITION_OBSERVATIONS_SCHEMA)
        if artifact.get("data") != artifact.get("payload"):
            raise ValueError("Condition observations data/payload projections differ.")
        data = artifact["data"]
        inventory = data["reaction_inventory"]
        if sha256_value(inventory) != data["reaction_inventory_sha256"]:
            raise ValueError("reaction_inventory_sha256 does not match reaction_inventory.")
        reaction_ids = [row["reaction_id"] for row in inventory]
        if len(reaction_ids) != len(set(reaction_ids)):
            raise ValueError("reaction_inventory contains duplicate reaction_id values.")
        observations = data["observations"]
        observation_ids = [row["observation_id"] for row in observations]
        if len(observation_ids) != len(set(observation_ids)):
            raise ValueError("observations contains duplicate observation_id values.")

        known_values = {
            "reaction_ids": {row["reaction_id"] for row in inventory},
            "product_labels": {
                row["product_label"] for row in inventory if row.get("product_label")
            },
            "figure_ids": {
                row["source_figure_id"]
                for row in inventory
                if row.get("source_figure_id")
            },
            "record_classes": {row["record_class"] for row in inventory},
        }
        selector_issues: list[dict[str, Any]] = []
        targets: dict[str, set[str]] = {}
        valid_observations: list[dict[str, Any]] = []
        for observation in observations:
            observation_id = observation["observation_id"]
            if observation["field"] not in ALL_VALUE_FIELDS:
                selector_issues.append(
                    {
                        "code": "UNKNOWN_CONDITION_OR_RESULT_FIELD",
                        "observation_id": observation_id,
                        "field": observation["field"],
                    }
                )
                targets[observation_id] = set()
                continue
            applies_to = observation["applies_to"]
            excludes = observation["excludes"]
            issues_before = len(selector_issues)
            if not _selector_has_terms(applies_to):
                selector_issues.append(
                    {
                        "code": "EMPTY_APPLICABILITY_SELECTOR",
                        "observation_id": observation_id,
                    }
                )
            if applies_to["all_records"] and any(
                applies_to[key]
                for key in (
                    "reaction_ids",
                    "product_labels",
                    "figure_ids",
                    "record_classes",
                )
            ):
                selector_issues.append(
                    {
                        "code": "ALL_RECORDS_WITH_FILTERS",
                        "observation_id": observation_id,
                    }
                )
            for selector_name, known in known_values.items():
                for value in applies_to[selector_name]:
                    if value not in known:
                        selector_issues.append(
                            {
                                "code": "UNKNOWN_SELECTOR_TARGET",
                                "observation_id": observation_id,
                                "selector": selector_name,
                                "value": value,
                            }
                        )
                for value in excludes[selector_name]:
                    if value not in known:
                        selector_issues.append(
                            {
                                "code": "UNKNOWN_EXCLUSION_TARGET",
                                "observation_id": observation_id,
                                "selector": selector_name,
                                "value": value,
                            }
                        )
            matched = {
                row["reaction_id"]
                for row in inventory
                if _matches(row, applies_to)
                and not (_selector_has_terms(excludes) and _matches(row, excludes))
            }
            if not matched:
                selector_issues.append(
                    {
                        "code": "SELECTOR_MATCHED_NO_RECORDS",
                        "observation_id": observation_id,
                    }
                )
            if observation["layer"] == "OPTIMIZATION_ROW" and any(
                row["record_class"] != "OPTIMIZATION"
                for row in inventory
                if row["reaction_id"] in matched
            ):
                selector_issues.append(
                    {
                        "code": "OPTIMIZATION_OBSERVATION_TARGETS_NON_OPTIMIZATION_RECORD",
                        "observation_id": observation_id,
                    }
                )
            if observation["evidence_status"] in {"EXPLICIT", "CALCULATED"} and not observation["sources"]:
                selector_issues.append(
                    {
                        "code": "OBSERVATION_PROVENANCE_MISSING",
                        "observation_id": observation_id,
                    }
                )
            if observation["evidence_status"] == "CALCULATED" and not isinstance(
                observation.get("calculation"), dict
            ):
                selector_issues.append(
                    {
                        "code": "CALCULATION_RECEIPT_MISSING",
                        "observation_id": observation_id,
                    }
                )
            if observation["evidence_status"] == "NOT_APPLICABLE" and _string_value(
                observation.get("value")
            ):
                selector_issues.append(
                    {
                        "code": "NOT_APPLICABLE_HAS_VALUE",
                        "observation_id": observation_id,
                    }
                )
            targets[observation_id] = matched
            if len(selector_issues) == issues_before:
                valid_observations.append(observation)

        compiled_records: list[dict[str, Any]] = []
        optimization_records: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        status_summary: Counter[str] = Counter()
        provenance: list[dict[str, Any]] = []
        for record in inventory:
            reaction_id = record["reaction_id"]
            applicable = [
                observation
                for observation in valid_observations
                if reaction_id in targets[observation["observation_id"]]
            ]
            condition_fields: dict[str, dict[str, Any]] = {}
            result_fields: dict[str, dict[str, Any]] = {}
            record_conflicts: list[dict[str, Any]] = []
            for field in (*CONDITION_VALUE_FIELDS, *RESULT_VALUE_FIELDS):
                rows = [
                    _field_observation(observation)
                    for observation in applicable
                    if observation["field"] == field
                ]
                compiled, field_conflicts = _compile_field(rows, targets)
                if field in CONDITION_VALUE_FIELDS:
                    condition_fields[field] = compiled
                else:
                    result_fields[field] = compiled
                status_summary[compiled["status"]] += 1
                for conflict in field_conflicts:
                    resolved_conflict = {
                        "reaction_id": reaction_id,
                        "field": field,
                        **conflict,
                    }
                    conflicts.append(resolved_conflict)
                    record_conflicts.append(resolved_conflict)
            condition_bundle, bundle_warnings = normalize_condition_bundle(
                {
                    "bundle_version": "condition-details-1.0.0",
                    "fields": condition_fields,
                    "raw_source_texts": [
                        {
                            "text": observation["raw_text"],
                            "sources": _source_rows(observation),
                        }
                        for observation in applicable
                        if observation["raw_text"]
                    ],
                }
            )
            unresolved = sorted(
                {
                    item["observation_id"]
                    for item in selector_issues
                    if item.get("observation_id") in observation_ids
                    and reaction_id in targets.get(item["observation_id"], set())
                }
            )
            compiled_record = {
                "reaction_id": reaction_id,
                "record_class": record["record_class"],
                "source_figure_id": record.get("source_figure_id"),
                "product_label": record.get("product_label"),
                "source_record_sha256": record.get("source_record_sha256"),
                "condition_details": condition_bundle,
                "result_details": _result_bundle(result_fields),
                "applied_observation_ids": sorted(
                    observation["observation_id"] for observation in applicable
                ),
                "unresolved_observation_ids": unresolved,
            }
            if record["record_class"] == "OPTIMIZATION":
                optimization_records.append(compiled_record)
            else:
                compiled_records.append(compiled_record)
            for observation in applicable:
                for source_index, source in enumerate(observation["sources"]):
                    source_hash = source.get("source_image_sha256") or source.get(
                        "source_pdf_sha256"
                    )
                    target_collection = (
                        "optimization_records"
                        if record["record_class"] == "OPTIMIZATION"
                        else "records"
                    )
                    target_index = (
                        len(optimization_records) - 1
                        if record["record_class"] == "OPTIMIZATION"
                        else len(compiled_records) - 1
                    )
                    provenance.append(
                        {
                            "evidence_id": (
                                f"condition:{observation['observation_id']}:"
                                f"{reaction_id}:{source_index}"
                            ),
                            "producer": self.stage_id,
                            "source_type": "CONDITION_SOURCE_OBSERVATION",
                            "source_ref": source["source_ref"],
                            "source_hash": source_hash,
                            "page": source.get("page"),
                            "bbox": source.get("bbox"),
                            "field_paths": [
                                f"data.{target_collection}.{target_index}."
                                f"{'condition_details' if observation['field'] in CONDITION_VALUE_FIELDS else 'result_details'}."
                                f"fields.{observation['field']}"
                            ],
                            "notes": (
                                "Selector-bound condition/result observation; "
                                "no source-priority inference was applied."
                            ),
                        }
                    )
            for warning in bundle_warnings:
                selector_issues.append(
                    {
                        **warning,
                        "reaction_id": reaction_id,
                        "observation_id": "",
                    }
                )

        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        output_paths = {
            "condition_structuring": artifact_dir / "condition_structuring.json",
            "condition_conflicts": artifact_dir / "condition_conflicts.json",
            "condition_coverage": artifact_dir / "condition_coverage.json",
        }
        coverage = {
            "document_id": data["document_id"],
            "reaction_record_count": len(compiled_records),
            "optimization_record_count": len(optimization_records),
            "observation_count": len(observations),
            "applied_observation_count": len(
                {
                    observation_id
                    for row in (*compiled_records, *optimization_records)
                    for observation_id in row["applied_observation_ids"]
                }
            ),
            "unapplied_observation_ids": sorted(
                set(observation_ids)
                - {
                    observation_id
                    for row in (*compiled_records, *optimization_records)
                    for observation_id in row["applied_observation_ids"]
                }
            ),
            "field_status_counts": dict(sorted(status_summary.items())),
            "source_conflict_field_count": len(conflicts),
            "selector_issue_count": len(selector_issues),
            "missing_conditions_block_nonformal_output": False,
        }
        atomic_write_json(
            output_paths["condition_conflicts"],
            {
                "document_id": data["document_id"],
                "compiler_version": COMPILER_VERSION,
                "conflicts": conflicts,
                "selector_issues": selector_issues,
            },
        )
        atomic_write_json(output_paths["condition_coverage"], coverage)
        if not inventory:
            document_status = "NO_RECORDS"
            module_status = ModuleStatus.NO_DATA
        elif conflicts or selector_issues:
            document_status = "REVIEW_REQUIRED"
            module_status = ModuleStatus.REVIEW_REQUIRED
        elif status_summary["PARTIAL_EVIDENCE"]:
            document_status = "STRUCTURED_WITH_GAPS"
            module_status = ModuleStatus.SUCCESS
        else:
            # NOT_FOUND is an expected field-level result, not a compiler
            # failure and not a reason to suppress a non-formal row.
            document_status = (
                "STRUCTURED_WITH_GAPS"
                if status_summary["NOT_FOUND"]
                else "STRUCTURED_COMPLETE"
            )
            module_status = ModuleStatus.SUCCESS
        compiled_data = {
            "document_id": data["document_id"],
            "compiler_version": COMPILER_VERSION,
            "source_paths": {"condition_observations": str(source_path)},
            "reaction_inventory_sha256": data["reaction_inventory_sha256"],
            "records": compiled_records,
            "optimization_records": optimization_records,
            "conflicts": conflicts,
            "selector_issues": selector_issues,
            "status_summary": dict(sorted(status_summary.items())),
            "document_status": document_status,
            "missing_conditions_block_nonformal_output": False,
            "release_authority": "NONE",
            "outputs": {
                name: str(path.resolve()) for name, path in output_paths.items()
            },
        }
        issues = [
            {
                "code": "CONDITION_SOURCE_CONFLICTS_RETAINED",
                "message": "One or more condition/result fields have unresolved source disagreements.",
                "severity": "WARNING",
                "details": {"conflict_count": len(conflicts)},
            }
            for _ in [0]
            if conflicts
        ]
        if selector_issues:
            issues.append(
                {
                    "code": "CONDITION_SELECTOR_REVIEW_REQUIRED",
                    "message": "One or more observations could not be applied under the explicit selector contract.",
                    "severity": "WARNING",
                    "details": {"selector_issue_count": len(selector_issues)},
                }
            )
        return ModuleExecution(
            status=module_status,
            data=compiled_data,
            provenance=provenance,
            issues=issues,
            metrics=coverage,
        )
