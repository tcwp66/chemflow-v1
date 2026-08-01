"""Frozen formal AHO reaction-results CSV contract.

The delivery header is declared in ``config/output_schema.yaml`` so that the
workflow, its validator, and the user-facing export have one auditable source
of truth.  This module fails closed if that declaration is malformed rather
than silently changing column order during an export.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from chem_workflow.io import sha256_file


_CONTRACT_PATH = Path(__file__).resolve().parents[4] / "config" / "output_schema.yaml"
EXPECTED_CSV_HEADERS = (
    "Reactant SMILES", "Product SMILES", "Solvent SMILES", "Additive SMILES", "Metal",
    "Ligand SMILES", "Catalyst SMILES(RDKit)", "Pressure/atm", "Temperature/C", "S/C",
    "ddG", "ee", "Scaffold type", "Multi-scaffold type", "Dihedral Tag", "Match Pattern",
    "Match Pattern Back", "Match Index", "Olefin Type", "DOI",
)


def load_aho_output_contract() -> dict[str, Any]:
    with _CONTRACT_PATH.open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle)
    if not isinstance(value, dict):
        raise ValueError("AHO output contract must be a YAML object")
    columns = value.get("columns")
    if (
        value.get("schema_name") != "chem_workflow.aho_reaction_results_csv"
        or not isinstance(value.get("schema_version"), str)
        or not isinstance(value.get("contract_id"), str)
        or not isinstance(columns, list)
        or not columns
        or not all(isinstance(column, str) and column.strip() for column in columns)
        or len(columns) != len(set(columns))
        or tuple(columns) != EXPECTED_CSV_HEADERS
    ):
        raise ValueError("AHO output contract is malformed or does not match the frozen 20-column header")
    rules = value.get("rules")
    if not isinstance(rules, dict) or rules.get("implicit_index_column_allowed") is not False:
        raise ValueError("AHO output contract must forbid an implicit index column")
    return value


AHO_OUTPUT_CONTRACT = load_aho_output_contract()
CSV_HEADERS = tuple(AHO_OUTPUT_CONTRACT["columns"])
OUTPUT_CONTRACT_PATH = _CONTRACT_PATH
OUTPUT_CONTRACT_SHA256 = sha256_file(_CONTRACT_PATH)
