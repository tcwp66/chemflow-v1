"""Hash-bound raw MolScribe collection for Codex direct delivery.

This is intentionally not the production OCSR stage.  Production OCSR keeps
its crop-QC and human-review routing unchanged.  A user-authorized
``CODEX_DIRECT_DELIVERY`` may collect *raw* MolScribe strings from selected
public structure crops so Codex can visually audit them before writing a
non-formal CSV.  It never repairs SMILES, assigns labels or reaction roles,
or grants any release status.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from chem_workflow.config import load_config
from chem_workflow.io import atomic_write_json, load_json, sha256_file, write_jsonl
from chem_workflow.modules.codex_direct_delivery.authorization import (
    resolve_direct_delivery_authorization,
)
from chem_workflow.modules.ocsr import PersistentMolScribeWorkerAdapter
from chem_workflow.modules.ocsr.input_quality import (
    OcsrInputPolicy,
    assess_ocsr_image,
    plan_and_render_adaptive_pdf_crop,
)


DIRECT_OCSR_VERSION = "codex-direct-ocsr-1.3.0"


class DirectOcsrError(ValueError):
    """Raised when an authorized direct raw-candidate collection is invalid."""


def _authorize(*, document_id: str, source_pdf: Path, release_policy: Path) -> tuple[dict[str, Any], str]:
    if not document_id:
        raise DirectOcsrError("document_id must be non-empty")
    if not source_pdf.is_file():
        raise DirectOcsrError(f"source PDF does not exist: {source_pdf}")
    if not release_policy.is_file():
        raise DirectOcsrError(f"release policy does not exist: {release_policy}")
    source_hash = sha256_file(source_pdf)
    policy = load_config(release_policy)
    try:
        return (
            resolve_direct_delivery_authorization(
                policy, document_id=document_id, source_pdf_sha256=source_hash
            ),
            source_hash,
        )
    except ValueError as exc:
        raise DirectOcsrError(str(exc)) from exc


def collect_raw_molscribe_candidates(
    *,
    document_id: str,
    source_pdf: Path,
    release_policy: Path,
    structure_segments: Path,
    figure_ids: set[str],
    segment_ids: set[str] | None = None,
    worker_command: tuple[str, ...],
    checkpoint: Path,
    output_dir: Path,
    inference_timeout_seconds: int,
    startup_timeout_seconds: int,
    input_policy: OcsrInputPolicy | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """Collect raw candidates only from policy-compliant, source-bound crops.

    Direct delivery has the same input-evidence requirement as production
    OCSR.  In particular, a small segmentation raster is not an admissible
    substitute for a high-resolution source-PDF crop.  The direct path may
    still retain an explicit ``INPUT_BLOCKED`` row when no compliant crop can
    be rendered, but it must never send that low-resolution image to
    MolScribe.
    """

    override, source_hash = _authorize(
        document_id=document_id,
        source_pdf=source_pdf.resolve(),
        release_policy=release_policy.resolve(),
    )
    if not structure_segments.is_file():
        raise DirectOcsrError(f"structure_segments does not exist: {structure_segments}")
    if not figure_ids:
        raise DirectOcsrError("at least one figure id is required")
    if not worker_command:
        raise DirectOcsrError("MolScribe worker command must be non-empty")
    if not checkpoint.is_file():
        raise DirectOcsrError(f"MolScribe checkpoint does not exist: {checkpoint}")
    if config_path is not None and not config_path.is_file():
        raise DirectOcsrError(f"config does not exist: {config_path}")
    active_policy = input_policy or OcsrInputPolicy()

    payload = load_json(structure_segments)
    if not isinstance(payload, dict):
        raise DirectOcsrError("structure_segments must be a JSON object")
    raw_segments = payload.get("segments")
    if not isinstance(raw_segments, list):
        raise DirectOcsrError("structure_segments does not contain a segments list")
    figures = {
        str(item.get("figure_id")): item
        for item in payload.get("figures", [])
        if isinstance(item, dict) and isinstance(item.get("figure_id"), str)
    }
    selected: list[dict[str, Any]] = []
    for segment in raw_segments:
        if not isinstance(segment, dict) or segment.get("figure_id") not in figure_ids:
            continue
        if segment_ids is not None and str(segment.get("segment_id") or "") not in segment_ids:
            continue
        selected.append(segment)
    selected.sort(key=lambda value: (str(value.get("figure_id")), str(value.get("segment_id"))))
    if not selected:
        raise DirectOcsrError("no usable structure crops were selected")

    output_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = output_dir / "codex_direct_molscribe_candidates.jsonl"
    manifest_path = output_dir / "codex_direct_molscribe_manifest.json"
    if jsonl_path.exists() or manifest_path.exists():
        raise DirectOcsrError("direct OCSR output already exists; use a new run_id")

    prepared: list[tuple[int, dict[str, Any], Path, str, dict[str, Any], dict[str, Any] | None, Path | None]] = []
    rows_by_index: dict[int, dict[str, Any]] = {}
    for index, segment in enumerate(selected, start=1):
        request_id = f"direct-molscribe-{index:03d}"
        native_crop, native_kind = _native_direct_crop(segment)
        initial_quality: dict[str, Any] | None = None
        initial_error: str | None = None
        if native_crop is not None:
            try:
                initial_quality = assess_ocsr_image(native_crop, policy=active_policy)
            except (OSError, ValueError) as exc:
                initial_error = f"{type(exc).__name__}: {exc}"[:500]

        input_plan: dict[str, Any]
        chosen_crop = native_crop
        crop_kind = native_kind or "unavailable"
        final_quality = initial_quality
        if initial_quality is None or initial_quality.get("status") != "SUITABLE":
            chosen_crop, input_plan = plan_and_render_adaptive_pdf_crop(
                source_pdf=source_pdf.resolve(),
                segment=segment,
                figure=figures.get(str(segment.get("figure_id") or "")),
                selected_crop_kind="expanded_masked",
                output_dir=output_dir / "adaptive_pdf_inputs" / _safe_segment_id(str(segment.get("segment_id") or index)),
                policy=active_policy,
            )
            final_quality = input_plan.get("final_quality") if isinstance(input_plan.get("final_quality"), dict) else None
            crop_kind = "adaptive_pdf_render"
        else:
            input_plan = {
                "planner_version": "direct-native-ocsr-input-1.0.0",
                "status": "NATIVE_CROP_ACCEPTED",
                "reason": None,
                "selected_crop_path": str(native_crop),
                "selected_crop_sha256": sha256_file(native_crop),
                "policy": active_policy.to_dict(),
                "policy_sha256": active_policy.fingerprint,
                "final_quality": initial_quality,
            }

        base = {
            "request_id": request_id,
            "segment_id": segment.get("segment_id"),
            "source_figure_id": segment.get("figure_id"),
            "original_segment_crop_path": str(native_crop) if native_crop is not None else None,
            "original_segment_crop_sha256": sha256_file(native_crop) if native_crop is not None else None,
            "original_segment_crop_kind": native_kind,
            "input_quality": {"initial": initial_quality, "final": final_quality, "initial_error": initial_error},
            "input_plan": input_plan,
        }
        if chosen_crop is None:
            rows_by_index[index] = {
                **base,
                "source_crop_path": None,
                "source_crop_sha256": None,
                "crop_kind": "unavailable",
                "status": "INPUT_BLOCKED",
                "molscribe_raw_candidate": None,
                "model_confidence": None,
                "model_version": None,
                "runtime_seconds": 0.0,
                "error_code": str(input_plan.get("reason") or "ADAPTIVE_OCSR_INPUT_BLOCKED"),
                "error_message": "MolScribe was not invoked because no source-bound OCSR input satisfied the direct-delivery input policy.",
                "runtime_metadata": {},
            }
            continue
        prepared.append((index, segment, chosen_crop, crop_kind, base, final_quality, native_crop))

    adapter = PersistentMolScribeWorkerAdapter(
        command=worker_command,
        checkpoint_path=checkpoint,
        inference_timeout_seconds=inference_timeout_seconds,
        startup_timeout_seconds=startup_timeout_seconds,
        model_version="1.1.1",
    )
    try:
        if prepared:
            adapter.start()
        for index, segment, crop, crop_kind, base, final_quality, _native_crop in prepared:
            result = adapter.run(crop, "SOURCE_CROP_UNMODIFIED", {"request_id": base["request_id"], "segment_id": segment.get("segment_id")})
            rows_by_index[index] = {
                **base,
                "source_crop_path": str(crop),
                "source_crop_sha256": sha256_file(crop),
                "crop_kind": crop_kind,
                "input_status": base["input_plan"].get("status"),
                "status": result.status,
                "molscribe_raw_candidate": result.raw_smiles,
                "model_confidence": result.confidence,
                "model_version": result.model_version,
                "runtime_seconds": result.runtime_seconds,
                "error_code": result.error_code,
                "error_message": result.error_message,
                "runtime_metadata": result.runtime_metadata or {},
            }
        adapter_details = adapter.provenance_config()
    finally:
        adapter.close()
    rows = [rows_by_index[index] for index in sorted(rows_by_index)]

    write_jsonl(jsonl_path, rows)
    manifest = {
        "manifest_version": DIRECT_OCSR_VERSION,
        "delivery_mode": "CODEX_DIRECT_DELIVERY",
        "formal_release": False,
        "purpose": "RAW_MOLSCRIBE_CANDIDATES_FOR_CODEX_VISUAL_AUDIT_ONLY",
        # Raw OCSR is a handoff, never an extraction terminal state.  Keep
        # this explicit so a successful model invocation cannot be narrated
        # or automated as a completed reaction extraction.
        "completion_status": "RAW_CANDIDATES_REVIEW_REQUIRED",
        "is_complete": False,
        "next_required_stage": "CODEX_CHEMICAL_REVIEW_AND_DIRECT_DELIVERY",
        "review_coverage": {
            "status": "NOT_STARTED",
            "reviewed_structure_count": 0,
            "total_structure_count": len(rows),
        },
        "document_id": document_id,
        "source_pdf": str(source_pdf.resolve()),
        "source_pdf_sha256": source_hash,
        "release_policy": str(release_policy.resolve()),
        "release_policy_sha256": sha256_file(release_policy),
        "config": {
            "path": str(config_path.resolve()) if config_path is not None else None,
            "sha256": sha256_file(config_path) if config_path is not None else None,
        },
        "authorization_override_id": override.get("override_id"),
        "authorization_scope": override.get("scope"),
        "structure_segments": {
            "path": str(structure_segments.resolve()),
            "sha256": sha256_file(structure_segments),
            "selected_figure_ids": sorted(figure_ids),
            "selected_segment_ids": sorted(segment_ids) if segment_ids is not None else None,
        },
        "molscribe": adapter_details,
        "ocsr_input_policy": {
            "value": active_policy.to_dict(),
            "sha256": active_policy.fingerprint,
        },
        "outputs": {
            "candidates_jsonl": {"path": str(jsonl_path), "sha256": sha256_file(jsonl_path)},
        },
        "candidate_count": len(rows),
        "success_count": sum(row["status"] == "SUCCESS" for row in rows),
        "failure_count": sum(row["status"] != "SUCCESS" for row in rows),
        "adaptive_rerender_count": sum(row.get("crop_kind") == "adaptive_pdf_render" for row in rows),
        "input_blocked_count": sum(row["status"] == "INPUT_BLOCKED" for row in rows),
        "codex_constraints": {
            "raw_candidate_only": True,
            "smiles_repair_permitted_only_in_later_user_authorized_review": True,
            "label_binding_or_reaction_pairing_not_performed_here": True,
            "formal_release_granted": False,
        },
    }
    atomic_write_json(manifest_path, manifest)
    return {
        "manifest_path": str(manifest_path),
        "candidates_path": str(jsonl_path),
        "candidate_count": len(rows),
        "success_count": manifest["success_count"],
        "failure_count": manifest["failure_count"],
        "adaptive_rerender_count": manifest["adaptive_rerender_count"],
        "input_blocked_count": manifest["input_blocked_count"],
    }


def _native_direct_crop(segment: dict[str, Any]) -> tuple[Path | None, str | None]:
    """Return the best declared raster only for initial quality assessment.

    The returned image is never enlarged or silently substituted.  An
    unsuitable raster triggers deterministic source-PDF rendering above.
    """

    candidates = segment.get("candidate_crop_paths")
    if isinstance(candidates, dict):
        for kind in ("expanded_masked", "raw_masked", "bbox"):
            value = candidates.get(kind)
            path = Path(value).resolve() if isinstance(value, str) and value else None
            if path is not None and path.is_file():
                return path, kind
    value = segment.get("structure_crop_path")
    path = Path(value).resolve() if isinstance(value, str) and value else None
    return (path, "structure_crop") if path is not None and path.is_file() else (None, None)


def _safe_segment_id(value: str) -> str:
    return "".join(character if character.isalnum() or character in {"-", "_"} else "_" for character in value)
