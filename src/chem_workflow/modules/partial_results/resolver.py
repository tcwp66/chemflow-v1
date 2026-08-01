"""Read-only checkpoint projection for verified partial Scope observations.

This is intentionally not a topology, structure, graph, or exporter module.
It only consumes schema-validated public checkpoint artifacts and preserves
already verified fields when other cards or shared template evidence remain in
review.  It invokes no model, OCR, detector, cropper, OCSR, RDKit, or AI.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import csv
import json
import os
from pathlib import Path
import re
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.schemas.figure_labels import (
    RESULT_LINE_TOKENS_SCHEMA_NAME,
    SCOPE_CARDS_SCHEMA_NAME,
    STRUCTURE_LABEL_MAPPING_SCHEMA_NAME,
)
from chem_workflow.schemas.partial_results import (
    PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA,
    PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA_NAME,
    VERIFIED_PARTIAL_RECORDS_SCHEMA,
    VERIFIED_PARTIAL_RECORDS_SCHEMA_NAME,
)
from chem_workflow.schemas.scope_instances_v2 import SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME
from chem_workflow.schemas.structure_identity import CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME
from chem_workflow.schemas.topology_resume import (
    TOPOLOGY_RESUME_REPORT_SCHEMA_NAME,
    TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME,
)
from chem_workflow.statuses.common import ModuleStatus, REUSABLE_STATUSES


RESOLVER_VERSION = "partial-results-resume-1.0.0"
_LOCAL_FIELD_BLOCKS = {
    "RESULT_LINE_SPLIT_UNRESOLVED",
    "OCR_TOKEN_UNRESOLVED",
    "DUPLICATE_LABEL_CONFLICT",
}
_SHARED_DIRECTION_BLOCKS = {
    "DIRECTION_EVIDENCE_MISSING",
    "ARROW_DIRECTION_UNRESOLVED",
    "TEMPLATE_LABEL_UNRESOLVED",
    "LABEL_ROLE_CONFLICT",
    "TEMPLATE_SEMANTIC_CONFLICT",
}
_PERCENT = re.compile(r"^\s*(\d{1,3}(?:\.\d+)?)\s*%\s*$")
_RATIO = re.compile(r"^\s*(?:>|≥)?\s*\d+(?:\.\d+)?(?:\s*:\s*\d+(?:\.\d+)?)?\s*$")


@dataclass(frozen=True)
class PartialResultsResumeSettings:
    scope_cards_path: Path
    structure_label_mapping_path: Path
    result_line_tokens_path: Path
    topology_resume_report_path: Path
    topology_unresolved_objects_path: Path
    confirmed_structure_pool_path: Path | None = None
    scope_card_result_bindings_v2_path: Path | None = None


@dataclass(frozen=True)
class VerifiedInput:
    path: Path
    data: dict[str, Any]
    source_sha256: str


def _checkpoint_path_for_projection(path: Path, stage_id: str) -> Path:
    if path.parent.parent.name != "artifacts":
        raise ValueError(f"Bare projection is outside a run artifact directory: {path}")
    return path.parent.parent.parent / "checkpoints" / f"{stage_id}.json"


def _load_verified(path: Path, expected_schema: str, stage_id: str) -> VerifiedInput:
    """Prove an input is an existing, schema-valid, fingerprinted checkpoint.

    A public projection is accepted only if it byte-equates to its companion
    envelope or authoritative checkpoint payload.  This prevents a historical
    result or manually edited JSON from masquerading as this resume input.
    """

    source = path.resolve()
    raw = load_json(source)
    if not isinstance(raw, dict):
        raise ValueError(f"Input is not a JSON object: {source}")
    if raw.get("schema_name") is None:
        companion = source.with_name(f"{source.stem}.artifact.json")
        if companion.is_file():
            envelope = load_json(companion)
        else:
            checkpoint = _checkpoint_path_for_projection(source, stage_id)
            if not checkpoint.is_file():
                raise ValueError(f"Missing authoritative checkpoint for {source}: {checkpoint}")
            checkpoint_payload = load_json(checkpoint)
            if not isinstance(checkpoint_payload, dict) or checkpoint_payload.get("stage_id") != stage_id:
                raise ValueError(f"Checkpoint stage mismatch for {source}")
            envelope = checkpoint_payload.get("artifact")
        if not isinstance(envelope, dict):
            raise ValueError(f"Missing artifact envelope for {source}")
        payload = envelope.get("payload")
        if not isinstance(payload, dict) or sha256_value(raw) != sha256_value(payload):
            raise ValueError(f"Projection does not match its authoritative envelope: {source}")
    else:
        envelope = raw
        payload = envelope.get("payload")
    if envelope.get("schema_name") != expected_schema:
        raise ValueError(f"Schema mismatch for {source}: expected {expected_schema}")
    schema = SCHEMA_REGISTRY.get(expected_schema)
    if schema is None:
        raise ValueError(f"Unregistered input schema: {expected_schema}")
    validate_artifact(envelope, schema)
    if ModuleStatus(str(envelope.get("status"))) not in REUSABLE_STATUSES:
        raise ValueError(f"Input checkpoint is not recoverable: {source}")
    if not isinstance(payload, dict) or envelope.get("data") != payload:
        raise ValueError(f"Envelope data/payload mismatch: {source}")
    fingerprints = envelope.get("input_fingerprints")
    if not isinstance(fingerprints, dict) or not fingerprints:
        raise ValueError(f"Input lacks complete input fingerprints: {source}")
    return VerifiedInput(path=source, data=payload, source_sha256=sha256_file(source))


def _unique_strings(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(value) for value in values if isinstance(value, str) and value))


def _evidence(*values: object) -> list[str]:
    flattened: list[str] = []
    for value in values:
        if isinstance(value, dict):
            flattened.extend(_unique_strings(value.get("evidence_refs")))
        else:
            flattened.extend(_unique_strings(value))
    return list(dict.fromkeys(flattened))


def _label_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if not normalized or len(normalized) > 32 or "%" in normalized:
        return None
    # General identifier syntax: numeric, alpha-numeric, multi-letter,
    # hyphenated, apostrophe, and balanced-parenthesis labels are allowed.
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9'\-()]*)", normalized):
        return None
    depth = 0
    for character in normalized:
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        if depth < 0:
            return None
    return normalized if depth == 0 else None


def _percentage(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    match = _PERCENT.fullmatch(value)
    if match is None:
        return None
    parsed = float(match.group(1))
    return parsed if 0.0 <= parsed <= 100.0 else None


def _ratio(value: object) -> str | None:
    if not isinstance(value, str) or not _RATIO.fullmatch(value):
        return None
    return re.sub(r"\s+", "", value).replace("≥", ">=")


def _same_number(left: object, right: object) -> bool:
    return isinstance(left, (int, float)) and isinstance(right, (int, float)) and abs(float(left) - float(right)) < 1e-6


def _field(value: object, status: str, reason: str | None, evidence_refs: list[str]) -> dict[str, Any]:
    return {"value": value, "status": status, "reason": reason, "evidence_refs": evidence_refs}


def _token_values(tokens: list[dict[str, Any]], token_type: str, normalizer) -> tuple[list[Any], list[str]]:
    values: list[Any] = []
    refs: list[str] = []
    for token in tokens:
        if token.get("token_type") != token_type:
            continue
        normalized = normalizer(token.get("normalized_text"))
        if normalized is None:
            continue
        values.append(normalized)
        refs.extend(_evidence(token))
    return list(dict.fromkeys(values)), list(dict.fromkeys(refs))


def _atomic_write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    """Write the non-formal CSV explicitly as UTF-8, atomically."""

    columns = [
        "record_id", "document_id", "figure_id", "scope_card_id", "scope_card_status", "figure_status",
        "structure_object_id", "compound_label", "yield", "ee", "dr", "er", "footnotes",
        "reaction_direction", "confirmed_fields", "unresolved_fields", "blocking_scope", "evidence_refs",
        "record_status", "release_to_partial", "release_to_graph", "release_to_csv_formal",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", errors="strict", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="raise")
        writer.writeheader()
        for row in rows:
            writer.writerow({
                key: json.dumps(row[key], ensure_ascii=False, sort_keys=True) if isinstance(row[key], (list, dict)) else row[key]
                for key in columns
            })
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


class PartialResultsResumeResolver(BaseModule):
    """Project independently verified Scope-card fields without formal release."""

    stage_id = "partial_results_resume"
    producer_module = "partial_results_resume_resolver"
    producer_version = RESOLVER_VERSION
    schema_name = VERIFIED_PARTIAL_RECORDS_SCHEMA_NAME
    output_schema = VERIFIED_PARTIAL_RECORDS_SCHEMA
    public_artifact_filename = "verified_partial_records.json"

    def __init__(self, settings: PartialResultsResumeSettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "resolver_version": RESOLVER_VERSION, "records": [],
            "figure_statuses": [], "record_status_summary": {}, "excluded_scope_card_count": 0,
            "confirmed_structure_pool_count": 0, "release_to_partial": False,
            "release_to_graph": False, "release_to_csv_formal": False, "false_release_count": 0,
            "outputs": {},
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        declared: list[tuple[str, Path, str, str]] = [
            ("scope_cards", self.settings.scope_cards_path, SCOPE_CARDS_SCHEMA_NAME, "figure_label_resolver"),
            ("structure_label_mapping", self.settings.structure_label_mapping_path, STRUCTURE_LABEL_MAPPING_SCHEMA_NAME, "figure_label_resolver"),
            ("result_line_tokens", self.settings.result_line_tokens_path, RESULT_LINE_TOKENS_SCHEMA_NAME, "figure_label_resolver"),
            ("topology_resume_report", self.settings.topology_resume_report_path, TOPOLOGY_RESUME_REPORT_SCHEMA_NAME, "topology_resume"),
            ("topology_unresolved_objects", self.settings.topology_unresolved_objects_path, TOPOLOGY_UNRESOLVED_OBJECTS_SCHEMA_NAME, "topology_resume"),
        ]
        if self.settings.confirmed_structure_pool_path is not None:
            declared.append(("confirmed_structure_pool", self.settings.confirmed_structure_pool_path, CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME, "structure_identity"))
        if self.settings.scope_card_result_bindings_v2_path is not None:
            declared.append(("scope_card_result_bindings_v2", self.settings.scope_card_result_bindings_v2_path, SCOPE_CARD_RESULT_BINDINGS_V2_SCHEMA_NAME, "scope_card_result_binding_resolver_v2"))
        verified = {name: _load_verified(path, schema, stage) for name, path, schema, stage in declared}
        document_ids = {str(value.data.get("document_id")) for value in verified.values() if isinstance(value.data.get("document_id"), str) and value.data.get("document_id")}
        if len(document_ids) != 1:
            raise ValueError("Partial-results resume inputs must share exactly one document_id")
        document_id = document_ids.pop()

        cards = [row for row in verified["scope_cards"].data.get("cards", []) if isinstance(row, dict)]
        mappings = [row for row in verified["structure_label_mapping"].data.get("mappings", []) if isinstance(row, dict)]
        tokens_by_line: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for token in verified["result_line_tokens"].data.get("tokens", []):
            if isinstance(token, dict) and isinstance(token.get("parent_line_id"), str):
                tokens_by_line[token["parent_line_id"]].append(token)
        for values in tokens_by_line.values():
            values.sort(key=lambda item: int(item.get("token_index", 0)))

        mapping_by_structure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for mapping in mappings:
            structure_id = mapping.get("structure_object_id")
            if isinstance(structure_id, str) and structure_id:
                mapping_by_structure[structure_id].append(mapping)
        result_bindings_by_card: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if "scope_card_result_bindings_v2" in verified:
            for row in verified["scope_card_result_bindings_v2"].data.get("bindings", []):
                if isinstance(row, dict) and row.get("status") == "RESULT_LINE_BOUND" and isinstance(row.get("scope_card_id"), str):
                    result_bindings_by_card[row["scope_card_id"]].append(row)

        unresolved_rows = [row for row in verified["topology_unresolved_objects"].data.get("objects", []) if isinstance(row, dict)]
        local_blocks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        shared_blocks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in unresolved_rows:
            category = str(row.get("failure_category") or "")
            scope_card_id = row.get("scope_card_id")
            if isinstance(scope_card_id, str) and scope_card_id:
                local_blocks[scope_card_id].append(row)
            elif category in _SHARED_DIRECTION_BLOCKS:
                figure_id = row.get("figure_id")
                if isinstance(figure_id, str) and figure_id:
                    shared_blocks[figure_id].append(row)

        pool_candidates_by_structure: dict[str, list[dict[str, Any]]] = defaultdict(list)
        if "confirmed_structure_pool" in verified:
            for row in verified["confirmed_structure_pool"].data.get("structures", []):
                if not isinstance(row, dict):
                    continue
                structure_id = row.get("structure_object_id")
                status = str(row.get("structure_identity_status") or "")
                if isinstance(structure_id, str) and status in {"STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"}:
                    # ScopeCards use segmentation IDs while StructureIdentity
                    # publishes a canonical object ID.  ``segment_id`` is the
                    # only declared alias accepted here; a non-unique alias
                    # remains unresolved rather than being guessed.
                    for identifier in (structure_id, row.get("segment_id")):
                        if isinstance(identifier, str) and identifier:
                            pool_candidates_by_structure[identifier].append(row)
        pool_by_structure = {
            identifier: rows[0]
            for identifier, rows in pool_candidates_by_structure.items()
            if len({str(row.get("structure_object_id")) for row in rows}) == 1
        }
        confirmed_structure_pool_count = len({
            str(row.get("structure_object_id"))
            for row in pool_by_structure.values()
            if isinstance(row.get("structure_object_id"), str)
        })

        topology_data = verified["topology_resume_report"].data
        global_topology_status = str(topology_data.get("topology_fusion_status") or "TOPOLOGY_REVIEW_REQUIRED")
        figure_ids = sorted({str(card["figure_id"]) for card in cards if isinstance(card.get("figure_id"), str)})
        figure_statuses = [
            {
                "figure_id": figure_id,
                "status": "TOPOLOGY_REVIEW_REQUIRED" if any(row.get("figure_id") == figure_id for row in unresolved_rows) else global_topology_status,
                "unresolved_object_count": sum(row.get("figure_id") == figure_id for row in unresolved_rows),
                "release_to_scope": False,
                "release_to_graph": False,
                "release_to_csv_formal": False,
            }
            for figure_id in figure_ids
        ]
        figure_status_by_id = {item["figure_id"]: item["status"] for item in figure_statuses}

        records: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        excluded_count = 0
        for card in cards:
            record = self._record_for_card(
                document_id=document_id,
                card=card,
                tokens=tokens_by_line.get(str(card.get("result_line_id")), []),
                mappings=mapping_by_structure.get(str(card.get("structure_object_id")), []),
                result_bindings=result_bindings_by_card.get(str(card.get("scope_card_id")), []),
                local_blocks=local_blocks.get(str(card.get("scope_card_id")), []),
                shared_direction_blocks=shared_blocks.get(str(card.get("figure_id")), []),
                figure_status=figure_status_by_id.get(str(card.get("figure_id")), global_topology_status),
                pool_record=pool_by_structure.get(str(card.get("structure_object_id"))),
            )
            if record is None:
                excluded_count += 1
                continue
            records.append(record)
            provenance.append({
                "evidence_id": f"partial-record:{record['record_id']}",
                "producer": self.producer_module,
                "source_type": "CHECKPOINT_FIELD_PROJECTION",
                "source_ref": record["scope_card_id"],
                "source_hash": None,
                "page": None,
                "bbox": None,
                "field_paths": [f"data.records.{record['record_id']}"],
                "notes": "Read-only projection; never a formal Graph or CSV release input.",
            })

        records.sort(key=lambda item: (item["figure_id"], item["scope_card_id"]))
        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        csv_path = artifact_dir / "partial_verified_results.csv"
        report_path = artifact_dir / "partial_verified_results_report.json"
        _atomic_write_csv(csv_path, records)
        source_artifacts = {name: {"path": str(value.path), "sha256": value.source_sha256} for name, value in verified.items()}
        report_data = {
            "document_id": document_id, "resolver_version": RESOLVER_VERSION,
            "csv_path": str(csv_path.resolve()), "csv_sha256": sha256_file(csv_path), "row_count": len(records),
            "source_artifacts": source_artifacts, "release_to_partial": bool(records),
            "release_to_graph": False, "release_to_csv_formal": False, "false_release_count": 0,
        }
        report_artifact = make_artifact(
            schema_name=PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA_NAME,
            run_id=context.run_id, stage_id=self.stage_id,
            status=ModuleStatus.SUCCESS if records else ModuleStatus.NO_DATA,
            data=report_data, producer_module=self.producer_module, producer_version=self.producer_version,
            input_fingerprints={name: value.source_sha256 for name, value in verified.items()},
            config_fingerprints={}, model_weight_sha256={}, provenance=provenance,
        )
        validate_artifact(report_artifact, PARTIAL_VERIFIED_RESULTS_REPORT_SCHEMA)
        atomic_write_json(report_path, report_artifact)
        data = {
            "document_id": document_id, "resolver_version": RESOLVER_VERSION, "records": records,
            "figure_statuses": figure_statuses,
            "record_status_summary": dict(sorted(Counter(row["record_status"] for row in records).items())),
            "excluded_scope_card_count": excluded_count, "confirmed_structure_pool_count": confirmed_structure_pool_count,
            "release_to_partial": bool(records), "release_to_graph": False, "release_to_csv_formal": False,
            "false_release_count": 0,
            "outputs": {
                "verified_partial_records": str((artifact_dir / self.public_artifact_filename).resolve()),
                "partial_verified_results_csv": str(csv_path.resolve()),
                "partial_verified_results_report": str(report_path.resolve()),
            },
        }
        return ModuleExecution(
            status=ModuleStatus.SUCCESS if records else ModuleStatus.NO_DATA,
            data=data, provenance=provenance,
            metrics={
                "record_count": len(records), "excluded_scope_card_count": excluded_count,
                "confirmed_structure_pool_count": confirmed_structure_pool_count,
                "model_invocation_count": 0, "false_release_count": 0,
            },
        )

    def _record_for_card(
        self, *, document_id: str, card: dict[str, Any], tokens: list[dict[str, Any]],
        mappings: list[dict[str, Any]], result_bindings: list[dict[str, Any]], local_blocks: list[dict[str, Any]],
        shared_direction_blocks: list[dict[str, Any]], figure_status: str,
        pool_record: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        card_id = str(card["scope_card_id"])
        local_categories = {str(row.get("failure_category") or "") for row in local_blocks}
        local_evidence = _evidence([row.get("evidence_refs", []) for row in local_blocks])
        field_blocked = bool(local_categories & _LOCAL_FIELD_BLOCKS)
        field_statuses: dict[str, dict[str, Any]] = {}

        label_values, label_refs = _token_values(tokens, "compound_label_token", _label_value)
        if field_blocked:
            field_statuses["compound_label"] = _field(None, "UNRESOLVED", "LOCAL_TOKEN_OR_OCR_REVIEW_REQUIRED", local_evidence)
        elif len(label_values) == 1:
            field_statuses["compound_label"] = _field(label_values[0], "VERIFIED", None, label_refs)
        elif len(label_values) > 1:
            field_statuses["compound_label"] = _field(None, "CONFLICT", "MULTIPLE_COMPOUND_LABEL_TOKENS", label_refs)
        else:
            field_statuses["compound_label"] = _field(None, "UNRESOLVED", "COMPOUND_LABEL_NOT_CONFIRMED", label_refs)

        for field_name, token_type in (("yield", "yield_token"), ("ee", "ee_token")):
            values, refs = _token_values(tokens, token_type, _percentage)
            card_value = card.get(field_name)
            if field_blocked:
                field_statuses[field_name] = _field(None, "UNRESOLVED", "LOCAL_TOKEN_OR_OCR_REVIEW_REQUIRED", local_evidence)
            elif len(values) == 1 and _same_number(values[0], card_value):
                field_statuses[field_name] = _field(values[0], "VERIFIED", None, refs)
            elif len(values) > 1:
                field_statuses[field_name] = _field(None, "CONFLICT", f"MULTIPLE_{field_name.upper()}_TOKENS", refs)
            elif card_value is None:
                field_statuses[field_name] = _field(None, "NOT_OBSERVED", "FIELD_NOT_OBSERVED", refs)
            else:
                field_statuses[field_name] = _field(None, "UNRESOLVED", "TOKEN_CARD_VALUE_MISMATCH", refs)

        for field_name, token_type in (("dr", "dr_token"), ("er", "er_token")):
            values, refs = _token_values(tokens, token_type, _ratio)
            card_value = card.get(field_name)
            normalized_card = _ratio(str(card_value)) if card_value is not None else None
            if field_blocked:
                field_statuses[field_name] = _field(None, "UNRESOLVED", "LOCAL_TOKEN_OR_OCR_REVIEW_REQUIRED", local_evidence)
            elif len(values) == 1 and values[0] == normalized_card:
                field_statuses[field_name] = _field(values[0], "VERIFIED", None, refs)
            elif len(values) > 1:
                field_statuses[field_name] = _field(None, "CONFLICT", f"MULTIPLE_{field_name.upper()}_TOKENS", refs)
            elif card_value is None:
                field_statuses[field_name] = _field(None, "NOT_OBSERVED", "FIELD_NOT_OBSERVED", refs)
            else:
                field_statuses[field_name] = _field(None, "UNRESOLVED", "TOKEN_CARD_VALUE_MISMATCH", refs)

        footnotes, footnote_refs = _token_values(tokens, "footnote_token", lambda value: value.strip() if isinstance(value, str) and value.strip() else None)
        expected_footnotes = [str(value) for value in card.get("footnotes", []) if isinstance(value, str)]
        if field_blocked:
            field_statuses["footnotes"] = _field([], "UNRESOLVED", "LOCAL_TOKEN_OR_OCR_REVIEW_REQUIRED", local_evidence)
        elif footnotes and footnotes == expected_footnotes:
            field_statuses["footnotes"] = _field(footnotes, "VERIFIED", None, footnote_refs)
        elif not footnotes and not expected_footnotes:
            field_statuses["footnotes"] = _field([], "NOT_OBSERVED", "NO_FOOTNOTE_TOKEN", [])
        else:
            field_statuses["footnotes"] = _field([], "UNRESOLVED", "FOOTNOTE_TOKEN_CARD_VALUE_MISMATCH", footnote_refs)

        mapping_confirmed = any(
            row.get("mapping_status") == "MAPPING_CONFIRMED"
            and row.get("uniqueness_status") == "UNIQUE"
            and row.get("structure_object_id") == card.get("structure_object_id")
            for row in mappings
        )
        v2_binding = result_bindings[0] if len(result_bindings) == 1 else None
        v2_binding_confirmed = (
            isinstance(v2_binding, dict)
            and v2_binding.get("figure_id") == card.get("figure_id")
            and v2_binding.get("structure_object_id") == card.get("structure_object_id")
            and v2_binding.get("result_line_id") == card.get("result_line_id")
            and bool(_evidence(v2_binding))
        )
        if v2_binding_confirmed:
            field_statuses["structure_result_binding"] = _field(str(card.get("structure_object_id")), "VERIFIED", None, _evidence(card, v2_binding))
        elif mapping_confirmed and card.get("matching_status") == "INSTANCE_CONFIRMED":
            field_statuses["structure_result_binding"] = _field(str(card.get("structure_object_id")), "VERIFIED", None, _evidence(card, mappings))
        else:
            reason = "STRUCTURE_RESULT_BINDING_UNRESOLVED" if "STRUCTURE_RESULT_BINDING_UNRESOLVED" in local_categories else "UNIQUE_MAPPING_NOT_CONFIRMED"
            field_statuses["structure_result_binding"] = _field(None, "UNRESOLVED", reason, _evidence(card, local_evidence))

        structure_id = card.get("structure_object_id") if isinstance(card.get("structure_object_id"), str) else None
        if pool_record is not None and structure_id is not None:
            field_statuses["structure_identity"] = _field(structure_id, "VERIFIED", None, _evidence(pool_record))
        else:
            field_statuses["structure_identity"] = _field(None, "UNRESOLVED", "CONFIRMED_STRUCTURE_POOL_ENTRY_NOT_AVAILABLE", [])

        shared_evidence = _evidence([row.get("evidence_refs", []) for row in shared_direction_blocks])
        if shared_direction_blocks:
            field_statuses["reaction_direction"] = _field(None, "UNRESOLVED", "SHARED_TEMPLATE_DIRECTION_REVIEW_REQUIRED", shared_evidence)
            field_statuses["reaction_role"] = _field(None, "UNRESOLVED", "SHARED_TEMPLATE_DIRECTION_REVIEW_REQUIRED", shared_evidence)
            field_statuses["formal_mapping"] = _field(None, "UNRESOLVED", "SHARED_TEMPLATE_DIRECTION_REVIEW_REQUIRED", shared_evidence)
        else:
            field_statuses["reaction_direction"] = _field(None, "UNRESOLVED", "FORMAL_TOPOLOGY_NOT_CONFIRMED", [])
            field_statuses["reaction_role"] = _field(None, "UNRESOLVED", "FORMAL_TOPOLOGY_NOT_CONFIRMED", [])
            field_statuses["formal_mapping"] = _field(None, "UNRESOLVED", "FORMAL_TOPOLOGY_NOT_CONFIRMED", [])

        confirmed_fields = [name for name, value in field_statuses.items() if value["status"] == "VERIFIED"]
        if not confirmed_fields:
            return None
        unresolved_fields = [name for name, value in field_statuses.items() if value["status"] != "VERIFIED"]
        blocking_scope = {
            "scope_card": [
                {"object_id": row.get("object_id"), "failure_category": row.get("failure_category"), "required_next_action": row.get("required_next_action")}
                for row in local_blocks
            ],
            "shared_template": [
                {"object_id": row.get("object_id"), "failure_category": row.get("failure_category"), "required_next_action": row.get("required_next_action"), "blocked_fields": ["reaction_direction", "reaction_role", "formal_mapping"]}
                for row in shared_direction_blocks
            ],
            "formal_release": ["TOPOLOGY_AND_REACTION_ROLE_NOT_CONFIRMED"],
        }
        values = {name: field_statuses[name]["value"] if field_statuses[name]["status"] == "VERIFIED" else None for name in ("compound_label", "yield", "ee", "dr", "er", "reaction_direction")}
        footnotes_value = field_statuses["footnotes"]["value"] if field_statuses["footnotes"]["status"] == "VERIFIED" else []
        record_id = f"partial-record-{sha256_value({'document_id': document_id, 'scope_card_id': card_id, 'fields': {name: field_statuses[name]['value'] for name in confirmed_fields}})[:16]}"
        return {
            "record_id": record_id, "document_id": document_id, "figure_id": str(card["figure_id"]),
            "scope_card_id": card_id, "scope_card_status": str(card.get("matching_status") or card.get("mapping_status")),
            "figure_status": figure_status, "structure_object_id": structure_id if field_statuses["structure_identity"]["status"] == "VERIFIED" else None,
            **values, "footnotes": footnotes_value,
            "confirmed_fields": confirmed_fields, "unresolved_fields": unresolved_fields,
            "field_statuses": field_statuses, "blocking_scope": blocking_scope,
            "evidence_refs": _evidence(card, label_refs, footnote_refs, *[value["evidence_refs"] for value in field_statuses.values()]),
            "record_status": "PARTIAL_VERIFIED", "release_to_partial": True,
            "release_to_graph": False, "release_to_csv_formal": False,
        }
