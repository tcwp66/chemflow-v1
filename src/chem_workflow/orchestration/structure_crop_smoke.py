"""Test-only, failure-safe component smoke for a real structure crop.

This boundary deliberately reuses the production OCSR preprocessing and
secondary-model adapters, but never creates a production crop-QC, resolved
structure, graph, or CSV record.  It is evidence collection only.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.io import atomic_write_json, load_json, sha256_file, sha256_value
from chem_workflow.modules.ocsr import DecimerImageTransformerAdapter, PersistentMolScribeWorkerAdapter
from chem_workflow.modules.ocsr.adapters import OcsrAdapter
from chem_workflow.modules.ocsr.candidate_generator import _prepare_variants, _secondary_escalation_reasons
from chem_workflow.modules.ocsr.input_quality import assess_ocsr_image, denoise_topology_check
from chem_workflow.modules.stereo_evidence import JsonCommandStereoAuditor
from chem_workflow.modules.validator import JsonCommandRdkitValidationProvider
from chem_workflow.modules.visual_reviewer import JsonCommandRdkitStructureRenderer
from chem_workflow.schemas.test_structure_smoke import validate_test_only_output, validate_test_structure_input


_MATCH_FIELDS = (
    "ring_system_match", "aromaticity_match", "atom_elements_match",
    "substituent_identity_match", "substituent_position_match", "bond_order_match",
    "charge_match", "component_count_match", "abbreviation_match", "stereo_match",
)
_VARIANTS = ("RGB", "GRAY", "DENOISE")


def _command_with_checkpoint(command: tuple[str, ...], checkpoint: Path) -> tuple[str, ...]:
    """Honor the CLI checkpoint contract without duplicating an explicit flag."""
    return command if "--checkpoint" in command else (*command, "--checkpoint", str(checkpoint.resolve()))


def build_test_structure_input(*, crop: Path, context_crop: Path, figure_image: Path, compound_label: str, reaction_role: str, fixture_manifest: Path) -> dict[str, Any]:
    """Build a non-production input record directly from immutable fixture bytes."""
    for name, path in (("crop", crop), ("context crop", context_crop), ("figure image", figure_image), ("fixture manifest", fixture_manifest)):
        if not path.is_file():
            raise FileNotFoundError(f"{name} does not exist: {path}")
    if reaction_role not in {"reactant", "product", "unknown"}:
        raise ValueError("reaction_role must be reactant, product, or unknown")
    manifest_hash = sha256_file(fixture_manifest)
    fixture_id = f"fixture-{sha256_value({'manifest': manifest_hash, 'crop': sha256_file(crop), 'label': compound_label, 'role': reaction_role})[:16]}"
    return {
        "schema_name": "test_structure_input", "schema_version": "1.0.0", "test_only": True,
        "source_type": "GOLDEN_FIXTURE_EVIDENCE", "crop_path": str(crop.resolve()), "crop_sha256": sha256_file(crop),
        "context_crop_path": str(context_crop.resolve()), "figure_image_path": str(figure_image.resolve()),
        "compound_label": compound_label, "reaction_role": reaction_role, "fixture_id": fixture_id,
        "fixture_manifest_sha256": manifest_hash, "created_by": "smoke_harness",
    }


def _empty_review(reason: str, renderer_summary: dict[str, Any] | None) -> dict[str, Any]:
    return ({field: None for field in _MATCH_FIELDS} | {
        "missing_in_render": [], "extra_in_render": [], "unexplained_difference": [reason],
        "review_status": "HUMAN_REVIEW_REQUIRED", "visual_outcome": "HUMAN_REVIEW_REQUIRED",
        "reviewer_model": None, "rdkit_audit_summary": renderer_summary,
    })


def _read_review(path: Path | None, *, renderer_summary: dict[str, Any] | None, crop_sha256: str, candidate_key: str | None = None) -> tuple[dict[str, Any], str]:
    """Read observation-only blind review data, bound to the source crop.

    A response may carry ``reviews: {"initial:RGB": {...}}`` so every
    preprocessing candidate is reviewed independently.  The legacy ``review``
    envelope is accepted only for one candidate, retaining compatibility with
    already-recorded evidence.
    """
    if path is None:
        result = _empty_review("REVIEWER_NOT_CONFIGURED", renderer_summary)
        return result, result["review_status"]
    value = load_json(path)
    if not isinstance(value, dict):
        raise ValueError("visual review response must be a JSON object")
    reviews = value.get("reviews")
    if isinstance(reviews, dict) and candidate_key is not None:
        review = reviews.get(candidate_key)
        if review is None:
            result = _empty_review(f"REVIEW_MISSING_FOR_{candidate_key}", renderer_summary)
            return result, result["review_status"]
    else:
        review = value.get("review", value)
    if not isinstance(review, dict):
        raise ValueError("visual review response must be a JSON object")
    if review.get("source_crop_sha256") != crop_sha256:
        raise ValueError("visual review response is not bound to the current crop SHA-256 (source crop); a changed crop invalidates the old review")
    forbidden = {key for key in review if any(token in key.casefold() for token in ("smiles", "candidate", "release", "arbitration"))}
    if forbidden:
        raise ValueError(f"visual review response contains forbidden structure/release keys: {sorted(forbidden)}")
    result = {field: review.get(field) for field in _MATCH_FIELDS}
    for field, value in result.items():
        if not isinstance(value, bool) and value is not None:
            raise ValueError(f"visual review field {field} must be boolean or null")
    for field in ("missing_in_render", "extra_in_render", "unexplained_difference"):
        items = review.get(field, [])
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise ValueError(f"visual review field {field} must be a string list")
        result[field] = items
    passed = all(result[field] is True or (field == "stereo_match" and result[field] is None) for field in _MATCH_FIELDS)
    result["review_status"] = "VISUAL_REVIEW_PASS" if passed and not any(result[field] for field in ("missing_in_render", "extra_in_render", "unexplained_difference")) else "HUMAN_REVIEW_REQUIRED"
    result["visual_outcome"] = "VISUAL_EXACT_MATCH" if result["review_status"] == "VISUAL_REVIEW_PASS" else "HUMAN_REVIEW_REQUIRED"
    result["reviewer_model"] = str(review.get("reviewer_model") or "external-blind-reviewer")
    result["rdkit_audit_summary"] = renderer_summary
    return result, result["review_status"]


def _fixture_bbox(manifest: Path, label: str) -> tuple[int, int, int, int] | None:
    """Locate a fixture-declared reference bbox; never infer structure content."""
    golden = manifest.parent / "golden" / "json"
    if not golden.is_dir():
        return None
    for path in sorted(golden.glob("*.json")):
        try:
            value = load_json(path)
        except Exception:
            continue
        if not isinstance(value, dict):
            continue
        target = value.get("target") if isinstance(value.get("target"), dict) else value
        source = value.get("source") if isinstance(value.get("source"), dict) else {}
        if str(target.get("compound_label") or target.get("label") or "") != label:
            continue
        bbox = source.get("reference_bbox_px")
        if isinstance(bbox, list) and len(bbox) == 4 and all(isinstance(n, int) for n in bbox):
            return tuple(bbox)
    return None


def _fixture_page_number(manifest: Path, label: str) -> int | None:
    golden = manifest.parent / "golden" / "json"
    if not golden.is_dir():
        return None
    for path in sorted(golden.glob("*.json")):
        try:
            value = load_json(path)
        except Exception:
            continue
        target = value.get("target") if isinstance(value, dict) and isinstance(value.get("target"), dict) else {}
        source = value.get("source") if isinstance(value, dict) and isinstance(value.get("source"), dict) else {}
        if str(target.get("compound_label") or "") == label and isinstance(source.get("page_number"), int):
            return int(source["page_number"])
    return None


def _wide_recrop(*, figure_image: Path, fixture_manifest: Path, compound_label: str, output_dir: Path, source_crop: Path, source_pdf: Path | None = None, source_page_number: int | None = None) -> tuple[Path | None, dict[str, Any]]:
    """Refuse the retired fixture-geometry high-resolution recrop path.

    A component smoke input does not carry a public Figure-to-PDF transform
    nor a selected structure mask.  Rendering an arbitrary fixture bbox at a
    fixed DPI was therefore neither reproducible nor safe.  Production OCSR
    uses ``plan_and_render_adaptive_pdf_crop`` only after those evidence
    fields are present.  The test-only command records this explicit block
    rather than silently creating a plausible-looking crop.
    """
    del figure_image, fixture_manifest, compound_label, output_dir
    pdf_path = source_pdf.resolve() if source_pdf and source_pdf.is_file() else None
    return None, {
        "status": "RECROP_UNAVAILABLE",
        "reason": "ADAPTIVE_RECROP_REQUIRES_DECLARED_SEGMENT_GEOMETRY",
        "source_pdf_path": str(pdf_path) if pdf_path else None,
        "source_pdf_sha256": sha256_file(pdf_path) if pdf_path else None,
        "source_page_number": source_page_number,
        "source_crop_sha256": sha256_file(source_crop),
        "required_evidence": [
            "structure_segments.figure.page_bbox",
            "structure_segments.figure.image_width/image_height",
            "selected_segment_mask",
            "selected_crop_kind",
        ],
        "production_route": "ocsr-candidates --structure-segments --crop-qc --high-res-source-pdf",
    }
def _candidate_record(*, model_name: str, model: Any, phase: str, variant: str, source_crop: Path, prepared_crop: Path, checkpoint_hash: str | None, fixture_id: str) -> dict[str, Any]:
    return {
        "test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": fixture_id,
        "candidate_key": f"{phase}:{variant}", "phase": phase, "preprocess_variant": variant,
        "model_name": model_name, "status": model.status, "model_result_status": model.status, "model_version": model.model_version,
        "checkpoint_sha256": checkpoint_hash, "source_crop_sha256": sha256_file(source_crop), "input_sha256": sha256_file(prepared_crop),
        "input_path": str(prepared_crop), "raw_smiles": model.raw_smiles, "model_confidence": model.confidence,
        "runtime_seconds": model.runtime_seconds, "error_code": model.error_code, "error_message": model.error_message,
        "worker_runtime": getattr(model, "runtime_metadata", None),
        "mock_invocation_count": 0, "checkpoint_status": "MISS", "invocation_count": 1,
    }


def _assess_candidate(*, candidate: dict[str, Any], validator: JsonCommandRdkitValidationProvider, renderer: JsonCommandRdkitStructureRenderer, auditor: JsonCommandStereoAuditor, output_dir: Path, visual_review_response: Path | None, source_crop_sha256: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    validation = validator.validate_structure({"original_smiles": candidate["raw_smiles"], "emit_inchi": True}) if candidate.get("raw_smiles") else None
    validation_data = validation.payload if validation and validation.status == "SUCCESS" else {}
    canonical = validation_data.get("canonical_smiles_isomeric") if validation_data.get("parse_pass") is True else None
    rendered = renderer.render(canonical) if isinstance(canonical, str) else None
    render_path: Path | None = None
    if rendered and rendered.status == "SUCCESS" and rendered.png_bytes:
        safe_key = candidate["candidate_key"].replace(":", "_").lower()
        render_path = output_dir / "renders" / f"rdkit_{safe_key}.png"
        render_path.parent.mkdir(parents=True, exist_ok=True)
        render_path.write_bytes(rendered.png_bytes)
    review, _ = _read_review(visual_review_response, renderer_summary=rendered.audit_summary if rendered else None, crop_sha256=source_crop_sha256, candidate_key=candidate["candidate_key"])
    review.update({"test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": candidate["fixture_id"], "candidate_key": candidate["candidate_key"], "source_crop_sha256": source_crop_sha256, "render_path": str(render_path) if render_path else None, "render_sha256": sha256_file(render_path) if render_path else None})
    audit = auditor.audit(canonical) if isinstance(canonical, str) else {"status": "FAILED", "error_code": "RAW_SMILES_MISSING"}
    stereo_status = "STEREO_NOT_APPLICABLE" if audit.get("status") == "SUCCESS" and audit.get("stereo_type") == "NONE" else "STEREO_UNRESOLVED"
    rdkit = {"test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": candidate["fixture_id"], "candidate_key": candidate["candidate_key"], "rdkit_status": validation.status if validation else "NOT_RUN", "rdkit_version": validation.rdkit_version if validation else None, "validation": validation_data, "canonical_smiles_isomeric": canonical, "error_code": validation.error_code if validation else "RAW_SMILES_MISSING", "error_message": validation.error_message if validation else "Model returned no raw SMILES."}
    stereo = {"test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": candidate["fixture_id"], "candidate_key": candidate["candidate_key"], "stereo_status": stereo_status, "rdkit_stereo_audit": audit}
    candidate["rdkit_status"] = rdkit["rdkit_status"]
    candidate["canonical_smiles_isomeric"] = canonical
    candidate["visual_status"] = review["review_status"]
    candidate["stereo_status"] = stereo_status
    candidate["render_path"] = review["render_path"]
    return rdkit, review, stereo


def _stable_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in candidates:
        canonical = item.get("canonical_smiles_isomeric")
        if isinstance(canonical, str) and item.get("visual_status") == "VISUAL_REVIEW_PASS":
            groups.setdefault(canonical, []).append(item)
    return max(groups.values(), key=len, default=[])


def _run_variants(*, phase: str, source_crop: Path, adapter: OcsrAdapter, input_record: dict[str, Any], output_dir: Path, validator: JsonCommandRdkitValidationProvider, renderer: JsonCommandRdkitStructureRenderer, auditor: JsonCommandStereoAuditor, visual_review_response: Path | None, checkpoint_hash: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    prepared = _prepare_variants(source_crop, output_dir / "preprocessed" / phase, set(_VARIANTS))
    candidates: list[dict[str, Any]] = []
    validations: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    stereos: list[dict[str, Any]] = []
    source_sha = sha256_file(source_crop)
    for variant in _VARIANTS:
        topology = denoise_topology_check(prepared["RGB"], prepared[variant]) if variant == "DENOISE" else None
        if topology and topology["status"] == "DENOISE_TOPOLOGY_DAMAGE":
            candidate = {"test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "candidate_key": f"{phase}:{variant}", "phase": phase, "preprocess_variant": variant, "model_name": "MolScribe", "status": "SKIPPED", "model_result_status": "SKIPPED", "checkpoint_sha256": checkpoint_hash, "source_crop_sha256": source_sha, "input_sha256": sha256_file(prepared[variant]), "input_path": str(prepared[variant]), "raw_smiles": None, "model_confidence": None, "runtime_seconds": 0.0, "worker_runtime": None, "error_code": "DENOISE_TOPOLOGY_DAMAGE", "error_message": "Denoising changed connected components, ring closures, or endpoints; candidate excluded.", "denoise_topology_check": topology, "mock_invocation_count": 0, "checkpoint_status": "MISS", "invocation_count": 0}
        else:
            model = adapter.run(prepared[variant], variant, {"request_id": f"{input_record['fixture_id']}:{phase}:{variant}"})
            candidate = _candidate_record(model_name="MolScribe", model=model, phase=phase, variant=variant, source_crop=source_crop, prepared_crop=prepared[variant], checkpoint_hash=checkpoint_hash, fixture_id=input_record["fixture_id"])
            if topology:
                candidate["denoise_topology_check"] = topology
        if candidate["status"] == "SKIPPED":
            candidates.append(candidate)
            validations.append({"test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "candidate_key": candidate["candidate_key"], "rdkit_status": "NOT_RUN", "error_code": candidate["error_code"], "error_message": candidate["error_message"]})
            stereos.append({"test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "candidate_key": candidate["candidate_key"], "stereo_status": "STEREO_UNRESOLVED", "rdkit_stereo_audit": {"status": "NOT_RUN", "error_code": candidate["error_code"]}})
            continue
        rdkit, review, stereo = _assess_candidate(candidate=candidate, validator=validator, renderer=renderer, auditor=auditor, output_dir=output_dir, visual_review_response=visual_review_response, source_crop_sha256=source_sha)
        candidates.append(candidate); validations.append(rdkit); reviews.append(review); stereos.append(stereo)
    return candidates, validations, reviews, stereos


def run_structure_crop_real_smoke(*, crop: Path, context_crop: Path, figure_image: Path, compound_label: str, reaction_role: str, config_path: Path, output_dir: Path, fixture_manifest: Path, molscribe_command: tuple[str, ...], molscribe_checkpoint: Path, rdkit_command: tuple[str, ...], rdkit_render_command: tuple[str, ...], stereo_audit_command: tuple[str, ...], visual_review_response: Path | None = None, decimer_command: tuple[str, ...] | None = None, decimer_checkpoint: Path | None = None, decimer_timeout_seconds: int = 90, molscribe_startup_timeout_seconds: int = 180, source_pdf: Path | None = None, source_page_number: int | None = None) -> dict[str, Any]:
    """Execute the production-equivalent safety decisions without production output."""
    if not molscribe_command or not molscribe_checkpoint.is_file():
        raise ValueError("A real MolScribe command and immutable checkpoint are required; no mock/fallback is available.")
    if decimer_timeout_seconds <= 0:
        raise ValueError("decimer_timeout_seconds must be positive")
    if not config_path.is_file():
        raise FileNotFoundError(f"config does not exist: {config_path}")
    output_dir = output_dir.resolve(); output_dir.mkdir(parents=True, exist_ok=True)
    input_record = build_test_structure_input(crop=crop.resolve(), context_crop=context_crop.resolve(), figure_image=figure_image.resolve(), compound_label=compound_label, reaction_role=reaction_role, fixture_manifest=fixture_manifest.resolve())
    validate_test_structure_input(input_record)
    atomic_write_json(output_dir / "test_structure_input.artifact.json", input_record)
    adapter = PersistentMolScribeWorkerAdapter(command=molscribe_command, checkpoint_path=molscribe_checkpoint.resolve(), inference_timeout_seconds=180, startup_timeout_seconds=molscribe_startup_timeout_seconds, model_version="1.1.1")
    adapter.start()
    validator = JsonCommandRdkitValidationProvider(rdkit_command, timeout_seconds=60)
    renderer = JsonCommandRdkitStructureRenderer(rdkit_render_command, timeout_seconds=60)
    auditor = JsonCommandStereoAuditor(stereo_audit_command, timeout_seconds=60)
    input_quality = assess_ocsr_image(crop.resolve())
    candidates: list[dict[str, Any]] = []; validations: list[dict[str, Any]] = []; reviews: list[dict[str, Any]] = []; stereos: list[dict[str, Any]] = []
    stable: list[dict[str, Any]] = []
    recrop_path: Path | None = None
    recrop_info: dict[str, Any] = {"status": "RECROP_NOT_NEEDED"}
    if input_quality["status"] == "RECROP_REQUIRED":
        recrop_path, recrop_info = _wide_recrop(figure_image=figure_image.resolve(), fixture_manifest=fixture_manifest.resolve(), compound_label=compound_label, output_dir=output_dir, source_crop=crop.resolve(), source_pdf=source_pdf.resolve() if source_pdf else None, source_page_number=source_page_number)
        if recrop_path is not None:
            recrop_info["triggering_input_quality"] = input_quality
            recrop_quality = assess_ocsr_image(recrop_path)
            recrop_info["post_recrop_input_quality"] = recrop_quality
            if recrop_quality["status"] == "RECROP_REQUIRED":
                recrop_info["status"] = "RECROP_INSUFFICIENT_REVIEW_REQUIRED"
            else:
                more, more_validations, more_reviews, more_stereos = _run_variants(phase="recrop", source_crop=recrop_path, adapter=adapter, input_record=input_record, output_dir=output_dir, validator=validator, renderer=renderer, auditor=auditor, visual_review_response=visual_review_response.resolve() if visual_review_response else None, checkpoint_hash=sha256_file(molscribe_checkpoint))
                candidates.extend(more); validations.extend(more_validations); reviews.extend(more_reviews); stereos.extend(more_stereos)
                stable = _stable_candidates(more)
    else:
        candidates, validations, reviews, stereos = _run_variants(phase="initial", source_crop=crop.resolve(), adapter=adapter, input_record=input_record, output_dir=output_dir, validator=validator, renderer=renderer, auditor=auditor, visual_review_response=visual_review_response.resolve() if visual_review_response else None, checkpoint_hash=sha256_file(molscribe_checkpoint))
        stable = _stable_candidates(candidates)
        if len(stable) < 2:
            recrop_path, recrop_info = _wide_recrop(figure_image=figure_image.resolve(), fixture_manifest=fixture_manifest.resolve(), compound_label=compound_label, output_dir=output_dir, source_crop=crop.resolve(), source_pdf=source_pdf.resolve() if source_pdf else None, source_page_number=source_page_number)
        if recrop_path is not None:
            more, more_validations, more_reviews, more_stereos = _run_variants(phase="recrop", source_crop=recrop_path, adapter=adapter, input_record=input_record, output_dir=output_dir, validator=validator, renderer=renderer, auditor=auditor, visual_review_response=visual_review_response.resolve() if visual_review_response else None, checkpoint_hash=sha256_file(molscribe_checkpoint))
            candidates.extend(more); validations.extend(more_validations); reviews.extend(more_reviews); stereos.extend(more_stereos)
            stable = _stable_candidates(more)
    final_phase_candidates = [item for item in candidates if item["phase"] == ("recrop" if recrop_path else "initial") and item.get("status") != "SKIPPED"]
    forced = ("PREPROCESS_STABILITY_FAILED",) if len(stable) < 2 else ()
    if any(item.get("visual_status") != "VISUAL_REVIEW_PASS" for item in final_phase_candidates):
        forced = (*forced, "VISUAL_REVIEW_MISMATCH_OR_PENDING")
    escalation_reasons = _secondary_escalation_reasons(mode="adaptive", crop={}, segment=None, candidates=final_phase_candidates, confidence_threshold=0.6, forced=forced)
    decimer_record: dict[str, Any] | None = None
    if escalation_reasons and decimer_command and decimer_checkpoint and decimer_checkpoint.exists():
        decimer = DecimerImageTransformerAdapter(command=_command_with_checkpoint(decimer_command, decimer_checkpoint), checkpoint_path=decimer_checkpoint.resolve(), timeout_seconds=decimer_timeout_seconds, model_version="configured")
        decimer_input = _prepare_variants(recrop_path or crop.resolve(), output_dir / "preprocessed" / "decimer", {"RGB"})["RGB"]
        model = decimer.run(decimer_input, "RGB", {"request_id": f"{input_record['fixture_id']}:decimer:RGB"})
        decimer_record = _candidate_record(model_name="DECIMER_IMAGE_TRANSFORMER", model=model, phase="decimer", variant="RGB", source_crop=recrop_path or crop.resolve(), prepared_crop=decimer_input, checkpoint_hash=sha256_file(decimer_checkpoint), fixture_id=input_record["fixture_id"])
        rdkit, review, stereo = _assess_candidate(candidate=decimer_record, validator=validator, renderer=renderer, auditor=auditor, output_dir=output_dir, visual_review_response=visual_review_response.resolve() if visual_review_response else None, source_crop_sha256=sha256_file(recrop_path or crop.resolve()))
        candidates.append(decimer_record); validations.append(rdkit); reviews.append(review); stereos.append(stereo)
    elif escalation_reasons:
        decimer_record = {"test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "model_name": "DECIMER_IMAGE_TRANSFORMER", "model_result_status": "NOT_AVAILABLE", "error_code": "DECIMER_NOT_CONFIGURED", "error_message": "Secondary model was required but no real DECIMER command/checkpoint was supplied.", "secondary_escalation_reasons": list(escalation_reasons), "mock_invocation_count": 0, "invocation_count": 0}
        candidates.append(decimer_record)
    # A DECIMER result is additional evidence only; it never replaces the stable MolScribe pair.
    preprocess_pass = len(stable) >= 2
    selected = stable[0] if preprocess_pass else None
    stereo_selected = next((item for item in stereos if selected and item["candidate_key"] == selected["candidate_key"]), None)
    passed = bool(preprocess_pass and selected and stereo_selected and stereo_selected["stereo_status"] == "STEREO_NOT_APPLICABLE")
    ocsr = {"schema_name": "test_ocsr_candidates", "schema_version": "1.0.0", "test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "input_quality": input_quality, "preprocess_stability_status": "PREPROCESS_STABILITY_PASS" if preprocess_pass else "PREPROCESS_STABILITY_FAILED", "candidates": candidates, "secondary_escalation_reasons": list(escalation_reasons), "recrop": recrop_info}
    rdkit_output = {"schema_name": "test_rdkit_validation", "schema_version": "1.0.0", "test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "validations": validations}
    visual_output = {"schema_name": "test_visual_structure_review", "schema_version": "1.0.0", "test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "reviews": reviews}
    stereo_output = {"schema_name": "test_stereo_evidence", "schema_version": "1.0.0", "test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "evidence": stereos}
    for path, value in ((output_dir / "test_ocsr_candidates.json", ocsr), (output_dir / "test_rdkit_validation.json", rdkit_output), (output_dir / "test_visual_structure_review.json", visual_output), (output_dir / "test_stereo_evidence.json", stereo_output)):
        validate_test_only_output(value); atomic_write_json(path, value)
    review_queue = {"schema_name": "test_structure_review_queue", "schema_version": "1.0.0", "test_only": True, "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "status": "EMPTY" if passed else "REVIEW_REQUIRED", "reasons": [] if passed else ["PREPROCESS_STABILITY_FAILED" if not preprocess_pass else "STEREO_EVIDENCE_UNRESOLVED", *list(escalation_reasons)]}
    validate_test_only_output(review_queue); atomic_write_json(output_dir / "review_queue.json", review_queue)
    worker_metrics = adapter.provenance_config()
    adapter.close()
    report = {"schema_name": "structure_crop_real_smoke_report", "schema_version": "1.2.0", "test_only": True, "status": "COMPONENT_STRUCTURE_SMOKE_PASS" if passed else "COMPONENT_STRUCTURE_SMOKE_REVIEW_REQUIRED", "release_to_graph": False, "release_to_csv": False, "fixture_id": input_record["fixture_id"], "input_sha256": input_record["crop_sha256"], "preprocess_stability_status": ocsr["preprocess_stability_status"], "molscribe_invocation_count": sum(int(item.get("invocation_count", 0)) for item in candidates if item.get("model_name") == "MolScribe"), "molscribe_worker_model_load_count": 1, "molscribe_worker_restart_count": worker_metrics.get("worker_restart_count", 0), "molscribe_worker_runtime": worker_metrics.get("runtime", {}), "decimer_invocation_count": 1 if decimer_record and decimer_record.get("invocation_count") == 1 else 0, "mock_invocation_count": 0, "manual_smiles_injection_count": 0, "visual_review_count": len(reviews), "recrop": recrop_info, "secondary_escalation_reasons": list(escalation_reasons), "outputs": {"input": str(output_dir / "test_structure_input.artifact.json"), "ocsr": str(output_dir / "test_ocsr_candidates.json"), "rdkit": str(output_dir / "test_rdkit_validation.json"), "visual": str(output_dir / "test_visual_structure_review.json"), "stereo": str(output_dir / "test_stereo_evidence.json"), "review_queue": str(output_dir / "review_queue.json")}}
    validate_test_only_output(report); atomic_write_json(output_dir / "structure_crop_real_smoke_report.json", report)
    return report
