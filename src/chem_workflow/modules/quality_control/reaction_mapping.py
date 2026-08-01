"""Reaction-level atom mapping, role and functional-group continuity validation."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_value
from chem_workflow.modules.quality_control.provider import JsonCommandQualityProvider
from chem_workflow.schemas.quality_control import (
    REACTION_ATOM_MAPPING_VALIDATION_SCHEMA,
    REACTION_MAPPING_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus


VALIDATOR_VERSION = "reaction-atom-mapping-validator-1.0.0"
_EXCLUDED_ROLES = {"catalyst", "photocatalyst", "ligand", "base", "solvent", "additive"}


@dataclass(frozen=True)
class ReactionAtomMappingSettings:
    reactions_path: Path
    minimum_mapped_atom_ratio: float = 0.45
    mcs_timeout_seconds: int = 15


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected public data object: {path}")
    return data


def _as_smiles_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [item for item in value.split(".") if item]
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, str) and item]
    return []


def _reaction_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("reactions", "records", "reaction_instances"):
        rows = data.get(key)
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


class ReactionAtomMappingValidator(BaseModule):
    stage_id = "reaction_atom_mapping_validator"
    schema_name = REACTION_MAPPING_SCHEMA_NAME
    output_schema = REACTION_ATOM_MAPPING_VALIDATION_SCHEMA
    producer_version = VALIDATOR_VERSION

    def __init__(self, settings: ReactionAtomMappingSettings, *, provider: JsonCommandQualityProvider) -> None:
        self.settings = settings
        self.provider = provider

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable",
            "validator_version": VALIDATOR_VERSION,
            "source_paths": {},
            "rdkit_backend": self.provider.provenance_config(),
            "records": [],
            "status_summary": {"NO_REACTIONS": 1},
            "document_status": "NO_REACTIONS",
            "outputs": {
                "reaction_atom_mapping_validation": "unavailable",
                "review_queue": "unavailable",
            },
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        path = self.settings.reactions_path.resolve()
        if not path.is_file():
            raise FileNotFoundError(f"reactions input does not exist: {path}")
        source = _data(path)
        document_id = source.get("document_id")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError("Reaction mapping input requires document_id.")
        records: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for position, row in enumerate(_reaction_rows(source)):
            reaction_id = str(row.get("reaction_id") or row.get("reaction_instance_id") or f"reaction-{position + 1}")
            structure_ids = [
                str(value)
                for value in (
                    row.get("structure_ids", [])
                    if isinstance(row.get("structure_ids"), list)
                    else [
                        row.get("structure_id"),
                        row.get("reactant_structure_id"),
                        row.get("product_structure_id"),
                    ]
                )
                if isinstance(value, str) and value
            ]
            reactants = _as_smiles_list(row.get("reactant_smiles"))
            products = _as_smiles_list(row.get("product_smiles"))
            if not reactants and isinstance(row.get("reaction_smiles"), str) and ">>" in row["reaction_smiles"]:
                left, right = row["reaction_smiles"].split(">>", 1)
                reactants, products = _as_smiles_list(left), _as_smiles_list(right)
            roles = row.get("reactant_roles")
            roles = [str(value).casefold() for value in roles] if isinstance(roles, list) else ["unknown"] * len(reactants)
            payload = {
                "operation": "reaction_mapping",
                "reactant_smiles": reactants,
                "product_smiles": products,
                "reactant_roles": roles,
                "mcs_timeout_seconds": self.settings.mcs_timeout_seconds,
            }
            result = self.provider.run(payload)
            issue_codes: list[str] = []
            if result.get("status") != "SUCCESS":
                mapping_facts: dict[str, Any] = {}
                mapping_status = "INSUFFICIENT_EVIDENCE"
                role_status = "INSUFFICIENT_EVIDENCE"
                overall = "INSUFFICIENT_EVIDENCE"
                issue_codes.append(str(result.get("error_code") or "REACTION_MAPPING_UNAVAILABLE"))
                issues.append({
                    "code": str(result.get("error_code") or "REACTION_MAPPING_UNAVAILABLE"),
                    "message": str(result.get("error_message") or "Reaction mapping failed."),
                    "severity": "ERROR",
                    "details": {"reaction_id": reaction_id},
                })
            else:
                mapping_facts = {key: value for key, value in result.items() if key not in {"status", "rdkit_version"}}
                raw_mapping = str(result.get("mapping_status") or "MAPPING_FAILED")
                mapping_status = "PASS" if raw_mapping == "MAPPING_CONFIRMED" else "INSUFFICIENT_EVIDENCE" if raw_mapping == "MAPPING_AMBIGUOUS" else "FAIL"
                role_status = str(result.get("role_assignment_status") or "INSUFFICIENT_EVIDENCE")
                ratio = float(result.get("mapped_atom_ratio") or 0.0)
                if raw_mapping == "MAPPING_AMBIGUOUS":
                    issue_codes.append("MCS_MAPPING_AMBIGUOUS")
                if ratio < self.settings.minimum_mapped_atom_ratio:
                    mapping_status = "FAIL"
                    issue_codes.append("SUBJECT_SCAFFOLD_NOT_CONSERVED")
                if any(role in _EXCLUDED_ROLES for role in roles):
                    # The roles are recorded as excluded facts; their SMILES
                    # are never considered the mapped substrate.
                    mapping_facts["excluded_reactant_indices"] = [
                        index for index, role in enumerate(roles) if role in _EXCLUDED_ROLES
                    ]
                unmapped = mapping_facts.get("unmapped_product_atoms", [])
                atom_source_status = "PASS" if not unmapped else "INSUFFICIENT_EVIDENCE"
                mapping_facts["atom_source_status"] = atom_source_status
                if unmapped:
                    issue_codes.append("UNMAPPED_PRODUCT_ATOM_SOURCE_REQUIRES_CO_REACTANT_AUDIT")
                before_groups = mapping_facts.get("reactant_features", {}).get("key_functional_groups", {})
                after_groups = mapping_facts.get("product_features", {}).get("key_functional_groups", {})
                mapping_facts["functional_group_changes"] = {
                    key: int(after_groups.get(key, 0)) - int(before_groups.get(key, 0))
                    for key in sorted(set(before_groups) | set(after_groups))
                } if isinstance(before_groups, dict) and isinstance(after_groups, dict) else {}
                overall = "FAIL" if mapping_status == "FAIL" or role_status == "FAIL" else "INSUFFICIENT_EVIDENCE" if "INSUFFICIENT_EVIDENCE" in {mapping_status, role_status, atom_source_status} else "PASS"
            record = {
                "reaction_id": reaction_id,
                "structure_ids": list(dict.fromkeys(structure_ids)),
                "reactant_smiles": reactants,
                "product_smiles": products,
                "reactant_roles": roles,
                "mapped_atom_ratio": mapping_facts.get("mapped_atom_ratio"),
                "formed_bonds": mapping_facts.get("formed_bonds", []),
                "broken_bonds": mapping_facts.get("broken_bonds", []),
                "bond_order_changes": mapping_facts.get("bond_order_changes", []),
                "added_fragments": mapping_facts.get("added_fragment_element_counts", {}),
                "removed_fragments": mapping_facts.get("removed_fragment_element_counts", {}),
                "unmapped_product_atoms": mapping_facts.get("unmapped_product_atoms", []),
                "created_stereo_centers": mapping_facts.get("created_stereo_centers", []),
                "destroyed_stereo_centers": mapping_facts.get("destroyed_stereo_centers", []),
                "changed_stereo_centers": mapping_facts.get("changed_stereo_centers", []),
                "mapping_status": mapping_status,
                "role_assignment_status": role_status,
                "atom_source_status": mapping_facts.get("atom_source_status", "INSUFFICIENT_EVIDENCE"),
                "mapping_facts": mapping_facts,
                "issue_codes": sorted(set(issue_codes)),
                "overall_status": overall,
                "evidence_refs": [
                    str(value) for value in row.get("evidence_refs", []) if isinstance(value, str)
                ],
            }
            records.append(record)
            provenance.append({
                "evidence_id": f"reaction-atom-mapping:{sha256_value(record)[:16]}",
                "producer": self.stage_id,
                "source_type": "RDKIT_MCS_AND_ROLE_ASSIGNMENT",
                "source_ref": str(path),
                "source_hash": sha256_value(row),
                "page": None,
                "bbox": None,
                "field_paths": [f"data.records[{reaction_id}]"],
                "notes": "Catalysts, photocatalysts, ligands, bases, solvents and additives were excluded by declared role.",
            })
        summary = Counter(row["overall_status"] for row in records)
        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        output_paths = {
            "reaction_atom_mapping_validation": artifact_dir / "reaction_atom_mapping_validation.json",
            "review_queue": artifact_dir / "reaction_atom_mapping_review_queue.json",
        }
        queue = [row for row in records if row["overall_status"] != "PASS"]
        if not records:
            document_status, status = "NO_REACTIONS", ModuleStatus.NO_DATA
        elif any(issue["code"].startswith("RDKIT_") for issue in issues):
            document_status, status = "RDKIT_UNAVAILABLE", ModuleStatus.REVIEW_REQUIRED
        elif queue:
            document_status, status = "REVIEW_REQUIRED", ModuleStatus.REVIEW_REQUIRED
        else:
            document_status, status = "VALIDATION_COMPLETE", ModuleStatus.SUCCESS
        atomic_write_json(output_paths["reaction_atom_mapping_validation"], {
            "document_id": document_id,
            "validator_version": VALIDATOR_VERSION,
            "records": records,
            "status_summary": dict(sorted(summary.items())),
        })
        atomic_write_json(output_paths["review_queue"], {
            "document_id": document_id,
            "validator_version": VALIDATOR_VERSION,
            "records": queue,
        })
        data = {
            "document_id": document_id,
            "validator_version": VALIDATOR_VERSION,
            "source_paths": {"reactions": str(path)},
            "rdkit_backend": self.provider.provenance_config(),
            "records": records,
            "status_summary": dict(sorted(summary.items())),
            "document_status": document_status,
            "outputs": {name: str(output.resolve()) for name, output in output_paths.items()},
        }
        return ModuleExecution(
            status=status,
            data=data,
            provenance=provenance,
            issues=issues,
            metrics={
                "reaction_count": len(records),
                "pass_count": sum(row["overall_status"] == "PASS" for row in records),
                "mapping_ambiguous_count": sum("MCS_MAPPING_AMBIGUOUS" in row["issue_codes"] for row in records),
                "role_unresolved_count": sum(row["role_assignment_status"] != "PASS" for row in records),
            },
        )
