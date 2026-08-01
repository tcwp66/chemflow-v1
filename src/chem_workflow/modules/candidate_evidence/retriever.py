"""Build candidate-local evidence bundles from the paper-local evidence index."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from chem_workflow.interfaces.base_module import ModuleExecution
from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.candidate_evidence.contract import CandidateEvidenceModule
from chem_workflow.statuses.common import ModuleStatus


BUNDLE_VERSION = "candidate-evidence-retriever-1.0.0"


@dataclass(frozen=True)
class CandidateEvidenceRetrieverSettings:
    paper_evidence_index_path: Path
    crop_qc_path: Path
    ocsr_candidates_path: Path
    validated_structures_path: Path | None = None
    visual_structure_review_path: Path | None = None
    stereo_evidence_path: Path | None = None


class CandidateEvidenceRetriever(CandidateEvidenceModule):
    """Read only public artifacts and preserve candidates even with sparse evidence."""

    public_artifact_filename = "candidate_evidence_bundles.json"

    def __init__(self, settings: CandidateEvidenceRetrieverSettings) -> None:
        self.settings = settings

    def execute(self, context, inputs: dict[str, dict[str, Any]]) -> ModuleExecution:
        del inputs
        paths = {
            "index": self.settings.paper_evidence_index_path.resolve(),
            "crop_qc": self.settings.crop_qc_path.resolve(),
            "ocsr": self.settings.ocsr_candidates_path.resolve(),
        }
        for key, path in (("validated", self.settings.validated_structures_path), ("visual", self.settings.visual_structure_review_path), ("stereo", self.settings.stereo_evidence_path)):
            if path is not None:
                paths[key] = path.resolve()
        source = {name: _data(path) for name, path in paths.items()}
        document_id = _same_document(source)
        entities_by_label = {
            label: row["compound_entity_id"]
            for row in source["index"].get("compound_registry", []) if isinstance(row, dict)
            for label in row.get("labels", []) if isinstance(label, str)
        }
        evidence = [row for row in source["index"].get("evidence_records", []) if isinstance(row, dict)]
        reactions = [row for row in source["index"].get("reaction_registry", []) if isinstance(row, dict)]
        crops = {str(row.get("segment_id")): row for row in source["crop_qc"].get("crops", []) if isinstance(row, dict) and isinstance(row.get("segment_id"), str)}
        targets = {str(row.get("segment_id")): row for row in source["ocsr"].get("targets", []) if isinstance(row, dict) and isinstance(row.get("segment_id"), str)}
        validation = _by_structure(source.get("validated", {}), "validated_structures", "structures")
        visual = _by_structure(source.get("visual", {}), "reviews")
        stereo = _by_structure(source.get("stereo", {}), "records")

        entity_targets: dict[str, list[tuple[str, dict[str, Any], dict[str, Any] | None, str | None]]] = defaultdict(list)
        for segment_id in sorted(set(crops) | set(targets)):
            crop, target = crops.get(segment_id, {}), targets.get(segment_id)
            label = _label_for(crop, target)
            entity_id = entities_by_label.get(label or "") or _segment_entity_id(segment_id)
            entity_targets[entity_id].append((segment_id, crop, target, label))

        store: list[dict[str, Any]] = []
        bundle_rows: list[dict[str, Any]] = []
        context.prepare()
        stage_dir = context.artifact_dir / self.stage_id
        bundle_root = stage_dir / "evidence_bundles"
        for entity_id, targets_for_entity in sorted(entity_targets.items()):
            candidates = _candidate_store_for_entity(
                entity_id=entity_id, targets=targets_for_entity, validation=validation, visual=visual, stereo=stereo,
            )
            store.extend(candidates)
            bundle = _bundle_for_entity(
                entity_id=entity_id, targets=targets_for_entity, candidates=candidates, evidence=evidence,
                reactions=reactions, abbreviations=source["index"].get("abbreviation_registry", []),
                bundle_path=bundle_root / _safe(entity_id) / "evidence_bundle.json",
            )
            atomic_write_json(Path(bundle["evidence_bundle_path"]), bundle)
            bundle_rows.append(bundle)

        store.sort(key=lambda row: row["candidate_id"])
        bundles_path = stage_dir / self.public_artifact_filename
        store_path = stage_dir / "structure_candidate_store.json"
        atomic_write_json(store_path, {"document_id": document_id, "candidates": store})
        status_summary = Counter(bundle["status"] for bundle in bundle_rows)
        data = {
            "document_id": document_id, "source_paper_evidence_index_path": str(paths["index"]),
            "source_crop_qc_path": str(paths["crop_qc"]), "source_ocsr_candidates_path": str(paths["ocsr"]),
            "bundle_version": BUNDLE_VERSION, "structure_candidate_store": store, "bundles": bundle_rows,
            "outputs": {
                "candidate_evidence_bundles_json": str(bundles_path.resolve()),
                "structure_candidate_store_json": str(store_path.resolve()), "evidence_bundle_root": str(bundle_root.resolve()),
            },
            "status_summary": dict(sorted(status_summary.items())),
            "document_status": "BUNDLES_READY" if bundle_rows else "NO_STRUCTURE_TARGETS",
        }
        provenance = [
            {
                "evidence_id": f"candidate-bundle:{bundle['compound_entity_id']}", "producer": self.producer_module,
                "source_type": "CANDIDATE_LOCAL_EVIDENCE_BUNDLE", "source_ref": bundle["evidence_bundle_path"],
                "source_hash": sha256_file(Path(bundle["evidence_bundle_path"])), "page": None, "bbox": None,
                "field_paths": ["data.bundles", "data.structure_candidate_store"],
                "notes": "Local deterministic retrieval; a missing name or SI record did not discard an OCSR candidate.",
            }
            for bundle in bundle_rows
        ]
        return ModuleExecution(
            status=ModuleStatus.SUCCESS if bundle_rows else ModuleStatus.NO_DATA,
            data=data, provenance=provenance,
            metrics={"bundle_count": len(bundle_rows), "candidate_count": len(store), "model_invocation_count": 0},
        )


def _data(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Public input does not exist: {path}")
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError(f"Public input must be a JSON object: {path}")
    return value["data"] if isinstance(value.get("schema_name"), str) and isinstance(value.get("data"), dict) else value


def _same_document(source: dict[str, dict[str, Any]]) -> str:
    identifiers = {str(value.get("document_id")) for value in source.values() if isinstance(value.get("document_id"), str) and value.get("document_id")}
    if len(identifiers) != 1:
        raise ValueError("Candidate evidence inputs must share exactly one document_id")
    return identifiers.pop()


def _by_structure(data: dict[str, Any], *keys: str) -> dict[str, dict[str, Any]]:
    values: list[Any] = []
    for key in keys:
        if isinstance(data.get(key), list):
            values = data[key]
            break
    return {str(row["structure_id"]): row for row in values if isinstance(row, dict) and isinstance(row.get("structure_id"), str)}


def _label_for(crop: dict[str, Any], target: dict[str, Any] | None) -> str | None:
    if isinstance(target, dict) and isinstance(target.get("compound_label"), str) and target["compound_label"]:
        return target["compound_label"]
    for evidence in crop.get("evidence", []) if isinstance(crop, dict) else []:
        if isinstance(evidence, dict) and isinstance(evidence.get("compound_label"), str) and evidence["compound_label"]:
            return evidence["compound_label"]
    return None


def _segment_entity_id(segment_id: str) -> str:
    return f"cmp_segment_{sha256_value(segment_id)[:16]}"


def _candidate_store_for_entity(*, entity_id: str, targets: list[tuple[str, dict[str, Any], dict[str, Any] | None, str | None]], validation: dict[str, dict[str, Any]], visual: dict[str, dict[str, Any]], stereo: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for segment_id, crop, target, _ in sorted(targets, key=lambda row: row[0]):
        source_rows = target.get("candidates", []) if isinstance(target, dict) else []
        for source in sorted((row for row in source_rows if isinstance(row, dict)), key=lambda row: str(row.get("candidate_id") or sha256_value(row))):
            # Never collapse observations merely because their raw strings
            # match: crop, model, and preprocessing provenance remain auditable.
            source_id = str(source.get("candidate_id") or sha256_value(source)[:16])
            structure_id = f"structure:{segment_id}"
            validated = validation.get(structure_id)
            selected = isinstance(validated, dict) and validated.get("selected_candidate_id") == source_id
            is_valid = bool(selected and validated.get("parse_pass") is True and validated.get("sanitize_pass") is True and validated.get("validation_status") == "STRUCTURE_VALID")
            is_invalid = bool(selected and validated.get("validation_status") in {"PARSE_FAILED", "SANITIZE_FAILED", "MARKUSH_OR_DUMMY", "ABNORMAL_ELEMENT"})
            review, stereo_row = visual.get(structure_id), stereo.get(structure_id)
            visual_status, visual_refs = _visual_status(review)
            stereo_status, stereo_refs = _stereo_status(stereo_row)
            contradiction_refs = [
                *(visual_refs if visual_status == "CONTRADICTED" else []),
                *(stereo_refs if stereo_status == "STEREO_CONTRADICTED" else []),
            ]
            support_refs = [str(item) for item in source.get("provenance_ids", []) if isinstance(item, str)]
            if selected and isinstance(validated, dict):
                support_refs.extend(str(item) for item in validated.get("evidence_refs", []) if isinstance(item, str))
            if visual_status == "SUPPORTED": support_refs.extend(visual_refs)
            if stereo_status in {"STEREO_VALIDATED", "STEREO_NOT_APPLICABLE"}: support_refs.extend(stereo_refs)
            raw_smiles = source.get("raw_smiles") if isinstance(source.get("raw_smiles"), str) else None
            candidate_id = f"cand_{sha256_value({'entity': entity_id, 'segment': segment_id, 'source': source_id, 'raw': raw_smiles})[:20]}"
            result.append({
                "candidate_id": candidate_id, "compound_entity_id": entity_id,
                "raw_smiles": raw_smiles,
                "normalized_smiles": validated.get("canonical_smiles_connectivity") if is_valid and isinstance(validated.get("canonical_smiles_connectivity"), str) else None,
                "isomeric_smiles": validated.get("canonical_smiles_isomeric") if is_valid and isinstance(validated.get("canonical_smiles_isomeric"), str) else None,
                "model": str(source.get("model_name") or "UNKNOWN"), "model_version": str(source.get("model_version")) if source.get("model_version") is not None else None,
                "preprocess_variant": str(source.get("preprocess_variant")) if source.get("preprocess_variant") is not None else None,
                "crop_id": segment_id, "crop_hash": target.get("input_image_hash") if isinstance(target, dict) and isinstance(target.get("input_image_hash"), str) else None,
                "model_confidence": float(source["model_confidence"]) if isinstance(source.get("model_confidence"), (int, float)) and not isinstance(source.get("model_confidence"), bool) else None,
                "rdkit_status": "VALID" if is_valid else ("INVALID" if is_invalid else "NOT_EVALUATED"),
                "visual_status": visual_status,
                "connectivity_status": "CONNECTIVITY_VALIDATED" if is_valid else ("CONNECTIVITY_CONTRADICTED" if contradiction_refs else "CONNECTIVITY_CANDIDATE"),
                "stereo_status": stereo_status,
                "supporting_evidence_ids": sorted(set(support_refs)), "contradicting_evidence_ids": sorted(set(contradiction_refs)),
                "source_candidate_ids": [source_id],
                "deduplication_status": "RAW_STRING_UNIQUE" if raw_smiles else "NO_RAW_SMILES",
                "release_to_graph": bool(is_valid and isinstance(validated, dict) and validated.get("release_to_graph") is True),
            })
    return sorted(result, key=lambda row: row["candidate_id"])


def _visual_status(row: dict[str, Any] | None) -> tuple[str, list[str]]:
    if not isinstance(row, dict): return "NOT_EVALUATED", []
    refs = [str(value) for value in row.get("evidence_refs", []) if isinstance(value, str)]
    mismatch = bool(row.get("mismatch_categories")) or str(row.get("release_status") or "") == "BLOCKED" and str(row.get("review_status") or "").endswith("FAIL")
    if mismatch: return "CONTRADICTED", refs
    if row.get("release_to_graph") is True or str(row.get("review_status") or "") in {"VISUAL_REVIEW_PASS", "VISUAL_CONNECTIVITY_MATCH"}:
        return "SUPPORTED", refs
    return "NOT_EVALUATED", refs


def _stereo_status(row: dict[str, Any] | None) -> tuple[str, list[str]]:
    if not isinstance(row, dict): return "STEREO_UNSPECIFIED", []
    refs = [str(value) for value in row.get("evidence_refs", []) if isinstance(value, str)]
    status = str(row.get("stereo_status") or "")
    if "CONFLICT" in status: return "STEREO_CONTRADICTED", refs
    if status == "STEREO_NOT_APPLICABLE": return "STEREO_NOT_APPLICABLE", refs
    if row.get("release_stereo") is True: return "STEREO_VALIDATED", refs
    if status: return "STEREO_CANDIDATE", refs
    return "STEREO_UNSPECIFIED", refs


def _bundle_for_entity(*, entity_id: str, targets: list[tuple[str, dict[str, Any], dict[str, Any] | None, str | None]], candidates: list[dict[str, Any]], evidence: list[dict[str, Any]], reactions: list[dict[str, Any]], abbreviations: object, bundle_path: Path) -> dict[str, Any]:
    labels = {label for _, _, _, label in targets if isinstance(label, str)}
    exact = [row["evidence_id"] for row in evidence if labels & set(row.get("compound_labels", []))]
    text = [row["evidence_id"] for row in evidence if row.get("document_role") == "main_text" and row["evidence_id"] in exact]
    caption = [row["evidence_id"] for row in evidence if row.get("document_role") == "caption" and row["evidence_id"] in exact]
    table = [row["evidence_id"] for row in evidence if row.get("document_role") == "table" and row["evidence_id"] in exact]
    si = [row["evidence_id"] for row in evidence if row.get("document_role") == "SI" and row["evidence_id"] in exact]
    memberships = [row for row in reactions if entity_id in row.get("reactant_entities", []) or entity_id in row.get("product_entities", [])]
    condition_ids = sorted({value for row in memberships for value in row.get("condition_evidence_ids", []) if isinstance(value, str)})
    symbols = [value for row in abbreviations if isinstance(row, dict) for value in row.get("evidence_ids", []) if isinstance(value, str)] if isinstance(abbreviations, list) else []
    stereo_ids = sorted({value for candidate in candidates for value in candidate["supporting_evidence_ids"] if value.startswith("stereo")})
    first_crop = targets[0][1] if targets else None
    target_crop = {
        "segment_id": targets[0][0], "figure_id": first_crop.get("figure_id"), "selected_crop_path": first_crop.get("selected_crop_path"),
        "crop_status": first_crop.get("status"), "release_to_ocsr": first_crop.get("release_to_ocsr"),
    } if isinstance(first_crop, dict) and targets else None
    deduped = list(dict.fromkeys([*exact, *condition_ids, *symbols, *stereo_ids]))
    priorities = [
        {"priority": 1, "kind": "EXACT_LABEL", "evidence_ids": exact},
        {"priority": 2, "kind": "SAME_FIGURE_SCHEME_TABLE", "evidence_ids": [*caption, *table]},
        {"priority": 3, "kind": "REACTION_SCENE", "evidence_ids": condition_ids},
        {"priority": 4, "kind": "LOCAL_TEXT", "evidence_ids": text},
        {"priority": 7, "kind": "SI_RECORD", "evidence_ids": si},
        {"priority": 8, "kind": "SYMBOL_DEFINITION", "evidence_ids": symbols},
        {"priority": 10, "kind": "STEREO_EVIDENCE", "evidence_ids": stereo_ids},
    ]
    return {
        "compound_entity_id": entity_id, "target_crop": target_crop, "ocr_labels": sorted(labels),
        "ocsr_candidates": [candidate["candidate_id"] for candidate in candidates], "text_evidence": text,
        "caption_evidence": caption, "table_evidence": table, "si_evidence": si,
        "symbol_definitions": sorted(set(symbols)),
        "reaction_context": {"reaction_entity_ids": [row["reaction_entity_id"] for row in memberships], "condition_evidence_ids": condition_ids, "general_template_ids": [row["general_template_id"] for row in memberships if isinstance(row.get("general_template_id"), str)]},
        "stereo_evidence": stereo_ids,
        "retrieval_manifest": {"version": BUNDLE_VERSION, "priorities": priorities, "deduplicated_evidence_ids": deduped},
        "evidence_bundle_path": str(bundle_path.resolve()),
        "status": "BUNDLE_READY" if candidates and exact else "BUNDLE_WITH_GAPS",
    }


def _safe(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "entity"
