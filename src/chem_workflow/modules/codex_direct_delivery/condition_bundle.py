"""Field-level reaction-condition handling for non-formal direct delivery.

The source paper may report different subsets of a condition in a Scheme
caption, table footnote, general procedure, and compound-specific procedure.
This module merges those source-bound layers without requiring every field and
without selecting one side of a source conflict.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any


CONDITION_BUNDLE_VERSION = "condition-details-1.0.0"
CONDITION_VALUE_FIELDS = (
    "reactant_1_amount_mmol",
    "reactant_1_equiv",
    "reactant_2_amount_mmol",
    "reactant_2_equiv",
    "reactant_stoichiometry",
    "reagents_and_equivalents",
    "catalyst",
    "catalyst_loading_mol_percent",
    "catalyst_smiles",
    "cocatalyst",
    "ligand",
    "ligand_loading_mol_percent",
    "base",
    "additives",
    "solvent",
    "solvent_ratio",
    "solvent_volume_mL",
    "concentration_M",
    "temperature_C",
    "time_h",
    "atmosphere",
    "pressure",
    "vessel",
    "irradiation",
    "current_or_potential",
    "workup_purification",
    "conditions_raw_source",
)
CONDITION_CSV_HEADERS = (
    *CONDITION_VALUE_FIELDS,
    "condition_field_statuses",
    "condition_status",
    "condition_conflicts",
    "condition_source_refs",
)
CONDITION_FIELD_STATUSES = {
    "EXPLICIT",
    "CALCULATED",
    "INHERITED",
    "NOT_FOUND",
    "NOT_APPLICABLE",
    "SOURCE_CONFLICT",
    "PARTIAL_EVIDENCE",
}


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value.casefold())
    )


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


def _source_rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    output: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        source_ref = _string_value(item.get("source_ref")).strip()
        if not source_ref:
            continue
        normalized = {
            "source_ref": source_ref,
            "source_excerpt": _string_value(item.get("source_excerpt")),
            "source_image_sha256": _string_value(item.get("source_image_sha256")),
            "source_pdf_sha256": _string_value(item.get("source_pdf_sha256")),
            "page": item.get("page"),
            "bbox": item.get("bbox"),
        }
        signature = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if signature not in seen:
            seen.add(signature)
            output.append(normalized)
    return output


def merge_condition_bundles(*layers: Any) -> dict[str, Any] | None:
    """Merge default, Figure/template, and record condition layers.

    Later layers replace only the fields they explicitly provide. Raw source
    text is accumulated so a card-level override cannot erase the shared
    Scheme caption or general procedure.
    """

    fields: dict[str, Any] = {}
    raw_source_texts: list[Any] = []
    supplied = False
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        bundle = layer.get("condition_details")
        if not isinstance(bundle, dict):
            continue
        supplied = True
        layer_fields = bundle.get("fields")
        if isinstance(layer_fields, dict):
            for name, value in layer_fields.items():
                field_name = str(name)
                existing = fields.get(field_name)
                if (
                    isinstance(existing, dict)
                    and isinstance(value, dict)
                    and not bool(value.get("applies_as_override"))
                    and _string_value(existing.get("value")).strip()
                    and _string_value(value.get("value")).strip()
                    and _string_value(existing.get("value")).strip()
                    != _string_value(value.get("value")).strip()
                ):
                    observations: list[dict[str, Any]] = []
                    for item in (existing, value):
                        if item.get("status") == "SOURCE_CONFLICT" and isinstance(
                            item.get("observations"), list
                        ):
                            observations.extend(item["observations"])
                        else:
                            observations.append({
                                "value": item.get("value"),
                                "sources": item.get("sources", []),
                                "note": item.get("note", ""),
                            })
                    fields[field_name] = {
                        "value": "",
                        "status": "SOURCE_CONFLICT",
                        "sources": [
                            *(
                                existing.get("sources", [])
                                if isinstance(existing.get("sources"), list)
                                else []
                            ),
                            *(
                                value.get("sources", [])
                                if isinstance(value.get("sources"), list)
                                else []
                            ),
                        ],
                        "observations": observations,
                        "note": "Conflicting values were retained during layered condition merge.",
                    }
                else:
                    fields[field_name] = value
        layer_raw = bundle.get("raw_source_texts")
        if isinstance(layer_raw, list):
            raw_source_texts.extend(layer_raw)
    if not supplied:
        return None
    return {
        "bundle_version": CONDITION_BUNDLE_VERSION,
        "fields": fields,
        "raw_source_texts": raw_source_texts,
    }


def normalize_condition_bundle(
    value: Any,
    *,
    legacy_conditions: Any = None,
    legacy_sources: Any = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Return a complete field-status matrix and non-blocking warnings."""

    warnings: list[dict[str, str]] = []
    raw_fields = value.get("fields") if isinstance(value, dict) else {}
    if not isinstance(raw_fields, dict):
        raw_fields = {}
        warnings.append({
            "code": "CONDITION_DETAILS_FIELDS_INVALID",
            "message": "condition_details.fields was not an object; source-visible values were retained where possible",
        })
    unknown = sorted(set(raw_fields) - set(CONDITION_VALUE_FIELDS))
    for name in unknown:
        warnings.append({
            "code": "UNKNOWN_CONDITION_FIELD",
            "message": f"condition_details.fields.{name} is not part of the versioned condition field contract",
        })

    legacy_source_rows = _source_rows(legacy_sources)
    fields: dict[str, dict[str, Any]] = {}
    for name in CONDITION_VALUE_FIELDS:
        raw = raw_fields.get(name)
        if raw is None and name == "conditions_raw_source" and _string_value(legacy_conditions).strip():
            raw = {
                "value": _string_value(legacy_conditions).strip(),
                "status": "EXPLICIT" if legacy_source_rows else "PARTIAL_EVIDENCE",
                "sources": legacy_source_rows,
                "note": "Migrated from the legacy combined conditions field.",
            }
        if raw is None:
            fields[name] = {
                "value": "",
                "status": "NOT_FOUND",
                "sources": [],
                "observations": [],
                "note": "",
            }
            continue
        if not isinstance(raw, dict):
            raw = {"value": raw, "status": "PARTIAL_EVIDENCE", "sources": []}
            warnings.append({
                "code": "CONDITION_FIELD_SCALAR_NORMALIZED",
                "message": f"{name} was supplied as a scalar and retained as PARTIAL_EVIDENCE",
            })
        status = _string_value(raw.get("status")).strip().upper() or "PARTIAL_EVIDENCE"
        if status not in CONDITION_FIELD_STATUSES:
            warnings.append({
                "code": "CONDITION_FIELD_STATUS_INVALID",
                "message": f"{name} had unsupported status {status!r}; retained as PARTIAL_EVIDENCE",
            })
            status = "PARTIAL_EVIDENCE"
        sources = _source_rows(raw.get("sources"))
        observations: list[dict[str, Any]] = []
        if isinstance(raw.get("observations"), list):
            for observation in raw["observations"]:
                if not isinstance(observation, dict):
                    continue
                observations.append({
                    "value": _string_value(observation.get("value")),
                    "sources": _source_rows(observation.get("sources")),
                    "note": _string_value(observation.get("note")),
                })
        field_value = _string_value(raw.get("value"))
        if status in {"EXPLICIT", "CALCULATED", "INHERITED"} and not sources:
            warnings.append({
                "code": "CONDITION_FIELD_PROVENANCE_MISSING",
                "message": f"{name} has a populated/evidenced status but no source reference",
            })
            status = "PARTIAL_EVIDENCE"
        if status in {"EXPLICIT", "CALCULATED", "INHERITED"} and sources and not any(
            _is_sha256(source.get("source_image_sha256"))
            or _is_sha256(source.get("source_pdf_sha256"))
            for source in sources
        ):
            warnings.append({
                "code": "CONDITION_FIELD_SOURCE_HASH_MISSING",
                "message": f"{name} has source references but no valid source image/PDF SHA-256",
            })
            status = "PARTIAL_EVIDENCE"
        if status == "SOURCE_CONFLICT" and len({
            observation["value"] for observation in observations if observation["value"]
        }) < 2:
            warnings.append({
                "code": "CONDITION_CONFLICT_OBSERVATIONS_INCOMPLETE",
                "message": f"{name} is SOURCE_CONFLICT but does not preserve two distinct observations",
            })
            status = "PARTIAL_EVIDENCE"
        if status == "SOURCE_CONFLICT" and any(
            not observation["sources"]
            or not any(
                _is_sha256(source.get("source_image_sha256"))
                or _is_sha256(source.get("source_pdf_sha256"))
                for source in observation["sources"]
            )
            for observation in observations
        ):
            warnings.append({
                "code": "CONDITION_CONFLICT_PROVENANCE_MISSING",
                "message": f"{name} has a conflict observation without hash-bound provenance",
            })
            status = "PARTIAL_EVIDENCE"
        fields[name] = {
            "value": field_value,
            "status": status,
            "sources": sources,
            "observations": observations,
            "note": _string_value(raw.get("note")),
            "observation_ids": [
                str(item)
                for item in raw.get("observation_ids", [])
                if isinstance(item, str) and item
            ] if isinstance(raw.get("observation_ids"), list) else [],
            "override_history": [
                item
                for item in raw.get("override_history", [])
                if isinstance(item, dict)
            ] if isinstance(raw.get("override_history"), list) else [],
        }

    raw_source_texts: list[dict[str, Any]] = []
    raw_items = value.get("raw_source_texts") if isinstance(value, dict) else None
    if isinstance(raw_items, list):
        for item in raw_items:
            if isinstance(item, dict):
                text = _string_value(item.get("text")).strip()
                if text:
                    raw_source_texts.append({
                        "text": text,
                        "sources": _source_rows(item.get("sources")),
                    })
            else:
                text = _string_value(item).strip()
                if text:
                    raw_source_texts.append({"text": text, "sources": []})

    statuses = [field["status"] for field in fields.values()]
    overall_status = (
        "SOURCE_CONFLICT"
        if "SOURCE_CONFLICT" in statuses
        else "PARTIAL_EVIDENCE"
        if any(status in {"NOT_FOUND", "PARTIAL_EVIDENCE"} for status in statuses)
        else "COMPLETE"
    )
    if value is None and not _string_value(legacy_conditions).strip():
        warnings.append({
            "code": "CONDITION_DETAILS_NOT_SUPPLIED",
            "message": "No condition_details bundle or legacy conditions text was supplied; all condition fields were marked NOT_FOUND",
        })
    return {
        "bundle_version": CONDITION_BUNDLE_VERSION,
        "overall_status": overall_status,
        "fields": fields,
        "raw_source_texts": raw_source_texts,
    }, warnings


def condition_csv_values(bundle: Any) -> list[str]:
    normalized = bundle if isinstance(bundle, dict) else {}
    fields = normalized.get("fields") if isinstance(normalized.get("fields"), dict) else {}
    values = [_string_value(fields.get(name, {}).get("value")) for name in CONDITION_VALUE_FIELDS]
    statuses = {
        name: _string_value(fields.get(name, {}).get("status") or "NOT_FOUND")
        for name in CONDITION_VALUE_FIELDS
    }
    conflict_messages: list[str] = []
    source_refs: list[str] = []
    for name in CONDITION_VALUE_FIELDS:
        field = fields.get(name)
        if not isinstance(field, dict):
            continue
        for source in field.get("sources", []):
            if isinstance(source, dict) and source.get("source_ref"):
                source_refs.append(str(source["source_ref"]))
        if field.get("status") != "SOURCE_CONFLICT":
            continue
        observations = []
        for observation in field.get("observations", []):
            if not isinstance(observation, dict):
                continue
            refs = [
                str(source.get("source_ref"))
                for source in observation.get("sources", [])
                if isinstance(source, dict) and source.get("source_ref")
            ]
            observations.append(
                f"{_string_value(observation.get('value'))}"
                + (f" [{'; '.join(refs)}]" if refs else "")
            )
            source_refs.extend(refs)
        conflict_messages.append(f"{name}: {' <> '.join(observations)}")
    return [
        *values,
        json.dumps(statuses, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        _string_value(normalized.get("overall_status") or "PARTIAL_EVIDENCE"),
        " | ".join(conflict_messages),
        "; ".join(dict.fromkeys(source_refs)),
    ]


def condition_field_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    statuses: Counter[str] = Counter()
    populated = 0
    conflicts = 0
    records_with_any_value = 0
    records_with_conflict = 0
    for record in records:
        bundle = record.get("condition_details")
        fields = bundle.get("fields") if isinstance(bundle, dict) else {}
        any_value = False
        any_conflict = False
        if isinstance(fields, dict):
            for field in fields.values():
                if not isinstance(field, dict):
                    continue
                status = _string_value(field.get("status") or "NOT_FOUND")
                statuses[status] += 1
                if _string_value(field.get("value")):
                    populated += 1
                    any_value = True
                if status == "SOURCE_CONFLICT":
                    conflicts += 1
                    any_conflict = True
        records_with_any_value += int(any_value)
        records_with_conflict += int(any_conflict)
    return {
        "bundle_version": CONDITION_BUNDLE_VERSION,
        "field_count_per_record": len(CONDITION_VALUE_FIELDS),
        "record_count": len(records),
        "records_with_any_condition_value": records_with_any_value,
        "records_with_source_conflict": records_with_conflict,
        "populated_field_count": populated,
        "source_conflict_field_count": conflicts,
        "field_status_counts": dict(sorted(statuses.items())),
        "missing_fields_block_nonformal_row_output": False,
    }
