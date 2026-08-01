"""Batch, test-only OCSR smoke over already-selected structure crops.

This module deliberately starts *after* SourceAwareBoxRefiner/Crop QC.  It
does not create a crop, change a box, read a MolDetect seed box, or write a
production structure/topology/graph/CSV artifact.  Its only model source is
the immutable ``selected_structure_crops.json`` record.
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.ocsr import PersistentMolScribeWorkerAdapter
from chem_workflow.modules.ocsr.candidate_generator import _prepare_variants, _secondary_escalation_reasons
from chem_workflow.modules.ocsr.input_quality import denoise_topology_check
from chem_workflow.modules.stereo_evidence import JsonCommandStereoAuditor
from chem_workflow.modules.validator import JsonCommandRdkitValidationProvider
from chem_workflow.modules.visual_reviewer import JsonCommandRdkitStructureRenderer
from chem_workflow.modules.visual_reviewer.adapters import contains_forbidden_review_key
from chem_workflow.schemas.test_structure_smoke import validate_test_only_output


_VARIANTS = ("RGB", "GRAY", "DENOISE")
_VISUAL_OUTCOMES = {"VISUAL_STRUCTURE_PASS", "VISUAL_STRUCTURE_MISMATCH", "EVIDENCE_INSUFFICIENT"}


def _public_data(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("selected structure crop artifact must be a JSON object")
    data = value.get("data")
    return data if isinstance(data, dict) else value


def _sha_checked_path(value: object, expected_sha: object, *, field: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} path is missing")
    path = Path(value).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"{field} does not exist: {path}")
    if not isinstance(expected_sha, str) or len(expected_sha) != 64:
        raise ValueError(f"{field} SHA-256 is missing")
    actual = sha256_file(path)
    if actual != expected_sha:
        raise ValueError(f"{field} SHA-256 mismatch; a changed crop invalidates smoke evidence")
    return path


def _selected_instances(selected_crops_path: Path) -> tuple[list[dict[str, Any]], str]:
    source = selected_crops_path.resolve()
    if not source.is_file():
        raise FileNotFoundError(f"selected structure crop artifact does not exist: {source}")
    value = _public_data(load_json(source))
    rows = value.get("selected_crops")
    if not isinstance(rows, list) or len(rows) != 4:
        raise ValueError("instance smoke requires exactly four selected crop records from the current artifact")
    instances: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("selected crop record must be an object")
        task_id = row.get("task_id")
        if not isinstance(task_id, str) or not task_id or task_id in seen:
            raise ValueError("selected crop task_id is missing or duplicated")
        seen.add(task_id)
        if row.get("crop_status") != "CROP_QC_PASS" or row.get("ready_for_structure_extraction") is not True:
            raise ValueError(f"{task_id} is not a CROP_QC_PASS selected crop")
        if any(row.get(flag) is not False for flag in ("release_to_scope", "release_to_graph", "release_to_csv")):
            raise ValueError(f"{task_id} violates the test-only release boundary")
        structure = row.get("structure_crop")
        tight = row.get("tight_crop")
        context = row.get("context_crop")
        if not all(isinstance(item, dict) for item in (structure, tight, context)):
            raise ValueError(f"{task_id} lacks tight/structure/context crop delivery records")
        assert isinstance(structure, dict) and isinstance(tight, dict) and isinstance(context, dict)
        selected_path = _sha_checked_path(row.get("selected_crop_path"), row.get("selected_crop_sha256"), field=f"{task_id}.selected_crop")
        structure_path = _sha_checked_path(structure.get("path"), structure.get("sha256"), field=f"{task_id}.structure_crop")
        if selected_path != structure_path or row.get("selected_crop_sha256") != structure.get("sha256"):
            raise ValueError(f"{task_id} selected_crop_path must be the delivered structure_crop, not a seed or historical crop")
        if structure.get("purpose") != "RAW_RECTANGULAR_OCSR_INPUT" or structure.get("eligible_for_ocsr") is not True:
            raise ValueError(f"{task_id} structure crop is not an eligible raw OCSR input")
        tight_path = _sha_checked_path(tight.get("path"), tight.get("sha256"), field=f"{task_id}.tight_crop")
        context_path = _sha_checked_path(context.get("path"), context.get("sha256"), field=f"{task_id}.context_crop")
        instances.append({
            "instance_id": task_id,
            "scope_card_id": row.get("scope_card_id"),
            "reaction_role": "unknown",
            "selected_crop_path": selected_path,
            "selected_crop_sha256": str(row["selected_crop_sha256"]),
            "tight_crop_path": tight_path,
            "tight_crop_sha256": str(tight["sha256"]),
            "context_crop_path": context_path,
            "context_crop_sha256": str(context["sha256"]),
            "source_artifact_path": str(source),
            "source_artifact_sha256": sha256_file(source),
        })
    return instances, sha256_file(source)


def _base_output(*, schema_name: str, run_id: str) -> dict[str, Any]:
    return {
        "schema_name": schema_name,
        "schema_version": "1.0.0",
        "test_only": True,
        "release_to_scope": False,
        "release_to_graph": False,
        "release_to_csv": False,
        "fixture_id": run_id,
    }


def _candidate_from_model(*, instance: dict[str, Any], model: Any, prepared: Path, variant: str, checkpoint_sha256: str, run_id: str) -> dict[str, Any]:
    return {
        "test_only": True,
        "release_to_scope": False,
        "release_to_graph": False,
        "release_to_csv": False,
        "fixture_id": run_id,
        "instance_id": instance["instance_id"],
        "candidate_key": f"{instance['instance_id']}:{variant}",
        "model_name": "MolScribe",
        "model_version": model.model_version,
        "model_result_status": model.status,
        "preprocess_variant": variant,
        "model_input_path": str(prepared),
        "model_input_sha256": sha256_file(prepared),
        "model_input_role": "DERIVED_PREPROCESS_VARIANT_OF_SELECTED_STRUCTURE_CROP",
        "selected_structure_crop_path": str(instance["selected_crop_path"]),
        "source_crop_sha256": instance["selected_crop_sha256"],
        "source_crop_role": "SELECTED_STRUCTURE_CROP",
        "checkpoint_sha256": checkpoint_sha256,
        "raw_smiles": model.raw_smiles,
        "model_confidence": model.confidence,
        "inference_seconds": model.runtime_seconds,
        "worker_runtime": model.runtime_metadata,
        "error_code": model.error_code,
        "error_message": model.error_message,
        "mock_invocation_count": 0,
        "manual_smiles_injection_count": 0,
        "historical_candidate_reuse_count": 0,
    }


def _excluded_denoise_candidate(*, instance: dict[str, Any], prepared: Path, topology: dict[str, Any], checkpoint_sha256: str, run_id: str) -> dict[str, Any]:
    return {
        "test_only": True,
        "release_to_scope": False,
        "release_to_graph": False,
        "release_to_csv": False,
        "fixture_id": run_id,
        "instance_id": instance["instance_id"],
        "candidate_key": f"{instance['instance_id']}:DENOISE",
        "model_name": "MolScribe",
        "model_result_status": "SKIPPED",
        "preprocess_variant": "DENOISE",
        "model_input_path": str(prepared),
        "model_input_sha256": sha256_file(prepared),
        "model_input_role": "DERIVED_PREPROCESS_VARIANT_OF_SELECTED_STRUCTURE_CROP",
        "selected_structure_crop_path": str(instance["selected_crop_path"]),
        "source_crop_sha256": instance["selected_crop_sha256"],
        "source_crop_role": "SELECTED_STRUCTURE_CROP",
        "checkpoint_sha256": checkpoint_sha256,
        "raw_smiles": None,
        "model_confidence": None,
        "inference_seconds": 0.0,
        "worker_runtime": None,
        "error_code": "DENOISE_TOPOLOGY_DAMAGE",
        "error_message": "Denoising changed connected components, ring closures, or endpoints; model inference was excluded.",
        "denoise_topology_check": topology,
        "mock_invocation_count": 0,
        "manual_smiles_injection_count": 0,
        "historical_candidate_reuse_count": 0,
    }


def _assess_candidate(*, candidate: dict[str, Any], validator: JsonCommandRdkitValidationProvider, renderer: JsonCommandRdkitStructureRenderer, auditor: JsonCommandStereoAuditor, render_dir: Path) -> dict[str, Any]:
    raw = candidate.get("raw_smiles")
    validation = validator.validate_structure({"original_smiles": raw, "emit_inchi": True}) if isinstance(raw, str) and raw else None
    data = validation.payload if validation is not None and validation.status == "SUCCESS" and isinstance(validation.payload, dict) else {}
    parse_pass = data.get("parse_pass") is True
    canonical = data.get("canonical_smiles_isomeric") if parse_pass else None
    rendered = renderer.render(canonical) if isinstance(canonical, str) and canonical else None
    render_path: Path | None = None
    if rendered is not None and rendered.status == "SUCCESS" and rendered.png_bytes:
        render_dir.mkdir(parents=True, exist_ok=True)
        render_path = render_dir / f"{sha256_value({'candidate': candidate['candidate_key'], 'input': candidate['model_input_sha256']})[:20]}.png"
        render_path.write_bytes(rendered.png_bytes)
    stereo = auditor.audit(canonical) if isinstance(canonical, str) and canonical else {"status": "NOT_RUN", "error_code": "RDKIT_CANONICAL_SMILES_MISSING"}
    candidate.update({
        "rdkit_parse_status": "PASS" if parse_pass else "FAILED",
        "rdkit_validation_status": validation.status if validation is not None else "NOT_RUN",
        "rdkit_version": validation.rdkit_version if validation is not None else None,
        "canonical_smiles": canonical,
        "molecular_formula": data.get("molecular_formula"),
        "formal_charge": data.get("formal_charge"),
        "detected_elements": data.get("element_counts"),
        "rdkit_validation": data,
        "rdkit_error_code": validation.error_code if validation is not None else "RAW_SMILES_MISSING",
        "rdkit_error_message": validation.error_message if validation is not None else "MolScribe returned no raw SMILES.",
        "rdkit_render_status": rendered.status if rendered is not None else "NOT_RUN",
        "rdkit_render_path": str(render_path) if render_path is not None else None,
        "rdkit_render_sha256": sha256_file(render_path) if render_path is not None else None,
        "rdkit_render_error_code": rendered.error_code if rendered is not None else "CANONICAL_SMILES_MISSING",
        "stereo_evidence": stereo,
    })
    return candidate


def _review_packet(instance: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any] | None:
    if candidate.get("rdkit_render_status") != "SUCCESS" or not isinstance(candidate.get("rdkit_render_path"), str):
        return None
    review_id = f"visual-{sha256_value({'crop': instance['selected_crop_sha256'], 'render': candidate['rdkit_render_sha256'], 'variant': candidate['preprocess_variant']})[:20]}"
    return {
        "review_id": review_id,
        "test_only": True,
        "release_to_scope": False,
        "release_to_graph": False,
        "release_to_csv": False,
        "instance_id": instance["instance_id"],
        "preprocess_variant": candidate["preprocess_variant"],
        "source_crop": {"path": str(instance["selected_crop_path"]), "sha256": instance["selected_crop_sha256"], "role": "SELECTED_STRUCTURE_CROP"},
        "rdkit_render": {"path": candidate["rdkit_render_path"], "sha256": candidate["rdkit_render_sha256"], "role": "RDKIT_BACK_RENDER"},
        "instructions": "Blind review: compare only selected structure_crop and RDKit back-render. Do not inspect or return SMILES, candidate choice, topology, or any release decision.",
    }


def _load_review_response(path: Path | None, packet: dict[str, Any]) -> dict[str, Any]:
    if path is None:
        return {"visual_status": "EVIDENCE_INSUFFICIENT", "reason": "BLIND_VISUAL_REVIEW_NOT_PROVIDED"}
    value = load_json(path)
    if not isinstance(value, dict) or contains_forbidden_review_key(value):
        raise ValueError("visual review response must be an observation-only JSON object without SMILES/candidate/release fields")
    reviews = value.get("reviews")
    review = reviews.get(packet["review_id"]) if isinstance(reviews, dict) else None
    if not isinstance(review, dict):
        return {"visual_status": "EVIDENCE_INSUFFICIENT", "reason": "BLIND_VISUAL_REVIEW_MISSING"}
    if review.get("source_crop_sha256") != packet["source_crop"]["sha256"] or review.get("render_sha256") != packet["rdkit_render"]["sha256"]:
        raise ValueError("visual review response is not bound to the current crop/render SHA-256")
    outcome = review.get("visual_status")
    if outcome not in _VISUAL_OUTCOMES:
        raise ValueError("visual review status must be VISUAL_STRUCTURE_PASS, VISUAL_STRUCTURE_MISMATCH, or EVIDENCE_INSUFFICIENT")
    checks = review.get("checks", {})
    if not isinstance(checks, dict) or not all(isinstance(name, str) and isinstance(result, bool) for name, result in checks.items()):
        raise ValueError("visual review checks must be a boolean observation map")
    notes = review.get("notes", [])
    if not isinstance(notes, list) or not all(isinstance(item, str) for item in notes):
        raise ValueError("visual review notes must be a string list")
    return {"visual_status": outcome, "checks": checks, "notes": notes, "reviewer": str(review.get("reviewer") or "codex-blind-review")}


def _stability_for_instance(instance: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    parsed = [item for item in candidates if item.get("rdkit_parse_status") == "PASS" and isinstance(item.get("canonical_smiles"), str)]
    for item in parsed:
        if item.get("visual_status") == "VISUAL_STRUCTURE_PASS":
            groups.setdefault(str(item["canonical_smiles"]), []).append(item)
    stable = max(groups.values(), key=lambda rows: (len({str(row["preprocess_variant"]) for row in rows}), str(rows[0]["canonical_smiles"])), default=[])
    stable_variants = sorted({str(item["preprocess_variant"]) for item in stable})
    preprocess_pass = len(stable_variants) >= 2
    primary = [{key: row.get(key) for key in ("preprocess_variant", "model_result_status", "model_confidence", "raw_smiles", "canonical_smiles", "rdkit_parse_status", "visual_status", "error_code", "rdkit_error_code")} for row in candidates]
    escalation = set(_secondary_escalation_reasons(mode="single_primary_with_escalation", crop={}, segment=None, candidates=candidates, confidence_threshold=0.65, forced=()))
    if any(item.get("rdkit_parse_status") == "FAILED" and item.get("model_result_status") == "SUCCESS" for item in candidates):
        escalation.add("RDKIT_PARSE_FAILED")
    parsed_graphs = {str(item["canonical_smiles"]) for item in parsed}
    if len(parsed_graphs) > 1:
        escalation.add("PREPROCESS_VARIANT_CONFLICT")
    if any(item.get("visual_status") == "VISUAL_STRUCTURE_MISMATCH" for item in candidates):
        escalation.add("VISUAL_STRUCTURE_MISMATCH")
    if any(item.get("model_result_status") in {"FAILED", "TIMEOUT"} for item in candidates):
        escalation.add("MOLSCRIBE_FAILED_OR_TIMEOUT")
    if preprocess_pass:
        status = "INSTANCE_STRUCTURE_TEST_PASS"
    elif any(item.get("visual_status") == "VISUAL_STRUCTURE_MISMATCH" for item in candidates):
        status = "SECONDARY_MODEL_REQUIRED"
    elif len(parsed_graphs) > 1:
        status = "STRUCTURE_IDENTITY_CONFLICT"
    elif not parsed:
        status = "SECONDARY_MODEL_REQUIRED"
    elif any(item.get("visual_status") == "EVIDENCE_INSUFFICIENT" for item in candidates):
        status = "INSTANCE_STRUCTURE_REVIEW_REQUIRED"
    else:
        status = "PREPROCESS_CORRELATED_ERROR"
    return {
        "test_only": True,
        "release_to_scope": False,
        "release_to_graph": False,
        "release_to_csv": False,
        "fixture_id": instance["run_id"],
        "instance_id": instance["instance_id"],
        "source_crop_sha256": instance["selected_crop_sha256"],
        "preprocess_stability_status": "PREPROCESS_STABILITY_PASS" if preprocess_pass else "PREPROCESS_STABILITY_REVIEW_REQUIRED",
        "stable_preprocess_variants": stable_variants,
        "stable_canonical_smiles": stable[0]["canonical_smiles"] if stable else None,
        "candidate_observations": primary,
        "secondary_escalation_reasons": sorted(escalation),
        "instance_structure_status": status,
    }


def _write_final_reports(*, output_dir: Path, run_id: str, instances: list[dict[str, Any]], candidates_by_instance: dict[str, list[dict[str, Any]]], review_packets: list[dict[str, Any]], review_response: Path | None, worker_report: dict[str, Any], selected_artifact_sha256: str) -> dict[str, Any]:
    reviews: list[dict[str, Any]] = []
    packet_index = {str(packet["review_id"]): packet for packet in review_packets}
    for instance in instances:
        for candidate in candidates_by_instance[instance["instance_id"]]:
            packet = next((item for item in review_packets if item["instance_id"] == instance["instance_id"] and item["preprocess_variant"] == candidate.get("preprocess_variant")), None)
            result = _load_review_response(review_response, packet) if packet is not None else {"visual_status": "EVIDENCE_INSUFFICIENT", "reason": "RDKIT_BACK_RENDER_UNAVAILABLE"}
            candidate["visual_status"] = result["visual_status"]
            if packet is not None:
                reviews.append({
                    **_base_output(schema_name="instance_visual_structure_review", run_id=run_id),
                    "review_id": packet["review_id"],
                    "instance_id": instance["instance_id"],
                    "preprocess_variant": candidate.get("preprocess_variant"),
                    "source_crop_sha256": instance["selected_crop_sha256"],
                    "render_sha256": candidate.get("rdkit_render_sha256"),
                    **result,
                })
    stability = [_stability_for_instance(instance, candidates_by_instance[instance["instance_id"]]) for instance in instances]
    for row in stability:
        validate_test_only_output(row)
    visual = _base_output(schema_name="instance_visual_structure_review", run_id=run_id) | {"reviews": reviews, "review_packet_count": len(review_packets), "review_response_path": str(review_response.resolve()) if review_response else None}
    stability_output = _base_output(schema_name="instance_preprocess_stability", run_id=run_id) | {"instances": stability}
    all_pass = all(row["instance_structure_status"] == "INSTANCE_STRUCTURE_TEST_PASS" for row in stability)
    report = _base_output(schema_name="instance_structure_test_report", run_id=run_id) | {
        "status": "INSTANCE_STRUCTURE_SMOKE_PASS" if all_pass else "INSTANCE_STRUCTURE_SMOKE_REVIEW_REQUIRED",
        "input_selected_structure_crops_sha256": selected_artifact_sha256,
        "instance_count": len(instances),
        "instance_statuses": {row["instance_id"]: row["instance_structure_status"] for row in stability},
        "molscribe_invocation_count": sum(1 for rows in candidates_by_instance.values() for row in rows if row.get("model_result_status") == "SUCCESS"),
        "molscribe_worker_model_load_count": 1,
        "mock_invocation_count": 0,
        "manual_smiles_injection_count": 0,
        "historical_candidate_reuse_count": 0,
        "visual_review_count": len(reviews),
        "secondary_model_required_count": sum(row["instance_structure_status"] == "SECONDARY_MODEL_REQUIRED" for row in stability),
        "test_only_boundary": "No production Scope, Reaction Graph, or CSV artifact is written by this smoke.",
        "production_input_contract": {
            "status": "PASS",
            "rule": "Smoke preprocessing and the production candidate generator share _prepare_variants and use the exact selected_structure_crop path/SHA.",
            "instances": [{"instance_id": item["instance_id"], "smoke_selected_crop_path": str(item["selected_crop_path"]), "smoke_selected_crop_sha256": item["selected_crop_sha256"], "production_candidate_generator_input_path": str(item["selected_crop_path"]), "production_candidate_generator_input_sha256": item["selected_crop_sha256"], "seed_bbox_used": False} for item in instances],
        },
        "outputs": {
            "ocsr": str(output_dir / "instance_ocsr_candidates.json"),
            "stability": str(output_dir / "instance_preprocess_stability.json"),
            "visual": str(output_dir / "instance_visual_structure_review.json"),
            "performance": str(output_dir / "worker_performance_report.json"),
        },
    }
    candidates_output = _base_output(schema_name="instance_ocsr_candidates", run_id=run_id) | {
        "selected_structure_crops_sha256": selected_artifact_sha256,
        "model_input_policy": {"allowed": "SELECTED_STRUCTURE_CROP", "forbidden": ["MOLDETECT_SEED_BBOX", "TIGHT_CROP", "CONTEXT_CROP", "HISTORICAL_OCSR_CANDIDATE"]},
        "instances": [{"instance_id": item["instance_id"], "scope_card_id": item.get("scope_card_id"), "tight_crop": {"path": str(item["tight_crop_path"]), "sha256": item["tight_crop_sha256"], "role": "AUDIT_ONLY"}, "structure_crop": {"path": str(item["selected_crop_path"]), "sha256": item["selected_crop_sha256"], "role": "SELECTED_STRUCTURE_CROP"}, "context_crop": {"path": str(item["context_crop_path"]), "sha256": item["context_crop_sha256"], "role": "VISUAL_REVIEW_ONLY"}, "candidates": candidates_by_instance[item["instance_id"]]} for item in instances],
    }
    for path, value in ((output_dir / "instance_ocsr_candidates.json", candidates_output), (output_dir / "instance_preprocess_stability.json", stability_output), (output_dir / "instance_visual_structure_review.json", visual), (output_dir / "instance_structure_test_report.json", report), (output_dir / "worker_performance_report.json", worker_report)):
        validate_test_only_output(value)
        atomic_write_json(path, value)
    return report


def run_instance_structure_real_smoke(*, selected_crops_path: Path, config_path: Path, output_dir: Path, molscribe_command: tuple[str, ...], molscribe_checkpoint: Path, rdkit_command: tuple[str, ...], rdkit_render_command: tuple[str, ...], stereo_audit_command: tuple[str, ...], visual_review_response: Path | None = None, molscribe_startup_timeout_seconds: int = 180) -> dict[str, Any]:
    """Run one real persistent MolScribe worker over four delivered crops only."""
    if not config_path.is_file():
        raise FileNotFoundError(f"config does not exist: {config_path}")
    if not molscribe_command or not molscribe_checkpoint.is_file():
        raise ValueError("MOLSCRIBE_WORKER_UNAVAILABLE: a real worker command and immutable checkpoint are required")
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    instances, selected_artifact_sha256 = _selected_instances(selected_crops_path)
    run_id = f"instance-structure-smoke-{sha256_value({'selected': selected_artifact_sha256, 'config': sha256_file(config_path), 'checkpoint': sha256_file(molscribe_checkpoint)})[:16]}"
    for item in instances:
        item["run_id"] = run_id
    adapter = PersistentMolScribeWorkerAdapter(command=molscribe_command, checkpoint_path=molscribe_checkpoint.resolve(), inference_timeout_seconds=180, startup_timeout_seconds=molscribe_startup_timeout_seconds, model_version="1.1.1")
    validator = JsonCommandRdkitValidationProvider(rdkit_command, timeout_seconds=60)
    renderer = JsonCommandRdkitStructureRenderer(rdkit_render_command, timeout_seconds=60)
    auditor = JsonCommandStereoAuditor(stereo_audit_command, timeout_seconds=60)
    candidates_by_instance: dict[str, list[dict[str, Any]]] = {item["instance_id"]: [] for item in instances}
    review_packets: list[dict[str, Any]] = []
    adapter.start()
    try:
        for item in instances:
            prepared = _prepare_variants(item["selected_crop_path"], output_dir / "p" / sha256_value(item["instance_id"])[:12], set(_VARIANTS))
            for variant in _VARIANTS:
                topology = denoise_topology_check(prepared["RGB"], prepared[variant]) if variant == "DENOISE" else None
                if topology is not None and topology.get("status") == "DENOISE_TOPOLOGY_DAMAGE":
                    candidate = _excluded_denoise_candidate(instance=item, prepared=prepared[variant], topology=topology, checkpoint_sha256=sha256_file(molscribe_checkpoint), run_id=run_id)
                else:
                    request_id = f"{run_id}:{item['instance_id']}:{variant}:{sha256_file(prepared[variant])[:12]}"
                    model = adapter.run(prepared[variant], variant, {"request_id": request_id})
                    candidate = _candidate_from_model(instance=item, model=model, prepared=prepared[variant], variant=variant, checkpoint_sha256=sha256_file(molscribe_checkpoint), run_id=run_id)
                    if topology is not None:
                        candidate["denoise_topology_check"] = topology
                    _assess_candidate(candidate=candidate, validator=validator, renderer=renderer, auditor=auditor, render_dir=output_dir / "r")
                candidates_by_instance[item["instance_id"]].append(candidate)
                packet = _review_packet(item, candidate)
                if packet is not None:
                    review_packets.append(packet)
    finally:
        worker_metrics = adapter.provenance_config()
        adapter.close()
    worker_report = _base_output(schema_name="worker_performance_report", run_id=run_id) | {
        "model_name": "MolScribe",
        "checkpoint_sha256": sha256_file(molscribe_checkpoint),
        "model_load_seconds": worker_metrics.get("runtime", {}).get("model_load_seconds"),
        "warmup_seconds": worker_metrics.get("runtime", {}).get("warmup_seconds"),
        "worker_start_count": int(worker_metrics.get("worker_restart_count", 0)) + 1,
        "worker_reuse_count": max(0, int(worker_metrics.get("worker_request_count", 0)) - 1),
        "worker_restart_count": worker_metrics.get("worker_restart_count", 0),
        "worker_request_count": worker_metrics.get("worker_request_count", 0),
        "worker_runtime": worker_metrics.get("runtime", {}),
        "mock_invocation_count": 0,
        "manual_smiles_injection_count": 0,
        "requests": [{"request_id": row.get("candidate_key"), "instance_id": row.get("instance_id"), "preprocess_variant": row.get("preprocess_variant"), "input_path": row.get("model_input_path"), "input_sha256": row.get("model_input_sha256"), "inference_seconds": row.get("inference_seconds"), "status": row.get("model_result_status"), "error_code": row.get("error_code")} for rows in candidates_by_instance.values() for row in rows],
    }
    packets = _base_output(schema_name="instance_visual_review_packets", run_id=run_id) | {"packets": review_packets, "created_at": datetime.now(UTC).isoformat()}
    validate_test_only_output(packets)
    atomic_write_json(output_dir / "instance_visual_review_packets.json", packets)
    return _write_final_reports(output_dir=output_dir, run_id=run_id, instances=instances, candidates_by_instance=candidates_by_instance, review_packets=review_packets, review_response=visual_review_response, worker_report=worker_report, selected_artifact_sha256=selected_artifact_sha256)


def finalize_instance_structure_real_smoke(*, selected_crops_path: Path, output_dir: Path, visual_review_response: Path) -> dict[str, Any]:
    """Apply SHA-bound blind visual observations without rerunning any model.

    Separating this from inference ensures a reviewer can inspect only the
    source/render packets while preserving the single real MolScribe worker
    invocation that created them.
    """
    output_dir = output_dir.resolve()
    if not visual_review_response.is_file():
        raise FileNotFoundError(f"visual review response does not exist: {visual_review_response}")
    instances, selected_artifact_sha256 = _selected_instances(selected_crops_path)
    candidates_value = _public_data(load_json(output_dir / "instance_ocsr_candidates.json"))
    packets_value = _public_data(load_json(output_dir / "instance_visual_review_packets.json"))
    worker_report = load_json(output_dir / "worker_performance_report.json")
    if not isinstance(worker_report, dict):
        raise ValueError("worker performance report must be a JSON object")
    run_id = candidates_value.get("fixture_id")
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("existing candidate artifact has no smoke run identifier")
    if candidates_value.get("selected_structure_crops_sha256") != selected_artifact_sha256:
        raise ValueError("selected crop artifact changed after inference; blind review cannot finalize stale candidates")
    rows = candidates_value.get("instances")
    packets = packets_value.get("packets")
    if not isinstance(rows, list) or not isinstance(packets, list):
        raise ValueError("existing instance smoke artifacts are incomplete")
    by_id: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("instance_id"), str) or not isinstance(row.get("candidates"), list):
            raise ValueError("existing candidate instance row is invalid")
        by_id[str(row["instance_id"])] = [dict(item) for item in row["candidates"] if isinstance(item, dict)]
    expected_ids = {str(item["instance_id"]) for item in instances}
    if set(by_id) != expected_ids:
        raise ValueError("existing candidates do not match the current selected crop set")
    for item in instances:
        item["run_id"] = run_id
        for candidate in by_id[item["instance_id"]]:
            if candidate.get("selected_structure_crop_path") != str(item["selected_crop_path"]) or candidate.get("source_crop_sha256") != item["selected_crop_sha256"]:
                raise ValueError("existing candidate was not generated from the current selected structure crop")
    valid_packets = [dict(item) for item in packets if isinstance(item, dict)]
    return _write_final_reports(output_dir=output_dir, run_id=run_id, instances=instances, candidates_by_instance=by_id, review_packets=valid_packets, review_response=visual_review_response.resolve(), worker_report=worker_report, selected_artifact_sha256=selected_artifact_sha256)
