from __future__ import annotations

from chem_workflow.modules.codex_direct_delivery.condition_bundle import (
    merge_condition_bundles,
    normalize_condition_bundle,
)


SOURCE_HASH = "a" * 64


def _field(value: str, source_ref: str, *, override: bool = False) -> dict:
    return {
        "value": value,
        "status": "EXPLICIT",
        "applies_as_override": override,
        "sources": [{
            "source_ref": source_ref,
            "source_image_sha256": SOURCE_HASH,
            "source_excerpt": value,
        }],
    }


def test_layered_condition_merge_preserves_unresolved_source_conflict():
    shared = {
        "condition_details": {
            "fields": {"reactant_2_equiv": _field("1.25", "main caption")}
        }
    }
    si = {
        "condition_details": {
            "fields": {"reactant_2_equiv": _field("1.2", "SI general procedure")}
        }
    }

    merged = merge_condition_bundles(shared, si)
    normalized, warnings = normalize_condition_bundle(merged)

    field = normalized["fields"]["reactant_2_equiv"]
    assert field["value"] == ""
    assert field["status"] == "SOURCE_CONFLICT"
    assert [item["value"] for item in field["observations"]] == ["1.25", "1.2"]
    assert warnings == []


def test_explicit_footnote_override_replaces_shared_value_without_conflict():
    shared = {
        "condition_details": {
            "fields": {"temperature_C": _field("24", "main caption")}
        }
    }
    footnote = {
        "condition_details": {
            "fields": {
                "temperature_C": _field(
                    "35", "scope footnote a", override=True
                )
            }
        }
    }

    merged = merge_condition_bundles(shared, footnote)
    normalized, warnings = normalize_condition_bundle(merged)

    field = normalized["fields"]["temperature_C"]
    assert field["value"] == "35"
    assert field["status"] == "EXPLICIT"
    assert field["sources"][0]["source_ref"] == "scope footnote a"
    assert warnings == []


def test_missing_fields_are_statused_without_failing_bundle_normalization():
    normalized, warnings = normalize_condition_bundle(None)

    assert normalized["overall_status"] == "PARTIAL_EVIDENCE"
    assert normalized["fields"]["catalyst"]["value"] == ""
    assert normalized["fields"]["catalyst"]["status"] == "NOT_FOUND"
    assert warnings[0]["code"] == "CONDITION_DETAILS_NOT_SUPPLIED"
