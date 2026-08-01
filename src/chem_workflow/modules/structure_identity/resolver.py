"""Resolve audited structure identity without requiring reaction topology.

This module is intentionally a join-and-gate layer.  It does not make model
calls, select or edit SMILES, create labels, or release graph / CSV records.
It turns already produced, hash-bound structure evidence into an independent
ConfirmedStructurePool and leaves topology to its own pipeline branch.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import csv
import os
from pathlib import Path
from typing import Any

from chem_workflow.interfaces.base_module import BaseModule, ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.schemas.structure_identity import (
    CONFIRMED_STRUCTURE_POOL_SCHEMA,
    CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME,
    GRAPH_CSV_RELEASE_REPORT_SCHEMA,
    GRAPH_CSV_RELEASE_REPORT_SCHEMA_NAME,
    CONFIRMED_STRUCTURES_EXPORT_REPORT_SCHEMA,
    CONFIRMED_STRUCTURES_EXPORT_REPORT_SCHEMA_NAME,
    REACTION_MAPPING_CANDIDATES_SCHEMA,
    REACTION_MAPPING_CANDIDATES_SCHEMA_NAME,
    STRUCTURE_CONFIRMATION_FINGERPRINTS_SCHEMA,
    STRUCTURE_CONFIRMATION_FINGERPRINTS_SCHEMA_NAME,
    STRUCTURE_IDENTITY_RECOVERY_QUEUE_SCHEMA,
    STRUCTURE_IDENTITY_RECOVERY_QUEUE_SCHEMA_NAME,
    STRUCTURE_IDENTITY_RESOLUTION_SCHEMA,
    STRUCTURE_IDENTITY_RESOLUTION_SCHEMA_NAME,
    STRUCTURE_LABEL_BINDING_SCHEMA,
    STRUCTURE_LABEL_BINDING_SCHEMA_NAME,
)
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.statuses.common import ModuleStatus
from chem_workflow.modules.event_role_identity import (
    build_event_role_identity,
    normalize_reaction_role,
    valid_event_role_identity,
)


IDENTITY_RESOLVER_VERSION = "structure-identity-resolver-1.3.0"
_CROP_PASS = {"CROP_QC_PASS", "CROP_PASS", "PASS"}
_VISUAL_PASS = {"VISUAL_REVIEW_PASS", "VISUAL_CONNECTIVITY_PASS"}
_VISUAL_OUTCOME_PASS = {"VISUAL_EXACT_MATCH", "VISUAL_CONNECTIVITY_MATCH", "VISUAL_STEREO_UNRESOLVED"}
_DIRECT_STABILITY = {"PREPROCESS_STABILITY_PASS", "DUAL_OCSR_EXACT_PASS", "SINGLE_PRIMARY_RDKIT_PARSE_PASS", "SINGLE_OCSR_VISUAL_PASS"}
_CONFLICT_MARKERS = ("CONFLICT", "MISMATCH", "FAILED", "UNAVAILABLE", "REQUIRED")


@dataclass(frozen=True)
class StructureIdentitySettings:
    crop_qc_path: Path
    structure_segments_path: Path
    ocsr_candidates_path: Path
    resolved_structures_path: Path
    validated_structures_path: Path
    visual_structure_review_path: Path
    generator_candidate_store_path: Path | None = None
    stereo_evidence_path: Path | None = None
    structure_label_mapping_path: Path | None = None
    multimodal_mapping_path: Path | None = None
    prior_confirmation_fingerprints_path: Path | None = None
    migration_mode: bool = False
    structure_ids: tuple[str, ...] = ()


def _data(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Expected JSON object: {path}")
    payload = value.get("data", value)
    if not isinstance(payload, dict):
        raise ValueError(f"Expected public data object: {path}")
    return payload, value


def _path_hash(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    return sha256_file(path) if path.is_file() else None


def _strings(value: object) -> list[str]:
    return list(dict.fromkeys(item for item in value if isinstance(item, str) and item)) if isinstance(value, list) else []


def _index(rows: object, key: str) -> dict[str, dict[str, Any]]:
    return {
        str(item[key]): item
        for item in rows if isinstance(item, dict) and isinstance(item.get(key), str) and item[key]
    } if isinstance(rows, list) else {}


def _stereo_records(data: object) -> list[dict[str, Any]]:
    """Return the current append-only stereo records, with legacy read support.

    ``chem_workflow.stereo_evidence`` publishes ``records``.  Older audit
    artifacts used ``structures`` or ``evidence``; accepting them here keeps
    identity recovery read-only, but never upgrades their status by itself.
    """
    if not isinstance(data, dict):
        return []
    for key in ("records", "structures", "evidence"):
        rows = data.get(key)
        if isinstance(rows, list):
            return [item for item in rows if isinstance(item, dict)]
    return []


def _is_real_model(candidate: dict[str, Any], envelope: dict[str, Any]) -> bool:
    if candidate.get("_hash_bound_generator_candidate") is True:
        return (
            candidate.get("candidate_origin") in {"AI_STRUCTURE_GENERATOR", "LOCAL_REPAIR"}
            and candidate.get("candidate_status") == "RDKIT_VALID"
            and isinstance(candidate.get("raw_smiles"), str)
            and _is_sha256(candidate.get("generator_request_sha256"))
            and _is_sha256(candidate.get("generator_receipt_sha256"))
            and _is_sha256(candidate.get("generator_source_crop_sha256"))
        )
    model = str(candidate.get("model") or candidate.get("model_name") or candidate.get("source") or "")
    if not model or "mock" in model.casefold() or candidate.get("mock") is True:
        return False
    raw = candidate.get("raw_smiles") or candidate.get("smiles") or candidate.get("raw_output")
    if not isinstance(raw, str) or not raw.strip():
        return False
    weights = envelope.get("model_weight_sha256")
    return candidate.get("checkpoint_sha256") is not None or candidate.get("checkpoint_hash") is not None or isinstance(weights, dict)


def _all_candidates(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    rows = data.get("targets", data.get("candidates", []))
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if not isinstance(rows, list):
        return result
    for target in rows:
        if not isinstance(target, dict):
            continue
        segment_id = target.get("segment_id") or target.get("structure_object_id")
        candidates = target.get("candidates") if isinstance(target.get("candidates"), list) else [target]
        if not isinstance(segment_id, str):
            continue
        result[segment_id].extend(item for item in candidates if isinstance(item, dict))
    return result


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value.casefold())
    )


def _all_generator_candidates(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Load only current, hash-bound candidate-store entries.

    Generator candidates are not OCSR model outputs and therefore cannot pass
    ``_is_real_model`` using a model checkpoint.  Their equivalent trust
    anchor is the importer-validated request/receipt pair plus the exact
    source crop hash.  This helper only makes such entries visible to the
    identity join; it grants no release authority.
    """

    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rows = data.get("candidate_store", [])
    if not isinstance(rows, list):
        return result
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        segment_id = entry.get("segment_id")
        if not isinstance(segment_id, str) or not segment_id:
            continue
        request_sha256 = entry.get("request_sha256")
        receipt_sha256 = entry.get("receipt_sha256")
        source_crop_sha256 = entry.get("source_crop_sha256")
        if not all(_is_sha256(value) for value in (request_sha256, receipt_sha256, source_crop_sha256)):
            continue
        candidates = entry.get("candidates", [])
        if not isinstance(candidates, list):
            continue
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            if candidate.get("candidate_origin") not in {"AI_STRUCTURE_GENERATOR", "LOCAL_REPAIR"}:
                continue
            if candidate.get("candidate_status") != "RDKIT_VALID":
                continue
            raw_smiles = candidate.get("raw_smiles")
            if not isinstance(raw_smiles, str) or not raw_smiles.strip():
                continue
            current = dict(candidate)
            current.update({
                "model_name": str(candidate["candidate_origin"]),
                # The hash-bound receipt is the immutable candidate source
                # fingerprint used where an OCSR checkpoint hash would
                # otherwise appear.
                "checkpoint_sha256": str(receipt_sha256),
                "generator_request_sha256": str(request_sha256),
                "generator_receipt_sha256": str(receipt_sha256),
                "generator_source_crop_sha256": str(source_crop_sha256),
                "_hash_bound_generator_candidate": True,
            })
            result[segment_id].append(current)
    return result


def _visual_pass(row: dict[str, Any] | None) -> bool:
    if not isinstance(row, dict):
        return False
    if "connectivity_review_status" in row:
        return (
            row.get("visual_review_validation_status") == "VALID"
            and row.get("connectivity_review_status") == "CONNECTIVITY_VISUAL_PASS"
        )
    if row.get("review_status") not in _VISUAL_PASS:
        return False
    if row.get("visual_outcome") not in _VISUAL_OUTCOME_PASS:
        return False
    checks = (
        "scaffold_match", "atom_elements_match", "substituent_identity_match",
        "substituent_position_match", "bond_order_match", "aromaticity_match",
        "charge_match", "component_count_match", "abbreviation_match",
    )
    return all(row.get(check) is True for check in checks)


def _model_conflict(resolved: dict[str, Any] | None) -> bool:
    if not isinstance(resolved, dict):
        return True
    status = str(resolved.get("comparison_status") or "")
    return bool(status) and any(marker in status for marker in _CONFLICT_MARKERS)


def _evidence(status: str, ref: str, note: str) -> dict[str, Any]:
    return {
        "evidence_id": f"structure-identity:{sha256_value([status, ref, note])[:16]}",
        "producer": "structure_identity_resolver",
        "source_type": status,
        "source_ref": ref,
        "source_hash": None,
        "page": None,
        "bbox": None,
        "field_paths": ["data.structures"],
        "notes": note,
    }


def _write_confirmed_structures_csv(path: Path, records: list[dict[str, Any]]) -> None:
    """Write only independently confirmed structures as an explicit UTF-8 sidecar.

    This is a structure-identity delivery, not the formal reaction CSV.  It
    deliberately contains explicit non-release flags in every row so a
    downstream consumer cannot mistake it for an AHO export.
    """

    columns = [
        "structure_object_id", "compound_label", "canonical_smiles", "isomeric_smiles",
        "connectivity_status", "stereo_status", "structure_identity_status",
        "source_crop_path", "source_crop_sha256", "model_name", "selected_candidate_id",
        "model_raw_output", "model_checkpoint_sha256", "rdkit_validation_status",
        "rdkit_render_path", "rdkit_render_sha256", "visual_review_status",
        "visual_review_outcome", "confirmation_fingerprint", "evidence_refs",
        "release_to_structure_output", "release_to_graph", "release_to_formal_csv",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", errors="strict", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="raise")
        writer.writeheader()
        for record in records:
            writer.writerow({
                key: ";".join(record.get(key, [])) if key == "evidence_refs" else record.get(key)
                for key in columns
            })
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


class StructureIdentityResolver(BaseModule):
    """Build a non-releasing pool from independent structure evidence."""

    stage_id = "structure_identity"
    producer_module = "structure_identity_resolver"
    producer_version = IDENTITY_RESOLVER_VERSION
    schema_name = STRUCTURE_IDENTITY_RESOLUTION_SCHEMA_NAME
    output_schema = STRUCTURE_IDENTITY_RESOLUTION_SCHEMA
    public_artifact_filename = "structure_identity_resolution.json"

    def __init__(self, settings: StructureIdentitySettings) -> None:
        self.settings = settings

    def empty_data(self) -> dict[str, Any]:
        return {
            "document_id": "unavailable", "resolver_version": IDENTITY_RESOLVER_VERSION, "mode": "MIGRATION" if self.settings.migration_mode else "PRODUCTION",
            "structures": [], "crop_ready_count": 0, "structure_identity_confirmed_count": 0,
            "connectivity_only_count": 0, "stereo_unresolved_count": 0,
            "evidence_recovery_required_count": 0, "visual_mismatch_count": 0,
            "stale_confirmation_count": 0, "confirmed_without_label_count": 0,
            "structure_output_confirmed_count": 0, "release_to_structure_output": False,
            "false_release_count": 0, "outputs": {},
        }

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        declared: dict[str, Path | None] = {
            "crop_qc": self.settings.crop_qc_path,
            "structure_segments": self.settings.structure_segments_path,
            "ocsr_candidates": self.settings.ocsr_candidates_path,
            "generator_candidate_store": self.settings.generator_candidate_store_path,
            "resolved_structures": self.settings.resolved_structures_path,
            "validated_structures": self.settings.validated_structures_path,
            "visual_structure_review": self.settings.visual_structure_review_path,
            "stereo_evidence": self.settings.stereo_evidence_path,
            "structure_label_mapping": self.settings.structure_label_mapping_path,
            "multimodal_mapping": self.settings.multimodal_mapping_path,
            "prior_confirmation_fingerprints": self.settings.prior_confirmation_fingerprints_path,
        }
        paths = {name: path.resolve() for name, path in declared.items() if path is not None}
        for name, path in paths.items():
            if not path.is_file():
                raise FileNotFoundError(f"{name} public JSON does not exist: {path}")
        source_with_envelopes = {name: _data(path) for name, path in paths.items()}
        source = {name: value[0] for name, value in source_with_envelopes.items()}
        envelopes = {name: value[1] for name, value in source_with_envelopes.items()}
        document_ids = {
            str(value["document_id"])
            for value in source.values()
            if isinstance(value.get("document_id"), str) and value["document_id"]
        }
        if len(document_ids) != 1:
            raise ValueError("Structure identity inputs must share exactly one document_id.")
        document_id = document_ids.pop()

        crops = _index(source["crop_qc"].get("crops", []), "segment_id")
        segments = _index(source["structure_segments"].get("segments", []), "segment_id")
        figures = _index(source["structure_segments"].get("figures", []), "figure_id")
        resolved = _index(source["resolved_structures"].get("resolved_structures", source["resolved_structures"].get("structures", [])), "structure_id")
        validated = _index(source["validated_structures"].get("validated_structures", source["validated_structures"].get("structures", [])), "structure_id")
        reviews = _index(source["visual_structure_review"].get("reviews", []), "structure_id")
        candidates_by_segment = _all_candidates(source["ocsr_candidates"])
        if "generator_candidate_store" in source:
            for segment_id, candidates in _all_generator_candidates(source["generator_candidate_store"]).items():
                candidates_by_segment[segment_id].extend(candidates)
        stereo_by_structure = _index(_stereo_records(source.get("stereo_evidence")), "structure_id")
        bindings = self._bindings(source, segments, resolved, crops)
        prior = self._prior_fingerprints(source.get("prior_confirmation_fingerprints", {}))

        all_ids = sorted(set(resolved) | set(validated) | {f"structure:{segment_id}" for segment_id in crops})
        if self.settings.structure_ids:
            wanted = set(self.settings.structure_ids)
            all_ids = [structure_id for structure_id in all_ids if structure_id in wanted]

        records: list[dict[str, Any]] = []
        recovery_queue: list[dict[str, Any]] = []
        provenance: list[dict[str, Any]] = []
        issues: list[dict[str, Any]] = []
        for structure_id in all_ids:
            resolved_row = resolved.get(structure_id)
            validated_row = validated.get(structure_id)
            segment_id = str((resolved_row or validated_row or {}).get("segment_id") or structure_id.removeprefix("structure:"))
            record, recoveries, local_issues = self._resolve_one(
                document_id=document_id,
                structure_id=structure_id,
                segment_id=segment_id,
                crop=crops.get(segment_id),
                segment=segments.get(segment_id),
                figure=figures.get(str((segments.get(segment_id) or {}).get("figure_id") or "")),
                candidates=candidates_by_segment.get(segment_id, []),
                candidate_envelope=envelopes["ocsr_candidates"],
                resolved=resolved_row,
                validated=validated_row,
                review=reviews.get(structure_id),
                stereo=stereo_by_structure.get(structure_id),
                binding=bindings.get(structure_id),
                prior_fingerprint=prior.get(structure_id),
            )
            records.append(record)
            recovery_queue.extend(recoveries)
            local_ref = f"structure:{structure_id}"
            provenance.append(_evidence("STRUCTURE_IDENTITY_RESOLUTION", local_ref, record["structure_identity_status"]))
            issues.extend(local_issues)

        context.prepare()
        artifact_dir = context.artifact_dir / self.stage_id
        output_paths = {
            "confirmed_structure_pool": artifact_dir / "confirmed_structure_pool.json",
            "structure_confirmation_fingerprints": artifact_dir / "structure_confirmation_fingerprints.json",
            "structure_identity_recovery_queue": artifact_dir / "structure_identity_recovery_queue.json",
            "structure_label_binding": artifact_dir / "structure_label_binding.json",
            "reaction_mapping_candidates": artifact_dir / "reaction_mapping_candidates.json",
            "graph_csv_release_report": artifact_dir / "graph_csv_release_report.json",
            "confirmed_structures_csv": artifact_dir / "confirmed_structures.csv",
            "confirmed_structures_export_report": artifact_dir / "confirmed_structures_export_report.json",
            "structure_identity_resolution": artifact_dir / "structure_identity_resolution.json",
        }
        pool = [item for item in records if item["structure_identity_status"] in {"STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"}]
        structure_output_records = [item for item in records if item["release_to_structure_output"] is True]
        _write_confirmed_structures_csv(output_paths["confirmed_structures_csv"], structure_output_records)
        fingerprint_rows = [{
            "structure_id": item["structure_object_id"], "confirmation_fingerprint": item["confirmation_fingerprint"],
            "confirmation_status": item["confirmation_status"], "input_components": item["confirmation_fingerprint_inputs"],
        } for item in records]
        binding_rows = [self._binding_projection(item) for item in records]
        mapping_rows = [self._mapping_projection(item) for item in records]
        release_report = self._release_report(document_id, records, mapping_rows)
        sidecars = {
            "confirmed_structure_pool": (CONFIRMED_STRUCTURE_POOL_SCHEMA_NAME, CONFIRMED_STRUCTURE_POOL_SCHEMA, {
                "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION, "structures": pool,
                "status_summary": dict(sorted(Counter(item["structure_identity_status"] for item in records).items())),
                "release_to_graph": False, "release_to_csv": False, "false_release_count": 0,
            }),
            "confirmed_structures_export_report": (CONFIRMED_STRUCTURES_EXPORT_REPORT_SCHEMA_NAME, CONFIRMED_STRUCTURES_EXPORT_REPORT_SCHEMA, {
                "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION,
                "csv_path": str(output_paths["confirmed_structures_csv"].resolve()),
                "csv_sha256": sha256_file(output_paths["confirmed_structures_csv"]),
                "row_count": len(structure_output_records),
                "status_summary": dict(sorted(Counter(item["structure_identity_status"] for item in records).items())),
                "release_to_structure_output": bool(structure_output_records),
                "release_to_graph": False, "release_to_formal_csv": False, "false_release_count": 0,
            }),
            "structure_confirmation_fingerprints": (STRUCTURE_CONFIRMATION_FINGERPRINTS_SCHEMA_NAME, STRUCTURE_CONFIRMATION_FINGERPRINTS_SCHEMA, {
                "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION, "fingerprints": fingerprint_rows,
                "stale_structure_ids": [item["structure_object_id"] for item in records if item["confirmation_status"] == "STRUCTURE_CONFIRMATION_STALE"],
                "release_to_graph": False, "release_to_csv": False,
            }),
            "structure_identity_recovery_queue": (STRUCTURE_IDENTITY_RECOVERY_QUEUE_SCHEMA_NAME, STRUCTURE_IDENTITY_RECOVERY_QUEUE_SCHEMA, {
                "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION, "queue": recovery_queue,
                "allowed_actions": ["RECROP", "SECONDARY_MODEL", "SYMBOL_DEFINITION", "STEREO_EVIDENCE", "TARGETED_VISUAL_REVIEW"],
                "release_to_graph": False, "release_to_csv": False,
            }),
            "structure_label_binding": (STRUCTURE_LABEL_BINDING_SCHEMA_NAME, STRUCTURE_LABEL_BINDING_SCHEMA, {
                "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION, "bindings": binding_rows,
                "status_summary": dict(sorted(Counter(item["label_binding_status"] for item in binding_rows).items())),
                "release_to_mapping": all(item["release_to_mapping"] for item in binding_rows) if binding_rows else False,
                "release_to_graph": False, "release_to_csv": False,
            }),
            "reaction_mapping_candidates": (REACTION_MAPPING_CANDIDATES_SCHEMA_NAME, REACTION_MAPPING_CANDIDATES_SCHEMA, {
                "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION, "candidates": mapping_rows,
                "status_summary": dict(sorted(Counter(item["reaction_mapping_status"] for item in mapping_rows).items())),
                "release_to_graph": False, "release_to_csv": False,
            }),
            "graph_csv_release_report": (GRAPH_CSV_RELEASE_REPORT_SCHEMA_NAME, GRAPH_CSV_RELEASE_REPORT_SCHEMA, release_report),
        }
        for output_name, (schema_name, schema, data) in sidecars.items():
            artifact = make_artifact(
                schema_name=schema_name, run_id=context.run_id, stage_id=self.stage_id,
                status=ModuleStatus.REVIEW_REQUIRED if records else ModuleStatus.NO_DATA, data=data,
                producer_module=self.producer_module, producer_version=self.producer_version,
                input_fingerprints={name: sha256_file(path) for name, path in paths.items()},
                config_fingerprints={}, model_weight_sha256={}, provenance=provenance,
            )
            validate_artifact(artifact, schema)
            atomic_write_json(output_paths[output_name], artifact)

        counts = Counter(item["structure_identity_status"] for item in records)
        recovery_count = sum(item["evidence_recovery_required"] for item in records)
        visual_mismatch_count = sum("VISUAL_STRUCTURE_MISMATCH" in item["identity_issues"] for item in records)
        stale_count = sum(item["confirmation_status"] == "STRUCTURE_CONFIRMATION_STALE" for item in records)
        data = {
            "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION,
            "mode": "MIGRATION" if self.settings.migration_mode else "PRODUCTION",
            "structures": records,
            "crop_ready_count": sum(item["crop_status"] == "CROP_QC_PASS" for item in records),
            "structure_identity_confirmed_count": counts["STRUCTURE_IDENTITY_CONFIRMED"],
            "connectivity_only_count": counts["STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"],
            "stereo_unresolved_count": sum(item["stereo_status"] == "STEREO_UNRESOLVED" for item in records),
            "evidence_recovery_required_count": recovery_count,
            "visual_mismatch_count": visual_mismatch_count,
            "stale_confirmation_count": stale_count,
            "confirmed_without_label_count": sum(item["structure_identity_status"] in {"STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"} and item["label_binding_status"] != "LABEL_BINDING_CONFIRMED" for item in records),
            "structure_output_confirmed_count": len(structure_output_records),
            "release_to_structure_output": bool(structure_output_records),
            "false_release_count": 0,
            "outputs": {name: str(path.resolve()) for name, path in output_paths.items()},
        }
        module_status = ModuleStatus.SUCCESS if records and not recovery_queue and not stale_count else ModuleStatus.REVIEW_REQUIRED if records else ModuleStatus.NO_DATA
        return ModuleExecution(
            status=module_status, data=data, provenance=provenance, issues=issues,
            metrics={"structure_count": len(records), "confirmed_pool_count": len(pool), "structure_output_confirmed_count": len(structure_output_records), "recovery_queue_count": len(recovery_queue), "false_release_count": 0},
        )

    def _resolve_one(self, *, document_id: str, structure_id: str, segment_id: str, crop: dict[str, Any] | None,
                     segment: dict[str, Any] | None, figure: dict[str, Any] | None, candidates: list[dict[str, Any]], candidate_envelope: dict[str, Any],
                     resolved: dict[str, Any] | None, validated: dict[str, Any] | None, review: dict[str, Any] | None,
                     stereo: dict[str, Any] | None, binding: dict[str, Any] | None, prior_fingerprint: dict[str, Any] | None) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        crop_path = (crop or {}).get("selected_crop_path") or (segment or {}).get("structure_crop_path")
        crop_hash = _path_hash(crop_path) or ((crop or {}).get("selected_crop_sha256") if isinstance((crop or {}).get("selected_crop_sha256"), str) else None)
        crop_pass = isinstance(crop, dict) and (str(crop.get("status") or "") in _CROP_PASS or crop.get("release_to_ocsr") is True)
        real_candidates = [item for item in candidates if _is_real_model(item, candidate_envelope)]
        selected_id = (resolved or {}).get("selected_candidate_id")
        selected_candidate = next((item for item in real_candidates if item.get("candidate_id") == selected_id), None)
        if selected_candidate is None and len(real_candidates) == 1:
            selected_candidate = real_candidates[0]
        raw_smiles = (resolved or {}).get("selected_smiles") or (selected_candidate or {}).get("raw_smiles") or (selected_candidate or {}).get("smiles")
        canonical = (validated or {}).get("canonical_smiles_connectivity") or (validated or {}).get("canonical_smiles") or (validated or {}).get("canonical_smiles_isomeric")
        isomeric = (validated or {}).get("canonical_smiles_isomeric")
        rdkit_pass = isinstance(validated, dict) and validated.get("parse_pass") is True and validated.get("sanitize_pass") is True and validated.get("release_connectivity") is True and isinstance(canonical, str)
        stability_status = str((resolved or {}).get("preprocess_stability_status") or (resolved or {}).get("comparison_status") or "")
        generator_candidate_stable = (
            stability_status == "SINGLE_VALID_CANDIDATE"
            and isinstance(selected_candidate, dict)
            and selected_candidate.get("_hash_bound_generator_candidate") is True
        )
        stable = (stability_status in _DIRECT_STABILITY or generator_candidate_stable) and not _model_conflict(resolved)
        visual_ok = _visual_pass(review)
        render_path = (review or {}).get("rendered_structure_path")
        render_hash = _path_hash(render_path)
        source_figure = (segment or {}).get("source_figure_path") or (segment or {}).get("figure_image_path") or (figure or {}).get("image_path")
        page_number = (segment or {}).get("page_number")
        bbox = (segment or {}).get("bbox_figure") or (segment or {}).get("bbox")
        review_input_hash = sha256_value({"crop": crop_hash, "render": render_hash, "review_bundle": _path_hash((review or {}).get("review_bundle_path"))}) if crop_hash and render_hash else None
        review_result = {key: (review or {}).get(key) for key in (
            "review_status", "visual_outcome", "connectivity_review_status", "stereo_review_status",
            "depiction_equivalence_status", "visual_review_validation_status", "scaffold_match",
            "atom_elements_match", "substituent_identity_match", "substituent_position_match",
            "bond_order_match", "aromaticity_match", "charge_match", "component_count_match",
            "abbreviation_match", "stereo_match", "mismatch_categories", "mismatch_evidence",
        )}
        stereo_evidence_result = (
            {
                "available": True,
                "stereo_status": (stereo or {}).get("stereo_status"),
                "evidence_status": (stereo or {}).get("evidence_status"),
                "binding_status": (stereo or {}).get("binding_status"),
                "release_stereo": (stereo or {}).get("release_stereo"),
                "release_to_graph": (stereo or {}).get("release_to_graph"),
                "release_to_csv": (stereo or {}).get("release_to_csv"),
                "evidence_refs": _strings((stereo or {}).get("evidence_refs")),
            }
            if isinstance(stereo, dict)
            else {"available": False}
        )
        model_raw_output = (selected_candidate or {}).get("raw_output") or (selected_candidate or {}).get("raw_smiles") or (selected_candidate or {}).get("smiles")
        rdkit_version = (validated or {}).get("rdkit_version") or ((validated or {}).get("provenance") or {}).get("rdkit_version")
        fingerprint_inputs = {
            "source_crop_sha256": crop_hash, "selected_candidate_id": selected_id,
            "selected_raw_model_output": model_raw_output, "canonical_smiles": canonical,
            "rdkit_version": rdkit_version, "rdkit_render_sha256": render_hash,
            "visual_review_input_sha256": review_input_hash, "visual_review_result": review_result,
            "stereo_evidence_result": stereo_evidence_result,
        }
        fingerprint = sha256_value(fingerprint_inputs) if all(value is not None for value in fingerprint_inputs.values()) else None
        identity_issues: list[str] = []
        if not crop_pass: identity_issues.append("CROP_QC_NOT_PASSED")
        if not isinstance(crop_path, str) or not crop_hash: identity_issues.append("CROP_PROVENANCE_INCOMPLETE")
        if not real_candidates: identity_issues.append("GENUINE_OCSR_OUTPUT_MISSING")
        if not isinstance(raw_smiles, str) or not raw_smiles: identity_issues.append("SELECTED_RAW_SMILES_MISSING")
        if not rdkit_pass: identity_issues.append("RDKIT_VALIDATION_FAILED")
        if not stable: identity_issues.append("PREPROCESS_OR_MODEL_CONFLICT")
        if not visual_ok: identity_issues.append("VISUAL_STRUCTURE_MISMATCH")
        if not isinstance(render_path, str) or not render_hash: identity_issues.append("RDKIT_RENDER_PROVENANCE_INCOMPLETE")
        if source_figure is None or page_number is None or bbox is None: identity_issues.append("SOURCE_COORDINATE_PROVENANCE_INCOMPLETE")
        if not isinstance(rdkit_version, str) or not review_input_hash or fingerprint is None: identity_issues.append("MINIMUM_PROVENANCE_INCOMPLETE")

        connectivity_status = "CONNECTIVITY_CONFIRMED" if rdkit_pass and visual_ok else "CONNECTIVITY_CONFLICT" if rdkit_pass and not visual_ok else "CONNECTIVITY_UNRESOLVED"
        source_stereo = str((stereo or {}).get("stereo_status") or (validated or {}).get("stereo_status") or "STEREO_UNRESOLVED")
        stereo_evidence_confirmed = (
            isinstance(stereo, dict)
            and stereo.get("release_stereo") is True
            and stereo.get("evidence_status") == "EVIDENCE_CONFIRMED"
            and source_stereo in {
                "STEREO_CONFIRMED", "STEREO_TEXT_CONFIRMED", "STEREO_IMAGE_CONFIRMED",
                "STEREO_TEXT_IMAGE_CONFIRMED", "STEREO_XRAY_CONFIRMED", "STEREO_NOT_APPLICABLE",
            }
        )
        if source_stereo in {"STEREO_NOT_APPLICABLE"}:
            stereo_status = "STEREO_NOT_APPLICABLE"
        elif stereo_evidence_confirmed and (review or {}).get("stereo_match") is True:
            stereo_status = "STEREO_CONFIRMED"
        elif source_stereo in {"STEREO_CONFLICT", "CONFLICT"}:
            stereo_status = "STEREO_CONFLICT"
        else:
            stereo_status = "STEREO_UNRESOLVED"
        structural_failures = [issue for issue in identity_issues if issue not in {"SOURCE_COORDINATE_PROVENANCE_INCOMPLETE", "MINIMUM_PROVENANCE_INCOMPLETE"}]
        migration_provenance_failure = self.settings.migration_mode and any(issue in identity_issues for issue in {"SOURCE_COORDINATE_PROVENANCE_INCOMPLETE", "MINIMUM_PROVENANCE_INCOMPLETE"})
        if migration_provenance_failure:
            identity_status = "STRUCTURE_IDENTITY_REVIEW_REQUIRED"
            confirmation_status = "STRUCTURE_CONFIRMATION_MIGRATION_REVIEW_REQUIRED"
        elif structural_failures or any(issue in identity_issues for issue in {"SOURCE_COORDINATE_PROVENANCE_INCOMPLETE", "MINIMUM_PROVENANCE_INCOMPLETE"}):
            identity_status = "STRUCTURE_IDENTITY_REVIEW_REQUIRED"
            confirmation_status = "NOT_CONFIRMED"
        elif stereo_status in {"STEREO_UNRESOLVED", "STEREO_CONFLICT"}:
            identity_status = "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"
            confirmation_status = "STRUCTURE_CONFIRMATION_CURRENT"
        else:
            identity_status = "STRUCTURE_IDENTITY_CONFIRMED"
            confirmation_status = "STRUCTURE_CONFIRMATION_CURRENT"
        if prior_fingerprint and fingerprint and prior_fingerprint.get("confirmation_fingerprint") != fingerprint:
            confirmation_status = "STRUCTURE_CONFIRMATION_STALE"
            identity_status = "STRUCTURE_IDENTITY_REVIEW_REQUIRED"
            identity_issues.append("STRUCTURE_CONFIRMATION_STALE")

        label_status = str((binding or {}).get("label_binding_status") or "LABEL_BINDING_UNRESOLVED")
        if label_status not in {
            "LABEL_BINDING_CONFIRMED",
            "LABEL_NOT_APPLICABLE",
            "LABEL_BINDING_UNRESOLVED",
            "LABEL_BINDING_CONFLICT",
        }:
            label_status = "LABEL_BINDING_UNRESOLVED"
        role_status = str((binding or {}).get("reaction_role_status") or "ROLE_UNRESOLVED")
        template_status = str((binding or {}).get("template_membership_status") or "TEMPLATE_MEMBERSHIP_UNRESOLVED")
        direction_status = str((binding or {}).get("direction_status") or "DIRECTION_UNRESOLVED")
        release_connectivity = identity_status in {"STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"} and connectivity_status == "CONNECTIVITY_CONFIRMED"
        release_stereo = identity_status == "STRUCTURE_IDENTITY_CONFIRMED" and stereo_status in {"STEREO_CONFIRMED", "STEREO_NOT_APPLICABLE"}
        event_role_identity = (binding or {}).get("event_role_identity")
        has_event_role_binding = (
            label_status == "LABEL_NOT_APPLICABLE"
            and valid_event_role_identity(event_role_identity, source_crop_sha256=crop_hash)
        )
        release_to_mapping = (
            identity_status == "STRUCTURE_IDENTITY_CONFIRMED"
            and (label_status == "LABEL_BINDING_CONFIRMED" or has_event_role_binding)
        )
        # A connectivity-only result is still useful as an independently
        # verified structure delivery: it has a real OCSR provenance, an
        # RDKit-normalised connectivity graph, and a blind crop-vs-depiction
        # pass.  It remains explicitly non-isomeric and queued for stereo
        # recovery, so this is never a substitute for a graph/CSV release.
        release_to_structure_output = (
            identity_status in {"STRUCTURE_IDENTITY_CONFIRMED", "STRUCTURE_IDENTITY_CONNECTIVITY_ONLY"}
            and connectivity_status == "CONNECTIVITY_CONFIRMED"
        )
        recovery_queue: list[dict[str, Any]] = []
        action_by_issue = {
            "CROP_QC_NOT_PASSED": "RECROP", "CROP_PROVENANCE_INCOMPLETE": "RECROP",
            "GENUINE_OCSR_OUTPUT_MISSING": "SECONDARY_MODEL", "SELECTED_RAW_SMILES_MISSING": "SECONDARY_MODEL",
            "RDKIT_VALIDATION_FAILED": "SECONDARY_MODEL", "PREPROCESS_OR_MODEL_CONFLICT": "SECONDARY_MODEL",
            "VISUAL_STRUCTURE_MISMATCH": "TARGETED_VISUAL_REVIEW", "RDKIT_RENDER_PROVENANCE_INCOMPLETE": "TARGETED_VISUAL_REVIEW",
            "MINIMUM_PROVENANCE_INCOMPLETE": "MIGRATION_EVIDENCE_AUDIT", "SOURCE_COORDINATE_PROVENANCE_INCOMPLETE": "MIGRATION_EVIDENCE_AUDIT",
            "STRUCTURE_CONFIRMATION_STALE": "RECONFIRM_STRUCTURE_IDENTITY",
        }
        for issue in identity_issues:
            recovery_queue.append({
                "structure_object_id": structure_id, "segment_id": segment_id, "status": "EVIDENCE_RECOVERY_REQUIRED",
                "reason": issue, "required_next_action": action_by_issue.get(issue, "TARGETED_VISUAL_REVIEW"),
                "evidence_refs": _strings((resolved or {}).get("evidence_refs")) + _strings((validated or {}).get("evidence_refs")),
                "release_to_graph": False, "release_to_csv": False,
            })
        if stereo_status in {"STEREO_UNRESOLVED", "STEREO_CONFLICT"} and not identity_issues:
            recovery_queue.append({
                "structure_object_id": structure_id, "segment_id": segment_id, "status": "EVIDENCE_RECOVERY_REQUIRED",
                "reason": stereo_status, "required_next_action": "STEREO_EVIDENCE",
                "evidence_refs": _strings((validated or {}).get("evidence_refs")), "release_to_graph": False, "release_to_csv": False,
            })
        record = {
            "confirmed_structure_id": f"confirmed:{structure_id}", "document_id": document_id,
            "figure_id": (segment or {}).get("figure_id"), "structure_object_id": structure_id, "segment_id": segment_id,
            "source_crop_path": crop_path, "source_crop_sha256": crop_hash, "model_input_role": "structure_crop",
            "source_figure_path": source_figure, "page_number": page_number, "source_bbox": bbox,
            "model_outputs": [{"candidate_id": item.get("candidate_id"), "model": item.get("model") or item.get("model_name"), "raw_smiles": item.get("raw_smiles") or item.get("smiles"), "raw_output": item.get("raw_output"), "checkpoint_sha256": item.get("checkpoint_sha256") or item.get("checkpoint_hash")} for item in real_candidates],
            "selected_candidate_id": selected_id, "raw_smiles": raw_smiles, "canonical_smiles": canonical,
            "isomeric_smiles": isomeric if release_stereo else None,
            "model_name": (selected_candidate or {}).get("model") or (selected_candidate or {}).get("model_name"),
            "model_raw_output": model_raw_output,
            "model_checkpoint_sha256": (selected_candidate or {}).get("checkpoint_sha256") or (selected_candidate or {}).get("checkpoint_hash"),
            "rdkit_validation_status": "RDKIT_VALIDATION_PASS" if rdkit_pass else "RDKIT_VALIDATION_FAILED",
            "visual_review_status": (review or {}).get("review_status") or "VISUAL_REVIEW_INCOMPLETE",
            "visual_review_outcome": (review or {}).get("visual_outcome"),
            "crop_status": "CROP_QC_PASS" if crop_pass else "CROP_QC_FAILED",
            "connectivity_status": connectivity_status, "stereo_status": stereo_status,
            "stereo_evidence_status": (stereo or {}).get("evidence_status") if isinstance(stereo, dict) else None,
            "stereo_evidence_ref": str(self.settings.stereo_evidence_path) if isinstance(stereo, dict) and self.settings.stereo_evidence_path else None,
            "structure_identity_status": identity_status, "confirmation_status": confirmation_status,
            "label_binding_status": label_status, "reaction_role_status": role_status,
            "compound_label": (binding or {}).get("compound_label") if isinstance((binding or {}).get("compound_label"), str) else None,
            "identity_binding_type": (binding or {}).get("identity_binding_type"),
            "event_role_identity": event_role_identity if isinstance(event_role_identity, dict) else None,
            "template_membership_status": template_status, "direction_status": direction_status,
            "reaction_mapping_status": "MAPPING_CANDIDATE_READY" if release_to_mapping else "MAPPING_BLOCKED",
            "rdkit_validation_ref": str(self.settings.validated_structures_path), "rdkit_render_path": render_path,
            "rdkit_render_sha256": render_hash, "visual_review_ref": str(self.settings.visual_structure_review_path),
            "confirmation_fingerprint": fingerprint, "confirmation_fingerprint_inputs": fingerprint_inputs,
            "structure_output_status": (
                "STRUCTURE_OUTPUT_CONFIRMED"
                if identity_status == "STRUCTURE_IDENTITY_CONFIRMED"
                else "STRUCTURE_OUTPUT_CONNECTIVITY_ONLY"
                if release_to_structure_output
                else "EVIDENCE_RECOVERY_REQUIRED"
            ),
            "identity_issues": list(dict.fromkeys(identity_issues)), "evidence_recovery_required": bool(recovery_queue),
            "release_connectivity": release_connectivity, "release_stereo": release_stereo,
            "release_to_mapping": release_to_mapping, "release_to_structure_output": release_to_structure_output,
            "release_to_graph": False, "release_to_csv": False, "release_to_formal_csv": False,
            "evidence_refs": list(dict.fromkeys([*_strings((resolved or {}).get("evidence_refs")), *_strings((validated or {}).get("evidence_refs")), *_strings((review or {}).get("evidence_refs")), *_strings((stereo or {}).get("evidence_refs")), *_strings((binding or {}).get("evidence_refs"))])),
        }
        issues = [{"code": issue, "message": "Structure identity is retained separately from topology and requires the recorded recovery action.", "severity": "WARNING", "details": {"structure_id": structure_id}} for issue in identity_issues]
        return record, recovery_queue, issues

    @staticmethod
    def _prior_fingerprints(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
        rows = data.get("fingerprints", data.get("structures", []))
        return _index(rows, "structure_id") if isinstance(rows, list) else {}

    @staticmethod
    def _bindings(
        source: dict[str, dict[str, Any]],
        segments: dict[str, dict[str, Any]],
        resolved: dict[str, dict[str, Any]],
        crops: dict[str, dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for key in ("structure_label_mapping", "multimodal_mapping"):
            value = source.get(key, {})
            candidates = value.get("mappings", value.get("structure_label_mappings", []))
            if isinstance(candidates, list): rows.extend(item for item in candidates if isinstance(item, dict))
        by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for structure_id, resolved_row in resolved.items():
            segment = segments.get(str(resolved_row.get("segment_id")))
            object_id = segment.get("figure_object_id") if isinstance(segment, dict) else None
            for row in rows:
                if row.get("structure_object_id") in {structure_id, resolved_row.get("segment_id")} or object_id is not None and row.get("figure_object_id") == object_id:
                    by_id[structure_id].append(row)
        result: dict[str, dict[str, Any]] = {}
        for structure_id, matches in by_id.items():
            labels = {str(item.get("compound_label")) for item in matches if isinstance(item.get("compound_label"), str) and item.get("compound_label")}
            if len(labels) == 1 and len(matches) == 1:
                item = matches[0]
                role = str(item.get("reaction_role") or "").upper()
                result[structure_id] = {
                    "label_binding_status": "LABEL_BINDING_CONFIRMED",
                    "compound_label": next(iter(labels)),
                    "reaction_role_status": f"{role}_ROLE_CONFIRMED" if role in {"REACTANT", "PRODUCT", "INTERMEDIATE"} else "ROLE_UNRESOLVED",
                    "template_membership_status": item.get("template_membership_status") or "TEMPLATE_MEMBERSHIP_UNRESOLVED",
                    "direction_status": item.get("direction_status") or "DIRECTION_UNRESOLVED",
                    "evidence_refs": _strings(item.get("evidence_refs")),
                }
            elif matches:
                result[structure_id] = {"label_binding_status": "LABEL_BINDING_CONFLICT", "reaction_role_status": "ROLE_CONFLICT", "template_membership_status": "TEMPLATE_MEMBERSHIP_UNRESOLVED", "direction_status": "DIRECTION_UNRESOLVED"}
        for structure_id, resolved_row in resolved.items():
            if structure_id in result:
                continue
            segment_id = str(resolved_row.get("segment_id") or "")
            segment = segments.get(segment_id)
            crop = crops.get(segment_id)
            if not isinstance(segment, dict) or not isinstance(crop, dict):
                continue
            crop_hash = crop.get("selected_crop_sha256")
            if not isinstance(crop_hash, str):
                crop_path = crop.get("selected_crop_path")
                crop_hash = _path_hash(crop_path) if isinstance(crop_path, str) else None
            identity = build_event_role_identity(
                structure_id=structure_id,
                segment_id=segment_id,
                source_crop_sha256=crop_hash if isinstance(crop_hash, str) else None,
                sources=(segment, resolved_row),
            )
            if not valid_event_role_identity(identity, source_crop_sha256=crop_hash if isinstance(crop_hash, str) else None):
                continue
            role = normalize_reaction_role(identity.get("reaction_role"))
            result[structure_id] = {
                "label_binding_status": "LABEL_NOT_APPLICABLE",
                "compound_label": None,
                "reaction_role_status": (
                    f"{role}_ROLE_CONFIRMED"
                    if role is not None
                    else "ROLE_DEFERRED_TO_REACTION_TOPOLOGY"
                ),
                "template_membership_status": segment.get("template_membership_status") or "TEMPLATE_MEMBERSHIP_UNRESOLVED",
                "direction_status": segment.get("direction_status") or "DIRECTION_UNRESOLVED",
                "identity_binding_type": identity["identity_type"],
                "event_role_identity": identity,
                "evidence_refs": list(dict.fromkeys([
                    *_strings(segment.get("provenance_ids")),
                    *_strings(segment.get("evidence_refs")),
                    *_strings(resolved_row.get("evidence_refs")),
                ])),
            }
        return result

    @staticmethod
    def _binding_projection(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "structure_object_id": item["structure_object_id"], "confirmed_structure_id": item["confirmed_structure_id"],
            "compound_label": item.get("compound_label"), "label_binding_status": item["label_binding_status"],
            "identity_binding_type": item.get("identity_binding_type"),
            "event_role_identity": item.get("event_role_identity"),
            "reaction_role_status": item["reaction_role_status"], "template_membership_status": item["template_membership_status"],
            "direction_status": item["direction_status"], "release_to_mapping": item["release_to_mapping"],
            "release_to_graph": False, "release_to_csv": False, "evidence_refs": item["evidence_refs"],
        }

    @staticmethod
    def _mapping_projection(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "structure_object_id": item["structure_object_id"], "confirmed_structure_id": item["confirmed_structure_id"],
            "reaction_mapping_status": item["reaction_mapping_status"], "identity_status": item["structure_identity_status"],
            "label_binding_status": item["label_binding_status"], "reaction_role_status": item["reaction_role_status"],
            "identity_binding_type": item.get("identity_binding_type"),
            "event_role_identity": item.get("event_role_identity"),
            "template_membership_status": item["template_membership_status"], "direction_status": item["direction_status"],
            "release_to_graph": False, "release_to_csv": False, "evidence_refs": item["evidence_refs"],
        }

    @staticmethod
    def _release_report(document_id: str, records: list[dict[str, Any]], mappings: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "document_id": document_id, "resolver_version": IDENTITY_RESOLVER_VERSION,
            "structures": [{"structure_object_id": item["structure_object_id"], "structure_identity_status": item["structure_identity_status"], "release_to_graph": False, "release_to_csv": False} for item in records],
            "mapping_candidates": mappings,
            "release_to_graph_count": 0, "release_to_csv_count": 0, "false_release_count": 0,
        }
