"""Fail-closed adapters for replaying public artifact projections formally."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chem_workflow.io import load_json, sha256_file
from chem_workflow.schemas import SCHEMA_REGISTRY
from chem_workflow.schemas.common import make_artifact, validate_artifact
from chem_workflow.statuses.common import ModuleStatus


def _data(value: dict[str, Any]) -> dict[str, Any]:
    candidate = value.get("data") if value.get("schema_name") else value
    if not isinstance(candidate, dict):
        raise ValueError("Source projection must contain a JSON object.")
    return candidate


def _status(data: dict[str, Any]) -> ModuleStatus:
    values = " ".join(str(data.get(key, "")) for key in ("document_status", "status"))
    return ModuleStatus.REVIEW_REQUIRED if any(token in values for token in ("REVIEW", "UNRESOLVED", "CONFLICT", "PARTIAL")) else ModuleStatus.SUCCESS


@dataclass(frozen=True)
class AdaptedArtifact:
    artifact: dict[str, Any]
    audit: dict[str, Any]


class ArtifactEnvelopeAdapter:
    """Wrap a validated public projection without inventing evidence fields."""

    version = "artifact-envelope-adapter-1.0.0"

    def adapt(self, *, source_path: Path, schema_name: str, producer_module: str, version_field: str, run_id: str, stage_id: str) -> AdaptedArtifact:
        source_path = source_path.resolve()
        raw = load_json(source_path)
        if not isinstance(raw, dict):
            raise ValueError(f"{source_path.name} must be a JSON object.")
        data = _data(raw)
        document_id = data.get("document_id")
        if not isinstance(document_id, str) or not document_id:
            raise ValueError(f"{source_path.name} lacks document_id; refusing envelope adaptation.")
        version = data.get(version_field)
        if not isinstance(version, str) or not version:
            raise ValueError(f"{source_path.name} lacks required producer version field {version_field!r}.")
        if schema_name not in SCHEMA_REGISTRY:
            raise ValueError(f"Unknown frozen schema: {schema_name}")
        original_sha = sha256_file(source_path)
        provenance = [{
            "evidence_id": f"projection-source:{original_sha[:24]}",
            "producer": self.version,
            "source_type": "PUBLIC_ARTIFACT_PROJECTION",
            "source_ref": str(source_path),
            "source_hash": original_sha,
            "page": None,
            "bbox": None,
            "field_paths": ["data"],
            "notes": f"original_source_path={source_path}; original_sha256={original_sha}; source_producer={raw.get('producer_module', producer_module)}",
        }]
        artifact = make_artifact(
            schema_name=schema_name,
            run_id=run_id,
            stage_id=stage_id,
            status=_status(data),
            data=data,
            producer_module=producer_module,
            producer_version=version,
            provenance=provenance,
            input_fingerprints={"original_source_path": str(source_path), "original_sha256": original_sha},
            model_weight_sha256={},
            metrics={"adapter_version": self.version, "source_was_envelope": bool(raw.get("schema_name"))},
        )
        validate_artifact(artifact, SCHEMA_REGISTRY[schema_name])
        return AdaptedArtifact(artifact=artifact, audit={
            "schema_name": schema_name, "original_source_path": str(source_path), "original_sha256": original_sha,
            "source_producer": raw.get("producer_module", producer_module), "producer_version": version,
            "document_id": document_id, "status": artifact["status"], "valid": True,
        })


class TopologyPromotionValidator:
    """Re-validates resume evidence before a topology-parser formal projection."""

    version = "topology-promotion-validator-1.0.0"

    def promote(self, *, resume_path: Path, fusion_report_path: Path, run_id: str, output_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
        resume_raw, fusion_raw = load_json(resume_path.resolve()), load_json(fusion_report_path.resolve())
        if not isinstance(resume_raw, dict) or not isinstance(fusion_raw, dict):
            raise ValueError("Topology resume and fusion report must be JSON objects.")
        resume, fusion = _data(resume_raw), _data(fusion_raw)
        resume_sha, fusion_sha = sha256_file(resume_path), sha256_file(fusion_report_path)
        document_match = isinstance(resume.get("document_id"), str) and resume.get("document_id") == fusion.get("document_id")
        all_confirmed = resume.get("document_status") == "TOPOLOGY_CONFIRMED" and fusion.get("topology_fusion_status") == "TOPOLOGY_CONFIRMED"
        no_unresolved = not resume.get("unresolved_objects") and int(fusion.get("unresolved_object_count", 0)) == 0
        release_scope = fusion.get("release_to_scope") is True
        promoted = bool(document_match and all_confirmed and no_unresolved and release_scope)
        data = dict(resume)
        # A historical parser used LABEL_UNRESOLVED for an object with no
        # observed label candidates at all.  Preserve actual OCR conflicts,
        # but normalise the demonstrably absent-label case without inventing a
        # label or changing any structure/role evidence.
        for structure in data.get("structure_objects", []):
            if isinstance(structure, dict) and structure.get("label_status") == "LABEL_UNRESOLVED" and not structure.get("label_candidates"):
                structure["label_status"] = "LABEL_NOT_PRESENT"
        data["topology_output_path"] = str(output_path.resolve())
        data["parser_version"] = self.version
        status = ModuleStatus.SUCCESS if promoted else ModuleStatus.REVIEW_REQUIRED
        issues: list[dict[str, object]] = []
        if not promoted:
            issues.append({"code": "TOPOLOGY_PROMOTION_BLOCKED", "severity": "ERROR", "message": "Resume evidence does not meet the frozen formal topology gate.", "details": {"document_match": document_match, "all_confirmed": all_confirmed, "no_unresolved": no_unresolved, "release_scope": release_scope}})
        provenance = [{
            "evidence_id": f"topology-promotion:{resume_sha[:16]}", "producer": "topology_parser", "source_type": "TOPOLOGY_RESUME_REVALIDATION",
            "source_ref": str(resume_path.resolve()), "source_hash": resume_sha, "page": None, "bbox": None,
            "field_paths": ["data.figure_reactions", "data.unresolved_objects"],
            "notes": f"derived_from={resume_path.resolve()}; resume_artifact_sha256={resume_sha}; fusion_report_sha256={fusion_sha}",
        }]
        artifact = make_artifact(schema_name="chem_workflow.reaction_topology", run_id=run_id, stage_id="topology_parser", status=status, data=data,
            producer_module="topology_parser", producer_version=self.version, provenance=provenance,
            input_fingerprints={"resume_artifact_sha256": resume_sha, "fusion_report_sha256": fusion_sha}, model_weight_sha256={}, issues=issues,
            metrics={"promotion_valid": promoted, "unresolved_object_count": int(fusion.get("unresolved_object_count", 0))})
        validate_artifact(artifact, SCHEMA_REGISTRY["chem_workflow.reaction_topology"])
        report = {"document_id": resume.get("document_id"), "derived_from": str(resume_path.resolve()), "resume_artifact_sha256": resume_sha,
                  "fusion_report_sha256": fusion_sha, "promotion_validator_version": self.version, "promotion_status": "PROMOTED" if promoted else "PROMOTION_BLOCKED",
                  "checks": {"document_id_match": document_match, "topology_confirmed": all_confirmed, "unresolved_objects_empty": no_unresolved, "release_to_scope": release_scope},
                  "formal_reaction_topology_path": str(output_path.resolve()), "release_to_scope": False if not promoted else True,
                  "release_to_graph": False, "release_to_csv": False}
        return artifact, report
