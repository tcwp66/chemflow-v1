from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import sha256_file, write_jsonl
from chem_workflow.modules.exporter import ExporterModule
from chem_workflow.statuses.common import ModuleStatus

CSV_COLUMNS = [
    "序号",
    "Reactant SMILES",
    "Product SMILES",
    "Solvent SMILES",
    "Additive SMILES",
    "Metal",
    "Ligand SMILES",
    "Catalyst SMILES(RDKit)",
    "Pressure/atm",
    "Temperature/C",
    "S/C",
    "ddG",
    "ee",
    "Scaffold type",
    "Multi-scaffold type",
    "Dihedral Tag",
    "Match Pattern",
    "Match Pattern Back",
    "Match Index",
    "Olefin Type",
    "DOI",
]

CONDITION_COLUMN_MAP = {
    "Pressure/atm": "pressure_atm",
    "Temperature/C": "temperature_c",
    "S/C": "s_c",
    "ddG": "ddg",
    "ee": "ee",
    "Scaffold type": "scaffold_type",
    "Multi-scaffold type": "multi_scaffold_type",
    "Dihedral Tag": "dihedral_tag",
    "Match Pattern": "match_pattern",
    "Match Pattern Back": "match_pattern_back",
    "Match Index": "match_index",
    "Olefin Type": "olefin_type",
}


def _joined_verified_smiles(node_ids: list[str], nodes: dict[str, dict[str, Any]]) -> tuple[str, str, list[str], str | None]:
    selected = [nodes[node_id]["structure"] for node_id in node_ids]
    if selected and all(item["status"] == "VERIFIED" and item["value"] for item in selected):
        return ".".join(item["value"] for item in selected), "VERIFIED", sum((item["provenance_ids"] for item in selected), []), None
    provenance_ids = sum((item["provenance_ids"] for item in selected), [])
    return "", "UNRESOLVED", provenance_ids, "ONE_OR_MORE_GRAPH_NODES_UNRESOLVED"


class MockExporter(ExporterModule):
    def execute(self, context, inputs) -> ModuleExecution:
        graph = inputs["reaction_graph"]["data"]
        output_dir = context.artifact_dir / "exporter"
        output_dir.mkdir(parents=True, exist_ok=True)
        csv_path = output_dir / context.config["export"]["csv_filename"]
        provenance_path = output_dir / context.config["export"]["provenance_filename"]
        encoding = context.config["export"].get("encoding", "utf-8-sig")

        nodes = {item["node_id"]: item for item in graph["nodes"]}
        rows: list[dict[str, Any]] = []
        provenance_rows: list[dict[str, Any]] = []
        for row_number, edge in enumerate(graph["edges"], start=1):
            reactant, reactant_status, reactant_prov, reactant_reason = _joined_verified_smiles(edge["reactant_node_ids"], nodes)
            product, product_status, product_prov, product_reason = _joined_verified_smiles(edge["product_node_ids"], nodes)
            row = {column: "" for column in CSV_COLUMNS}
            row["序号"] = row_number
            row["Reactant SMILES"] = reactant
            row["Product SMILES"] = product
            doi = edge["doi"]
            row["DOI"] = doi["value"] or ""
            for column, condition_key in CONDITION_COLUMN_MAP.items():
                condition = edge["conditions"].get(condition_key)
                if condition and condition["value"] is not None:
                    row[column] = condition["value"]
            rows.append(row)

            field_state = {
                "Reactant SMILES": (reactant_status, reactant_prov, reactant_reason),
                "Product SMILES": (product_status, product_prov, product_reason),
                "DOI": (doi["status"], doi["provenance_ids"], doi.get("reason")),
            }
            for column in CSV_COLUMNS[1:]:
                if column in field_state:
                    status, provenance_ids, reason = field_state[column]
                elif column in CONDITION_COLUMN_MAP:
                    condition = edge["conditions"].get(CONDITION_COLUMN_MAP[column])
                    status = condition["status"] if condition else "NOT_EVALUATED"
                    provenance_ids = condition["provenance_ids"] if condition else []
                    reason = condition.get("reason") if condition else "FIELD_NOT_PRESENT_IN_MOCK_GRAPH"
                else:
                    status, provenance_ids, reason = "NOT_EVALUATED", [], "FIELD_NOT_PRESENT_IN_MOCK_GRAPH"
                provenance_rows.append(
                    {
                        "row_number": row_number,
                        "reaction_id": edge["reaction_id"],
                        "field": column,
                        "value": row[column] if row[column] != "" else None,
                        "status": status,
                        "provenance_ids": provenance_ids,
                        "reason": reason,
                    }
                )

        with csv_path.open("w", encoding=encoding, newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        write_jsonl(provenance_path, provenance_rows)

        delivery_status = "EMPTY" if not rows else "PARTIAL"
        status = ModuleStatus.NO_DATA if not rows else ModuleStatus.REVIEW_REQUIRED
        return ModuleExecution(
            status=status,
            data={
                "files": [
                    {"kind": "CSV", "path": str(csv_path.resolve()), "sha256": sha256_file(csv_path)},
                    {"kind": "PROVENANCE_JSONL", "path": str(provenance_path.resolve()), "sha256": sha256_file(provenance_path)},
                ],
                "row_count": len(rows),
                "delivery_status": delivery_status,
            },
            issues=[
                {
                    "code": "MOCK_PARTIAL_DELIVERY",
                    "message": "CSV is generated from the Reaction Graph; unresolved structures remain blank with explicit provenance states.",
                    "severity": "WARNING" if rows else "INFO",
                    "details": {"row_count": len(rows)},
                }
            ],
            metrics={"row_count": len(rows), "provenance_row_count": len(provenance_rows), "mock": True},
        )
