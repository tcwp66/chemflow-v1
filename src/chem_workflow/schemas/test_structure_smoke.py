"""Schemas for non-production component smoke artifacts."""
from __future__ import annotations
from typing import Any
from jsonschema import Draft202012Validator

TEST_STRUCTURE_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "title": "test_structure_input", "type": "object",
    "required": ["schema_name", "schema_version", "test_only", "source_type", "crop_path", "crop_sha256", "context_crop_path", "figure_image_path", "compound_label", "reaction_role", "fixture_id", "fixture_manifest_sha256", "created_by"],
    "properties": {"schema_name": {"const": "test_structure_input"}, "schema_version": {"const": "1.0.0"}, "test_only": {"const": True}, "source_type": {"const": "GOLDEN_FIXTURE_EVIDENCE"}, "crop_path": {"type": "string", "minLength": 1}, "crop_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}, "context_crop_path": {"type": "string", "minLength": 1}, "figure_image_path": {"type": "string", "minLength": 1}, "compound_label": {"type": "string", "minLength": 1}, "reaction_role": {"enum": ["reactant", "product", "unknown"]}, "fixture_id": {"type": "string", "minLength": 1}, "fixture_manifest_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}, "created_by": {"const": "smoke_harness"}}, "additionalProperties": False,
}

TEST_ONLY_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "title": "test_structure_smoke_output", "type": "object",
    "required": ["test_only", "release_to_graph", "release_to_csv", "fixture_id"],
    "properties": {"test_only": {"const": True}, "release_to_graph": {"const": False}, "release_to_csv": {"const": False}, "fixture_id": {"type": "string", "minLength": 1}},
}


def validate_test_structure_input(value: dict[str, Any]) -> None:
    Draft202012Validator(TEST_STRUCTURE_INPUT_SCHEMA).validate(value)


def validate_test_only_output(value: dict[str, Any]) -> None:
    Draft202012Validator(TEST_ONLY_OUTPUT_SCHEMA).validate(value)
