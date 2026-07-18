"""Condition and result projection with explicit inherited-condition evidence."""

from __future__ import annotations

from typing import Any


def _unique(values: list[object]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if isinstance(item, str) and item))


def _field(event: dict[str, Any] | None, field_name: str) -> dict[str, Any]:
    if event is None:
        return {"value": None, "source_type": "NOT_FOUND", "source_event_id": None, "evidence_refs": [], "confidence": None}
    conditions = event.get("conditions", {}) if isinstance(event.get("conditions"), dict) else {}
    value = conditions.get(field_name)
    field_confidence = event.get("field_confidences", {}).get(field_name, {}) if isinstance(event.get("field_confidences"), dict) else {}
    inherited_from = conditions.get("inherited_from")
    inherited = isinstance(inherited_from, str) and field_confidence.get("status") == "INHERITED_STANDARD_CONDITION"
    return {
        "value": value,
        "source_type": "INHERITED" if inherited else "EXPLICIT" if value is not None else "NOT_FOUND",
        "source_event_id": inherited_from if inherited else str(event.get("event_id")) if value is not None else None,
        "evidence_refs": _unique(list(field_confidence.get("evidence_refs", [])) + list(event.get("evidence_refs", []))) if value is not None else [],
        "confidence": field_confidence.get("confidence") if isinstance(field_confidence.get("confidence"), (int, float)) else None,
    }


def build_condition_bundle(event: dict[str, Any] | None, topology: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Project text-only values; raw image-condition text stays non-normalized."""
    conditions = {
        "temperature_c": _field(event, "temperature_c"),
        "pressure_atm": _field(event, "pressure_atm"),
        "time_h": _field(event, "time_h"),
        "substrate_catalyst_ratio": _field(event, "substrate_catalyst_ratio"),
        "solvent_node_ids": [], "additive_node_ids": [], "catalyst_node_ids": [], "ligand_node_ids": [], "reagent_node_ids": [],
        "other_conditions": [], "conflicts": [],
    }
    results = {"yield_percent": _field(event, "yield_percent"), "ee_percent": _field(event, "ee_percent"), "dr": _field(event, "dr"), "ddg": _field(event, "ddg")}
    evidence = _unique([reference for value in [*conditions.values(), *results.values()] if isinstance(value, dict) for reference in value.get("evidence_refs", [])])
    if topology is not None:
        for condition in topology.get("condition_regions", []):
            if not isinstance(condition, dict):
                continue
            conditions["other_conditions"].append({"condition_region_id": condition.get("condition_region_id"), "text": condition.get("text"), "evidence_refs": _unique(list(condition.get("evidence_refs", []))), "status": condition.get("status")})
            evidence.extend(condition.get("evidence_refs", []))
    inherited = event.get("inherited_conditions") if isinstance(event, dict) and isinstance(event.get("inherited_conditions"), dict) else {}
    if inherited:
        for name, inherited_value in inherited.items():
            current = conditions.get(name)
            if isinstance(current, dict) and current.get("value") is not None and inherited_value is not None and current["value"] != inherited_value:
                conditions["conflicts"].append({"field": name, "explicit_value": current["value"], "inherited_value": inherited_value, "resolution": "EXPLICIT_PRECEDENCE_RECORDED"})
    return conditions, results, _unique(evidence)


class ConditionInheritanceResolver:
    """Project only declared standard-condition inheritance with provenance."""

    def resolve(self, event: dict[str, Any] | None, topology: dict[str, Any] | None) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        return build_condition_bundle(event, topology)
