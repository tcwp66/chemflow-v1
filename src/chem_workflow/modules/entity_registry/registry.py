"""Exact-name registry that never turns a familiar label into an uncited SMILES."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from chem_workflow.io import atomic_write_json, sha256_file, sha256_value
from chem_workflow.schemas.entity_registry import DOI_ENTITY_BINDING_SCHEMA, ENTITY_REGISTRY_ENTRY_SCHEMA


REGISTRY_VERSION = "doi-entity-registry-1.1.0"
DOI_RE = re.compile(r"^10\.\d{4,9}/[!-~]+$", re.IGNORECASE)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(path)
    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no}: invalid JSONL") from exc
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_no}: expected object")
        rows.append(value)
    return rows


def _normalise_doi(value: str) -> str:
    doi = re.sub(r"^(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)", "", value.strip(), flags=re.I)
    if not DOI_RE.fullmatch(doi):
        raise ValueError("DOI_FORMAT_INVALID")
    return doi


def _structure_signature(entity: dict[str, Any]) -> str | None:
    """Return the binding signature for an externally referenced structure only."""
    smiles = entity.get("canonical_smiles")
    inchikey = entity.get("inchikey")
    if entity.get("structure_status") != "EXTERNAL_STRUCTURE_REFERENCE" or not isinstance(smiles, str) or not smiles or not isinstance(inchikey, str) or not inchikey:
        return None
    return sha256_value({"entity_id": entity.get("entity_id"), "canonical_smiles": smiles, "inchikey": inchikey})


@dataclass(frozen=True)
class RegistryValidationResult:
    valid: bool
    errors: list[str]
    warnings: list[str]
    entity_count: int
    binding_count: int


class EntityRegistry:
    def __init__(self, entities_path: Path | tuple[Path, ...] | list[Path], bindings_path: Path) -> None:
        paths = (entities_path,) if isinstance(entities_path, Path) else tuple(entities_path)
        if not paths:
            raise ValueError("At least one entity registry path is required")
        self.entities_paths = tuple(path.resolve() for path in paths)
        self.entities_path = self.entities_paths[0]
        self.bindings_path = bindings_path.resolve()
        self.entities = [row for path in self.entities_paths for row in _read_jsonl(path)]
        self.bindings = _read_jsonl(self.bindings_path)

    def validate(self) -> RegistryValidationResult:
        errors: list[str] = []
        warnings: list[str] = []
        entity_validator = Draft202012Validator(ENTITY_REGISTRY_ENTRY_SCHEMA)
        binding_validator = Draft202012Validator(DOI_ENTITY_BINDING_SCHEMA)
        identifiers: set[str] = set()
        aliases: dict[str, set[str]] = {}
        for index, entity in enumerate(self.entities, start=1):
            for error in entity_validator.iter_errors(entity):
                errors.append(f"ENTITY_SCHEMA:{index}:{error.message}")
            identifier = entity.get("entity_id")
            if identifier in identifiers:
                errors.append(f"ENTITY_ID_DUPLICATE:{identifier}")
            if isinstance(identifier, str):
                identifiers.add(identifier)
            smiles, status = entity.get("canonical_smiles"), entity.get("structure_status")
            if status == "NAME_ONLY" and (smiles is not None or entity.get("inchikey") is not None):
                errors.append(f"NAME_ONLY_HAS_STRUCTURE:{identifier}")
            if status == "EXTERNAL_STRUCTURE_REFERENCE" and (not isinstance(smiles, str) or not smiles or not isinstance(entity.get("inchikey"), str)):
                errors.append(f"EXTERNAL_STRUCTURE_INCOMPLETE:{identifier}")
            if status == "NAME_ONLY":
                warnings.append(f"NAME_ONLY_NOT_RELEASE_ELIGIBLE:{identifier}")
            for alias in entity.get("aliases", []):
                if isinstance(alias, str):
                    aliases.setdefault(alias.casefold(), set()).add(str(identifier))
        for alias, matches in aliases.items():
            if len(matches) > 1:
                errors.append(f"ALIAS_AMBIGUOUS:{alias}:{','.join(sorted(matches))}")
        seen_bindings: set[str] = set()
        for index, binding in enumerate(self.bindings, start=1):
            for error in binding_validator.iter_errors(binding):
                errors.append(f"BINDING_SCHEMA:{index}:{error.message}")
            binding_id = binding.get("binding_id")
            if binding_id in seen_bindings:
                errors.append(f"BINDING_ID_DUPLICATE:{binding_id}")
            if isinstance(binding_id, str):
                seen_bindings.add(binding_id)
            entity_id = binding.get("entity_id")
            if entity_id not in identifiers:
                errors.append(f"BINDING_ENTITY_UNKNOWN:{binding_id}")
            if binding.get("binding_status") == "DOI_ENTITY_VERIFIED" and (not binding.get("structure_signature_sha256") or not binding.get("reviewed_by")):
                errors.append(f"VERIFIED_BINDING_REVIEW_OR_SIGNATURE_MISSING:{binding_id}")
            if binding.get("binding_status") == "DOI_ENTITY_VERIFIED" and entity_id in identifiers:
                entity = next((item for item in self.entities if item.get("entity_id") == entity_id), None)
                expected_signature = _structure_signature(entity) if isinstance(entity, dict) else None
                if expected_signature is None or binding.get("structure_signature_sha256") != expected_signature:
                    errors.append(f"VERIFIED_BINDING_SIGNATURE_MISMATCH:{binding_id}")
        return RegistryValidationResult(not errors, sorted(set(errors)), sorted(set(warnings)), len(self.entities), len(self.bindings))

    def resolve(self, name: str, doi: str, *, entity_type: str | None = None) -> dict[str, Any]:
        canonical_doi = _normalise_doi(doi)
        matches = [item for item in self.entities if name.casefold() in {str(alias).casefold() for alias in item.get("aliases", [])} and (entity_type is None or item.get("entity_type") == entity_type)]
        if len(matches) != 1:
            return {"status": "ENTITY_NAME_UNRESOLVED" if not matches else "ENTITY_NAME_AMBIGUOUS", "entity_id": None, "canonical_smiles": None, "binding_id": None}
        entity = matches[0]
        bindings = [item for item in self.bindings if item.get("entity_id") == entity["entity_id"] and item.get("doi", "").casefold() == canonical_doi.casefold() and item.get("binding_status") == "DOI_ENTITY_VERIFIED"]
        if len(bindings) != 1:
            return {"status": "DOI_ENTITY_BINDING_NOT_FOUND" if not bindings else "DOI_ENTITY_BINDING_AMBIGUOUS", "entity_id": entity["entity_id"], "canonical_smiles": None, "binding_id": None}
        if entity.get("structure_status") != "EXTERNAL_STRUCTURE_REFERENCE" or not isinstance(entity.get("canonical_smiles"), str):
            return {"status": "ENTITY_STRUCTURE_NOT_RELEASED", "entity_id": entity["entity_id"], "canonical_smiles": None, "binding_id": bindings[0]["binding_id"]}
        return {
            "status": "DOI_ENTITY_VERIFIED",
            "entity_id": entity["entity_id"],
            "entity_type": entity["entity_type"],
            "canonical_smiles": entity["canonical_smiles"],
            "inchikey": entity["inchikey"],
            "binding_id": bindings[0]["binding_id"],
            "binding_observed_name": bindings[0].get("observed_name"),
            "structure_signature_sha256": _structure_signature(entity),
            "entity_evidence_refs": list(entity["evidence_refs"]),
            "binding_evidence_refs": list(bindings[0]["evidence_refs"]),
            "evidence_refs": [*entity["evidence_refs"], *bindings[0]["evidence_refs"]],
        }

    def write_validation_report(self, output_path: Path) -> dict[str, Any]:
        result = self.validate()
        report = {"registry_version": REGISTRY_VERSION, "entities_paths": [str(path) for path in self.entities_paths], "bindings_path": str(self.bindings_path), "entities_sha256": {str(path): sha256_file(path) for path in self.entities_paths}, "bindings_sha256": sha256_file(self.bindings_path), "valid": result.valid, "entity_count": result.entity_count, "binding_count": result.binding_count, "errors": result.errors, "warnings": result.warnings}
        atomic_write_json(output_path, report)
        return report
