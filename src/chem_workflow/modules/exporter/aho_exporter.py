"""Deterministic, evidence-preserving export of released Reaction Graph records.

This module deliberately does *not* perform chemistry.  It serializes only the
already released graph facts, turns an explicitly percent-valued ee into the
reference dataset's fraction convention, and blocks records whose required
export facts are unavailable or malformed.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import os
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value, write_jsonl
from chem_workflow.modules.exporter.contract import AhoCsvExportModule
from chem_workflow.modules.exporter.output_contract import (
    AHO_OUTPUT_CONTRACT,
    CSV_HEADERS,
    OUTPUT_CONTRACT_PATH,
    OUTPUT_CONTRACT_SHA256,
)
from chem_workflow.statuses.common import ModuleStatus


AHO_EXPORTER_VERSION = "aho-csv-exporter-2.1.0"
DELIVERY_MANIFEST_VERSION = "aho-formal-delivery-manifest-1.0.0"
DELIVERY_ROW_VERSION = "aho-delivery-row-1.0.0"
PROVENANCE_HEADERS = [
    "row_index", "reaction_id", "output_column", "output_value", "source_file", "page", "block_id",
    "figure_id", "segment_id", "structure_id", "evidence_text", "evidence_image_path",
    "extraction_method", "inherited", "confidence", "validation_status", "visual_review_status",
    "decision_reason", "missing_reason", "evidence_checked", "blocking_status",
]
SCAFFOLD_TYPES = {"P,N type", "binol type", "double P type", "ferrocene type", "single P type", "others"}
OLEFIN_TYPES = {"di-sub", "tri-sub", "tetra-sub", "others"}
DOI_RE = re.compile(r"^10\.\d{4,9}/[!-~]+$", re.IGNORECASE)
NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
MATCH_INDEX_RE = re.compile(r"^\[\d+(?:,\d+)*\](?:,\[\d+(?:,\d+)*\])*$")
DIHEDRAL_RE = re.compile(r"^-?1(?:,-?1)*$")
_FORMAL_STEREO_STATUSES = {
    "STEREO_NOT_APPLICABLE", "STEREO_TEXT_CONFIRMED", "STEREO_IMAGE_CONFIRMED",
    "STEREO_TEXT_IMAGE_CONFIRMED", "STEREO_XRAY_CONFIRMED", "STEREO_CONFIRMED",
}


@dataclass(frozen=True)
class AhoExportSettings:
    reaction_graph_path: Path
    graph_build_report_path: Path
    graph_review_queue_path: Path
    reference_csv_path: Path | None = None
    export_optimization: bool = False
    export_control_experiment: bool = False
    allow_reagent_as_additive: bool = False
    resume: bool = True
    force: bool = False


def _data(path: Path) -> dict[str, Any]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    data = value.get("data", value)
    if not isinstance(data, dict):
        raise ValueError(f"Expected public data object: {path}")
    return data


def _strings(values: Iterable[object]) -> list[str]:
    return list(dict.fromkeys(str(value) for value in values if isinstance(value, str) and value.strip()))


def _natural_key(value: object) -> tuple[object, ...]:
    """Sort labels as 2a, 2b, ..., 2z, 2aa rather than lexicographically."""
    text = str(value or "")
    pieces: list[object] = []
    for part in re.findall(r"\d+|[A-Za-z]+|[^A-Za-z\d]+", text):
        if part.isdigit():
            pieces.append((0, int(part)))
        elif part.isalpha():
            number = 0
            for char in part.casefold():
                number = number * 26 + ord(char) - 96
            pieces.append((1, number, part.casefold()))
        else:
            pieces.append((2, part.casefold()))
    return tuple(pieces)


def _format_number(value: object, *, maximum_decimals: int | None = None) -> str:
    if isinstance(value, bool) or value is None or isinstance(value, str) and not value.strip():
        raise ValueError("value is not a numeric scalar")
    try:
        decimal = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid numeric value: {value!r}") from exc
    if not decimal.is_finite():
        raise ValueError(f"non-finite numeric value: {value!r}")
    if maximum_decimals is not None:
        decimal = decimal.quantize(Decimal(1).scaleb(-maximum_decimals), rounding=ROUND_HALF_UP)
    text = format(decimal, "f").rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _unpack_value(value: object, evidence: list[str]) -> tuple[object, list[str], bool, str, float | None, str | None]:
    """Accept upstream FieldValue-like records without inventing evidence."""
    if isinstance(value, dict) and "value" in value:
        refs = _strings([*evidence, *value.get("evidence_refs", []), *value.get("provenance_ids", [])])
        return value.get("value"), refs, value.get("source_type") == "INHERITED", str(value.get("source_type") or "REACTION_GRAPH_FIELD"), value.get("confidence") if isinstance(value.get("confidence"), (int, float)) else None, value.get("evidence_text") if isinstance(value.get("evidence_text"), str) else None
    return value, evidence, False, "REACTION_GRAPH_FIELD", None, None


def _metadata(reaction: dict[str, Any], *keys: str) -> object:
    metadata = reaction.get("aho_fields") if isinstance(reaction.get("aho_fields"), dict) else {}
    for key in keys:
        if key in metadata:
            return metadata[key]
        if key in reaction:
            return reaction[key]
    return None


def _normalise_doi(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("DOI is missing")
    doi = value.strip()
    doi = re.sub(r"^(?:doi\s*:\s*|https?://(?:dx\.)?doi\.org/)", "", doi, flags=re.IGNORECASE).strip()
    if "\ufffd" in doi or not DOI_RE.fullmatch(doi):
        raise ValueError("DOI does not pass the printable DOI format check")
    return doi


def _normalise_multi_scaffold(value: object) -> str:
    if value is None or value == "":
        return ""
    parsed = value
    if isinstance(value, str):
        try:
            parsed = ast.literal_eval(value)
        except (SyntaxError, ValueError) as exc:
            raise ValueError("Multi-scaffold type must be an explicit list") from exc
    if not isinstance(parsed, (list, tuple)) or not all(isinstance(item, str) and item in SCAFFOLD_TYPES for item in parsed):
        raise ValueError("Multi-scaffold type contains an unsupported value")
    return "[" + ", ".join(repr(item) for item in parsed) + "]"


def _normalise_match_index(value: object) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, (list, tuple)):
        groups = value if value and isinstance(value[0], (list, tuple)) else [value]
        if not all(all(isinstance(item, int) and item >= 0 for item in group) for group in groups):
            raise ValueError("Match Index must be non-negative integer groups")
        return ",".join("[" + ",".join(str(item) for item in group) + "]" for group in groups)
    text = str(value).replace(" ", "")
    if not MATCH_INDEX_RE.fullmatch(text):
        raise ValueError("Match Index has an unsupported format")
    return text


def _write_csv(path: Path, headers: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
        writer.writerow(headers)
        writer.writerows(rows)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


class AhoCsvExporter(AhoCsvExportModule):
    """Map an evidence-gated graph into the AHO reference CSV contract."""

    def __init__(self, settings: AhoExportSettings) -> None:
        self.settings = settings

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "reaction_graph": self.settings.reaction_graph_path.resolve(),
            "graph_build_report": self.settings.graph_build_report_path.resolve(),
            "graph_review_queue": self.settings.graph_review_queue_path.resolve(),
        }
        if self.settings.reference_csv_path is not None:
            paths["reference_csv"] = self.settings.reference_csv_path.resolve()
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} does not exist: {path}")
        reference_header: list[str] | None = None
        if "reference_csv" in paths:
            with paths["reference_csv"].open("r", encoding="utf-8", newline="") as handle:
                reference_header = next(csv.reader(handle), None)
            if reference_header != list(CSV_HEADERS):
                raise ValueError("Reference CSV header does not match the frozen AHO output contract")

        context.prepare()
        destination = context.artifact_dir / self.stage_id
        fingerprint = sha256_value({
            "inputs": {name: sha256_file(path) for name, path in paths.items()},
            "output_contract": {"path": str(OUTPUT_CONTRACT_PATH), "sha256": OUTPUT_CONTRACT_SHA256},
            "settings": {
                "export_optimization": self.settings.export_optimization,
                "export_control_experiment": self.settings.export_control_experiment,
                "allow_reagent_as_additive": self.settings.allow_reagent_as_additive,
            },
            "version": AHO_EXPORTER_VERSION,
        })
        checkpoint = destination / "export_checkpoint.json"
        if self.settings.resume and not self.settings.force and checkpoint.is_file():
            cached = load_json(checkpoint)
            if (
                isinstance(cached, dict)
                and cached.get("fingerprint") == fingerprint
                and isinstance(cached.get("data"), dict)
                and self._delivery_outputs_exist(cached["data"])
            ):
                return ModuleExecution(status=ModuleStatus.SUCCESS if cached["data"].get("report", {}).get("validation_pass") else ModuleStatus.REVIEW_REQUIRED, data=cached["data"], metrics={"checkpoint_hit": True})

        graph = _data(paths["reaction_graph"])
        report_input = _data(paths["graph_build_report"])
        queue_input = _data(paths["graph_review_queue"])
        nodes = {str(item.get("node_id")): item for item in graph.get("compound_nodes", []) if isinstance(item, dict) and isinstance(item.get("node_id"), str)}
        graph_reactions = [item for item in graph.get("reaction_nodes", []) if isinstance(item, dict)]
        ready_graph_ids = {str(item.get("reaction_id")) for item in graph_reactions if item.get("export_status") == "READY_FOR_EXPORT" and isinstance(item.get("reaction_id"), str)}
        blocked: list[dict[str, Any]] = []
        candidates: list[dict[str, Any]] = []
        for reaction in graph_reactions:
            reaction_id = str(reaction.get("reaction_id") or "unidentified")
            if reaction.get("export_status") != "READY_FOR_EXPORT":
                blocked.append({"reaction_id": reaction_id, "status": "BLOCKED_FROM_GRAPH", "reasons": _strings(reaction.get("blocking_statuses", [])) or ["GRAPH_NOT_READY_FOR_EXPORT"], "source": "reaction_graph"})
                continue
            scope = str(reaction.get("reaction_scope") or "UNKNOWN")
            if scope in {"MECHANISTIC", "CATALYTIC_CYCLE"} or scope == "OPTIMIZATION" and not self.settings.export_optimization or scope == "CONTROL_EXPERIMENT" and not self.settings.export_control_experiment:
                blocked.append({"reaction_id": reaction_id, "status": "EXPORT_SCOPE_EXCLUDED", "reasons": [f"SCOPE_{scope}_EXCLUDED"], "source": "export_policy"})
                continue
            try:
                candidates.extend(self._rows_for_reaction(reaction, nodes, graph))
            except ValueError as exc:
                blocked.append({"reaction_id": reaction_id, "status": "BLOCKED_FROM_EXPORT", "reasons": [str(exc)], "source": "aho_csv_exporter"})

        # Existing graph-review objects stay external to the formal dataset.
        queue_rows = queue_input.get("queue", queue_input.get("review_queue", []))
        if isinstance(queue_rows, list):
            for item in queue_rows:
                if isinstance(item, dict):
                    blocked.append({"reaction_id": item.get("object_id"), "status": "GRAPH_REVIEW_QUEUE", "reasons": _strings(item.get("statuses", [])) or ["REVIEW_REQUIRED"], "source": "graph_review_queue"})

        candidates.sort(key=self._sort_key)
        final_rows: list[dict[str, Any]] = []
        seen: set[tuple[object, ...]] = set()
        for item in candidates:
            key = self._dedupe_key(item)
            if key in seen:
                blocked.append({"reaction_id": item["reaction_id"], "status": "DUPLICATE_ROW_REMOVED", "reasons": ["SAME_EXPERIMENTAL_IDENTITY"], "source": "aho_csv_exporter"})
                continue
            seen.add(key)
            final_rows.append(item)
        for index, item in enumerate(final_rows):
            item["row_index"] = index

        dataset_path = destination / "aho_dataset.csv"
        provenance_path = destination / "aho_dataset_provenance.csv"
        blocked_path = destination / "aho_blocked_records.json"
        report_path = destination / "aho_csv_export_report.json"
        delivery_rows_path = destination / "aho_delivery_rows.jsonl"
        delivery_manifest_path = destination / "aho_delivery_manifest.json"
        output_paths = {
            "aho_dataset_csv": dataset_path,
            "provenance_csv": provenance_path,
            "report_json": report_path,
            "blocked_records_json": blocked_path,
            "delivery_rows_jsonl": delivery_rows_path,
            "delivery_manifest_json": delivery_manifest_path,
        }
        existing_paths = [str(path) for path in output_paths.values() if path.exists()]
        if existing_paths:
            return ModuleExecution(
                status=ModuleStatus.FAILED,
                data=self.empty_data(),
                issues=[{
                    "code": "DELIVERY_OUTPUT_EXISTS",
                    "message": "Refusing to replace an existing formal delivery; use a new run_id for a corrected export.",
                    "severity": "ERROR",
                    "details": {"existing_paths": existing_paths},
                }],
            )
        _write_csv(dataset_path, list(CSV_HEADERS), [[item["values"].get(header, "") for header in CSV_HEADERS] for item in final_rows])
        provenance_rows = [record for item in final_rows for record in self._provenance_rows(item, graph)]
        _write_csv(provenance_path, PROVENANCE_HEADERS, [[record.get(header, "") for header in PROVENANCE_HEADERS] for record in provenance_rows])
        atomic_write_json(blocked_path, {"blocked_records": blocked})
        report = self._validate_output(dataset_path, final_rows, provenance_rows, len(graph_reactions), ready_graph_ids, len(candidates), blocked, reference_header)
        report["output_contract"] = {
            "contract_id": AHO_OUTPUT_CONTRACT["contract_id"],
            "schema_name": AHO_OUTPUT_CONTRACT["schema_name"],
            "schema_version": AHO_OUTPUT_CONTRACT["schema_version"],
            "path": str(OUTPUT_CONTRACT_PATH),
            "sha256": OUTPUT_CONTRACT_SHA256,
            "external_reference_csv_checked": reference_header is not None,
        }
        report["graph_build_report_path"] = str(paths["graph_build_report"])
        report["graph_build_report_status"] = report_input.get("graph_status") or report_input.get("status")
        atomic_write_json(report_path, report)
        delivery_rows = self._delivery_rows(final_rows)
        write_jsonl(delivery_rows_path, delivery_rows)
        manifest = self._delivery_manifest(
            input_paths=paths,
            output_paths=output_paths,
            report=report,
            delivery_rows=delivery_rows,
            graph_review_queue=queue_input,
        )
        atomic_write_json(delivery_manifest_path, manifest)
        data = {
            "exporter_version": AHO_EXPORTER_VERSION,
            "outputs": {name: str(path) for name, path in output_paths.items()},
            "report": report,
            "blocked_records": blocked,
            "status_summary": {
                "EXPORTED": len(final_rows),
                "BLOCKED": len(blocked),
                "DUPLICATE_REMOVED": sum(item.get("status") == "DUPLICATE_ROW_REMOVED" for item in blocked),
                "SEALED_ROWS": len(delivery_rows),
            },
        }
        atomic_write_json(checkpoint, {"fingerprint": fingerprint, "data": data})
        status = ModuleStatus.SUCCESS if report["validation_pass"] and not blocked else ModuleStatus.REVIEW_REQUIRED
        return ModuleExecution(status=status, data=data, metrics={"checkpoint_hit": False, "exported_rows": len(final_rows), "blocked_rows": len(blocked)})

    @staticmethod
    def _delivery_outputs_exist(data: dict[str, Any]) -> bool:
        outputs = data.get("outputs")
        required = {
            "aho_dataset_csv",
            "provenance_csv",
            "report_json",
            "blocked_records_json",
            "delivery_rows_jsonl",
            "delivery_manifest_json",
        }
        if not isinstance(outputs, dict) or not required <= set(outputs):
            return False
        return all(isinstance(outputs[name], str) and Path(outputs[name]).is_file() for name in required)

    @staticmethod
    def _delivery_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Create the immutable handoff rows without altering the frozen CSV."""
        records: list[dict[str, Any]] = []
        for item in rows:
            field_evidence = {
                header: {
                    "value": item["values"].get(header, ""),
                    "evidence_refs": sorted(_strings(item["field_info"].get(header, {}).get("evidence_refs", []))),
                    "extraction_method": str(item["field_info"].get(header, {}).get("extraction_method") or "REACTION_GRAPH_FIELD_MAPPING"),
                    "missing_reason": item["field_info"].get(header, {}).get("missing_reason"),
                    "inherited": bool(item["field_info"].get(header, {}).get("inherited")),
                    "confidence": item["field_info"].get(header, {}).get("confidence"),
                }
                for header in CSV_HEADERS
            }
            record = {
                "delivery_row_version": DELIVERY_ROW_VERSION,
                "delivery_row_id": f"delivery:{item['reaction_id']}:{int(item['row_index']):06d}",
                "row_index": item["row_index"],
                "reaction_id": item["reaction_id"],
                "source_reaction_ids": sorted(_strings(item.get("source_reaction_ids", []))),
                "reaction_scope": item.get("reaction_scope"),
                "source_labels": _strings(item.get("labels", [])),
                "evidence_ids": sorted({ref for field in field_evidence.values() for ref in field["evidence_refs"]}),
                "fields": field_evidence,
            }
            record["source_row_sha256"] = sha256_value(record)
            records.append(record)
        return records

    @staticmethod
    def _delivery_manifest(
        *,
        input_paths: dict[str, Path],
        output_paths: dict[str, Path],
        report: dict[str, Any],
        delivery_rows: list[dict[str, Any]],
        graph_review_queue: dict[str, Any],
    ) -> dict[str, Any]:
        queue = graph_review_queue.get("queue", graph_review_queue.get("review_queue", []))
        queue_count = len(queue) if isinstance(queue, list) else 0
        manifest = {
            "manifest_version": DELIVERY_MANIFEST_VERSION,
            "producer": {"module": "aho_csv_exporter", "version": AHO_EXPORTER_VERSION},
            "output_contract": {
                "contract_id": AHO_OUTPUT_CONTRACT["contract_id"],
                "schema_name": AHO_OUTPUT_CONTRACT["schema_name"],
                "schema_version": AHO_OUTPUT_CONTRACT["schema_version"],
                "path": str(OUTPUT_CONTRACT_PATH),
                "sha256": OUTPUT_CONTRACT_SHA256,
            },
            "inputs": {
                name.lstrip("-").replace("-", "_"): {"path": str(path), "sha256": sha256_file(path)}
                for name, path in sorted(input_paths.items())
            },
            "outputs": {
                name: {"path": str(path), "sha256": sha256_file(path), "bytes": path.stat().st_size}
                for name, path in sorted(output_paths.items())
                if name != "delivery_manifest_json"
            },
            "row_lineage": {
                "record_count": len(delivery_rows),
                "source_row_sha256": [row["source_row_sha256"] for row in delivery_rows],
                "all_row_ids_unique": len({row["delivery_row_id"] for row in delivery_rows}) == len(delivery_rows),
            },
            "coverage": {
                "csv_rows": report.get("exported_rows", 0),
                "provenance_records": report.get("provenance_coverage", {}).get("records_written", 0),
                "expected_provenance_records": report.get("provenance_coverage", {}).get("expected_records", 0),
                "all_ready_graph_records_accounted": report.get("ready_for_export_accounted") is True,
                "validation_pass": report.get("validation_pass") is True,
                "external_graph_review_queue_count": queue_count,
            },
            "delivery_status": "SEALED_WITH_EXTERNAL_REVIEW_PENDING" if queue_count else "SEALED_FORMAL_CSV",
            "overwrite_policy": "REFUSE_EXISTING_DELIVERY_OUTPUTS",
        }
        manifest["manifest_sha256"] = sha256_value(manifest)
        return manifest

    def _rows_for_reaction(self, reaction: dict[str, Any], nodes: dict[str, dict[str, Any]], graph: dict[str, Any]) -> list[dict[str, Any]]:
        evidence = _strings(reaction.get("evidence_refs", []))
        reactants = self._participant_nodes(reaction, nodes, "REACTANT")
        products = self._participant_nodes(reaction, nodes, "PRODUCT")
        if not reactants or not products:
            raise ValueError("REACTANT_OR_PRODUCT_FORMAL_STRUCTURE_MISSING")
        # Substrate scopes are intentionally expanded by verified R/P combinations.
        pairs = [(reactants, products)]
        if reaction.get("reaction_scope") == "SUBSTRATE_SCOPE" and len(reactants) * len(products) > 1:
            pairs = [([reactant], [product]) for reactant in reactants for product in products]
        rows: list[dict[str, Any]] = []
        for reactant_group, product_group in pairs:
            values: dict[str, str] = {}
            field_info: dict[str, dict[str, Any]] = {}
            def put(header: str, value: str, *, refs: list[str] | None = None, method: str = "REACTION_GRAPH_FIELD_MAPPING", missing: str | None = None, inherited: bool = False, confidence: float | None = None) -> None:
                values[header] = value
                field_info[header] = {"evidence_refs": refs if refs is not None else evidence, "extraction_method": method, "missing_reason": missing, "inherited": inherited, "confidence": confidence}

            put("Reactant SMILES", ".".join(self._smiles(node) for node in reactant_group), refs=_strings([*evidence, *self._node_refs(reactant_group)]), method="FORMAL_REACTION_PARTICIPANT")
            put("Product SMILES", ".".join(self._smiles(node) for node in product_group), refs=_strings([*evidence, *self._node_refs(product_group)]), method="FORMAL_REACTION_PARTICIPANT")
            for header, condition_key, role, extra in [
                ("Solvent SMILES", "solvent_node_ids", "SOLVENT", False),
                ("Additive SMILES", "additive_node_ids", "ADDITIVE", False),
                ("Ligand SMILES", "ligand_node_ids", "LIGAND", False),
                ("Catalyst SMILES(RDKit)", "catalyst_node_ids", "CATALYST", False),
            ]:
                selected = self._condition_nodes(reaction, nodes, condition_key)
                if header == "Additive SMILES" and self.settings.allow_reagent_as_additive:
                    selected.extend(self._condition_nodes(reaction, nodes, "reagent_node_ids"))
                smiles = ".".join(self._smiles(node) for node in selected)
                textual = self._textual_condition_nodes(reaction, nodes, condition_key)
                if header == "Additive SMILES" and self.settings.allow_reagent_as_additive:
                    textual.extend(self._textual_condition_nodes(reaction, nodes, "reagent_node_ids"))
                put(
                    header,
                    smiles,
                    refs=_strings([*evidence, *self._node_refs(selected), *self._node_refs(textual)]),
                    method="FORMAL_CONDITION_NODE" if smiles else "MISSING_UPSTREAM_FIELD",
                    missing=None if smiles else "TEXT_EVIDENCE_PRESENT_STRUCTURE_UNRELEASED" if textual else "NO_RELEASED_FORMAL_NODE",
                )
            metals = [node.get("compound_label") for node_id, node in nodes.items() if node_id.startswith("agent:metal:") and node_id in reaction.get("conditions", {}).get("catalyst_node_ids", [])]
            metal = ";".join(_strings(metals))
            put("Metal", metal, refs=evidence, method="EXPLICIT_METAL_TEXT_NODE" if metal else "MISSING_UPSTREAM_FIELD", missing=None if metal else "NO_EXPLICIT_METAL_NODE")
            self._put_condition(put, "Pressure/atm", reaction, "pressure_atm", maximum_decimals=None)
            self._put_condition(put, "Temperature/C", reaction, "temperature_c", maximum_decimals=None)
            self._put_condition(put, "S/C", reaction, "substrate_catalyst_ratio", maximum_decimals=None)
            self._put_result(put, "ddG", reaction, "ddg", maximum_decimals=8)
            self._put_ee(put, reaction)
            self._put_metadata(put, "Scaffold type", reaction, ("scaffold_type", "Scaffold type"), enum=SCAFFOLD_TYPES)
            self._put_metadata(put, "Multi-scaffold type", reaction, ("multi_scaffold_type", "Multi-scaffold type"), transform=_normalise_multi_scaffold)
            self._put_metadata(put, "Dihedral Tag", reaction, ("dihedral_tag", "Dihedral Tag"), transform=self._dihedral)
            self._put_metadata(put, "Match Pattern", reaction, ("match_pattern", "Match Pattern"))
            self._put_metadata(put, "Match Pattern Back", reaction, ("match_pattern_back", "Match Pattern Back"))
            self._put_metadata(put, "Match Index", reaction, ("match_index", "Match Index"), transform=_normalise_match_index)
            self._put_metadata(put, "Olefin Type", reaction, ("olefin_type", "Olefin Type"), enum=OLEFIN_TYPES)
            raw_doi = _metadata(reaction, "doi", "DOI")
            doi, refs, inherited, method, confidence, _ = _unpack_value(raw_doi, evidence)
            put("DOI", _normalise_doi(doi), refs=refs, method=method, inherited=inherited, confidence=confidence)
            rows.append({"reaction_id": str(reaction["reaction_id"]), "source_reaction_ids": reaction.get("source_reaction_ids", []), "reaction_scope": reaction.get("reaction_scope"), "figure_ids": reaction.get("figure_ids", []), "labels": [node.get("compound_label") or "" for node in reactant_group], "values": values, "field_info": field_info, "reaction": reaction, "nodes": [*reactant_group, *product_group], "graph": graph})
        return rows

    @staticmethod
    def _node_refs(nodes: list[dict[str, Any]]) -> list[str]:
        return _strings(reference for node in nodes for reference in node.get("evidence_refs", []))

    @staticmethod
    def _smiles(node: dict[str, Any]) -> str:
        stereo_status = str(node.get("stereo_status") or "")
        isomeric = node.get("canonical_smiles_isomeric")
        connectivity = node.get("canonical_smiles_connectivity")
        if stereo_status not in _FORMAL_STEREO_STATUSES:
            # A graph policy can retain a connectivity-only node for research,
            # but the formal AHO CSV is not allowed to serialize it.
            raise ValueError("STEREO_EVIDENCE_NOT_RELEASED_FOR_CSV")
        value = isomeric or connectivity
        if not isinstance(value, str) or not value:
            raise ValueError("FORMAL_STRUCTURE_SMILES_MISSING")
        if any(marker in value for marker in ("@", "/", "\\")) and stereo_status == "STEREO_NOT_APPLICABLE":
            raise ValueError("UNCONFIRMED_ISOMERIC_SMILES_IN_CSV")
        return value

    @staticmethod
    def _participant_nodes(reaction: dict[str, Any], nodes: dict[str, dict[str, Any]], role: str) -> list[dict[str, Any]]:
        selected: list[dict[str, Any]] = []
        for participant in reaction.get("participants", []):
            if not isinstance(participant, dict) or participant.get("role") != role:
                continue
            node = nodes.get(str(participant.get("node_id")))
            if node and node.get("node_status") == "FORMAL_RELEASED" and node.get("release_to_export") is True:
                selected.append(node)
        return selected

    @staticmethod
    def _condition_nodes(reaction: dict[str, Any], nodes: dict[str, dict[str, Any]], key: str) -> list[dict[str, Any]]:
        identifiers = reaction.get("conditions", {}).get(key, [])
        if not isinstance(identifiers, list):
            return []
        return [nodes[item] for item in identifiers if isinstance(item, str) and item in nodes and nodes[item].get("node_status") == "FORMAL_RELEASED" and nodes[item].get("release_to_export") is True]

    @staticmethod
    def _textual_condition_nodes(reaction: dict[str, Any], nodes: dict[str, dict[str, Any]], key: str) -> list[dict[str, Any]]:
        identifiers = reaction.get("conditions", {}).get(key, [])
        if not isinstance(identifiers, list):
            return []
        return [nodes[item] for item in identifiers if isinstance(item, str) and item in nodes and nodes[item].get("node_status") == "TEXTUAL_ROLE_ONLY"]

    @staticmethod
    def _put_condition(put, header: str, reaction: dict[str, Any], key: str, *, maximum_decimals: int | None) -> None:
        raw = reaction.get("conditions", {}).get(key)
        value, refs, inherited, method, confidence, _ = _unpack_value(raw, _strings(reaction.get("evidence_refs", [])))
        if value is None or value == "":
            put(header, "", refs=refs, method="MISSING_UPSTREAM_FIELD", missing="NOT_FOUND", inherited=inherited, confidence=confidence)
            return
        put(header, _format_number(value, maximum_decimals=maximum_decimals), refs=refs, method=method, inherited=inherited, confidence=confidence)

    @staticmethod
    def _put_result(put, header: str, reaction: dict[str, Any], key: str, *, maximum_decimals: int | None) -> None:
        raw = reaction.get("results", {}).get(key)
        value, refs, inherited, method, confidence, _ = _unpack_value(raw, _strings(reaction.get("evidence_refs", [])))
        if value is None or value == "":
            put(header, "", refs=refs, method="MISSING_UPSTREAM_FIELD", missing="NOT_FOUND", inherited=inherited, confidence=confidence)
            return
        put(header, _format_number(value, maximum_decimals=maximum_decimals), refs=refs, method=method, inherited=inherited, confidence=confidence)

    @staticmethod
    def _put_ee(put, reaction: dict[str, Any]) -> None:
        raw = reaction.get("results", {}).get("ee_percent")
        value, refs, inherited, method, confidence, _ = _unpack_value(raw, _strings(reaction.get("evidence_refs", [])))
        if value is None or value == "":
            put("ee", "", refs=refs, method="MISSING_UPSTREAM_FIELD", missing="NOT_FOUND", inherited=inherited, confidence=confidence)
            return
        decimal = Decimal(str(value))
        if decimal < 0 or decimal > 100:
            raise ValueError("EE_OUT_OF_RANGE")
        if decimal > 1:
            decimal /= Decimal("100")
            method = "EE_PERCENT_TO_FRACTION"
        put("ee", _format_number(decimal), refs=refs, method=method, inherited=inherited, confidence=confidence)

    @staticmethod
    def _put_metadata(put, header: str, reaction: dict[str, Any], keys: tuple[str, ...], *, enum: set[str] | None = None, transform=None) -> None:
        raw = _metadata(reaction, *keys)
        value, refs, inherited, method, confidence, _ = _unpack_value(raw, _strings(reaction.get("evidence_refs", [])))
        if value is None or value == "":
            put(header, "", refs=refs, method="MISSING_UPSTREAM_FIELD", missing="UPSTREAM_FIELD_NOT_AVAILABLE", inherited=inherited, confidence=confidence)
            return
        if enum is not None and value not in enum:
            raise ValueError(f"{header.upper().replace(' ', '_')}_OUT_OF_ENUM")
        text = transform(value) if transform is not None else str(value)
        put(header, text, refs=refs, method=method, inherited=inherited, confidence=confidence)

    @staticmethod
    def _dihedral(value: object) -> str:
        if isinstance(value, (list, tuple)):
            value = ",".join(str(item) for item in value)
        text = str(value).replace(" ", "")
        if not DIHEDRAL_RE.fullmatch(text):
            raise ValueError("DIHEDRAL_TAG_FORMAT_INVALID")
        return text

    @staticmethod
    def _sort_key(row: dict[str, Any]) -> tuple[object, ...]:
        reaction = row["reaction"]
        source_order = reaction.get("source_order", reaction.get("source_event_order", 0))
        page = reaction.get("page_number", 0)
        figure = (reaction.get("figure_ids") or [""])[0]
        label = (row.get("labels") or [""])[0]
        return (_natural_key(source_order), _natural_key(page), _natural_key(figure), _natural_key(row["reaction_id"]), _natural_key(label))

    @staticmethod
    def _dedupe_key(row: dict[str, Any]) -> tuple[object, ...]:
        values = row["values"]
        return (values["Reactant SMILES"], values["Product SMILES"], values["Catalyst SMILES(RDKit)"], values["Ligand SMILES"], values["Pressure/atm"], values["Temperature/C"], values["S/C"], values["DOI"], tuple(row.get("source_reaction_ids") or [row["reaction_id"]]))

    @staticmethod
    def _provenance_rows(row: dict[str, Any], graph: dict[str, Any]) -> list[dict[str, str]]:
        source_file = str(graph.get("source_paths", {}).get("chemical_semantics", "")) if isinstance(graph.get("source_paths"), dict) else ""
        reaction = row["reaction"]
        first_node = row["nodes"][0] if row["nodes"] else {}
        occurrence = next(iter(first_node.get("source_occurrences", [])), {}) if isinstance(first_node.get("source_occurrences"), list) else {}
        records: list[dict[str, str]] = []
        for header in CSV_HEADERS:
            info = row["field_info"].get(header, {"evidence_refs": row["reaction"].get("evidence_refs", []), "extraction_method": "REACTION_GRAPH_FIELD_MAPPING", "missing_reason": None, "inherited": False, "confidence": None})
            value = row["values"].get(header, "")
            records.append({
                "row_index": str(row["row_index"]), "reaction_id": row["reaction_id"], "output_column": header, "output_value": value,
                "source_file": source_file, "page": str(occurrence.get("page") or reaction.get("page_number") or ""), "block_id": str(occurrence.get("block_id") or ""), "figure_id": str((reaction.get("figure_ids") or [""])[0]),
                "segment_id": str(first_node.get("segment_id") or ""), "structure_id": str(first_node.get("structure_id") or ""), "evidence_text": ";".join(info.get("evidence_refs", [])), "evidence_image_path": "",
                "extraction_method": str(info.get("extraction_method") or "REACTION_GRAPH_FIELD_MAPPING"), "inherited": str(bool(info.get("inherited"))).lower(), "confidence": "" if info.get("confidence") is None else _format_number(info["confidence"]),
                "validation_status": str(reaction.get("validation_status") or ""), "visual_review_status": str(first_node.get("visual_review_status") or ""), "decision_reason": "READY_FOR_EXPORT_GRAPH_GATE",
                "missing_reason": "" if value != "" else str(info.get("missing_reason") or "UPSTREAM_FIELD_NOT_AVAILABLE"), "evidence_checked": "true", "blocking_status": "",
            })
        return records

    @staticmethod
    def _validate_output(path: Path, rows: list[dict[str, Any]], provenance: list[dict[str, str]], total_graph_reactions: int, ready_graph_ids: set[str], candidate_count: int, blocked: list[dict[str, Any]], reference_header: list[str] | None) -> dict[str, Any]:
        errors: list[str] = []
        with path.open("r", encoding="utf-8", newline="") as handle:
            read_rows = list(csv.reader(handle))
        header = read_rows[0] if read_rows else []
        if header != list(CSV_HEADERS) or reference_header is not None and header != reference_header:
            errors.append("HEADER_CONTRACT_MISMATCH")
        if any(len(row) != len(CSV_HEADERS) for row in read_rows):
            errors.append("PHYSICAL_COLUMN_COUNT_INVALID")
        for row in read_rows[1:]:
            if not row[0] or not row[1]: errors.append("REACTANT_OR_PRODUCT_EMPTY")
            if not DOI_RE.fullmatch(row[19]): errors.append("DOI_INVALID")
            if row[11]:
                try:
                    if not Decimal(row[11]).is_finite() or not Decimal("0") <= Decimal(row[11]) <= Decimal("1"): errors.append("EE_OUT_OF_RANGE")
                except InvalidOperation: errors.append("EE_NOT_NUMERIC")
            for offset in (7, 8, 9, 10):
                if row[offset] and not NUMERIC_RE.fullmatch(row[offset]): errors.append("NUMERIC_FORMAT_INVALID")
            if row[13] and not re.fullmatch(r"\['(?:P,N type|binol type|double P type|ferrocene type|single P type|others)'(?:, '(?:P,N type|binol type|double P type|ferrocene type|single P type|others)')*\]", row[13]): errors.append("MULTI_SCAFFOLD_FORMAT_INVALID")
            if row[14] and not DIHEDRAL_RE.fullmatch(row[14]): errors.append("DIHEDRAL_TAG_FORMAT_INVALID")
            if row[17] and not MATCH_INDEX_RE.fullmatch(row[17]): errors.append("MATCH_INDEX_FORMAT_INVALID")
            if row[12] and row[12] not in SCAFFOLD_TYPES: errors.append("SCAFFOLD_TYPE_INVALID")
            if row[18] and row[18] not in OLEFIN_TYPES: errors.append("OLEFIN_TYPE_INVALID")
        expected_provenance = len(rows) * len(CSV_HEADERS)
        nonempty = sum(value != "" for row in rows for value in row["values"].values())
        covered_nonempty = sum(record["output_value"] != "" and bool(record["evidence_text"]) for record in provenance)
        if len(provenance) != expected_provenance or covered_nonempty < nonempty:
            errors.append("PROVENANCE_COVERAGE_INCOMPLETE")
        accounted_ids = {row["reaction_id"] for row in rows} | {str(item.get("reaction_id")) for item in blocked if isinstance(item.get("reaction_id"), str)}
        ready_accounted = ready_graph_ids <= accounted_ids
        if not ready_accounted:
            errors.append("READY_FOR_EXPORT_RECORD_NOT_ACCOUNTED")
        raw = path.read_bytes()
        if not raw.startswith(CSV_HEADERS[0].encode("utf-8") + b",") or b"\n" in raw.replace(b"\r\n", b""):
            errors.append("CSV_LINE_ENDING_INVALID")
        missing_counts = {header: sum(row["values"].get(header, "") == "" for row in rows) for header in CSV_HEADERS}
        nonempty_counts = {header: len(rows) - missing_counts[header] for header in CSV_HEADERS}
        return {
            "total_graph_reactions": total_graph_reactions, "ready_for_export": len(ready_graph_ids), "ready_for_export_accounted": ready_accounted, "eligible_row_candidates": candidate_count, "exported_rows": len(rows), "blocked_rows": len(blocked), "duplicate_rows_removed": sum(item.get("status") == "DUPLICATE_ROW_REMOVED" for item in blocked),
            "physical_column_count": len(CSV_HEADERS), "data_column_count": len(CSV_HEADERS), "headers_match_contract": header == list(CSV_HEADERS), "headers_match_external_reference": reference_header is None or header == reference_header, "implicit_index_column_present": False,
            "column_nonempty_counts": nonempty_counts, "missing_value_counts": missing_counts, "provenance_coverage": {"nonempty_fields": nonempty, "covered_nonempty_fields": covered_nonempty, "records_written": len(provenance), "expected_records": expected_provenance},
            "encoding": "utf-8", "line_ending": "CRLF", "validation_pass": not errors, "output_sha256": hashlib.sha256(raw).hexdigest(), "warnings": ["READY_FOR_EXPORT graph records blocked by CSV-required field checks are retained in aho_blocked_records.json." for _ in [0] if blocked], "errors": sorted(set(errors)),
        }
